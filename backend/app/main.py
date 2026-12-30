"""FastAPI application entry point."""

from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from alembic.config import Config
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select, text

from alembic import command

from .api.routes import router
from .config import get_settings
from .db import get_engine, session_scope
from .models import IngestionRun, utcnow
from .retrieval.models import get_reranker
from .retrieval.search import search_index
from .security import _configured_keys

log = logging.getLogger("regulens")
MAX_BODY_MARGIN = 1024 * 1024


def migrate() -> None:
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes["configure_logger"] = False
    command.upgrade(config, "head")


def _warm_up() -> None:
    try:
        with session_scope() as session:
            search_index.get(session)
        get_reranker()
    except Exception:  # requests will surface the problem; startup should not die for it
        log.exception("Search warm-up failed")


@asynccontextmanager
async def lifespan(_: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    keys = _configured_keys()  # fail fast on a malformed value
    if settings.environment == "production" and not keys:
        log.warning("REGULENS_API_KEYS is empty: every caller acts as the local administrator")
    migrate()
    with session_scope() as session:  # runs cut off by a restart must not look active
        for run in session.scalars(select(IngestionRun).where(IngestionRun.status == "running")):
            run.status, run.finished_at = "interrupted", utcnow()
    if settings.environment != "test":
        threading.Thread(target=_warm_up, daemon=True).start()
    yield


app = FastAPI(
    title="ReguLens AI",
    version="1.0.0",
    description="Regulatory intelligence and compliance research over official RBI publications. "
    "Decision support only; not legal advice.",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in get_settings().cors_origins.split(",") if o.strip()],
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type", "X-API-Key"],
)


@app.middleware("http")
async def guard(request: Request, call_next):
    limit = get_settings().max_upload_mb * 1024 * 1024 + MAX_BODY_MARGIN
    length = request.headers.get("content-length", "0")
    if not length.isdigit() or int(length) > limit:
        return JSONResponse({"detail": "Request body too large"}, 413)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(Exception)
async def unhandled(_: Request, exc: Exception):
    log.exception("Unhandled error", exc_info=exc)
    return JSONResponse({"detail": "Internal server error"}, 500)


@app.get("/api/health", tags=["operations"])
def health():
    with get_engine().connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok"}


app.include_router(router)
