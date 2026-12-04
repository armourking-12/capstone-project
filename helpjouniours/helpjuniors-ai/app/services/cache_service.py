"""Persistent PostgreSQL extraction caching keyed by file hash and extraction config."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.job import CacheEntry, ExtractionResult

EXTRACTION_CACHE_NAMESPACE = "gemini_extraction"
INTELLIGENCE_CACHE_NAMESPACE = "document_intelligence"
CHAT_CACHE_NAMESPACE = "academic_chat"


def compute_intelligence_cache_key(
    *,
    extraction_result_id: str,
    file_hash: str,
    gemini_model: str,
    prompt_version: str,
    schema_version: str,
    max_output_tokens: int,
) -> str:
    """Derive deterministic cache key for Milestone 4 document intelligence."""
    canonical = json.dumps(
        {
            "layer": "intelligence",
            "extraction_result_id": extraction_result_id,
            "file_hash": file_hash,
            "gemini_model": gemini_model,
            "prompt_version": prompt_version,
            "schema_version": schema_version,
            "max_output_tokens": max_output_tokens,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_chat_cache_key(
    *,
    normalized_query: str,
    scope_key: str,
    context_fingerprint: str,
    gemini_model: str,
    prompt_version: str,
) -> str:
    """Derive deterministic cache key for grounded single-turn academic chat answers."""
    canonical = json.dumps(
        {
            "layer": "chat",
            "query": normalized_query,
            "scope_key": scope_key,
            "context_fingerprint": context_fingerprint,
            "gemini_model": gemini_model,
            "prompt_version": prompt_version,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_extraction_cache_key(
    *,
    file_hash: str,
    gemini_model: str,
    prompt_version: str,
    schema_version: str,
    max_output_tokens: int,
) -> str:
    """Derive deterministic cache key invalidating automatically on config/prompt/schema change."""
    canonical = json.dumps(
        {
            "file_hash": file_hash,
            "gemini_model": gemini_model,
            "prompt_version": prompt_version,
            "schema_version": schema_version,
            "max_output_tokens": max_output_tokens,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_version_tag(*, gemini_model: str, prompt_version: str, schema_version: str) -> str:
    tag = f"{gemini_model}:{prompt_version}:{schema_version}"
    return tag[:64]


class ExtractionCacheService:
    """Reads and writes validated extraction results in PostgreSQL cache_entries + extraction_results."""

    async def get_cached_result(
        self,
        session: AsyncSession,
        *,
        cache_key: str,
        version_tag: str,
    ) -> ExtractionResult | None:
        now = datetime.now(timezone.utc)
        cache_stmt = select(CacheEntry).where(
            CacheEntry.cache_namespace == EXTRACTION_CACHE_NAMESPACE,
            CacheEntry.cache_key == cache_key,
            CacheEntry.version_tag == version_tag,
        )
        cache_entry = (await session.execute(cache_stmt)).scalar_one_or_none()
        if cache_entry is None:
            return None

        if cache_entry.expires_at is not None:
            expires_at = cache_entry.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at <= now:
                await session.delete(cache_entry)
                await session.flush()
                return None

        result_stmt = select(ExtractionResult).where(ExtractionResult.cache_key == cache_key)
        result = (await session.execute(result_stmt)).scalar_one_or_none()
        if result is None:
            await session.delete(cache_entry)
            await session.flush()
            return None

        cache_entry.hit_count += 1
        cache_entry.last_hit_at = now
        return result

    async def purge_expired_entries(self, session: AsyncSession) -> int:
        """Delete expired cache entries from PostgreSQL and return count removed."""
        now = datetime.now(timezone.utc)
        stmt = delete(CacheEntry).where(
            CacheEntry.cache_namespace == EXTRACTION_CACHE_NAMESPACE,
            CacheEntry.expires_at.is_not(None),
            CacheEntry.expires_at <= now,
        )
        res = await session.execute(stmt)
        await session.flush()
        return int(res.rowcount or 0)

    async def store_result(
        self,
        session: AsyncSession,
        *,
        result: ExtractionResult,
        version_tag: str,
        ttl_days: int,
    ) -> ExtractionResult:
        existing = (
            await session.execute(
                select(ExtractionResult).where(ExtractionResult.cache_key == result.cache_key)
            )
        ).scalar_one_or_none()

        if existing is None:
            session.add(result)
            await session.flush()
            persisted = result
        else:
            existing.gemini_model = result.gemini_model
            existing.prompt_version = result.prompt_version
            existing.schema_version = result.schema_version
            existing.mime_type = result.mime_type
            existing.file_size_bytes = result.file_size_bytes
            existing.page_count = result.page_count
            existing.result_json = result.result_json
            existing.warnings_json = result.warnings_json
            existing.input_tokens = result.input_tokens
            existing.output_tokens = result.output_tokens
            existing.total_tokens = result.total_tokens
            existing.estimated_cost_usd = result.estimated_cost_usd
            existing.processing_duration_ms = result.processing_duration_ms
            await session.flush()
            persisted = existing

        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(days=ttl_days)
        cache_stmt = select(CacheEntry).where(
            CacheEntry.cache_namespace == EXTRACTION_CACHE_NAMESPACE,
            CacheEntry.cache_key == persisted.cache_key,
            CacheEntry.version_tag == version_tag,
        )
        cache_entry = (await session.execute(cache_stmt)).scalar_one_or_none()
        if cache_entry is None:
            session.add(
                CacheEntry(
                    cache_namespace=EXTRACTION_CACHE_NAMESPACE,
                    cache_key=persisted.cache_key,
                    version_tag=version_tag,
                    payload_json={"extraction_result_id": persisted.id},
                    expires_at=expires_at,
                    hit_count=0,
                )
            )
        else:
            cache_entry.payload_json = {"extraction_result_id": persisted.id}
            cache_entry.expires_at = expires_at

        await session.flush()
        return persisted


class NamespacedJsonCacheService:
    """Reusable versioned PostgreSQL JSON cache backed by `cache_entries`."""

    def __init__(self, namespace: str) -> None:
        self._namespace = namespace[:32]

    async def get_cached_payload(
        self,
        session: AsyncSession,
        *,
        cache_key: str,
        version_tag: str,
    ) -> dict[str, Any] | None:
        now = datetime.now(timezone.utc)
        stmt = select(CacheEntry).where(
            CacheEntry.cache_namespace == self._namespace,
            CacheEntry.cache_key == cache_key,
            CacheEntry.version_tag == version_tag,
        )
        entry = (await session.execute(stmt)).scalar_one_or_none()
        if entry is None:
            return None

        if entry.expires_at is not None:
            expires_at = entry.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at <= now:
                await session.delete(entry)
                await session.flush()
                return None

        entry.hit_count += 1
        entry.last_hit_at = now
        return dict(entry.payload_json)

    async def store_payload(
        self,
        session: AsyncSession,
        *,
        cache_key: str,
        version_tag: str,
        payload_json: dict[str, Any],
        ttl_days: int,
    ) -> CacheEntry:
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(days=ttl_days)
        stmt = select(CacheEntry).where(
            CacheEntry.cache_namespace == self._namespace,
            CacheEntry.cache_key == cache_key,
            CacheEntry.version_tag == version_tag,
        )
        entry = (await session.execute(stmt)).scalar_one_or_none()
        if entry is None:
            entry = CacheEntry(
                cache_namespace=self._namespace,
                cache_key=cache_key,
                version_tag=version_tag,
                payload_json=payload_json,
                expires_at=expires_at,
                hit_count=0,
            )
            session.add(entry)
        else:
            entry.payload_json = payload_json
            entry.expires_at = expires_at
        await session.flush()
        return entry

    async def purge_expired_entries(self, session: AsyncSession) -> int:
        now = datetime.now(timezone.utc)
        stmt = delete(CacheEntry).where(
            CacheEntry.cache_namespace == self._namespace,
            CacheEntry.expires_at.is_not(None),
            CacheEntry.expires_at <= now,
        )
        res = await session.execute(stmt)
        await session.flush()
        return int(res.rowcount or 0)
