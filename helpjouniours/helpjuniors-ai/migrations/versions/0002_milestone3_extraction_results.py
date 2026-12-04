"""Milestone 3 extraction results table and job tracking columns.

Revision ID: 0002_milestone3_extraction
Revises: 0001_initial_foundation
Create Date: 2026-12-02 02:20:00
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0002_milestone3_extraction"
down_revision = "0001_initial_foundation"
branch_labels = None
depends_on = None

json_variant = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "extraction_results",
        sa.Column("file_hash", sa.String(length=64), nullable=False),
        sa.Column("cache_key", sa.String(length=128), nullable=False),
        sa.Column("gemini_model", sa.String(length=128), nullable=False),
        sa.Column("prompt_version", sa.String(length=64), nullable=False),
        sa.Column("schema_version", sa.String(length=64), nullable=False),
        sa.Column("mime_type", sa.String(length=128), nullable=False),
        sa.Column("file_size_bytes", sa.Integer(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("result_json", json_variant, nullable=False),
        sa.Column("warnings_json", json_variant, nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("estimated_cost_usd", sa.Float(), nullable=True),
        sa.Column("processing_duration_ms", sa.Integer(), nullable=True),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_extraction_results")),
        sa.UniqueConstraint("cache_key", name="uq_extraction_results_cache_key"),
    )
    op.create_index(
        "ix_extraction_results_file_hash",
        "extraction_results",
        ["file_hash"],
        unique=False,
    )

    with op.batch_alter_table("extraction_jobs") as batch_op:
        batch_op.add_column(sa.Column("document_title", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("mime_type", sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column("file_size_bytes", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "moderation_approved",
                sa.Boolean(),
                server_default=sa.text("false"),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "privacy_consent_granted",
                sa.Boolean(),
                server_default=sa.text("false"),
                nullable=False,
            )
        )
        batch_op.add_column(sa.Column("cache_key", sa.String(length=128), nullable=True))
        batch_op.add_column(
            sa.Column("extraction_result_id", sa.String(length=36), nullable=True)
        )
        batch_op.add_column(sa.Column("processing_duration_ms", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "cache_hit",
                sa.Boolean(),
                server_default=sa.text("false"),
                nullable=False,
            )
        )
        batch_op.create_foreign_key(
            op.f("fk_extraction_jobs_extraction_result_id_extraction_results"),
            "extraction_results",
            ["extraction_result_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index("ix_extraction_jobs_cache_key", ["cache_key"], unique=False)
        batch_op.create_index(
            "uq_extraction_jobs_active_hash_cache",
            ["file_hash", "cache_key"],
            unique=True,
            postgresql_where=sa.text("status IN ('pending', 'queued', 'processing')"),
            sqlite_where=sa.text("status IN ('pending', 'queued', 'processing')"),
        )

    with op.batch_alter_table("usage_metrics") as batch_op:
        batch_op.add_column(sa.Column("estimated_cost_usd", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("usage_metrics") as batch_op:
        batch_op.drop_column("estimated_cost_usd")

    with op.batch_alter_table("extraction_jobs") as batch_op:
        batch_op.drop_index("uq_extraction_jobs_active_hash_cache")
        batch_op.drop_index("ix_extraction_jobs_cache_key")
        batch_op.drop_constraint(
            op.f("fk_extraction_jobs_extraction_result_id_extraction_results"),
            type_="foreignkey",
        )
        batch_op.drop_column("cache_hit")
        batch_op.drop_column("processing_duration_ms")
        batch_op.drop_column("extraction_result_id")
        batch_op.drop_column("cache_key")
        batch_op.drop_column("privacy_consent_granted")
        batch_op.drop_column("moderation_approved")
        batch_op.drop_column("file_size_bytes")
        batch_op.drop_column("mime_type")
        batch_op.drop_column("document_title")

    op.drop_index("ix_extraction_results_file_hash", table_name="extraction_results")
    op.drop_table("extraction_results")
