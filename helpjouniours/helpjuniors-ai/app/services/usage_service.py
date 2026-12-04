"""Daily and monthly Gemini API usage tracking with atomic budget reservation."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timezone

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.limits import CostAndQuotaLimits, evaluate_quota_budget
from app.models.job import UsageMetric

# In-process fallback lock for SQLite tests; PostgreSQL uses pg_advisory_xact_lock across workers.
_SQLITE_BUDGET_LOCK = asyncio.Lock()


class QuotaBudgetExhaustedError(Exception):
    """Raised when configured daily/monthly Gemini usage limits are exhausted."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message


@dataclass(frozen=True)
class BudgetReservation:
    """Represents one reserved Gemini API request slot against daily/monthly budgets."""

    metric_date: date
    provider: str
    model_name: str


def compute_estimated_cost_usd(
    *,
    settings: Settings,
    input_tokens: int | None,
    output_tokens: int | None,
) -> float | None:
    """Compute cost ONLY when reliable pricing rates are explicitly configured."""
    if (
        settings.gemini_input_cost_per_1m_usd is None
        or settings.gemini_output_cost_per_1m_usd is None
        or input_tokens is None
        or output_tokens is None
    ):
        return None

    cost = (
        (input_tokens / 1_000_000.0) * settings.gemini_input_cost_per_1m_usd
        + (output_tokens / 1_000_000.0) * settings.gemini_output_cost_per_1m_usd
    )
    return round(cost, 8)


class UsageBudgetService:
    """Enforces daily/monthly Gemini quotas safely under concurrent worker execution."""

    @staticmethod
    def _is_postgresql(session: AsyncSession) -> bool:
        bind = session.get_bind()
        return bind is not None and bind.dialect.name == "postgresql"

    async def _ensure_today_metric_row(
        self,
        session: AsyncSession,
        *,
        today: date,
        provider: str,
        model_name: str,
    ) -> UsageMetric:
        if self._is_postgresql(session):
            stmt = (
                pg_insert(UsageMetric)
                .values(metric_date=today, provider=provider, model_name=model_name)
                .on_conflict_do_nothing(
                    index_elements=["metric_date", "provider", "model_name"]
                )
            )
            await session.execute(stmt)
        else:
            existing = (
                await session.execute(
                    select(UsageMetric).where(
                        UsageMetric.metric_date == today,
                        UsageMetric.provider == provider,
                        UsageMetric.model_name == model_name,
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                try:
                    async with session.begin_nested():
                        session.add(
                            UsageMetric(
                                metric_date=today,
                                provider=provider,
                                model_name=model_name,
                            )
                        )
                        await session.flush()
                except IntegrityError:
                    pass

        row_stmt = select(UsageMetric).where(
            UsageMetric.metric_date == today,
            UsageMetric.provider == provider,
            UsageMetric.model_name == model_name,
        )
        if self._is_postgresql(session):
            row_stmt = row_stmt.with_for_update()
        return (await session.execute(row_stmt)).scalar_one()

    async def _read_usage_totals(
        self,
        session: AsyncSession,
        *,
        today: date,
        provider: str,
    ) -> tuple[int, int, int, int]:
        month_start = today.replace(day=1)

        daily_stmt = select(
            func.coalesce(func.sum(UsageMetric.requests_count), 0),
            func.coalesce(func.sum(UsageMetric.input_tokens), 0),
            func.coalesce(func.sum(UsageMetric.output_tokens), 0),
        ).where(
            UsageMetric.metric_date == today,
            UsageMetric.provider == provider,
        )
        daily_requests, daily_in, daily_out = (await session.execute(daily_stmt)).one()

        monthly_stmt = select(
            func.coalesce(func.sum(UsageMetric.requests_count), 0)
        ).where(
            UsageMetric.metric_date >= month_start,
            UsageMetric.metric_date <= today,
            UsageMetric.provider == provider,
        )
        monthly_requests = (await session.execute(monthly_stmt)).scalar_one()
        return int(daily_requests), int(monthly_requests), int(daily_in), int(daily_out)

    async def assert_within_budget(
        self,
        session: AsyncSession,
        *,
        settings: Settings,
        model_name: str,
        provider: str = "gemini",
    ) -> None:
        """Non-mutating pre-check used for fast rejection before queuing a job."""
        today = datetime.now(timezone.utc).date()
        daily_requests, monthly_requests, daily_in, daily_out = await self._read_usage_totals(
            session, today=today, provider=provider
        )
        limits = CostAndQuotaLimits.from_settings(settings)
        evaluation = evaluate_quota_budget(
            limits=limits,
            daily_requests=daily_requests,
            monthly_requests=monthly_requests,
            daily_tokens=daily_in + daily_out,
            daily_input_tokens=daily_in,
            daily_output_tokens=daily_out,
        )
        if not evaluation.allowed:
            raise QuotaBudgetExhaustedError(
                evaluation.error_code or "BUDGET_EXHAUSTED",
                evaluation.reason or "Configured Gemini API budget has been exhausted.",
            )

    async def reserve_request_slot(
        self,
        session: AsyncSession,
        *,
        settings: Settings,
        model_name: str,
        provider: str = "gemini",
    ) -> BudgetReservation:
        """Atomically verify budgets and reserve 1 request slot before calling Gemini.

        On PostgreSQL, uses `pg_advisory_xact_lock` + row locking (`FOR UPDATE`) and commits
        immediately so locks are never held across external Gemini HTTP requests.
        """
        today = datetime.now(timezone.utc).date()
        limits = CostAndQuotaLimits.from_settings(settings)

        async def _reserve_in_tx() -> BudgetReservation:
            if self._is_postgresql(session):
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
                    {"lock_key": f"budget:{provider}"},
                )

            metric = await self._ensure_today_metric_row(
                session, today=today, provider=provider, model_name=model_name
            )
            daily_requests, monthly_requests, daily_in, daily_out = await self._read_usage_totals(
                session, today=today, provider=provider
            )
            evaluation = evaluate_quota_budget(
                limits=limits,
                daily_requests=daily_requests,
                monthly_requests=monthly_requests,
                daily_tokens=daily_in + daily_out,
                daily_input_tokens=daily_in,
                daily_output_tokens=daily_out,
            )
            if not evaluation.allowed:
                raise QuotaBudgetExhaustedError(
                    evaluation.error_code or "BUDGET_EXHAUSTED",
                    evaluation.reason or "Configured Gemini API budget has been exhausted.",
                )

            metric.requests_count += 1
            await session.commit()
            return BudgetReservation(metric_date=today, provider=provider, model_name=model_name)

        if self._is_postgresql(session):
            return await _reserve_in_tx()

        async with _SQLITE_BUDGET_LOCK:
            return await _reserve_in_tx()

    async def reconcile_reservation(
        self,
        session: AsyncSession,
        *,
        reservation: BudgetReservation,
        settings: Settings,
        success: bool,
        input_tokens: int | None,
        output_tokens: int | None,
        pages_processed: int,
        cache_miss: bool = True,
    ) -> None:
        """Record tokens, outcome, and optional cost without double-counting `requests_count`."""

        async def _reconcile() -> None:
            metric = await self._ensure_today_metric_row(
                session,
                today=reservation.metric_date,
                provider=reservation.provider,
                model_name=reservation.model_name,
            )
            if cache_miss:
                metric.cache_misses += 1
            if success:
                metric.documents_processed += 1
                metric.pages_processed += pages_processed
            else:
                metric.failed_requests_count += 1

            if input_tokens is not None:
                metric.input_tokens += input_tokens
            if output_tokens is not None:
                metric.output_tokens += output_tokens

            cost = compute_estimated_cost_usd(
                settings=settings,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )
            if cost is not None:
                metric.estimated_cost_usd = round((metric.estimated_cost_usd or 0.0) + cost, 8)
            await session.flush()

        if self._is_postgresql(session):
            await _reconcile()
            return

        async with _SQLITE_BUDGET_LOCK:
            await _reconcile()

    async def release_reservation(
        self,
        session: AsyncSession,
        *,
        reservation: BudgetReservation,
    ) -> None:
        """Release a reserved slot ONLY when Gemini was never actually invoked."""

        async def _release() -> None:
            metric = await self._ensure_today_metric_row(
                session,
                today=reservation.metric_date,
                provider=reservation.provider,
                model_name=reservation.model_name,
            )
            if metric.requests_count > 0:
                metric.requests_count -= 1
            await session.commit()

        if self._is_postgresql(session):
            await _release()
            return

        async with _SQLITE_BUDGET_LOCK:
            await _release()

    async def record_cache_hit(
        self,
        session: AsyncSession,
        *,
        model_name: str,
        provider: str = "gemini",
    ) -> None:
        today = datetime.now(timezone.utc).date()

        async def _hit() -> None:
            metric = await self._ensure_today_metric_row(
                session, today=today, provider=provider, model_name=model_name
            )
            metric.cache_hits += 1
            await session.flush()

        if self._is_postgresql(session):
            await _hit()
            return

        async with _SQLITE_BUDGET_LOCK:
            await _hit()
