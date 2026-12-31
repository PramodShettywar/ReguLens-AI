"""HTTP API. Every query is scoped to the caller; official documents are shared."""

from __future__ import annotations

import threading
from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..agents.graph import run_graph
from ..config import get_settings
from ..db import get_session, session_scope
from ..ingestion.extract import ExtractionError, detect_format, extract
from ..ingestion.fetcher import ArchiveFetcher
from ..ingestion.pipeline import create_run, load_sources, run_ingestion, store_raw, text_hash
from ..llm.providers import LLMConfig, load_llm_config, provider_status
from ..models import (
    AgentRun,
    Analysis,
    AppSetting,
    AuditLog,
    Chunk,
    Conversation,
    Document,
    IngestionRun,
    Message,
    Report,
    utcnow,
)
from ..retrieval.models import get_embedder, reranker_status
from ..retrieval.search import RetrievalConfig, load_retrieval_config, search
from ..schemas import (
    AskRequest,
    CompareRequest,
    IngestRequest,
    ReportRequest,
    SearchRequest,
    SettingsUpdate,
    document_out,
    iso,
)
from ..security import (
    User,
    audit,
    current_user,
    expensive_rate_limit,
    rate_limit,
    require_admin,
)
from ..services.reports import render_csv, render_pdf

router = APIRouter(prefix="/api", dependencies=[Depends(rate_limit), Depends(current_user)])
MEDIA = {
    "pdf": "application/pdf",
    "html": "text/plain; charset=utf-8",  # never render third-party HTML from our origin
    "csv": "text/csv; charset=utf-8",
}


def _official(session: Session, doc_id: str) -> Document:
    doc = session.get(Document, doc_id)
    if doc is None or doc.origin != "official":
        raise HTTPException(404, "Document not found")
    return doc


# --------------------------------------------------------------------- dashboard
@router.get("/dashboard", tags=["dashboard"])
def dashboard(session: Session = Depends(get_session), user: User = Depends(current_user)):
    """Metrics computed live from the index; nothing here is hard-coded."""
    official = Document.origin == "official"

    def grouped(column) -> list[dict[str, Any]]:
        rows = session.execute(
            select(column, func.count()).where(official).group_by(column).order_by(func.count().desc())
        )
        return [{"name": name, "count": n} for name, n in rows]

    years: dict[str, int] = {}
    for d in session.scalars(select(Document.publication_date).where(official)):
        key = str(d.year) if d else "Undated"
        years[key] = years.get(key, 0) + 1
    numbered = [int(y) for y in years if y.isdigit()]
    for year in range(min(numbered, default=0), max(numbered, default=-1) + 1):
        years.setdefault(str(year), 0)  # keep the time axis even
    families = (
        select(Document.family_key).where(official).group_by(Document.family_key).having(func.count() > 1)
    )
    versions: dict[str, list[Document]] = {}
    for doc in session.scalars(
        select(Document).where(official, Document.family_key.in_(families)).order_by(Document.version_number)
    ):
        versions.setdefault(doc.family_key, []).append(doc)
    changes = [
        {"family_key": k, "old": document_out(v[i]), "new": document_out(v[i + 1])}
        for k, v in versions.items()
        for i in range(len(v) - 1)
    ]
    changes.sort(key=lambda c: c["new"]["publication_date"] or "", reverse=True)
    recent = session.scalars(
        select(Document).where(official).order_by(Document.publication_date.desc().nulls_last()).limit(6)
    )
    last = session.scalar(select(IngestionRun).order_by(IngestionRun.started_at.desc()).limit(1))
    return {
        "totals": {
            "documents": session.scalar(select(func.count(Document.id)).where(official)),
            "current": session.scalar(
                select(func.count(Document.id)).where(official, Document.is_current.is_(True))
            ),
            "passages": session.scalar(select(func.count(Chunk.id)).join(Document).where(official)),
            "pages": session.scalar(select(func.sum(Document.page_count)).where(official)) or 0,
            "version_pairs": len(changes),
            "questions": session.scalar(
                select(func.count(AgentRun.id)).where(
                    AgentRun.owner == user.name, AgentRun.task == "question"
                )
            ),
        },
        "by_category": grouped(Document.category),
        "passages_by_category": [
            {"name": name, "count": n}
            for name, n in session.execute(
                select(Document.category, func.count(Chunk.id))
                .join(Chunk)
                .where(official)
                .group_by(Document.category)
                .order_by(func.count(Chunk.id).desc())
            )
        ],
        "by_type": grouped(Document.doc_type),
        "by_year": [{"name": k, "count": years[k]} for k in sorted(years)],
        "recent": [document_out(d) for d in recent],
        "changes": changes[:8],
        "last_ingestion": _run_out(last) if last else None,
    }


# --------------------------------------------------------------------- documents
@router.get("/documents", tags=["documents"])
def list_documents(
    session: Session = Depends(get_session),
    q: str | None = Query(None, max_length=200),
    category: str | None = Query(None, max_length=60),
    doc_type: str | None = Query(None, max_length=40),
    date_from: date | None = None,
    date_to: date | None = None,
    status: Literal["all", "current", "superseded"] = "all",
    sort: Literal["newest", "oldest", "title"] = "newest",
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    query = select(Document).where(Document.origin == "official")
    if q:
        term = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        query = query.where(
            or_(Document.title.ilike(term, escape="\\"), Document.reference_number.ilike(term, escape="\\"))
        )
    if category:
        query = query.where(Document.category == category)
    if doc_type:
        query = query.where(Document.doc_type == doc_type)
    if date_from:
        query = query.where(Document.publication_date >= date_from)
    if date_to:
        query = query.where(Document.publication_date <= date_to)
    if status != "all":
        query = query.where(Document.is_current.is_(status == "current"))
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    order = {
        "newest": Document.publication_date.desc().nulls_last(),
        "oldest": Document.publication_date.asc().nulls_last(),
        "title": Document.title.asc(),
    }[sort]
    docs = session.scalars(query.order_by(order, Document.id).limit(limit).offset(offset))
    return {"total": total, "items": [document_out(d) for d in docs]}


@router.get("/documents/{doc_id}", tags=["documents"])
def get_document(doc_id: str, session: Session = Depends(get_session)):
    doc = _official(session, doc_id)
    versions = session.scalars(
        select(Document)
        .where(Document.origin == "official", Document.family_key == doc.family_key)
        .order_by(Document.version_number)
    )
    return document_out(doc, detail=True) | {
        "versions": [document_out(v) for v in versions],
        "passages": [
            {
                "id": c.id,
                "text": c.text,
                "section": c.section,
                "clause": c.clause,
                "page_start": c.page_start,
                "page_end": c.page_end,
            }
            for c in doc.chunks
        ],
    }


@router.get("/documents/{doc_id}/original", tags=["documents"])
def original_file(doc_id: str, session: Session = Depends(get_session)):
    """The stored copy of the file exactly as retrieved from the official source."""
    doc = _official(session, doc_id)
    root = get_settings().data_dir.resolve()
    path = (root / doc.raw_path).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(404, "The stored original is not available")
    return FileResponse(
        path,
        media_type=MEDIA[doc.file_format],
        filename=f"{doc.family_key}-v{doc.version_number}.{doc.file_format}",
        content_disposition_type="inline",
    )


@router.post("/search", tags=["search"])
def search_documents(body: SearchRequest, session: Session = Depends(get_session)):
    config = load_retrieval_config(session)
    config = config.model_copy(
        update={"top_k": body.top_k, "candidates": max(config.candidates, body.top_k)}
        | ({"mode": body.mode} if body.mode else {})
    )
    hits = search(session, body.query, body.filters, config)
    return {"query": body.query, "mode": config.mode, "hits": [h.as_dict() for h in hits]}


# --------------------------------------------------------------------- assistant
def _conversation(session: Session, conversation_id: str, user: User) -> Conversation:
    conv = session.get(Conversation, conversation_id)
    if conv is None or conv.owner != user.name:
        raise HTTPException(404, "Conversation not found")
    return conv


@router.post("/ask", tags=["assistant"], dependencies=[Depends(expensive_rate_limit)])
def ask(body: AskRequest, session: Session = Depends(get_session), user: User = Depends(current_user)):
    if body.conversation_id:
        conv = _conversation(session, body.conversation_id, user)
    else:
        conv = Conversation(owner=user.name, title=body.question[:120])
        session.add(conv)
        session.flush()
    history = [
        {
            "role": m.role,
            "content": m.content,
            "standalone": (m.payload or {}).get("standalone_question", ""),
        }
        for m in conv.messages[-8:]
    ]
    result = run_graph(
        session,
        {
            "task": "question",
            "question": body.question,
            "history": history,
            "filters": body.filters.model_dump(mode="json"),
        },
        user.name,
    )
    question = Message(
        conversation_id=conv.id,
        role="user",
        content=body.question,
        payload={"standalone_question": result.get("standalone_question") or body.question},
    )
    session.add(question)
    session.flush()
    answer = Message(
        conversation_id=conv.id,
        role="assistant",
        content=result.get("answer") or result.get("error", ""),
        payload=result,
    )
    session.add(answer)
    conv.updated_at = utcnow()
    audit(session, user, "ask", conversation=conv.id, run=result["run_id"], status=result["status"])
    session.flush()
    return {"conversation_id": conv.id, "message_id": answer.id, **result}


@router.get("/conversations", tags=["assistant"])
def list_conversations(session: Session = Depends(get_session), user: User = Depends(current_user)):
    rows = session.scalars(
        select(Conversation)
        .where(Conversation.owner == user.name)
        .order_by(Conversation.updated_at.desc())
        .limit(50)
    )
    return [{"id": c.id, "title": c.title, "updated_at": iso(c.updated_at)} for c in rows]


@router.get("/conversations/{conversation_id}", tags=["assistant"])
def get_conversation(
    conversation_id: str, session: Session = Depends(get_session), user: User = Depends(current_user)
):
    conv = _conversation(session, conversation_id, user)
    return {
        "id": conv.id,
        "title": conv.title,
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "payload": m.payload,
                "created_at": iso(m.created_at),
            }
            for m in conv.messages
        ],
    }


@router.delete("/conversations/{conversation_id}", status_code=204, tags=["assistant"])
def delete_conversation(
    conversation_id: str, session: Session = Depends(get_session), user: User = Depends(current_user)
):
    session.delete(_conversation(session, conversation_id, user))
    audit(session, user, "conversation.delete", conversation=conversation_id)


# --------------------------------------------------------------------- change intelligence
@router.get("/changes/families", tags=["changes"])
def version_families(session: Session = Depends(get_session)):
    """Document families with at least two indexed versions."""
    out: dict[str, list[dict[str, Any]]] = {}
    for doc in session.scalars(
        select(Document)
        .where(Document.origin == "official")
        .order_by(Document.family_key, Document.version_number)
    ):
        out.setdefault(doc.family_key, []).append(document_out(doc))
    return [
        {"family_key": k, "title": v[-1]["title"], "category": v[-1]["category"], "versions": v}
        for k, v in out.items()
        if len(v) > 1
    ]


@router.post("/changes/compare", tags=["changes"], dependencies=[Depends(expensive_rate_limit)])
def compare_versions(
    body: CompareRequest, session: Session = Depends(get_session), user: User = Depends(current_user)
):
    if body.old_id == body.new_id:
        raise HTTPException(422, "Choose two different documents")
    old, new = _official(session, body.old_id), _official(session, body.new_id)
    result = run_graph(session, {"task": "change", "old_id": old.id, "new_id": new.id}, user.name)
    if result["status"] == "error":
        raise HTTPException(500, f"Comparison failed ({result['error']})")
    analysis = Analysis(
        owner=user.name,
        kind="change",
        title=f"{old.title} ({old.publication_date}) vs {new.title} ({new.publication_date})",
        result=result,
        run_id=result["run_id"],
    )
    session.add(analysis)
    audit(session, user, "change.compare", old=old.id, new=new.id)
    session.flush()
    return {"analysis_id": analysis.id, **result}


# --------------------------------------------------------------------- compliance
async def read_upload(file: UploadFile) -> bytes:
    limit = get_settings().max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"Files are limited to {get_settings().max_upload_mb} MB")
    if not data:
        raise HTTPException(422, "The file is empty")
    return data


@router.post("/compliance/analyze", tags=["compliance"], dependencies=[Depends(expensive_rate_limit)])
async def analyze(
    file: UploadFile = File(...),
    category: str | None = Form(None, max_length=60),
    user: User = Depends(current_user),
):
    data = await read_upload(file)
    return await run_in_threadpool(_analyze_policy, data, file.filename or "", category, user)


def _analyze_policy(data: bytes, filename: str, category: str | None, user: User) -> dict[str, Any]:
    try:
        fmt = detect_format(data, filename)
        extracted = extract(data, fmt)
    except ExtractionError as exc:
        with session_scope() as session:
            audit(session, user, "upload.rejected", bytes=len(data), reason=str(exc)[:200])
        raise HTTPException(422, str(exc)) from exc
    title = "".join(c for c in filename if c.isprintable())[:200] or "Untitled policy"
    with session_scope() as session:
        digest, raw_path = store_raw(data, fmt, "uploads")
        doc = session.scalar(
            select(Document).where(
                Document.origin == "user_upload", Document.owner == user.name, Document.sha256 == digest
            )
        )
        if doc is None:
            doc = Document(
                origin="user_upload",
                owner=user.name,
                title=title,
                doc_type="Uploaded policy",
                category=category or "Uploaded",
                file_format=fmt,
                raw_path=raw_path,
                sha256=digest,
                text_sha256=text_hash(extracted.text),
                page_count=extracted.page_count,
                word_count=len(extracted.text.split()),
                family_key=f"upload-{digest[:16]}",
                provenance=extracted.notes,
                blocks=extracted.as_dicts(),
            )
            session.add(doc)
            session.flush()
        result = run_graph(
            session,
            {
                "task": "compliance",
                "policy": {"title": title, "document_id": doc.id, "blocks": extracted.as_dicts()},
                "filters": {"category": category} if category else {},
            },
            user.name,
        )
        if result["status"] == "error":
            raise HTTPException(500, f"Analysis failed ({result['error']})")
        analysis = Analysis(
            owner=user.name, kind="compliance", title=title, result=result, run_id=result["run_id"]
        )
        session.add(analysis)
        audit(
            session,
            user,
            "compliance.analyze",
            document=doc.id,
            bytes=len(data),
            flagged=len(result["security_flags"]),
        )
        session.flush()
        return {"analysis_id": analysis.id, **result}


@router.get("/analyses", tags=["compliance"])
def list_analyses(
    kind: Literal["change", "compliance"] | None = None,
    session: Session = Depends(get_session),
    user: User = Depends(current_user),
):
    query = select(Analysis).where(Analysis.owner == user.name)
    if kind:
        query = query.where(Analysis.kind == kind)
    rows = session.scalars(query.order_by(Analysis.created_at.desc()).limit(50))
    return [{"id": a.id, "kind": a.kind, "title": a.title, "created_at": iso(a.created_at)} for a in rows]


@router.get("/analyses/{analysis_id}", tags=["compliance"])
def get_analysis(
    analysis_id: str, session: Session = Depends(get_session), user: User = Depends(current_user)
):
    row = session.get(Analysis, analysis_id)
    if row is None or row.owner != user.name:
        raise HTTPException(404, "Analysis not found")
    return {"analysis_id": row.id, "kind": row.kind, "title": row.title, **row.result}


# --------------------------------------------------------------------- reports
@router.post("/reports", tags=["reports"], status_code=201)
def create_report(
    body: ReportRequest, session: Session = Depends(get_session), user: User = Depends(current_user)
):
    if body.kind == "answer":
        message = session.get(Message, int(body.source_id)) if body.source_id.isdigit() else None
        if message is None or message.role != "assistant" or message.conversation.owner != user.name:
            raise HTTPException(404, "Answer not found")
        result = message.payload
        # A chat answer about version differences is reported in the change layout.
        kind = "change" if result.get("comparison") else "answer"
        title = f"Regulatory answer: {result.get('question', '')[:120]}"
        if result.get("status") == "error":
            raise HTTPException(422, "This run failed, so there is nothing to report")
    else:
        row = session.get(Analysis, body.source_id)
        if row is None or row.owner != user.name or row.kind != body.kind:
            raise HTTPException(404, "Analysis not found")
        result, kind = row.result, row.kind
        title = {"change": "Regulatory change report", "compliance": "Compliance gap analysis"}[
            kind
        ] + f": {row.title}"
    content = render_pdf(kind, title, result) if body.format == "pdf" else render_csv(kind, result)
    report = Report(
        owner=user.name, kind=kind, title=title[:300], format=body.format, path="", size_bytes=len(content)
    )
    session.add(report)
    session.flush()
    path = get_settings().subdir("reports") / f"{report.id}.{body.format}"
    path.write_bytes(content)
    report.path = str(path.relative_to(get_settings().data_dir))
    audit(session, user, "report.create", report=report.id, kind=kind, format=body.format)
    return _report_out(report)


def _report_out(r: Report) -> dict[str, Any]:
    return {
        "id": r.id,
        "kind": r.kind,
        "title": r.title,
        "format": r.format,
        "size_bytes": r.size_bytes,
        "created_at": iso(r.created_at),
    }


@router.get("/reports", tags=["reports"])
def list_reports(session: Session = Depends(get_session), user: User = Depends(current_user)):
    rows = session.scalars(
        select(Report).where(Report.owner == user.name).order_by(Report.created_at.desc()).limit(100)
    )
    return [_report_out(r) for r in rows]


@router.get("/reports/{report_id}/download", tags=["reports"])
def download_report(
    report_id: str, session: Session = Depends(get_session), user: User = Depends(current_user)
):
    row = session.get(Report, report_id)
    if row is None or row.owner != user.name:
        raise HTTPException(404, "Report not found")
    path = get_settings().data_dir / row.path
    if not path.is_file():
        raise HTTPException(404, "The report file is no longer available")
    return Response(
        path.read_bytes(),
        media_type=MEDIA[row.format],
        headers={
            "Content-Disposition": f'attachment; filename="regulens-{row.kind}-{row.id[:8]}.{row.format}"'
        },
    )


# --------------------------------------------------------------------- settings / operations
@router.get("/settings", tags=["settings"])
def get_app_settings(session: Session = Depends(get_session), user: User = Depends(current_user)):
    llm = load_llm_config(session)
    return {
        "user": {"name": user.name, "role": user.role},
        "llm": {"provider": llm.provider, "model": llm.model, "label": llm.label},
        "providers": provider_status(),
        "retrieval": load_retrieval_config(session).model_dump(),
        "embedding_model": get_embedder().name,
        "reranker": reranker_status(),
    }


@router.put("/settings", tags=["settings"])
def update_settings(
    body: SettingsUpdate, session: Session = Depends(get_session), user: User = Depends(require_admin)
):
    configs: dict[str, LLMConfig | RetrievalConfig] = {}
    if body.llm:
        status = {p["provider"]: p for p in provider_status()}[body.llm.provider]
        if not status["configured"]:
            raise HTTPException(
                422, f"Set the API key for '{body.llm.provider}' in the server environment first"
            )
        configs["llm"] = body.llm
    if body.retrieval:
        configs["retrieval"] = body.retrieval
    for key, config in configs.items():
        session.merge(AppSetting(key=key, value=config.model_dump()))
    audit(session, user, "settings.update", keys=sorted(configs))
    session.flush()
    return get_app_settings(session, user)


_ingest_lock = threading.Lock()


@router.post("/ingestion/run", tags=["ingestion"], status_code=202)
def start_ingestion(
    body: IngestRequest, session: Session = Depends(get_session), user: User = Depends(require_admin)
):
    specs = load_sources()
    if body.families:
        specs = [s for s in specs if s.family in body.families]
    archive = ArchiveFetcher() if body.offline else None
    if archive:
        specs = [s for s in specs if s.url in archive]
        if not specs:
            raise HTTPException(
                409, "No saved copies were found in data/archive. See the README for how to add them."
            )
    if not specs:
        raise HTTPException(422, "No sources matched")
    if not _ingest_lock.acquire(blocking=False):
        raise HTTPException(409, "An ingestion run is already in progress")
    try:
        audit(session, user, "ingestion.start", sources=len(specs), offline=body.offline)
        session.commit()
        run_id = create_run()

        def work() -> None:
            try:
                run_ingestion(specs, fetcher=archive, run_id=run_id, force=body.offline)
            finally:
                _ingest_lock.release()

        threading.Thread(target=work, daemon=True, name="ingestion").start()
    except BaseException:
        _ingest_lock.release()
        raise
    return {"run_id": run_id, "sources": len(specs)}


def _run_out(run: IngestionRun) -> dict[str, Any]:
    return {
        "id": run.id,
        "status": run.status,
        "started_at": iso(run.started_at),
        "finished_at": iso(run.finished_at),
        "counts": run.counts,
        "items": run.items,
    }


@router.get("/ingestion/runs", tags=["ingestion"])
def ingestion_runs(session: Session = Depends(get_session)):
    rows = session.scalars(select(IngestionRun).order_by(IngestionRun.started_at.desc()).limit(10))
    return {"sources": len(load_sources()), "runs": [_run_out(r) for r in rows]}


@router.get("/runs/{run_id}", tags=["operations"])
def get_run(run_id: str, session: Session = Depends(get_session), user: User = Depends(current_user)):
    run = session.get(AgentRun, run_id)
    if run is None or run.owner != user.name:
        raise HTTPException(404, "Run not found")
    return {
        "id": run.id,
        "task": run.task,
        "provider": run.provider,
        "status": run.status,
        "duration_ms": run.duration_ms,
        "steps": run.steps,
        "created_at": iso(run.created_at),
    }


@router.get("/audit", tags=["operations"])
def audit_log(
    limit: int = Query(50, ge=1, le=500),
    session: Session = Depends(get_session),
    _: User = Depends(require_admin),
):
    rows = session.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(limit))
    return [{"at": iso(a.at), "actor": a.actor, "action": a.action, "detail": a.detail} for a in rows]
