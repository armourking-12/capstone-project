"""Pydantic v2 schemas for Milestone 3 Gemini document extraction and job APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class ExtractedDefinition(BaseModel):
    term: str
    definition: str
    page_number: int | None = Field(default=None, ge=1)
    uncertain: bool = False


class ExtractedQuestionAnswer(BaseModel):
    question_number: str | None = None
    question_text: str
    marks: str | None = None
    answer_text: str | None = None
    topic: str | None = None
    page_number: int | None = Field(default=None, ge=1)
    uncertain: bool = False


class ExtractedEquation(BaseModel):
    raw_expression: str
    latex: str | None = None
    context: str | None = None
    page_number: int | None = Field(default=None, ge=1)
    uncertain: bool = False


class ExtractedTable(BaseModel):
    caption: str | None = None
    headers: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)
    page_number: int | None = Field(default=None, ge=1)
    uncertain: bool = False


class ExtractedDiagram(BaseModel):
    title_or_caption: str | None = None
    description: str
    labels: list[str] = Field(default_factory=list)
    relationships: list[str] = Field(default_factory=list)
    page_number: int | None = Field(default=None, ge=1)
    uncertain: bool = False


class PageReference(BaseModel):
    page_number: int = Field(ge=1)
    summary: str
    content_types: list[str] = Field(default_factory=list)


class ConfidenceIndicators(BaseModel):
    overall_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    handwriting_legibility: Literal["high", "medium", "low", "not_applicable", "unknown"] = "unknown"
    math_notation_clarity: Literal["high", "medium", "low", "not_applicable", "unknown"] = "unknown"
    scan_quality: Literal["high", "medium", "low", "unknown"] = "unknown"


class ExtractionWarning(BaseModel):
    code: str
    message: str
    page_number: int | None = Field(default=None, ge=1)
    severity: Literal["info", "warning", "high"] = "warning"


class DocumentExtractionResult(BaseModel):
    """Strict structured academic extraction output validated after Gemini inference."""

    document_title: str | None = None
    university_name: str | None = None
    subject_name: str | None = None
    subject_code: str | None = None
    semester: int | None = Field(default=None, ge=1, le=12)
    academic_year: str | None = None
    document_type: str | None = None
    examination_type: str | None = None
    language: str | None = None
    page_count: int | None = Field(default=None, ge=1)

    main_topics: list[str] = Field(default_factory=list)
    subtopics: list[str] = Field(default_factory=list)
    important_definitions: list[ExtractedDefinition] = Field(default_factory=list)
    questions_and_answers: list[ExtractedQuestionAnswer] = Field(default_factory=list)
    mathematical_equations: list[ExtractedEquation] = Field(default_factory=list)
    tables: list[ExtractedTable] = Field(default_factory=list)
    diagram_descriptions: list[ExtractedDiagram] = Field(default_factory=list)
    important_technical_terms: list[str] = Field(default_factory=list)
    page_references: list[PageReference] = Field(default_factory=list)
    confidence_indicators: ConfidenceIndicators = Field(default_factory=ConfidenceIndicators)
    warnings: list[ExtractionWarning] = Field(default_factory=list)


class ExtractionUsageSummary(BaseModel):
    gemini_model: str
    prompt_version: str
    schema_version: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    estimated_cost_usd: float | None = None
    processing_duration_ms: int | None = None
    cache_hit: bool = False


class ExtractionJobResponse(BaseModel):
    job_id: str
    mongo_resource_id: str
    file_hash: str
    access_scope: str
    status: str
    attempts: int
    pages_total: int | None = None
    cache_hit: bool = False
    extraction_result_id: str | None = None
    processing_duration_ms: int | None = None
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime


class ExtractionJobResultResponse(BaseModel):
    job_id: str
    status: str
    cache_hit: bool
    usage: ExtractionUsageSummary
    extraction: DocumentExtractionResult
