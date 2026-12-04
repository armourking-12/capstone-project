"""Configurable cost-control, quota, and ingestion limits."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.config import Settings


@dataclass(frozen=True)
class CostAndQuotaLimits:
    """Immutable snapshot of active free-tier protection limits."""

    gemini_daily_request_limit: int
    gemini_monthly_request_limit: int
    gemini_daily_token_limit: int
    max_pages_per_document: int
    max_file_size_bytes: int
    gemini_max_daily_input_tokens: int = 400_000
    gemini_max_daily_output_tokens: int = 100_000

    @classmethod
    def from_settings(cls, settings: Settings) -> "CostAndQuotaLimits":
        return cls(
            gemini_daily_request_limit=settings.gemini_daily_request_limit,
            gemini_monthly_request_limit=settings.gemini_monthly_request_limit,
            gemini_daily_token_limit=settings.gemini_daily_token_limit,
            max_pages_per_document=settings.max_pages_per_document,
            max_file_size_bytes=settings.max_file_size_mb * 1024 * 1024,
            gemini_max_daily_input_tokens=settings.gemini_max_daily_input_tokens,
            gemini_max_daily_output_tokens=settings.gemini_max_daily_output_tokens,
        )


@dataclass(frozen=True)
class QuotaEvaluation:
    """Result of checking current usage against configured limits."""

    allowed: bool
    error_code: str | None = None
    reason: str | None = None


def evaluate_quota_budget(
    *,
    limits: CostAndQuotaLimits,
    daily_requests: int,
    monthly_requests: int,
    daily_tokens: int,
    daily_input_tokens: int = 0,
    daily_output_tokens: int = 0,
) -> QuotaEvaluation:
    """Determine whether a new Gemini call stays inside configured free-tier caps."""
    if daily_requests >= limits.gemini_daily_request_limit:
        return QuotaEvaluation(
            allowed=False,
            error_code="DAILY_REQUEST_BUDGET_EXHAUSTED",
            reason=(
                f"Daily Gemini request cap reached "
                f"({daily_requests}/{limits.gemini_daily_request_limit})."
            ),
        )
    if monthly_requests >= limits.gemini_monthly_request_limit:
        return QuotaEvaluation(
            allowed=False,
            error_code="MONTHLY_REQUEST_BUDGET_EXHAUSTED",
            reason=(
                f"Monthly Gemini request cap reached "
                f"({monthly_requests}/{limits.gemini_monthly_request_limit})."
            ),
        )
    if daily_input_tokens >= limits.gemini_max_daily_input_tokens:
        return QuotaEvaluation(
            allowed=False,
            error_code="DAILY_INPUT_TOKEN_BUDGET_EXHAUSTED",
            reason=(
                f"Daily Gemini input token cap reached "
                f"({daily_input_tokens}/{limits.gemini_max_daily_input_tokens})."
            ),
        )
    if daily_output_tokens >= limits.gemini_max_daily_output_tokens:
        return QuotaEvaluation(
            allowed=False,
            error_code="DAILY_OUTPUT_TOKEN_BUDGET_EXHAUSTED",
            reason=(
                f"Daily Gemini output token cap reached "
                f"({daily_output_tokens}/{limits.gemini_max_daily_output_tokens})."
            ),
        )
    if daily_tokens >= limits.gemini_daily_token_limit:
        return QuotaEvaluation(
            allowed=False,
            error_code="DAILY_TOKEN_BUDGET_EXHAUSTED",
            reason=(
                f"Daily Gemini token cap reached "
                f"({daily_tokens}/{limits.gemini_daily_token_limit})."
            ),
        )
    return QuotaEvaluation(allowed=True)
