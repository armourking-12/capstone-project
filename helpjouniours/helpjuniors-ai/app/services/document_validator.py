"""File signature, MIME type, size, page-count, and SHA-256 validation."""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass

from pypdf import PdfReader

SUPPORTED_EXTRACTION_MIME_TYPES: frozenset[str] = frozenset(
    {
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/webp",
    }
)


class DocumentValidationError(Exception):
    """Raised when an uploaded document fails security, format, or size validation."""

    def __init__(self, error_code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class ValidatedDocument:
    """Validated file metadata and hash ready for extraction."""

    file_bytes: bytes
    mime_type: str
    file_size_bytes: int
    file_hash: str
    page_count: int


def _matches_magic_signature(data: bytes, mime_type: str) -> bool:
    if mime_type == "application/pdf":
        return b"%PDF-" in data[:1024]
    if mime_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime_type == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False


def validate_document_bytes(
    data: bytes,
    *,
    declared_mime_type: str,
    max_file_size_bytes: int,
    max_pages_per_document: int,
) -> ValidatedDocument:
    """Validate file contents, magic signature, size, PDF page limit, and compute SHA-256."""
    normalized_mime = declared_mime_type.split(";")[0].strip().lower()
    if normalized_mime not in SUPPORTED_EXTRACTION_MIME_TYPES:
        raise DocumentValidationError(
            "UNSUPPORTED_MIME_TYPE",
            f"Unsupported document MIME type '{normalized_mime}'. Allowed: PDF, PNG, JPEG, WEBP.",
            status_code=415,
        )

    size = len(data)
    if size == 0:
        raise DocumentValidationError(
            "EMPTY_DOCUMENT",
            "Document file is empty (0 bytes).",
            status_code=400,
        )

    if size > max_file_size_bytes:
        max_mb = round(max_file_size_bytes / (1024 * 1024), 2)
        raise DocumentValidationError(
            "DOCUMENT_TOO_LARGE",
            f"Document exceeds the maximum allowed size of {max_mb} MB.",
            status_code=413,
        )

    if not _matches_magic_signature(data, normalized_mime):
        raise DocumentValidationError(
            "INVALID_FILE_SIGNATURE",
            "File signature does not match the declared MIME type.",
            status_code=400,
        )

    page_count = 1
    if normalized_mime == "application/pdf":
        try:
            reader = PdfReader(io.BytesIO(data), strict=False)
            page_count = len(reader.pages)
        except Exception as exc:
            raise DocumentValidationError(
                "CORRUPTED_PDF",
                "The PDF document appears corrupted or unreadable.",
                status_code=400,
            ) from exc

        if page_count <= 0:
            raise DocumentValidationError(
                "EMPTY_PDF",
                "The PDF document contains zero pages.",
                status_code=400,
            )
        if page_count > max_pages_per_document:
            raise DocumentValidationError(
                "PAGE_LIMIT_EXCEEDED",
                f"Document has {page_count} pages, exceeding the configured limit of {max_pages_per_document}.",
                status_code=413,
            )

    file_hash = hashlib.sha256(data).hexdigest()
    return ValidatedDocument(
        file_bytes=data,
        mime_type=normalized_mime,
        file_size_bytes=size,
        file_hash=file_hash,
        page_count=page_count,
    )
