"""Request bodies and response helpers."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from .config import get_settings
from .llm.providers import LLMConfig
from .models import Document
from .retrieval.search import RetrievalConfig, SearchFilters


class SearchRequest(BaseModel):
    query: str = Field(min_length=2, max_length=2000)
    filters: SearchFilters = SearchFilters()
    top_k: int = Field(10, ge=1, le=20)
    mode: Literal["hybrid", "dense", "keyword"] | None = None


class AskRequest(BaseModel):
    question: str
    conversation_id: str | None = Field(None, max_length=32)
    filters: SearchFilters = SearchFilters()

    @field_validator("question")
    @classmethod
    def _bounded(cls, value: str) -> str:
        value = value.replace("\x00", "").strip()
        limit = get_settings().max_question_chars
        if len(value) < 3:
            raise ValueError("Enter a question")
        if len(value) > limit:
            raise ValueError(f"Questions are limited to {limit} characters")
        return value


class CompareRequest(BaseModel):
    old_id: str = Field(max_length=32)
    new_id: str = Field(max_length=32)


class ReportRequest(BaseModel):
    kind: Literal["answer", "change", "compliance"]
    source_id: str = Field(max_length=32, description="Message id (answer) or analysis id")
    format: Literal["pdf", "csv"] = "pdf"


class SettingsUpdate(BaseModel):
    llm: LLMConfig | None = None
    retrieval: RetrievalConfig | None = None


class IngestRequest(BaseModel):
    families: list[str] | None = None
    offline: bool = False  # load the saved copies in data/archive instead of contacting RBI


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat() if value.tzinfo else value.isoformat() + "+00:00"


def document_out(doc: Document, detail: bool = False) -> dict[str, Any]:
    out = {
        "id": doc.id,
        "title": doc.title,
        "doc_type": doc.doc_type,
        "category": doc.category,
        "reference_number": doc.reference_number,
        "publication_date": doc.publication_date.isoformat() if doc.publication_date else None,
        "effective_date": doc.effective_date.isoformat() if doc.effective_date else None,
        "updated_date": doc.updated_date.isoformat() if doc.updated_date else None,
        "applies_to": doc.applies_to,
        "source_url": doc.source_url,
        "file_url": doc.file_url,
        "file_format": doc.file_format,
        "page_count": doc.page_count,
        "word_count": doc.word_count,
        "family_key": doc.family_key,
        "version_number": doc.version_number,
        "is_current": doc.is_current,
        "near_duplicate_of": doc.near_duplicate_of,
        "retrieved_at": iso(doc.retrieved_at),
    }
    if detail:
        out |= {
            "sha256": doc.sha256,
            "last_checked_at": iso(doc.last_checked_at),
            "provenance": doc.provenance,
            "note": (doc.provenance or {}).get("curator_note"),
            "official_pdf_url": (doc.provenance or {}).get("official_pdf_url"),
        }
    return out
