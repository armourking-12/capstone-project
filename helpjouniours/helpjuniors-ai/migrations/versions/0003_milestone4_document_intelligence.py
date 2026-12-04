"""Milestone 4 Document Intelligence normalized tables and extraction job type tracking.

Revision ID: 0003_milestone4_intelligence
Revises: 0002_milestone3_extraction
Create Date: 2026-12-02 03:12:00
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0003_milestone4_intelligence"
down_revision = "0002_milestone3_extraction"
branch_labels = None
depends_on = None

json_variant = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    with op.batch_alter_table("extraction_jobs") as batch_op:
        batch_op.add_column(
            sa.Column(
                "job_type",
                sa.String(length=32),
                server_default="extraction",
                nullable=False,
            )
        )
        batch_op.create_index(
            "ix_extraction_jobs_job_type_status",
            ["job_type", "status", "created_at"],
            unique=False,
        )

    op.create_table(
        "academic_subjects",
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("normalized_name", sa.String(length=255), nullable=False),
        sa.Column("subject_code", sa.String(length=64), nullable=True),
        sa.Column("normalized_subject_code", sa.String(length=64), nullable=True),
        sa.Column("university_name", sa.String(length=255), nullable=True),
        sa.Column(
            "normalized_university_name",
            sa.String(length=255),
            server_default="",
            nullable=False,
        ),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("aliases_json", json_variant, nullable=True),
        sa.Column("metadata_json", json_variant, nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_academic_subjects")),
        sa.UniqueConstraint(
            "normalized_university_name",
            "normalized_name",
            name="uq_academic_subjects_univ_norm_name",
        ),
    )
    op.create_index(
        "ix_academic_subjects_normalized_name",
        "academic_subjects",
        ["normalized_name"],
        unique=False,
    )
    op.create_index(
        "ix_academic_subjects_univ_subject_code",
        "academic_subjects",
        ["normalized_university_name", "normalized_subject_code"],
        unique=False,
    )

    op.create_table(
        "academic_documents",
        sa.Column("extraction_result_id", sa.String(length=36), nullable=False),
        sa.Column("extraction_job_id", sa.String(length=36), nullable=True),
        sa.Column("intelligence_job_id", sa.String(length=36), nullable=True),
        sa.Column("mongo_resource_id", sa.String(length=64), nullable=False),
        sa.Column("file_hash", sa.String(length=64), nullable=False),
        sa.Column("owner_clerk_id", sa.String(length=128), nullable=True),
        sa.Column(
            "access_scope",
            sa.String(length=16),
            server_default="public",
            nullable=False,
        ),
        sa.Column(
            "moderation_approved",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("document_title", sa.String(length=255), nullable=True),
        sa.Column(
            "document_type",
            sa.String(length=64),
            server_default="other",
            nullable=False,
        ),
        sa.Column("university_name", sa.String(length=255), nullable=True),
        sa.Column(
            "normalized_university_name",
            sa.String(length=255),
            server_default="",
            nullable=False,
        ),
        sa.Column("subject_id", sa.String(length=36), nullable=True),
        sa.Column("course_code", sa.String(length=64), nullable=True),
        sa.Column("exam_year", sa.Integer(), nullable=True),
        sa.Column("semester", sa.String(length=64), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("confidence_score", sa.Float(), nullable=True),
        sa.Column("intelligence_model", sa.String(length=128), nullable=True),
        sa.Column("prompt_version", sa.String(length=64), nullable=True),
        sa.Column("schema_version", sa.String(length=64), nullable=True),
        sa.Column("cache_key", sa.String(length=128), nullable=True),
        sa.Column("metadata_json", json_variant, nullable=True),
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
        sa.CheckConstraint(
            "access_scope IN ('public', 'private')",
            name=op.f("ck_academic_documents_valid_access_scope"),
        ),
        sa.CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0.0 AND confidence_score <= 1.0)",
            name=op.f("ck_academic_documents_valid_confidence_score"),
        ),
        sa.ForeignKeyConstraint(
            ["extraction_job_id"],
            ["extraction_jobs.id"],
            name=op.f("fk_academic_documents_extraction_job_id_extraction_jobs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["extraction_result_id"],
            ["extraction_results.id"],
            name=op.f("fk_academic_documents_extraction_result_id_extraction_results"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["intelligence_job_id"],
            ["extraction_jobs.id"],
            name=op.f("fk_academic_documents_intelligence_job_id_extraction_jobs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["subject_id"],
            ["academic_subjects.id"],
            name=op.f("fk_academic_documents_subject_id_academic_subjects"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_academic_documents")),
        sa.UniqueConstraint(
            "extraction_result_id",
            name="uq_academic_documents_extraction_result_id",
        ),
    )
    op.create_index("ix_academic_documents_cache_key", "academic_documents", ["cache_key"], unique=False)
    op.create_index(
        "ix_academic_documents_extraction_job_id",
        "academic_documents",
        ["extraction_job_id"],
        unique=False,
    )
    op.create_index("ix_academic_documents_file_hash", "academic_documents", ["file_hash"], unique=False)
    op.create_index(
        "ix_academic_documents_intelligence_job_id",
        "academic_documents",
        ["intelligence_job_id"],
        unique=False,
    )
    op.create_index(
        "ix_academic_documents_mongo_resource_id",
        "academic_documents",
        ["mongo_resource_id"],
        unique=False,
    )
    op.create_index(
        "ix_academic_documents_normalized_univ",
        "academic_documents",
        ["normalized_university_name"],
        unique=False,
    )
    op.create_index(
        "ix_academic_documents_owner_clerk_id",
        "academic_documents",
        ["owner_clerk_id"],
        unique=False,
    )
    op.create_index("ix_academic_documents_subject_id", "academic_documents", ["subject_id"], unique=False)

    op.create_table(
        "academic_topics",
        sa.Column("subject_id", sa.String(length=36), nullable=False),
        sa.Column("parent_topic_id", sa.String(length=36), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("normalized_name", sa.String(length=255), nullable=False),
        sa.Column("module_number", sa.String(length=64), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("aliases_json", json_variant, nullable=True),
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
        sa.ForeignKeyConstraint(
            ["parent_topic_id"],
            ["academic_topics.id"],
            name=op.f("fk_academic_topics_parent_topic_id_academic_topics"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["subject_id"],
            ["academic_subjects.id"],
            name=op.f("fk_academic_topics_subject_id_academic_subjects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_academic_topics")),
        sa.UniqueConstraint(
            "subject_id",
            "normalized_name",
            name="uq_academic_topics_subject_norm_name",
        ),
    )
    op.create_index(
        "ix_academic_topics_normalized_name",
        "academic_topics",
        ["normalized_name"],
        unique=False,
    )
    op.create_index(
        "ix_academic_topics_parent_topic_id",
        "academic_topics",
        ["parent_topic_id"],
        unique=False,
    )

    op.create_table(
        "academic_concepts",
        sa.Column("subject_id", sa.String(length=36), nullable=True),
        sa.Column("topic_id", sa.String(length=36), nullable=True),
        sa.Column("parent_concept_id", sa.String(length=36), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("normalized_name", sa.String(length=255), nullable=False),
        sa.Column(
            "concept_type",
            sa.String(length=64),
            server_default="concept",
            nullable=False,
        ),
        sa.Column("canonical_summary", sa.Text(), nullable=True),
        sa.Column("aliases_json", json_variant, nullable=True),
        sa.Column("metadata_json", json_variant, nullable=True),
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
        sa.ForeignKeyConstraint(
            ["parent_concept_id"],
            ["academic_concepts.id"],
            name=op.f("fk_academic_concepts_parent_concept_id_academic_concepts"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["subject_id"],
            ["academic_subjects.id"],
            name=op.f("fk_academic_concepts_subject_id_academic_subjects"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["topic_id"],
            ["academic_topics.id"],
            name=op.f("fk_academic_concepts_topic_id_academic_topics"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_academic_concepts")),
    )
    op.create_index(
        "ix_academic_concepts_normalized_name",
        "academic_concepts",
        ["normalized_name"],
        unique=False,
    )
    op.create_index(
        "ix_academic_concepts_parent_concept_id",
        "academic_concepts",
        ["parent_concept_id"],
        unique=False,
    )
    op.create_index("ix_academic_concepts_topic_id", "academic_concepts", ["topic_id"], unique=False)
    op.create_index(
        "uq_academic_concepts_subject_norm_name",
        "academic_concepts",
        ["subject_id", "normalized_name"],
        unique=True,
        postgresql_where=sa.text("subject_id IS NOT NULL"),
        sqlite_where=sa.text("subject_id IS NOT NULL"),
    )
    op.create_index(
        "uq_academic_concepts_unscoped_norm_name",
        "academic_concepts",
        ["normalized_name"],
        unique=True,
        postgresql_where=sa.text("subject_id IS NULL"),
        sqlite_where=sa.text("subject_id IS NULL"),
    )

    op.create_table(
        "concept_relationships",
        sa.Column("document_id", sa.String(length=36), nullable=False),
        sa.Column("source_concept_id", sa.String(length=36), nullable=False),
        sa.Column("target_concept_id", sa.String(length=36), nullable=False),
        sa.Column("relationship_type", sa.String(length=32), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("evidence_text", sa.Text(), nullable=True),
        sa.Column("confidence_score", sa.Float(), nullable=True),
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
        sa.CheckConstraint(
            "source_concept_id <> target_concept_id",
            name=op.f("ck_concept_relationships_no_self_loop"),
        ),
        sa.CheckConstraint(
            "relationship_type IN ('PREREQUISITE_OF', 'PART_OF', 'RELATED_TO', 'DERIVED_FROM', 'APPLIED_IN', 'CONTRASTS_WITH')",
            name=op.f("ck_concept_relationships_valid_relationship_type"),
        ),
        sa.CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0.0 AND confidence_score <= 1.0)",
            name=op.f("ck_concept_relationships_valid_confidence_score"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["academic_documents.id"],
            name=op.f("fk_concept_relationships_document_id_academic_documents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_concept_id"],
            ["academic_concepts.id"],
            name=op.f("fk_concept_relationships_source_concept_id_academic_concepts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["target_concept_id"],
            ["academic_concepts.id"],
            name=op.f("fk_concept_relationships_target_concept_id_academic_concepts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_concept_relationships")),
        sa.UniqueConstraint(
            "document_id",
            "source_concept_id",
            "target_concept_id",
            "relationship_type",
            name="uq_concept_relationships_doc_src_tgt_type",
        ),
    )
    op.create_index(
        "ix_concept_relationships_document_id",
        "concept_relationships",
        ["document_id"],
        unique=False,
    )
    op.create_index(
        "ix_concept_relationships_source_concept_id",
        "concept_relationships",
        ["source_concept_id"],
        unique=False,
    )
    op.create_index(
        "ix_concept_relationships_target_concept_id",
        "concept_relationships",
        ["target_concept_id"],
        unique=False,
    )

    op.create_table(
        "academic_questions",
        sa.Column("document_id", sa.String(length=36), nullable=False),
        sa.Column("extraction_result_id", sa.String(length=36), nullable=False),
        sa.Column("subject_id", sa.String(length=36), nullable=True),
        sa.Column("topic_id", sa.String(length=36), nullable=True),
        sa.Column("question_number", sa.String(length=64), nullable=True),
        sa.Column("question_text", sa.Text(), nullable=False),
        sa.Column("normalized_question_hash", sa.String(length=64), nullable=False),
        sa.Column("answer_text", sa.Text(), nullable=True),
        sa.Column(
            "question_type",
            sa.String(length=64),
            server_default="other",
            nullable=False,
        ),
        sa.Column("marks", sa.Float(), nullable=True),
        sa.Column("difficulty", sa.String(length=32), nullable=True),
        sa.Column("bloom_level", sa.String(length=32), nullable=True),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("evidence_text", sa.Text(), nullable=True),
        sa.Column("confidence_score", sa.Float(), nullable=True),
        sa.Column("metadata_json", json_variant, nullable=True),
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
        sa.CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0.0 AND confidence_score <= 1.0)",
            name=op.f("ck_academic_questions_valid_confidence_score"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["academic_documents.id"],
            name=op.f("fk_academic_questions_document_id_academic_documents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["extraction_result_id"],
            ["extraction_results.id"],
            name=op.f("fk_academic_questions_extraction_result_id_extraction_results"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["subject_id"],
            ["academic_subjects.id"],
            name=op.f("fk_academic_questions_subject_id_academic_subjects"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["topic_id"],
            ["academic_topics.id"],
            name=op.f("fk_academic_questions_topic_id_academic_topics"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_academic_questions")),
        sa.UniqueConstraint(
            "document_id",
            "normalized_question_hash",
            name="uq_academic_questions_doc_hash",
        ),
    )
    op.create_index(
        "ix_academic_questions_document_id",
        "academic_questions",
        ["document_id"],
        unique=False,
    )
    op.create_index(
        "ix_academic_questions_extraction_result_id",
        "academic_questions",
        ["extraction_result_id"],
        unique=False,
    )
    op.create_index(
        "ix_academic_questions_subject_id",
        "academic_questions",
        ["subject_id"],
        unique=False,
    )
    op.create_index(
        "ix_academic_questions_topic_id",
        "academic_questions",
        ["topic_id"],
        unique=False,
    )

    op.create_table(
        "document_concepts",
        sa.Column("document_id", sa.String(length=36), nullable=False),
        sa.Column("concept_id", sa.String(length=36), nullable=False),
        sa.Column("topic_id", sa.String(length=36), nullable=True),
        sa.Column(
            "mention_role",
            sa.String(length=32),
            server_default="mentioned",
            nullable=False,
        ),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("page_numbers_json", json_variant, nullable=True),
        sa.Column("evidence_text", sa.Text(), nullable=True),
        sa.Column("confidence_score", sa.Float(), nullable=True),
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
        sa.CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0.0 AND confidence_score <= 1.0)",
            name=op.f("ck_document_concepts_valid_confidence_score"),
        ),
        sa.ForeignKeyConstraint(
            ["concept_id"],
            ["academic_concepts.id"],
            name=op.f("fk_document_concepts_concept_id_academic_concepts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["academic_documents.id"],
            name=op.f("fk_document_concepts_document_id_academic_documents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["topic_id"],
            ["academic_topics.id"],
            name=op.f("fk_document_concepts_topic_id_academic_topics"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_concepts")),
        sa.UniqueConstraint(
            "document_id",
            "concept_id",
            name="uq_document_concepts_doc_concept",
        ),
    )
    op.create_index("ix_document_concepts_concept_id", "document_concepts", ["concept_id"], unique=False)
    op.create_index(
        "ix_document_concepts_document_id",
        "document_concepts",
        ["document_id"],
        unique=False,
    )
    op.create_index("ix_document_concepts_topic_id", "document_concepts", ["topic_id"], unique=False)

    op.create_table(
        "question_concepts",
        sa.Column("question_id", sa.String(length=36), nullable=False),
        sa.Column("concept_id", sa.String(length=36), nullable=False),
        sa.Column(
            "is_primary",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("relevance_score", sa.Float(), nullable=True),
        sa.Column("confidence_score", sa.Float(), nullable=True),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("evidence_text", sa.Text(), nullable=True),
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
        sa.CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0.0 AND confidence_score <= 1.0)",
            name=op.f("ck_question_concepts_valid_confidence_score"),
        ),
        sa.CheckConstraint(
            "relevance_score IS NULL OR (relevance_score >= 0.0 AND relevance_score <= 1.0)",
            name=op.f("ck_question_concepts_valid_relevance_score"),
        ),
        sa.ForeignKeyConstraint(
            ["concept_id"],
            ["academic_concepts.id"],
            name=op.f("fk_question_concepts_concept_id_academic_concepts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["academic_questions.id"],
            name=op.f("fk_question_concepts_question_id_academic_questions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_question_concepts")),
        sa.UniqueConstraint(
            "question_id",
            "concept_id",
            name="uq_question_concepts_question_concept",
        ),
    )
    op.create_index("ix_question_concepts_concept_id", "question_concepts", ["concept_id"], unique=False)
    op.create_index("ix_question_concepts_question_id", "question_concepts", ["question_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_question_concepts_question_id", table_name="question_concepts")
    op.drop_index("ix_question_concepts_concept_id", table_name="question_concepts")
    op.drop_table("question_concepts")

    op.drop_index("ix_document_concepts_topic_id", table_name="document_concepts")
    op.drop_index("ix_document_concepts_document_id", table_name="document_concepts")
    op.drop_index("ix_document_concepts_concept_id", table_name="document_concepts")
    op.drop_table("document_concepts")

    op.drop_index("ix_academic_questions_topic_id", table_name="academic_questions")
    op.drop_index("ix_academic_questions_subject_id", table_name="academic_questions")
    op.drop_index("ix_academic_questions_extraction_result_id", table_name="academic_questions")
    op.drop_index("ix_academic_questions_document_id", table_name="academic_questions")
    op.drop_table("academic_questions")

    op.drop_index("ix_concept_relationships_target_concept_id", table_name="concept_relationships")
    op.drop_index("ix_concept_relationships_source_concept_id", table_name="concept_relationships")
    op.drop_index("ix_concept_relationships_document_id", table_name="concept_relationships")
    op.drop_table("concept_relationships")

    op.drop_index("uq_academic_concepts_unscoped_norm_name", table_name="academic_concepts")
    op.drop_index("uq_academic_concepts_subject_norm_name", table_name="academic_concepts")
    op.drop_index("ix_academic_concepts_topic_id", table_name="academic_concepts")
    op.drop_index("ix_academic_concepts_parent_concept_id", table_name="academic_concepts")
    op.drop_index("ix_academic_concepts_normalized_name", table_name="academic_concepts")
    op.drop_table("academic_concepts")

    op.drop_index("ix_academic_topics_parent_topic_id", table_name="academic_topics")
    op.drop_index("ix_academic_topics_normalized_name", table_name="academic_topics")
    op.drop_table("academic_topics")

    op.drop_index("ix_academic_documents_subject_id", table_name="academic_documents")
    op.drop_index("ix_academic_documents_owner_clerk_id", table_name="academic_documents")
    op.drop_index("ix_academic_documents_normalized_univ", table_name="academic_documents")
    op.drop_index("ix_academic_documents_mongo_resource_id", table_name="academic_documents")
    op.drop_index("ix_academic_documents_intelligence_job_id", table_name="academic_documents")
    op.drop_index("ix_academic_documents_file_hash", table_name="academic_documents")
    op.drop_index("ix_academic_documents_extraction_job_id", table_name="academic_documents")
    op.drop_index("ix_academic_documents_cache_key", table_name="academic_documents")
    op.drop_table("academic_documents")

    op.drop_index("ix_academic_subjects_univ_subject_code", table_name="academic_subjects")
    op.drop_index("ix_academic_subjects_normalized_name", table_name="academic_subjects")
    op.drop_table("academic_subjects")

    with op.batch_alter_table("extraction_jobs") as batch_op:
        batch_op.drop_index("ix_extraction_jobs_job_type_status")
        batch_op.drop_column("job_type")
