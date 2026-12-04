"""Tests for Milestone 4 deterministic normalization and strict Pydantic schemas."""

from __future__ import annotations

import hashlib

import pytest
from pydantic import ValidationError

from app.models.intelligence import AcademicDocumentType, RelationshipType
from app.schemas.intelligence import (
    DocumentIntelligenceMetadata,
    DocumentIntelligenceResult,
    ExtractedConceptItem,
    ExtractedConceptRelationshipItem,
    ExtractedQuestionItem,
    ExtractedTopicItem,
    IntelligenceDocumentSource,
    PrerequisiteRelationshipItem,
    QuestionConceptMappingItem,
    UniversitySubjectMetadata,
)
from app.services.normalization_service import (
    build_concept_scope_key,
    build_subject_scope_key,
    clean_display_name,
    compute_question_hash,
    merge_aliases,
    normalize_concept_name,
    normalize_question_text,
    normalize_subject_code,
    normalize_subject_name,
    normalize_topic_name,
    normalize_university_name,
)


def test_deterministic_normalization_examples_and_anti_stemming():
    """Verify whitespace/case/punctuation handling while avoiding aggressive stemming."""
    assert normalize_university_name("  University of   Mumbai  ") == "university of mumbai"
    assert (
        normalize_university_name("Dr. A.P.J. Abdul Kalam Technical University (AKTU)")
        == "dr a p j abdul kalam technical university aktu"
    )
    assert normalize_university_name(None) == ""

    assert normalize_subject_name("  Data Structures & Algorithms ") == "data structures and algorithms"
    assert normalize_subject_name("Operating Systems") == "operating systems"
    assert normalize_subject_code("  cs - 301 ") == "CS301"
    assert normalize_subject_code("EC_402.A") == "EC402A"
    assert normalize_subject_code("   ") is None

    # Punctuation variations merge cleanly while preserving + and # semantics
    assert normalize_concept_name("Banker's   Algorithm") == "bankers algorithm"
    assert normalize_concept_name("Bankers Algorithm") == "bankers algorithm"
    assert normalize_concept_name("Round-Robin Scheduling") == "round robin scheduling"
    assert normalize_concept_name("Round Robin Scheduling") == "round robin scheduling"

    assert normalize_concept_name("B+ Tree") == "b+ tree"
    assert normalize_concept_name("B-Tree") == "b tree"
    assert normalize_concept_name("C++") != normalize_concept_name("C")
    assert normalize_concept_name("C#") != normalize_concept_name("C")

    # Avoid aggressive stemming (singular vs plural / distinct nouns stay distinct)
    assert normalize_topic_name("Operating Systems") != normalize_topic_name("Operating System")
    assert normalize_concept_name("Process") != normalize_concept_name("Processes")

    # Display name & alias merging preserve surface forms
    assert clean_display_name("  Banker\u2019s   Algorithm ") == "Banker's Algorithm"
    merged = merge_aliases(["Banker's Algorithm"], "Bankers Algorithm", "banker's algorithm", "OS Deadlock Avoidance")
    assert merged == ["Banker's Algorithm", "Bankers Algorithm", "OS Deadlock Avoidance"]

    # Deterministic question normalization and hashing
    q1 = "  What is   a   Deadlock ?  "
    q2 = "what is a deadlock?"
    assert normalize_question_text(q1) == "what is a deadlock?"
    assert compute_question_hash(q1) == compute_question_hash(q2)

    # Scoped keys isolate subjects & concepts cleanly
    assert build_subject_scope_key("Mumbai University", "DBMS") != build_subject_scope_key(
        "Pune University", "DBMS"
    )
    assert build_concept_scope_key("subj-1", "Deadlock") != build_concept_scope_key(
        "subj-2", "Deadlock"
    )


def test_pydantic_intelligence_schemas_accept_valid_and_reject_invalid_payloads():
    """Validate strict Pydantic v2 constraints, enums, UUIDs, self-loops, and provenance."""
    valid = DocumentIntelligenceResult(
        metadata=DocumentIntelligenceMetadata(
            document_title="OS End Sem PYQ 2024",
            document_type=AcademicDocumentType.PYQ,
            university_subject=UniversitySubjectMetadata(
                university_name="University of Mumbai",
                subject_name="Operating Systems",
                subject_code="CSC502",
                subject_aliases=["OS"],
            ),
            exam_year=2024,
            semester="5",
            summary="Exam paper covering CPU scheduling and deadlocks.",
            confidence_score=0.94,
        ),
        topics=[
            ExtractedTopicItem(
                name="Deadlocks",
                subtopics=["Deadlock Avoidance", "Deadlock Detection"],
                module_number="Module 3",
                page_number=2,
                evidence_text="Module 3: Deadlocks",
                confidence_score=0.9,
            )
        ],
        concepts=[
            ExtractedConceptItem(
                name="Banker's Algorithm",
                concept_type="algorithm",
                topic_name="Deadlocks",
                aliases=["Bankers Algorithm"],
                mention_role="primary",
                page_number=2,
                page_numbers=[2, 4],
                evidence_text="Explain Banker's algorithm for deadlock avoidance.",
                confidence_score=0.96,
            ),
            ExtractedConceptItem(
                name="Deadlock Avoidance",
                concept_type="concept",
                topic_name="Deadlocks",
                page_number=2,
                confidence_score=0.91,
            ),
        ],
        concept_relationships=[
            ExtractedConceptRelationshipItem(
                source_concept_name="Banker's Algorithm",
                target_concept_name="Deadlock Avoidance",
                relationship_type=RelationshipType.APPLIED_IN,
                page_number=2,
                evidence_text="Banker's algorithm is used for deadlock avoidance.",
                confidence_score=0.9,
            )
        ],
        prerequisite_relationships=[
            PrerequisiteRelationshipItem(
                prerequisite_concept_name="Resource Allocation Graph",
                dependent_concept_name="Deadlock Avoidance",
                page_number=1,
                evidence_text="Section 2 states Resource Allocation Graphs must be understood prior to Deadlock Avoidance.",
                confidence_score=0.85,
            )
        ],
        questions=[
            ExtractedQuestionItem(
                question_number="Q2(a)",
                question_text="Explain Banker's algorithm with an example.",
                topic_name="Deadlocks",
                question_type="long_answer",
                marks=10.0,
                difficulty="medium",
                bloom_level="understand",
                page_number=2,
                evidence_text="Q2(a) Explain Banker's algorithm with an example. [10]",
                confidence_score=0.95,
                concepts=[
                    QuestionConceptMappingItem(
                        concept_name="Banker's Algorithm",
                        is_primary=True,
                        relevance_score=0.98,
                        confidence_score=0.95,
                        page_number=2,
                        evidence_text="Directly tests Banker's algorithm.",
                    )
                ],
            )
        ],
    )
    assert valid.metadata.document_type == AcademicDocumentType.PYQ
    assert valid.concepts[0].page_numbers == [2, 4]

    # Reject unknown extra fields
    with pytest.raises(ValidationError):
        DocumentIntelligenceMetadata(document_title="Test", unexpected_field="bad")  # type: ignore[call-arg]

    # Reject invalid relationship type
    with pytest.raises(ValidationError):
        ExtractedConceptRelationshipItem(
            source_concept_name="A",
            target_concept_name="B",
            relationship_type="INVENTED_REL",  # type: ignore[arg-type]
        )

    # Reject self-referencing relationship and prerequisite
    with pytest.raises(ValidationError):
        ExtractedConceptRelationshipItem(
            source_concept_name="Deadlock",
            target_concept_name="deadlock",
            relationship_type=RelationshipType.RELATED_TO,
        )
    with pytest.raises(ValidationError):
        PrerequisiteRelationshipItem(
            prerequisite_concept_name="Deadlock",
            dependent_concept_name="Deadlock",
            evidence_text="Same concept",
        )

    # Reject ungrounded prerequisite without evidence_text (do not invent prerequisites)
    with pytest.raises(ValidationError):
        ExtractedConceptRelationshipItem(
            source_concept_name="Paging",
            target_concept_name="Virtual Memory",
            relationship_type=RelationshipType.PREREQUISITE_OF,
            evidence_text=None,
        )

    # Reject out-of-range confidence and page number < 1
    with pytest.raises(ValidationError):
        ExtractedConceptItem(name="Paging", confidence_score=1.2)
    with pytest.raises(ValidationError):
        ExtractedQuestionItem(question_text="Define paging.", page_number=0)

    # Reject invalid UUID in IntelligenceDocumentSource
    with pytest.raises(ValidationError):
        IntelligenceDocumentSource(
            extraction_result_id="not-a-valid-uuid-at-all-1234567890",
            mongo_resource_id="670000000000000000000001",
            file_hash=hashlib.sha256(b"abc").hexdigest(),
        )
