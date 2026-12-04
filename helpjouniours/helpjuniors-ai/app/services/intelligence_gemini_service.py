"""Gemini text-based document intelligence service reusing Milestone 3 transport & retries."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

from app.core.config import Settings
from app.schemas.intelligence import DocumentIntelligenceResult
from app.services.gemini_service import (
    GeminiConfigurationError,
    GeminiDisabledError,
    OfficialGenAITransport,
    execute_with_gemini_retries,
    extract_usage_tokens,
    parse_validated_model,
)

INTELLIGENCE_SYSTEM_INSTRUCTION = (
    "You are an academic knowledge-extraction engine for HelpJuniors (university PYQs, "
    "notes, assignments, lab manuals, exam papers). Given structured Milestone 3 document "
    "extraction JSON, produce clean normalized academic intelligence JSON matching the target schema.\n"
    "STRICT RULES:\n"
    "1. Never invent facts, universities, subject names, marks, or dates absent from the extraction.\n"
    "2. Preserve page numbers (page_number / page_numbers), verbatim evidence_text snippets, "
    "and realistic confidence_score values (0.0 to 1.0).\n"
    "3. Keep uncertain or distinct concepts separate. Do not merge distinct terms into one.\n"
    "4. Do NOT invent PREREQUISITE_OF relationships. Include PREREQUISITE_OF only when the source "
    "document explicitly states a prerequisite with non-empty evidence_text.\n"
    "5. Never emit self-referencing relationships or self-parenting topics/concepts.\n"
    "6. Extract exam/practice questions with topic_name, marks, bloom_level, difficulty, and "
    "tested concept mappings whenever present in the extraction."
)


@dataclass(frozen=True)
class GeminiIntelligenceOutput:
    """Validated Milestone 4 payload plus token/latency telemetry."""

    result: DocumentIntelligenceResult
    model: str
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    duration_ms: int


class IntelligenceTextTransport(Protocol):
    """Text-only Gemini transport protocol for easy mocking without quota usage."""

    def generate_structured_from_text(
        self,
        *,
        api_key: str,
        model: str,
        system_instruction: str,
        prompt: str,
        response_schema: Any,
        max_output_tokens: int,
        temperature: float = 0.1,
    ) -> Any: ...


class GeminiIntelligenceService:
    """Transforms persisted Milestone 3 extraction JSON into Milestone 4 intelligence."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: IntelligenceTextTransport | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport or OfficialGenAITransport()

    def ensure_ready(self) -> None:
        if not self._settings.gemini_enabled:
            raise GeminiDisabledError()
        if not self._settings.gemini_api_key.strip():
            raise GeminiConfigurationError()

    async def extract_intelligence(
        self,
        *,
        extraction_json: dict[str, Any],
        document_title: str | None = None,
        mime_type: str | None = None,
        page_count: int | None = None,
    ) -> GeminiIntelligenceOutput:
        """Analyze Milestone 3 extraction JSON without re-uploading any PDF to Gemini."""
        self.ensure_ready()

        context_header = {
            "document_title_hint": document_title,
            "mime_type": mime_type,
            "page_count": page_count,
            "extracted_content": extraction_json,
        }
        prompt = (
            "Analyze the following Milestone 3 academic document extraction JSON and emit "
            "structured DocumentIntelligenceResult JSON.\n\n"
            f"{json.dumps(context_header, ensure_ascii=False)}"
        )

        response, duration_ms = await execute_with_gemini_retries(
            self._settings,
            self._transport.generate_structured_from_text,
            api_key=self._settings.gemini_api_key,
            model=self._settings.gemini_model,
            system_instruction=INTELLIGENCE_SYSTEM_INSTRUCTION,
            prompt=prompt,
            response_schema=DocumentIntelligenceResult,
            max_output_tokens=self._settings.gemini_intelligence_max_output_tokens,
            temperature=0.1,
        )
        validated = parse_validated_model(response, DocumentIntelligenceResult)
        in_tok, out_tok, tot_tok = extract_usage_tokens(response)
        return GeminiIntelligenceOutput(
            result=validated,
            model=self._settings.gemini_model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            total_tokens=tot_tok,
            duration_ms=duration_ms,
        )
