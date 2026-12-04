"""Operational tables for extraction jobs, results, logs, model versions, cache, and quotas."""

from __future__ import annotations

import enum
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, JSONVariant, TimestampMixin, UUIDPrimaryKeyMixin


class JobStatus(str, enum.Enum):
    """Document extraction lifecycle statuses."""

    PENDING_APPROVAL = "pending_approval"
    PENDING = "pending"
    QUEUED = "queued"
    PROCESSING = "processing"
    EXTRACTION_COMPLETED = "extraction_completed"
    INDEXING = "indexing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    NEEDS_REVIEW = "needs_review"


class ModelVersion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Tracks active and historical AI/embedding/prompt versions for cache & reindex safety."""

    __tablename__ = "model_versions"
    __table_args__ = (
        UniqueConstraint("component", "version_tag", name="uq_model_versions_component_tag"),
    )

    component: Mapped[str] = mapped_column(String(32), nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    version_tag: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    schema_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    config_json: Mapped[dict[str, Any] | None] = mapped_column(JSONVariant, nullable=True)


class ExtractionResult(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Validated Gemini structured extraction payload keyed by content + config hash."""

    __tablename__ = "extraction_results"
    __table_args__ = (
        UniqueConstraint("cache_key", name="uq_extraction_results_cache_key"),
        Index("ix_extraction_results_file_hash", "file_hash"),
    )

    file_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    cache_key: Mapped[str] = mapped_column(String(128), nullable=False)
    gemini_model: Mapped[str] = mapped_column(String(128), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(64), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    result_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, nullable=False)
    warnings_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONVariant, nullable=True)

    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    processing_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)


class ExtractionJob(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persistent PostgreSQL-backed background job queue for document extraction."""

    __tablename__ = "extraction_jobs"
    __table_args__ = (
        Index("ix_extraction_jobs_status_created", "status", "created_at"),
        Index("ix_extraction_jobs_job_type_status", "job_type", "status", "created_at"),
        Index("ix_extraction_jobs_file_hash", "file_hash"),
        Index("ix_extraction_jobs_mongo_resource_id", "mongo_resource_id"),
        Index("ix_extraction_jobs_cache_key", "cache_key"),
        Index(
            "uq_extraction_jobs_active_hash_cache",
            "file_hash",
            "cache_key",
            unique=True,
            postgresql_where=text("status IN ('pending', 'queued', 'processing')"),
            sqlite_where=text("status IN ('pending', 'queued', 'processing')"),
        ),
    )

    job_type: Mapped[str] = mapped_column(
        String(32), default="extraction", server_default="extraction", nullable=False
    )
    mongo_resource_id: Mapped[str] = mapped_column(String(64), nullable=False)
    file_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_provider: Mapped[str] = mapped_column(String(32), nullable=False)
    access_scope: Mapped[str] = mapped_column(String(16), default="public", nullable=False)
    owner_clerk_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    document_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mime_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    file_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    moderation_approved: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    privacy_consent_granted: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    cache_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    extraction_result_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("extraction_results.id", ondelete="SET NULL"),
        nullable=True,
    )
    processing_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cache_hit: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )

    status: Mapped[str] = mapped_column(
        String(32),
        default=JobStatus.PENDING.value,
        nullable=False,
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)

    resume_from_page: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    pages_completed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pages_total: Mapped[int | None] = mapped_column(Integer, nullable=True)

    locked_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    logs: Mapped[list["ProcessingLog"]] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
    )
    result: Mapped["ExtractionResult | None"] = relationship(
        "ExtractionResult",
        foreign_keys=[extraction_result_id],
    )


class ProcessingLog(Base):
    """Structured execution log entries tied to an extraction job."""

    __tablename__ = "processing_logs"
    __table_args__ = (Index("ix_processing_logs_job_created", "job_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("extraction_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    level: Mapped[str] = mapped_column(String(16), default="INFO", nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    details_json: Mapped[dict[str, Any] | None] = mapped_column(JSONVariant, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    job: Mapped["ExtractionJob"] = relationship(back_populates="logs")


class CacheEntry(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persistent shared PostgreSQL L2 cache for extraction and future retrieval layers."""

    __tablename__ = "cache_entries"
    __table_args__ = (
        UniqueConstraint(
            "cache_namespace",
            "cache_key",
            "version_tag",
            name="uq_cache_entries_ns_key_ver",
        ),
        Index("ix_cache_entries_expires_at", "expires_at"),
    )

    cache_namespace: Mapped[str] = mapped_column(String(32), nullable=False)
    cache_key: Mapped[str] = mapped_column(String(128), nullable=False)
    version_tag: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    hit_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_hit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UsageMetric(TimestampMixin, Base):
    """Daily aggregated API, token, page, and cache usage metrics for cost control."""

    __tablename__ = "usage_metrics"
    __table_args__ = (
        UniqueConstraint(
            "metric_date",
            "provider",
            "model_name",
            name="uq_usage_metrics_date_provider_model",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    metric_date: Mapped[date] = mapped_column(Date, nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)

    requests_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_requests_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    estimated_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    pages_processed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    documents_processed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cache_hits: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cache_misses: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
