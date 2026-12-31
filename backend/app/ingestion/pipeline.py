"""Ingestion pipeline: fetch -> extract -> metadata -> dedupe -> version -> chunk -> embed."""

from __future__ import annotations

import argparse
import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session, undefer

from ..config import get_settings
from ..db import migrate, session_scope
from ..models import Chunk, Document, IngestionRun, utcnow
from ..retrieval.models import get_embedder
from ..retrieval.search import passage_text
from ..taxonomy import classify_topic
from .chunker import chunk_blocks
from .extract import Extracted, ExtractionError, detect_format, extract
from .fetcher import ArchiveFetcher, Fetcher, FetchError, SourceRefused, import_page
from .metadata import (
    find_effective_date,
    find_issue_date,
    find_reference,
    find_repeal_notice,
    find_updated_date,
    parse_landing_page,
)

log = logging.getLogger(__name__)
SOURCES_FILE = Path(__file__).with_name("sources.yaml")
NEAR_DUPLICATE = 0.9
MIN_WORDS = 60  # shorter than any real instrument: an error page or an empty shell


@dataclass
class SourceSpec:
    """One curated official source. Only `url` and `family` are mandatory; the rest are hints."""

    url: str
    family: str
    doc_type: str = "Circular"
    category: str | None = None
    title: str | None = None
    date: date | None = None
    effective_date: date | None = None
    applies_to: str | None = None
    pdf_url: str | None = None
    prefer: str = "html"  # html | pdf; pdf needs its host on the allowlist
    superseded: bool = False  # RBI itself has replaced or withdrawn it
    note: str | None = None


@dataclass
class Outcome:
    status: str  # new | new_version | unchanged | duplicate
    document: Document
    notes: list[str] = field(default_factory=list)


def load_sources(path: Path = SOURCES_FILE) -> list[SourceSpec]:
    data = yaml.safe_load(path.read_text("utf-8")) if path.exists() else None
    return [SourceSpec(**item) for item in (data or {}).get("sources", [])]


# ------------------------------------------------------------------ storage and similarity
def store_raw(data: bytes, fmt: str, folder: str) -> tuple[str, str]:
    """Content-addressed storage; user-supplied file names never touch the filesystem."""
    digest = hashlib.sha256(data).hexdigest()
    path = get_settings().subdir(folder) / f"{digest}.{fmt}"
    if not path.exists():
        path.write_bytes(data)
    return digest, str(path.relative_to(get_settings().data_dir))


def text_hash(text: str) -> str:
    return hashlib.sha256(re.sub(r"\W+", "", text.lower()).encode()).hexdigest()


def shingles(text: str, size: int = 5) -> set[int]:
    words = re.findall(r"\w+", text.lower())
    return {hash(tuple(words[i : i + size])) for i in range(max(1, len(words) - size + 1))}


def similarity(a: str, b: str) -> float:
    x, y = shingles(a), shingles(b)
    return len(x & y) / len(x | y) if x | y else 0.0


def document_text(doc: Document) -> str:
    return "\n\n".join(b["text"] for b in doc.blocks)


# ------------------------------------------------------------------ persistence
def build_chunks(doc: Document, extracted: Extracted, embed: bool = True) -> None:
    pieces = chunk_blocks(extracted.blocks)
    vectors = None
    embedder = get_embedder() if embed else None
    if embedder and pieces:
        vectors = embedder.embed([passage_text(doc.title, p.section, p.text) for p in pieces])
    doc.chunks = [
        Chunk(
            ordinal=i,
            text=p.text,
            section=p.section,
            clause=p.clause,
            page_start=p.page_start,
            page_end=p.page_end,
            embedding=vectors[i].tobytes() if vectors is not None else None,
            embedding_model=embedder.name if embedder else None,
        )
        for i, p in enumerate(pieces)
    ]


def add_official_document(
    session: Session,
    *,
    data: bytes,
    fmt: str,
    extracted: Extracted,
    title: str,
    family_key: str,
    doc_type: str,
    category: str | None = None,
    reference_number: str | None = None,
    publication_date: date | None = None,
    effective_date: date | None = None,
    updated_date: date | None = None,
    applies_to: str | None = None,
    source_url: str | None = None,
    file_url: str | None = None,
    superseded: bool = False,
    provenance: dict[str, Any] | None = None,
    retrieved_at: datetime | None = None,
) -> Outcome:
    """Insert a document, resolving exact duplicates, near duplicates and versions."""
    digest, raw_path = store_raw(data, fmt, "raw")
    text = extracted.text
    text_digest = text_hash(text)
    now = retrieved_at or utcnow()

    existing = session.scalar(
        select(Document).where(
            Document.origin == "official",
            (Document.sha256 == digest) | (Document.text_sha256 == text_digest),
        )
    )
    if existing:
        existing.last_checked_at = now
        same_source = existing.family_key == family_key
        return Outcome("unchanged" if same_source else "duplicate", existing)

    siblings = list(
        session.scalars(
            select(Document)
            .where(Document.origin == "official", Document.family_key == family_key)
            .order_by(Document.version_number)
        )
    )
    doc = Document(
        origin="official",
        owner="",
        title=title,
        doc_type=doc_type,
        category=category or classify_topic(title, text),
        reference_number=reference_number,
        publication_date=publication_date,
        effective_date=effective_date,
        updated_date=updated_date,
        applies_to=applies_to,
        source_url=source_url,
        file_url=file_url,
        file_format=fmt,
        raw_path=raw_path,
        sha256=digest,
        text_sha256=text_digest,
        page_count=extracted.page_count,
        word_count=len(text.split()),
        family_key=family_key,
        retrieved_at=now,
        last_checked_at=now,
        provenance=(provenance or {}) | {"superseded_by_rbi": superseded, **extracted.notes},
        blocks=extracted.as_dicts(),
    )
    notes = []
    for other in session.scalars(
        select(Document)
        .where(Document.origin == "official", Document.family_key != family_key)
        .where(Document.word_count.between(int(doc.word_count * 0.8), int(doc.word_count * 1.25)))
        .options(undefer(Document.blocks))
    ):
        score = similarity(text, document_text(other))
        if score >= NEAR_DUPLICATE:
            doc.near_duplicate_of = other.id
            notes.append(f"near duplicate of {other.id} (similarity {score:.2f})")
            break
    build_chunks(doc, extracted)
    session.add(doc)
    _renumber([*siblings, doc])
    session.flush()
    return Outcome("new_version" if siblings else "new", doc, notes)


def _renumber(family: list[Document]) -> None:
    """Order versions by publication date; only the newest one RBI still maintains is current."""
    family.sort(key=lambda d: (d.publication_date or date.min, d.retrieved_at.replace(tzinfo=None)))
    for number, doc in enumerate(family, start=1):
        doc.version_number = number
        doc.is_current = number == len(family) and not doc.provenance.get("superseded_by_rbi")


# ------------------------------------------------------------------ official sources
def ingest_source(session: Session, spec: SourceSpec, fetcher: Fetcher | ArchiveFetcher) -> Outcome:
    page = fetcher.fetch(spec.url)
    fmt = detect_format(page.content, page.final_url, page.content_type)
    provenance: dict[str, Any] = {
        "landing_url": spec.url,
        "metadata_source": {},
        "curator_note": spec.note,
    }
    title, published, updated, pdf_url = None, None, None, spec.pdf_url
    landing_path = None
    repeal: str | None = None
    if fmt == "html":
        landing = parse_landing_page(page.content, page.final_url)
        title, published, updated = landing.title, landing.publication_date, landing.updated_date
        pdf_url = pdf_url or landing.pdf_url
        repeal = find_repeal_notice([b.text for b in extract(page.content, "html").blocks[:8]])
        landing_path = store_raw(page.content, "html", "raw")[1]
        provenance["landing_page_path"] = landing_path
        provenance["official_pdf_url"] = pdf_url

    chosen = page
    extracted: Extracted | None = None
    if fmt == "html" and spec.prefer == "pdf" and pdf_url:
        try:
            chosen = fetcher.fetch(pdf_url)
            fmt = detect_format(chosen.content, chosen.final_url, chosen.content_type)
            extracted = extract(chosen.content, fmt)
            stamp = find_updated_date(extracted.text)
            if updated and stamp and stamp < updated:
                raise ExtractionError(f"The PDF is older ({stamp}) than the web page ({updated})")
        except SourceRefused:
            raise
        except (FetchError, ExtractionError) as exc:
            log.warning("PDF unusable for %s, indexing the HTML text instead: %s", spec.url, exc)
            provenance["pdf_error"] = str(exc)
            chosen, fmt, extracted = page, "html", None
    if extracted is None:
        extracted = extract(chosen.content, fmt)

    if len(extracted.text.split()) < MIN_WORDS:
        raise ExtractionError("Too little text for an official document; the page was not indexed")
    lines = [b.text for b in extracted.blocks[:25]]
    head = " ".join(lines)
    provenance["repeal_notice"] = repeal
    updated = updated or find_updated_date(head)
    resolved_date = published or spec.date or find_issue_date(lines)
    provenance["metadata_source"] = {
        "title": "landing page" if title else "curated source list",
        "publication_date": "landing page"
        if published
        else "curated source list"
        if spec.date
        else "document text"
        if resolved_date
        else None,
    }
    return add_official_document(
        session,
        data=chosen.content,
        fmt=fmt,
        extracted=extracted,
        title=spec.title or title or extracted.blocks[0].text[:300],
        family_key=spec.family,
        doc_type=spec.doc_type,
        category=spec.category,
        reference_number=find_reference(head),
        publication_date=resolved_date,
        effective_date=spec.effective_date or find_effective_date(extracted.text),
        updated_date=updated,
        applies_to=spec.applies_to,
        source_url=spec.url,
        file_url=chosen.final_url,
        superseded=spec.superseded or bool(repeal),
        provenance=provenance,
        retrieved_at=chosen.retrieved_at,
    )


def _recently_checked(url: str) -> bool:
    cutoff = utcnow() - timedelta(hours=get_settings().refetch_after_hours)
    with session_scope() as session:
        return bool(
            session.scalar(
                select(Document.id).where(Document.source_url == url, Document.last_checked_at > cutoff)
            )
        )


def create_run() -> str:
    with session_scope() as session:
        run = IngestionRun(counts={}, items=[])
        session.add(run)
        session.flush()
        return run.id


def run_ingestion(
    specs: list[SourceSpec] | None = None,
    fetcher: Fetcher | ArchiveFetcher | None = None,
    run_id: str | None = None,
    force: bool = False,
) -> str:
    """Ingest every source, one transaction each, so one bad document cannot spoil a run."""
    specs = load_sources() if specs is None else specs
    run_id = run_id or create_run()
    own_fetcher = fetcher is None
    fetcher = fetcher or Fetcher()
    counts: dict[str, int] = {"total": len(specs)}
    items: list[dict[str, Any]] = []
    status = "completed"
    try:
        for spec in specs:
            item: dict[str, Any] = {"url": spec.url, "family": spec.family}
            try:
                if not force and _recently_checked(spec.url):
                    counts["skipped"] = counts.get("skipped", 0) + 1
                    continue
                with session_scope() as session:
                    outcome = ingest_source(session, spec, fetcher)
                    item |= {
                        "status": outcome.status,
                        "document_id": outcome.document.id,
                        "title": outcome.document.title,
                        "notes": outcome.notes,
                    }
            except (FetchError, ExtractionError) as exc:
                item |= {"status": "failed", "error": str(exc)}
            except Exception as exc:  # keep going, but leave a trace of the unexpected
                log.exception("Unexpected ingestion failure for %s", spec.url)
                item |= {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
            counts[item["status"]] = counts.get(item["status"], 0) + 1
            items.append(item)
            log.info("%-12s %s", item["status"], item.get("title") or item.get("error"))
            _save_run(run_id, counts, items, "running")
        if counts.get("failed"):
            status = "partial" if len(specs) > counts["failed"] else "failed"
    except BaseException:
        status = "failed"
        raise
    finally:
        _save_run(run_id, counts, items, status, finished=True)
        if own_fetcher:
            fetcher.close()
    return run_id


def _save_run(run_id: str, counts: dict, items: list, status: str, finished: bool = False) -> None:
    with session_scope() as session:
        run = session.get(IngestionRun, run_id)
        if run is None:
            return
        run.counts, run.items, run.status = dict(counts), list(items), status
        if finished:
            run.finished_at = utcnow()


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest official RBI documents")
    parser.add_argument("--sources", type=Path, default=SOURCES_FILE)
    parser.add_argument("--family", action="append", help="only ingest these families")
    parser.add_argument("--force", action="store_true", help="also re-check recently checked sources")
    parser.add_argument(
        "--offline", action="store_true", help="rebuild from the local archive, without the network"
    )
    parser.add_argument(
        "--import-page",
        nargs=2,
        metavar=("URL", "FILE"),
        help="add a page you saved from your browser; URL must be listed in the sources file",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    migrate()
    specs = load_sources(args.sources)
    if args.import_page:
        url, file = args.import_page
        specs = [s for s in specs if s.url == url]
        if not specs:
            parser.error(f"Add this URL to {args.sources} first: {url}")
        import_page(url, Path(file).read_bytes())
        args.offline = True
    if args.family:
        specs = [s for s in specs if s.family in args.family]
    run_id = run_ingestion(
        specs, fetcher=ArchiveFetcher() if args.offline else None, force=args.force or args.offline
    )
    with session_scope() as session:
        run = session.get(IngestionRun, run_id)
        print(f"Run {run_id}: {run.status} {run.counts}")


if __name__ == "__main__":
    main()
