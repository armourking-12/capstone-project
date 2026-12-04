"""Milestone 4 Document Intelligence ORM models."""

from __future__ import annotations

import enum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, JSONVariant, TimestampMixin, UUIDPrimaryKeyMixin


class AcademicDocumentType(str, enum.Enum):
    """Canonical academic resource classifications."""

    PYQ = "pyq"
    STUDY_NOTES = "study_notes"
    ASSIGNMENT = "assignment"
    LAB_MANUAL = "lab_manual"
    HANDWRITTEN_NOTES = "handwritten_notes"
    EXAM_PAPER = "exam_paper"
    OTHER = "other"


class RelationshipType(str, enum.Enum):
    """Controlled semantic relationship types between academic concepts."""

    PREREQUISITE_OF = "PREREQUISITE_OF"
    PART_OF = "PART_OF"
    RELATED_TO = "RELATED_TO"
    DERIVED_FROM = "DERIVED_FROM"
    APPLIED_IN = "APPLIED_IN"
    CONTRASTS_WITH = "CONTRASTS_WITH"


class AcademicSubject(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Normalized academic subject scoped to optional university context."""

    __tablename__ = "academic_subjects"
    __table_args__ = (
        UniqueConstraint(
            "normalized_university_name",
            "normalized_name",
            name="uq_academic_subjects_univ_norm_name",
        ),
        Index("ix_academic_subjects_normalized_name", "normalized_name"),
        Index(
            "ix_academic_subjects_univ_subject_code",
            "normalized_university_name",
            "normalized_subject_code",
        ),
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False)
    subject_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    normalized_subject_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    university_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    normalized_university_name: Mapped[str] = mapped_column(
        String(255),
        default="",
        server_default="",
        nullable=False,
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    aliases_json: Mapped[list[str] | None] = mapped_column(JSONVariant, nullable=True)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSONVariant, nullable=True)

    documents: Mapped[list["AcademicDocument"]] = relationship(back_populates="subject")
    topics: Mapped[list["AcademicTopic"]] = relationship(
        back_populates="subject",
        cascade="all, delete-orphan",
    )
    concepts: Mapped[list["AcademicConcept"]] = relationship(back_populates="subject")
    questions: Mapped[list["AcademicQuestion"]] = relationship(back_populates="subject")


class AcademicDocument(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Intelligence document mapped 1-to-1 with a Milestone 3 ExtractionResult."""

    __tablename__ = "academic_documents"
    __table_args__ = (
        UniqueConstraint(
            "extraction_result_id",
            name="uq_academic_documents_extraction_result_id",
        ),
        CheckConstraint(
            "access_scope IN ('public', 'private')",
            name="valid_access_scope",
        ),
        CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0.0 AND confidence_score <= 1.0)",
            name="valid_confidence_score",
        ),
        Index("ix_academic_documents_extraction_job_id", "extraction_job_id"),
        Index("ix_academic_documents_intelligence_job_id", "intelligence_job_id"),
        Index("ix_academic_documents_mongo_resource_id", "mongo_resource_id"),
        Index("ix_academic_documents_file_hash", "file_hash"),
        Index("ix_academic_documents_owner_clerk_id", "owner_clerk_id"),
        Index("ix_academic_documents_subject_id", "subject_id"),
        Index("ix_academic_documents_normalized_univ", "normalized_university_name"),
        Index("ix_academic_documents_cache_key", "cache_key"),
    )

    extraction_result_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("extraction_results.id", ondelete="RESTRICT"),
        nullable=False,
    )
    extraction_job_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("extraction_jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    intelligence_job_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("extraction_jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    mongo_resource_id: Mapped[str] = mapped_column(String(64), nullable=False)
    file_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_clerk_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    access_scope: Mapped[str] = mapped_column(
        String(16),
        default="public",
        server_default="public",
        nullable=False,
    )
    moderation_approved: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
    )

    document_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    document_type: Mapped[str] = mapped_column(
        String(64),
        default=AcademicDocumentType.OTHER.value,
        server_default=AcademicDocumentType.OTHER.value,
        nullable=False,
    )
    university_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    normalized_university_name: Mapped[str] = mapped_column(
        String(255),
        default="",
        server_default="",
        nullable=False,
    )
    subject_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("academic_subjects.id", ondelete="SET NULL"),
        nullable=True,
    )
    course_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    exam_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    semester: Mapped[str | None] = mapped_column(String(64), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)

    intelligence_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    schema_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cache_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSONVariant, nullable=True)

    subject: Mapped["AcademicSubject | None"] = relationship(back_populates="documents")
    questions: Mapped[list["AcademicQuestion"]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
    )
    concept_links: Mapped[list["DocumentConcept"]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
    )
    concept_relationships: Mapped[list["ConceptRelationship"]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
    )


class AcademicTopic(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Normalized syllabus/course topic scoped to a subject."""

    __tablename__ = "academic_topics"
    __table_args__ = (
        UniqueConstraint(
            "subject_id",
            "normalized_name",
            name="uq_academic_topics_subject_norm_name",
        ),
        Index("ix_academic_topics_normalized_name", "normalized_name"),
        Index("ix_academic_topics_parent_topic_id", "parent_topic_id"),
    )

    subject_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("academic_subjects.id", ondelete="CASCADE"),
        nullable=False,
    )
    parent_topic_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("academic_topics.id", ondelete="SET NULL"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False)
    module_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    aliases_json: Mapped[list[str] | None] = mapped_column(JSONVariant, nullable=True)

    subject: Mapped["AcademicSubject"] = relationship(back_populates="topics")
    parent_topic: Mapped["AcademicTopic | None"] = relationship(
        "AcademicTopic",
        remote_side="AcademicTopic.id",
    )
    concepts: Mapped[list["AcademicConcept"]] = relationship(back_populates="topic")
    questions: Mapped[list["AcademicQuestion"]] = relationship(back_populates="topic")


class AcademicConcept(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Normalized academic concept deduplicated within subject scope."""

    __tablename__ = "academic_concepts"
    __table_args__ = (
        Index("ix_academic_concepts_normalized_name", "normalized_name"),
        Index("ix_academic_concepts_topic_id", "topic_id"),
        Index("ix_academic_concepts_parent_concept_id", "parent_concept_id"),
        Index(
            "uq_academic_concepts_subject_norm_name",
            "subject_id",
            "normalized_name",
            unique=True,
            postgresql_where=text("subject_id IS NOT NULL"),
            sqlite_where=text("subject_id IS NOT NULL"),
        ),
        Index(
            "uq_academic_concepts_unscoped_norm_name",
            "normalized_name",
            unique=True,
            postgresql_where=text("subject_id IS NULL"),
            sqlite_where=text("subject_id IS NULL"),
        ),
    )

    subject_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("academic_subjects.id", ondelete="SET NULL"),
        nullable=True,
    )
    topic_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("academic_topics.id", ondelete="SET NULL"),
        nullable=True,
    )
    parent_concept_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("academic_concepts.id", ondelete="SET NULL"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(255), nullable=False)
    concept_type: Mapped[str] = mapped_column(
        String(64),
        default="concept",
        server_default="concept",
        nullable=False,
    )
    canonical_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    aliases_json: Mapped[list[str] | None] = mapped_column(JSONVariant, nullable=True)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSONVariant, nullable=True)

    subject: Mapped["AcademicSubject | None"] = relationship(back_populates="concepts")
    topic: Mapped["AcademicTopic | None"] = relationship(back_populates="concepts")
    parent_concept: Mapped["AcademicConcept | None"] = relationship(
        "AcademicConcept",
        remote_side="AcademicConcept.id",
    )
    document_links: Mapped[list["DocumentConcept"]] = relationship(
        back_populates="concept",
        cascade="all, delete-orphan",
    )
    question_links: Mapped[list["QuestionConcept"]] = relationship(
        back_populates="concept",
        cascade="all, delete-orphan",
    )


class ConceptRelationship(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Evidence-backed typed edge between two academic concepts within a document."""

    __tablename__ = "concept_relationships"
    __table_args__ = (
        UniqueConstraint(
            "document_id",
            "source_concept_id",
            "target_concept_id",
            "relationship_type",
            name="uq_concept_relationships_doc_src_tgt_type",
        ),
        CheckConstraint(
            "source_concept_id <> target_concept_id",
            name="no_self_loop",
        ),
        CheckConstraint(
            "relationship_type IN ('PREREQUISITE_OF', 'PART_OF', 'RELATED_TO', 'DERIVED_FROM', 'APPLIED_IN', 'CONTRASTS_WITH')",
            name="valid_relationship_type",
        ),
        CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0.0 AND confidence_score <= 1.0)",
            name="valid_confidence_score",
        ),
        Index("ix_concept_relationships_document_id", "document_id"),
        Index("ix_concept_relationships_source_concept_id", "source_concept_id"),
        Index("ix_concept_relationships_target_concept_id", "target_concept_id"),
    )

    document_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("academic_documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_concept_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("academic_concepts.id", ondelete="CASCADE"),
        nullable=False,
    )
    target_concept_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("academic_concepts.id", ondelete="CASCADE"),
        nullable=False,
    )
    relationship_type: Mapped[str] = mapped_column(String(32), nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    evidence_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)

    document: Mapped["AcademicDocument"] = relationship(back_populates="concept_relationships")
    source_concept: Mapped["AcademicConcept"] = relationship(
        "AcademicConcept",
        foreign_keys=[source_concept_id],
    )
    target_concept: Mapped["AcademicConcept"] = relationship(
        "AcademicConcept",
        foreign_keys=[target_concept_id],
    )


class AcademicQuestion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Structured academic/exam question extracted with source document provenance."""

    __tablename__ = "academic_questions"
    __table_args__ = (
        UniqueConstraint(
            "document_id",
            "normalized_question_hash",
            name="uq_academic_questions_doc_hash",
        ),
        CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0.0 AND confidence_score <= 1.0)",
            name="valid_confidence_score",
        ),
        Index("ix_academic_questions_document_id", "document_id"),
        Index("ix_academic_questions_extraction_result_id", "extraction_result_id"),
        Index("ix_academic_questions_subject_id", "subject_id"),
        Index("ix_academic_questions_topic_id", "topic_id"),
    )

    document_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("academic_documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    extraction_result_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("extraction_results.id", ondelete="RESTRICT"),
        nullable=False,
    )
    subject_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("academic_subjects.id", ondelete="SET NULL"),
        nullable=True,
    )
    topic_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("academic_topics.id", ondelete="SET NULL"),
        nullable=True,
    )
    question_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_question_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    answer_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    question_type: Mapped[str] = mapped_column(
        String(64),
        default="other",
        server_default="other",
        nullable=False,
    )
    marks: Mapped[float | None] = mapped_column(Float, nullable=True)
    difficulty: Mapped[str | None] = mapped_column(String(32), nullable=True)
    bloom_level: Mapped[str | None] = mapped_column(String(32), nullable=True)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    evidence_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSONVariant, nullable=True)

    document: Mapped["AcademicDocument"] = relationship(back_populates="questions")
    subject: Mapped["AcademicSubject | None"] = relationship(back_populates="questions")
    topic: Mapped["AcademicTopic | None"] = relationship(back_populates="questions")
    concept_links: Mapped[list["QuestionConcept"]] = relationship(
        back_populates="question",
        cascade="all, delete-orphan",
    )


class DocumentConcept(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Association between an academic document and an extracted concept with provenance."""

    __tablename__ = "document_concepts"
    __table_args__ = (
        UniqueConstraint(
            "document_id",
            "concept_id",
            name="uq_document_concepts_doc_concept",
        ),
        CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0.0 AND confidence_score <= 1.0)",
            name="valid_confidence_score",
        ),
        Index("ix_document_concepts_document_id", "document_id"),
        Index("ix_document_concepts_concept_id", "concept_id"),
        Index("ix_document_concepts_topic_id", "topic_id"),
    )

    document_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("academic_documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    concept_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("academic_concepts.id", ondelete="CASCADE"),
        nullable=False,
    )
    topic_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("academic_topics.id", ondelete="SET NULL"),
        nullable=True,
    )
    mention_role: Mapped[str] = mapped_column(
        String(32),
        default="mentioned",
        server_default="mentioned",
        nullable=False,
    )
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_numbers_json: Mapped[list[int] | None] = mapped_column(JSONVariant, nullable=True)
    evidence_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)

    document: Mapped["AcademicDocument"] = relationship(back_populates="concept_links")
    concept: Mapped["AcademicConcept"] = relationship(back_populates="document_links")
    topic: Mapped["AcademicTopic | None"] = relationship("AcademicTopic")


class QuestionConcept(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Association between an academic question and a tested/referenced concept."""

    __tablename__ = "question_concepts"
    __table_args__ = (
        UniqueConstraint(
            "question_id",
            "concept_id",
            name="uq_question_concepts_question_concept",
        ),
        CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0.0 AND confidence_score <= 1.0)",
            name="valid_confidence_score",
        ),
        CheckConstraint(
            "relevance_score IS NULL OR (relevance_score >= 0.0 AND relevance_score <= 1.0)",
            name="valid_relevance_score",
        ),
        Index("ix_question_concepts_question_id", "question_id"),
        Index("ix_question_concepts_concept_id", "concept_id"),
    )

    question_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("academic_questions.id", ondelete="CASCADE"),
        nullable=False,
    )
    concept_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("academic_concepts.id", ondelete="CASCADE"),
        nullable=False,
    )
    is_primary: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default=text("true"),
        nullable=False,
    )
    relevance_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    evidence_text: Mapped[str | None] = mapped_column(Text, nullable=True)

    question: Mapped["AcademicQuestion"] = relationship(back_populates="concept_links")
    concept: Mapped["AcademicConcept"] = relationship(back_populates="question_links")
