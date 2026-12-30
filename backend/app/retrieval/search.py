"""Hybrid retrieval: FAISS dense search + BM25, reciprocal-rank fusion, reranking."""

from __future__ import annotations

import logging
import math
import threading
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import faiss
import numpy as np
from pydantic import BaseModel, Field
from rank_bm25 import BM25Okapi
from sqlalchemy import func, select
from sqlalchemy.orm import Session, undefer

from ..config import get_settings
from ..models import AppSetting, Chunk, Document
from ..taxonomy import expand_abbreviations
from .models import get_embedder, get_reranker, tokenize

log = logging.getLogger(__name__)


class SearchFilters(BaseModel):
    category: str | None = None
    doc_type: str | None = None
    document_ids: list[str] | None = None
    date_from: date | None = None
    date_to: date | None = None
    include_superseded: bool = False


class RetrievalConfig(BaseModel):
    mode: str = Field("hybrid", pattern="^(hybrid|dense|keyword)$")
    top_k: int = Field(6, ge=1, le=20)
    candidates: int = Field(30, ge=10, le=100)
    dense_weight: float = Field(0.5, ge=0, le=1)
    rerank: bool = True
    max_per_document: int = Field(4, ge=1, le=20)


def load_retrieval_config(session: Session) -> RetrievalConfig:
    row = session.get(AppSetting, "retrieval")
    return RetrievalConfig(**row.value) if row else RetrievalConfig()


@dataclass
class Hit:
    chunk_id: int
    document_id: str
    text: str
    section: str
    clause: str | None
    page_start: int | None
    page_end: int | None
    score: float  # final ordering score, 0..1
    cosine: float
    coverage: float  # share of the query's informative terms present in the passage
    bm25: float
    title: str = ""
    doc_type: str = ""
    category: str = ""
    reference_number: str | None = None
    publication_date: str | None = None
    effective_date: str | None = None
    source_url: str | None = None
    file_url: str | None = None
    is_current: bool = True
    version_number: int = 1

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def passage_text(title: str, section: str, text: str) -> str:
    """Text given to the embedder/BM25: the passage plus the context it sits in."""
    head = f"{title}. {section}".strip(". ")
    return f"{head}\n{text}"


@dataclass
class _Index:
    signature: tuple
    ids: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))
    faiss: Any = None
    bm25: BM25Okapi | None = None
    tokens: list[frozenset[str]] = field(default_factory=list)
    position: dict[int, int] = field(default_factory=dict)
    frequency: Counter[str] = field(default_factory=Counter)


class SearchIndex:
    """In-memory index derived from the database, rebuilt whenever the corpus changes.

    Embeddings live in the `chunks` table, so the index can never disagree with the stored
    documents and any number of API processes stay consistent.
    """

    def __init__(self) -> None:
        self._index = _Index(signature=())
        self._lock = threading.Lock()

    @staticmethod
    def _signature(session: Session) -> tuple:
        n, top = session.execute(
            select(func.count(Chunk.id), func.max(Chunk.id))
            .join(Document)
            .where(Document.origin == "official")
        ).one()
        return (n, top or 0, get_embedder().name)

    def get(self, session: Session) -> _Index:
        signature = self._signature(session)
        if self._index.signature == signature:
            return self._index
        with self._lock:
            if self._index.signature != signature:
                self._index = self._build(session, signature)
        return self._index

    @staticmethod
    def _build(session: Session, signature: tuple) -> _Index:
        embedder = get_embedder()
        rows = session.execute(
            select(Chunk, Document.title)
            .join(Document)
            .where(Document.origin == "official")
            .options(undefer(Chunk.embedding))
            .order_by(Chunk.id)
        ).all()
        if not rows:
            return _Index(signature=signature)
        stale = [(c, t) for c, t in rows if c.embedding_model != embedder.name or c.embedding is None]
        if stale:
            log.info("Embedding %d passages with %s", len(stale), embedder.name)
            vectors = embedder.embed([passage_text(t, c.section, c.text) for c, t in stale])
            for (chunk, _), vector in zip(stale, vectors, strict=True):
                chunk.embedding = vector.tobytes()
                chunk.embedding_model = embedder.name
            session.flush()
        matrix = np.stack([np.frombuffer(c.embedding, dtype=np.float32) for c, _ in rows])
        index = faiss.IndexFlatIP(embedder.dim)
        index.add(matrix)
        tokens = [tokenize(passage_text(t, c.section, c.text)) for c, t in rows]
        ids = np.array([c.id for c, _ in rows], dtype=np.int64)
        log.info("Search index ready: %d passages", len(rows))
        return _Index(
            signature,
            ids,
            index,
            BM25Okapi([t or ["_"] for t in tokens]),
            [frozenset(t) for t in tokens],
            {int(i): n for n, i in enumerate(ids)},
            Counter(term for t in tokens for term in set(t)),
        )

    def idf(self, session: Session, term: str) -> float:
        """Smoothed inverse document frequency; terms absent from the corpus score highest."""
        index = self.get(session)
        return math.log(1 + (len(index.ids) + 0.5) / (index.frequency.get(term, 0) + 0.5))


search_index = SearchIndex()


def _allowed_positions(session: Session, index: _Index, filters: SearchFilters) -> np.ndarray:
    query = select(Chunk.id).join(Document).where(Document.origin == "official")
    if not filters.include_superseded and not filters.document_ids:
        query = query.where(Document.is_current.is_(True))
    if filters.category:
        query = query.where(Document.category == filters.category)
    if filters.doc_type:
        query = query.where(Document.doc_type == filters.doc_type)
    if filters.document_ids:
        query = query.where(Document.id.in_(filters.document_ids))
    if filters.date_from:
        query = query.where(Document.publication_date >= filters.date_from)
    if filters.date_to:
        query = query.where(Document.publication_date <= filters.date_to)
    found = [index.position[i] for i in session.scalars(query) if i in index.position]
    return np.array(sorted(found), dtype=np.int64)


def coverage(session: Session, terms: list[str], present: frozenset[str]) -> float:
    weights = {t: search_index.idf(session, t) for t in set(terms)}
    total = sum(weights.values())
    return sum(w for t, w in weights.items() if t in present) / total if total else 0.0


def search(
    session: Session,
    query: str,
    filters: SearchFilters | None = None,
    config: RetrievalConfig | None = None,
) -> list[Hit]:
    filters = filters or SearchFilters()
    config = config or load_retrieval_config(session)
    index = search_index.get(session)
    if index.faiss is None or not query.strip():
        return []
    allowed = _allowed_positions(session, index, filters)
    if not len(allowed):
        return []

    expanded = expand_abbreviations(query)
    n = min(config.candidates, len(allowed))
    vector = get_embedder().embed([expanded])
    selector = faiss.SearchParameters(sel=faiss.IDSelectorBatch(allowed))
    _, dense_ids = index.faiss.search(vector, n, params=selector)
    dense = [int(i) for i in dense_ids[0] if i >= 0]

    query_tokens = tokenize(expanded)
    lexical = np.asarray(index.bm25.get_scores(query_tokens))
    ranked = allowed[np.argsort(-lexical[allowed], kind="stable")][:n]
    keyword = [int(i) for i in ranked if lexical[i] > 0]

    fused: dict[int, float] = {}
    weights = {"dense": (1.0, 0.0), "keyword": (0.0, 1.0)}.get(
        config.mode, (config.dense_weight, 1 - config.dense_weight)
    )
    for weight, ranking in zip(weights, (dense, keyword), strict=True):
        for rank, pos in enumerate(ranking):
            if weight:
                fused[pos] = fused.get(pos, 0.0) + weight / (60 + rank)
    order = sorted(fused, key=lambda p: -fused[p])[: config.candidates]
    if not order:
        return []

    rows = {
        c.id: (c, d)
        for c, d in session.execute(
            select(Chunk, Document).join(Document).where(Chunk.id.in_([int(index.ids[p]) for p in order]))
        )
    }
    base_terms = tokenize(query) or query_tokens
    vectors = np.stack([index.faiss.reconstruct(p) for p in order])
    cosines = vectors @ vector[0]
    covers = np.array([coverage(session, base_terms, index.tokens[p]) for p in order])
    top_fused = fused[order[0]]
    fusion = np.array([fused[p] / top_fused for p in order])

    if not config.rerank or get_settings().reranker_backend == "none":
        final = fusion
    elif reranker := get_reranker():
        texts = [
            passage_text(
                rows[int(index.ids[p])][1].title,
                rows[int(index.ids[p])][0].section,
                rows[int(index.ids[p])][0].text,
            )
            for p in order
        ]
        # Fusion acts as a small prior: it breaks ties among passages the model rates alike.
        final = 0.9 * reranker.score(query, texts) + 0.1 * fusion
    else:
        final = 0.45 * np.clip(cosines, 0, 1) + 0.35 * covers + 0.2 * fusion

    hits: list[Hit] = []
    per_doc: dict[str, int] = {}
    for i in np.argsort(-final, kind="stable"):
        chunk, doc = rows[int(index.ids[order[i]])]
        if per_doc.get(doc.id, 0) >= config.max_per_document and not filters.document_ids:
            continue
        per_doc[doc.id] = per_doc.get(doc.id, 0) + 1
        hits.append(
            make_hit(
                chunk,
                doc,
                score=float(final[i]),
                cosine=float(cosines[i]),
                coverage=float(covers[i]),
                bm25=float(lexical[order[i]]),
            )
        )
        if len(hits) >= config.top_k:
            break
    return hits


def make_hit(chunk: Chunk, doc: Document, **scores: float) -> Hit:
    values = {"score": 0.0, "cosine": 0.0, "coverage": 0.0, "bm25": 0.0} | scores
    return Hit(
        chunk_id=chunk.id,
        document_id=doc.id,
        text=chunk.text,
        section=chunk.section,
        clause=chunk.clause,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
        **{k: round(v, 4) for k, v in values.items()},
        title=doc.title,
        doc_type=doc.doc_type,
        category=doc.category,
        reference_number=doc.reference_number,
        publication_date=doc.publication_date.isoformat() if doc.publication_date else None,
        effective_date=doc.effective_date.isoformat() if doc.effective_date else None,
        source_url=doc.source_url,
        file_url=doc.file_url,
        is_current=doc.is_current,
        version_number=doc.version_number,
    )
