"""Deterministic academic text normalization without embeddings or stemming."""

from __future__ import annotations

import hashlib
import re
import unicodedata

_APOSTROPHE_TRANS = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u02bc": "'",
        "`": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
    }
)
_SEPARATOR_PATTERN = re.compile(r"(?:_|[^\w\s+#])+")
_AMPERSAND_PATTERN = re.compile(r"\s*&\s*")
_CODE_STRIP_PATTERN = re.compile(r"[\s\-_./]+")
_PUNCT_SPACE_BEFORE = re.compile(r"\s+([?!.,;:])")


def clean_display_name(value: str | None) -> str | None:
    """Normalize Unicode compatibility and collapse erratic whitespace, keeping display casing."""
    if value is None:
        return None
    normalized = unicodedata.normalize("NFKC", value).translate(_APOSTROPHE_TRANS)
    collapsed = " ".join(normalized.split()).strip()
    return collapsed or None


def _normalize_academic_phrase(value: str | None, *, max_length: int = 255) -> str:
    """Lowercase and normalize punctuation carefully without aggressive stemming."""
    cleaned = clean_display_name(value)
    if not cleaned:
        return ""
    lowered = cleaned.casefold()
    lowered = _AMPERSAND_PATTERN.sub(" and ", lowered)
    lowered = lowered.replace("'", "")
    lowered = _SEPARATOR_PATTERN.sub(" ", lowered)
    collapsed = " ".join(lowered.split()).strip()
    return collapsed[:max_length]


def normalize_university_name(value: str | None) -> str:
    """Normalize a university name; returns empty string when absent."""
    return _normalize_academic_phrase(value, max_length=255)


def normalize_subject_name(value: str | None) -> str:
    """Normalize an academic subject name within its university scope."""
    return _normalize_academic_phrase(value, max_length=255)


def normalize_subject_code(value: str | None) -> str | None:
    """Canonicalize alphanumeric course/subject codes (e.g. 'cs - 301' -> 'CS301')."""
    cleaned = clean_display_name(value)
    if not cleaned:
        return None
    canonical = _CODE_STRIP_PATTERN.sub("", cleaned).upper()[:64]
    return canonical or None


def normalize_topic_name(value: str | None) -> str:
    """Normalize a syllabus/module topic name without stripping semantic plurals."""
    return _normalize_academic_phrase(value, max_length=255)


def normalize_concept_name(value: str | None) -> str:
    """Normalize a concept name carefully, preserving symbols like + and #."""
    return _normalize_academic_phrase(value, max_length=255)


def normalize_question_text(value: str) -> str:
    """Normalize question wording deterministically while preserving mathematical operators."""
    cleaned = clean_display_name(value)
    if not cleaned:
        return ""
    lowered = cleaned.casefold()
    lowered = _PUNCT_SPACE_BEFORE.sub(r"\1", lowered)
    return " ".join(lowered.split()).strip()


def compute_question_hash(question_text: str) -> str:
    """Return deterministic SHA-256 hex digest of normalized question text."""
    normalized = normalize_question_text(question_text)
    if not normalized:
        raise ValueError("Cannot compute hash for empty question text.")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def build_subject_scope_key(
    university_name: str | None,
    subject_name: str | None,
) -> tuple[str, str]:
    """Return normalized (university_name, subject_name) uniqueness key."""
    return (
        normalize_university_name(university_name),
        normalize_subject_name(subject_name),
    )


def build_concept_scope_key(subject_id: str | None, concept_name: str) -> tuple[str | None, str]:
    """Return subject-scoped normalized concept lookup key."""
    return (subject_id, normalize_concept_name(concept_name))


def merge_aliases(existing: list[str] | None, *candidates: str | None) -> list[str]:
    """Merge surface aliases deterministically without duplicate normalized display strings."""
    merged: list[str] = []
    seen_casefold: set[str] = set()

    for raw in [*(existing or []), *candidates]:
        cleaned = clean_display_name(raw)
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen_casefold:
            seen_casefold.add(key)
            merged.append(cleaned)
    return merged
