"""Strict Pydantic v2 schemas for Milestone 4 Document Intelligence."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.intelligence import AcademicDocumentType, RelationshipType


def _normalize_whitespace_basic(value: str) -> str:
    return " ".join(value.split()).strip()


def _validate_uuid_str(value: str) -> str:
    parsed = UUID(str(value).strip())
    return str(parsed)


UUIDStr = Annotated[str, Field(min_length=32, max_length=36)]
ConfidenceScore = Annotated[float, Field(ge=0.0, le=1.0)]
PageNumber = Annotated[int, Field(ge=1)]


class StrictIntelligenceModel(BaseModel):
    """Base schema rejecting unmodeled fields and trimming surrounding whitespace."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PageProvenance(StrictIntelligenceModel):
    """Page-level provenance and evidence snippet."""

    page_number: PageNumber | None = None
    page_numbers: list[PageNumber] = Field(default_factory=list)
    evidence_text: str | None = None
    confidence_score: ConfidenceScore | None = None

    @model_validator(mode="after")
    def _normalize_pages(self) -> "PageProvenance":
        if self.page_numbers:
            self.page_numbers = sorted(set(self.page_numbers))
        if self.page_number is not None and self.page_number not in self.page_numbers:
            self.page_numbers = sorted({*self.page_numbers, self.page_number})
        return self


class UniversitySubjectMetadata(StrictIntelligenceModel):
    """University and subject attribution extracted from document context."""

    university_name: str | None = Field(default=None, max_length=255)
    subject_name: str | None = Field(default=None, max_length=255)
    subject_code: str | None = Field(default=None, max_length=64)
    subject_aliases: list[str] = Field(default_factory=list)
    subject_description: str | None = None

    @field_validator("university_name", "subject_name", "subject_code", "subject_description")
    @classmethod
    def _empty_to_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = _normalize_whitespace_basic(value)
        return cleaned or None

    @field_validator("subject_aliases")
    @classmethod
    def _clean_aliases(cls, values: list[str]) -> list[str]:
        return [cleaned for item in values if (cleaned := _normalize_whitespace_basic(item))]


class DocumentIntelligenceMetadata(StrictIntelligenceModel):
    """Document-level intelligence metadata without inventing missing facts."""

    document_title: str | None = Field(default=None, max_length=255)
    document_type: AcademicDocumentType = AcademicDocumentType.OTHER
    university_subject: UniversitySubjectMetadata = Field(
        default_factory=UniversitySubjectMetadata
    )
    exam_year: int | None = Field(default=None, ge=1900, le=2100)
    semester: str | None = Field(default=None, max_length=64)
    summary: str | None = None
    confidence_score: ConfidenceScore | None = None

    @field_validator("document_title", "semester", "summary")
    @classmethod
    def _empty_to_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = _normalize_whitespace_basic(value)
        return cleaned or None


class ExtractedTopicItem(StrictIntelligenceModel):
    """Academic topic and optional subtopic structure."""

    name: str = Field(min_length=1, max_length=255)
    parent_topic_name: str | None = Field(default=None, max_length=255)
    subtopics: list[str] = Field(default_factory=list)
    module_number: str | None = Field(default=None, max_length=64)
    description: str | None = None
    aliases: list[str] = Field(default_factory=list)
    page_number: PageNumber | None = None
    evidence_text: str | None = None
    confidence_score: ConfidenceScore | None = None

    @field_validator("name")
    @classmethod
    def _require_non_blank_name(cls, value: str) -> str:
        cleaned = _normalize_whitespace_basic(value)
        if not cleaned:
            raise ValueError("Topic name must not be blank.")
        return cleaned

    @field_validator("parent_topic_name", "module_number", "description", "evidence_text")
    @classmethod
    def _optional_clean(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = _normalize_whitespace_basic(value)
        return cleaned or None

    @field_validator("subtopics", "aliases")
    @classmethod
    def _clean_string_list(cls, values: list[str]) -> list[str]:
        return [cleaned for item in values if (cleaned := _normalize_whitespace_basic(item))]

    @model_validator(mode="after")
    def _reject_self_parent(self) -> "ExtractedTopicItem":
        name_lower = self.name.casefold()
        if self.parent_topic_name and self.parent_topic_name.casefold() == name_lower:
            raise ValueError("Topic cannot reference itself as parent_topic_name.")
        for subtopic in self.subtopics:
            if subtopic.casefold() == name_lower:
                raise ValueError("Topic cannot include itself in subtopics.")
        return self


class ExtractedConceptItem(StrictIntelligenceModel):
    """Academic concept with optional parent/sub-concepts, aliases, and provenance."""

    name: str = Field(min_length=1, max_length=255)
    concept_type: Literal[
        "concept",
        "definition",
        "theorem",
        "formula",
        "algorithm",
        "architecture",
        "method",
        "exam_pattern",
        "principle",
        "other",
    ] = "concept"
    topic_name: str | None = Field(default=None, max_length=255)
    parent_concept_name: str | None = Field(default=None, max_length=255)
    sub_concepts: list[str] = Field(default_factory=list)
    canonical_summary: str | None = None
    aliases: list[str] = Field(default_factory=list)
    mention_role: Literal[
        "primary",
        "supporting",
        "definition",
        "formula",
        "example",
        "mentioned",
    ] = "mentioned"
    page_number: PageNumber | None = None
    page_numbers: list[PageNumber] = Field(default_factory=list)
    evidence_text: str | None = None
    confidence_score: ConfidenceScore | None = None

    @field_validator("name")
    @classmethod
    def _require_non_blank_name(cls, value: str) -> str:
        cleaned = _normalize_whitespace_basic(value)
        if not cleaned:
            raise ValueError("Concept name must not be blank.")
        return cleaned

    @field_validator(
        "topic_name",
        "parent_concept_name",
        "canonical_summary",
        "evidence_text",
    )
    @classmethod
    def _optional_clean(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = _normalize_whitespace_basic(value)
        return cleaned or None

    @field_validator("sub_concepts", "aliases")
    @classmethod
    def _clean_string_list(cls, values: list[str]) -> list[str]:
        return [cleaned for item in values if (cleaned := _normalize_whitespace_basic(item))]

    @model_validator(mode="after")
    def _validate_hierarchy_and_pages(self) -> "ExtractedConceptItem":
        name_lower = self.name.casefold()
        if self.parent_concept_name and self.parent_concept_name.casefold() == name_lower:
            raise ValueError("Concept cannot reference itself as parent_concept_name.")
        for sub in self.sub_concepts:
            if sub.casefold() == name_lower:
                raise ValueError("Concept cannot list itself as a sub_concept.")
        if self.page_numbers:
            self.page_numbers = sorted(set(self.page_numbers))
        if self.page_number is not None and self.page_number not in self.page_numbers:
            self.page_numbers = sorted({*self.page_numbers, self.page_number})
        elif self.page_number is None and self.page_numbers:
            self.page_number = self.page_numbers[0]
        return self


class ExtractedConceptRelationshipItem(StrictIntelligenceModel):
    """Typed directed relationship between two concepts with provenance."""

    source_concept_name: str = Field(min_length=1, max_length=255)
    target_concept_name: str = Field(min_length=1, max_length=255)
    relationship_type: RelationshipType
    page_number: PageNumber | None = None
    evidence_text: str | None = None
    confidence_score: ConfidenceScore | None = None

    @field_validator("source_concept_name", "target_concept_name")
    @classmethod
    def _require_non_blank_concept(cls, value: str) -> str:
        cleaned = _normalize_whitespace_basic(value)
        if not cleaned:
            raise ValueError("Relationship concept name must not be blank.")
        return cleaned

    @field_validator("evidence_text")
    @classmethod
    def _clean_evidence(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = _normalize_whitespace_basic(value)
        return cleaned or None

    @model_validator(mode="after")
    def _validate_edge(self) -> "ExtractedConceptRelationshipItem":
        if self.source_concept_name.casefold() == self.target_concept_name.casefold():
            raise ValueError("Self-referencing concept relationships are not allowed.")
        if self.relationship_type == RelationshipType.PREREQUISITE_OF and not self.evidence_text:
            raise ValueError(
                "Prerequisite relationships require explicit evidence_text and must not be invented."
            )
        return self


class PrerequisiteRelationshipItem(StrictIntelligenceModel):
    """Explicit prerequisite edge requiring source evidence (prevents hallucinated prerequisites)."""

    prerequisite_concept_name: str = Field(min_length=1, max_length=255)
    dependent_concept_name: str = Field(min_length=1, max_length=255)
    page_number: PageNumber | None = None
    evidence_text: str = Field(min_length=1)
    confidence_score: ConfidenceScore | None = None

    @field_validator("prerequisite_concept_name", "dependent_concept_name", "evidence_text")
    @classmethod
    def _require_non_blank(cls, value: str) -> str:
        cleaned = _normalize_whitespace_basic(value)
        if not cleaned:
            raise ValueError("Prerequisite fields and evidence_text must not be blank.")
        return cleaned

    @model_validator(mode="after")
    def _reject_self_reference(self) -> "PrerequisiteRelationshipItem":
        if (
            self.prerequisite_concept_name.casefold()
            == self.dependent_concept_name.casefold()
        ):
            raise ValueError("Self-referencing prerequisite relationships are not allowed.")
        return self

    def to_relationship_item(self) -> ExtractedConceptRelationshipItem:
        """Convert to canonical ExtractedConceptRelationshipItem."""
        return ExtractedConceptRelationshipItem(
            source_concept_name=self.prerequisite_concept_name,
            target_concept_name=self.dependent_concept_name,
            relationship_type=RelationshipType.PREREQUISITE_OF,
            page_number=self.page_number,
            evidence_text=self.evidence_text,
            confidence_score=self.confidence_score,
        )


class QuestionConceptMappingItem(StrictIntelligenceModel):
    """Link between an extracted academic question and an underlying concept."""

    concept_name: str = Field(min_length=1, max_length=255)
    is_primary: bool = True
    relevance_score: ConfidenceScore | None = None
    confidence_score: ConfidenceScore | None = None
    page_number: PageNumber | None = None
    evidence_text: str | None = None

    @field_validator("concept_name")
    @classmethod
    def _require_concept_name(cls, value: str) -> str:
        cleaned = _normalize_whitespace_basic(value)
        if not cleaned:
            raise ValueError("Question concept_name must not be blank.")
        return cleaned

    @field_validator("evidence_text")
    @classmethod
    def _clean_evidence(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = _normalize_whitespace_basic(value)
        return cleaned or None


class ExtractedQuestionItem(StrictIntelligenceModel):
    """Structured academic or exam question with concept mappings and provenance."""

    question_number: str | None = Field(default=None, max_length=64)
    question_text: str = Field(min_length=1)
    answer_text: str | None = None
    topic_name: str | None = Field(default=None, max_length=255)
    question_type: Literal[
        "short_answer",
        "long_answer",
        "numerical",
        "derivation",
        "mcq",
        "programming",
        "conceptual",
        "other",
    ] = "other"
    marks: float | None = Field(default=None, ge=0.0, le=1000.0)
    difficulty: Literal["easy", "medium", "hard", "unknown"] | None = None
    bloom_level: Literal[
        "remember",
        "understand",
        "apply",
        "analyze",
        "evaluate",
        "create",
    ] | None = None
    page_number: PageNumber | None = None
    evidence_text: str | None = None
    confidence_score: ConfidenceScore | None = None
    concepts: list[QuestionConceptMappingItem] = Field(default_factory=list)

    @field_validator("question_text")
    @classmethod
    def _require_question_text(cls, value: str) -> str:
        cleaned = _normalize_whitespace_basic(value)
        if not cleaned:
            raise ValueError("question_text must not be blank.")
        return cleaned

    @field_validator("question_number", "answer_text", "topic_name", "evidence_text")
    @classmethod
    def _optional_clean(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = _normalize_whitespace_basic(value)
        return cleaned or None


class DocumentIntelligenceResult(StrictIntelligenceModel):
    """Strict Milestone 4 structured document intelligence payload."""

    metadata: DocumentIntelligenceMetadata = Field(default_factory=DocumentIntelligenceMetadata)
    topics: list[ExtractedTopicItem] = Field(default_factory=list)
    concepts: list[ExtractedConceptItem] = Field(default_factory=list)
    concept_relationships: list[ExtractedConceptRelationshipItem] = Field(default_factory=list)
    prerequisite_relationships: list[PrerequisiteRelationshipItem] = Field(default_factory=list)
    questions: list[ExtractedQuestionItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    @field_validator("warnings")
    @classmethod
    def _clean_warnings(cls, values: list[str]) -> list[str]:
        return [cleaned for item in values if (cleaned := _normalize_whitespace_basic(item))]


class IntelligenceDocumentSource(StrictIntelligenceModel):
    """Verified source metadata tying an AcademicDocument strictly to Milestone 3 records."""

    extraction_result_id: UUIDStr
    extraction_job_id: UUIDStr | None = None
    intelligence_job_id: UUIDStr | None = None
    mongo_resource_id: str = Field(min_length=1, max_length=64)
    file_hash: str = Field(min_length=64, max_length=64)
    owner_clerk_id: str | None = Field(default=None, max_length=128)
    access_scope: Literal["public", "private"] = "public"
    moderation_approved: bool = False
    intelligence_model: str | None = Field(default=None, max_length=128)
    prompt_version: str | None = Field(default=None, max_length=64)
    schema_version: str | None = Field(default=None, max_length=64)
    cache_key: str | None = Field(default=None, max_length=128)

    @field_validator("extraction_result_id")
    @classmethod
    def _valid_result_uuid(cls, value: str) -> str:
        return _validate_uuid_str(value)

    @field_validator("extraction_job_id", "intelligence_job_id")
    @classmethod
    def _valid_optional_uuid(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_uuid_str(value)


class PersistedDocumentSummary(StrictIntelligenceModel):
    """Idempotent persistence report returned after storing DocumentIntelligenceResult."""

    document_id: UUIDStr
    extraction_result_id: UUIDStr
    subject_id: UUIDStr | None = None
    document_created: bool
    subjects_created: int = Field(ge=0)
    topics_created: int = Field(ge=0)
    concepts_created: int = Field(ge=0)
    concepts_reused: int = Field(ge=0)
    relationships_created: int = Field(ge=0)
    questions_created: int = Field(ge=0)
    questions_reused: int = Field(ge=0)
    question_concept_links_created: int = Field(ge=0)
    created_at: datetime | None = None
    updated_at: datetime | None = None


class IntelligenceJobCreateRequest(StrictIntelligenceModel):
    """Request to run or reuse Milestone 4 intelligence from an existing M3 job/result."""

    extraction_job_id: UUIDStr | None = None
    extraction_result_id: UUIDStr | None = None
    mongo_resource_id: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("extraction_job_id", "extraction_result_id")
    @classmethod
    def _validate_uuid_fields(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_uuid_str(value)

    @model_validator(mode="after")
    def _require_source_id(self) -> "IntelligenceJobCreateRequest":
        if not self.extraction_job_id and not self.extraction_result_id:
            raise ValueError("Provide extraction_job_id or extraction_result_id.")
        return self


class IntelligenceJobResponse(StrictIntelligenceModel):
    """Status representation of a Milestone 4 intelligence job."""

    job_id: str
    extraction_result_id: str | None = None
    document_id: str | None = None
    mongo_resource_id: str
    access_scope: str
    status: str
    cache_hit: bool = False
    processing_duration_ms: int | None = None
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime


class IntelligenceJobResultResponse(StrictIntelligenceModel):
    """Completed intelligence output + persistence summary for a job."""

    job_id: str
    document_id: str
    status: str
    cache_hit: bool
    summary: PersistedDocumentSummary | None = None
    intelligence: DocumentIntelligenceResult


class TopicView(StrictIntelligenceModel):
    id: str
    name: str
    normalized_name: str
    parent_topic_id: str | None = None
    module_number: str | None = None
    description: str | None = None
    aliases: list[str] = Field(default_factory=list)


class ConceptMentionView(StrictIntelligenceModel):
    concept_id: str
    name: str
    normalized_name: str
    concept_type: str
    canonical_summary: str | None = None
    aliases: list[str] = Field(default_factory=list)
    topic_id: str | None = None
    parent_concept_id: str | None = None
    mention_role: str = "mentioned"
    page_number: int | None = None
    page_numbers: list[int] = Field(default_factory=list)
    evidence_text: str | None = None
    confidence_score: float | None = None


class ConceptRelationshipView(StrictIntelligenceModel):
    id: str
    source_concept_id: str
    source_concept_name: str
    target_concept_id: str
    target_concept_name: str
    relationship_type: str
    page_number: int | None = None
    evidence_text: str | None = None
    confidence_score: float | None = None


class QuestionConceptRefView(StrictIntelligenceModel):
    concept_id: str
    concept_name: str
    is_primary: bool
    relevance_score: float | None = None
    confidence_score: float | None = None


class QuestionView(StrictIntelligenceModel):
    id: str
    question_number: str | None = None
    question_text: str
    answer_text: str | None = None
    question_type: str
    marks: float | None = None
    difficulty: str | None = None
    bloom_level: str | None = None
    page_number: int | None = None
    evidence_text: str | None = None
    confidence_score: float | None = None
    concepts: list[QuestionConceptRefView] = Field(default_factory=list)


class DocumentKnowledgeResponse(StrictIntelligenceModel):
    document_id: str
    extraction_result_id: str
    mongo_resource_id: str
    access_scope: str
    moderation_approved: bool
    document_title: str | None = None
    document_type: str
    university_name: str | None = None
    subject_id: str | None = None
    subject_name: str | None = None
    course_code: str | None = None
    exam_year: int | None = None
    semester: str | None = None
    summary: str | None = None
    confidence_score: float | None = None
    topics: list[TopicView] = Field(default_factory=list)
    concepts: list[ConceptMentionView] = Field(default_factory=list)
    relationships: list[ConceptRelationshipView] = Field(default_factory=list)
    questions: list[QuestionView] = Field(default_factory=list)


class ConceptDocumentRefView(StrictIntelligenceModel):
    document_id: str
    mongo_resource_id: str
    document_title: str | None = None
    document_type: str
    page_number: int | None = None
    page_numbers: list[int] = Field(default_factory=list)
    evidence_text: str | None = None
    confidence_score: float | None = None


class ConceptDetailResponse(StrictIntelligenceModel):
    id: str
    name: str
    normalized_name: str
    concept_type: str
    subject_id: str | None = None
    subject_name: str | None = None
    canonical_summary: str | None = None
    aliases: list[str] = Field(default_factory=list)
    documents: list[ConceptDocumentRefView] = Field(default_factory=list)
    relationships: list[ConceptRelationshipView] = Field(default_factory=list)
    questions: list[QuestionView] = Field(default_factory=list)


class ChatHistoryTurn(StrictIntelligenceModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class CatalogDefinitionHint(StrictIntelligenceModel):
    term: str = Field(min_length=1, max_length=200)
    definition: str = Field(min_length=1, max_length=1500)
    page_number: int | None = Field(default=None, ge=1, le=500)


class CatalogEquationHint(StrictIntelligenceModel):
    raw_expression: str = Field(min_length=1, max_length=500)
    latex: str | None = Field(default=None, max_length=500)
    context: str | None = Field(default=None, max_length=400)
    page_number: int | None = Field(default=None, ge=1, le=500)


class CatalogQuestionHint(StrictIntelligenceModel):
    question_number: str | None = Field(default=None, max_length=40)
    question_text: str = Field(min_length=1, max_length=2000)
    answer_text: str | None = Field(default=None, max_length=2500)
    marks: str | None = Field(default=None, max_length=32)
    topic: str | None = Field(default=None, max_length=200)
    page_number: int | None = Field(default=None, ge=1, le=500)


class CatalogResourceHint(StrictIntelligenceModel):
    """Sanitized public approved MongoDB resource + AI metadata forwarded by website BFF."""

    mongo_resource_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=255)
    subject: str | None = Field(default=None, max_length=255)
    university: str | None = Field(default=None, max_length=255)
    resource_type: str | None = Field(default=None, max_length=64)
    semester: int | None = Field(default=None, ge=1, le=12)
    year: int | None = Field(default=None, ge=1900, le=2100)
    course: str | None = Field(default=None, max_length=128)
    exam_type: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=1500)
    tags: list[str] = Field(default_factory=list, max_length=20)
    summary: str | None = Field(default=None, max_length=3000)
    subject_code: str | None = Field(default=None, max_length=64)
    topics: list[str] = Field(default_factory=list, max_length=50)
    subtopics: list[str] = Field(default_factory=list, max_length=80)
    concepts: list[str] = Field(default_factory=list, max_length=100)
    definitions: list[CatalogDefinitionHint] = Field(default_factory=list, max_length=40)
    equations: list[CatalogEquationHint] = Field(default_factory=list, max_length=30)
    questions: list[CatalogQuestionHint] = Field(default_factory=list, max_length=60)


class ChatRequest(StrictIntelligenceModel):
    message: str = Field(min_length=1, max_length=2000)
    mongo_resource_id: str | None = Field(default=None, max_length=64)
    document_id: str | None = Field(default=None, max_length=36)
    subject_filter: str | None = Field(default=None, max_length=255)
    history: list[ChatHistoryTurn] = Field(default_factory=list, max_length=10)
    catalog_hints: list[CatalogResourceHint] = Field(default_factory=list, max_length=8)


class ChatCitation(StrictIntelligenceModel):
    document_id: str | None = None
    mongo_resource_id: str
    document_title: str | None = None
    subject_name: str | None = None
    page_number: int | None = None
    evidence_text: str | None = None
    match_type: Literal["document_intelligence", "extraction_result", "catalog_match"]


class ChatConceptRef(StrictIntelligenceModel):
    concept_id: str
    name: str
    concept_type: str
    subject_name: str | None = None


class ChatQuestionRef(StrictIntelligenceModel):
    question_id: str
    question_number: str | None = None
    question_text: str
    marks: float | None = None
    page_number: int | None = None


class ChatResponse(StrictIntelligenceModel):
    answer: str
    citations: list[ChatCitation] = Field(default_factory=list)
    related_concepts: list[ChatConceptRef] = Field(default_factory=list)
    practice_questions: list[ChatQuestionRef] = Field(default_factory=list)
    grounded_document_count: int = Field(ge=0)
    document_indexed: bool = False
    cache_hit: bool = False
    model_name: str
    input_tokens: int | None = None
    output_tokens: int | None = None
