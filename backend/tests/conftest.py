"""Test environment: isolated data directory, offline embedder, synthetic documents.

Fixture texts are invented for testing and say so. They are never shipped in the corpus.
"""

from __future__ import annotations

import os
import tempfile

os.environ.update(
    REGULENS_ENVIRONMENT="test",
    REGULENS_DATA_DIR=tempfile.mkdtemp(prefix="regulens-test-"),
    REGULENS_EMBEDDING_BACKEND=os.environ.get("REGULENS_TEST_EMBEDDINGS", "hashing"),
    REGULENS_RERANKER_BACKEND="feature",
    REGULENS_LLM_PROVIDER="demo",
    REGULENS_API_KEYS="",
    REGULENS_RATE_LIMIT_PER_MINUTE="100000",
    REGULENS_EXPENSIVE_RATE_LIMIT_PER_MINUTE="100000",
)
os.environ.setdefault("REGULENS_DATABASE_URL", "")

from datetime import date  # noqa: E402

import pymupdf  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import Base, get_engine, migrate, session_scope  # noqa: E402
from app.ingestion.extract import extract  # noqa: E402
from app.ingestion.pipeline import add_official_document  # noqa: E402
from app.main import app  # noqa: E402

COMPLAINTS_V1 = """TEST FIXTURE DIRECTIONS ON COMPLAINTS

CHAPTER I PRELIMINARY

1. These synthetic directions are invented for software testing and are not a real regulation.

CHAPTER II COMPLAINT HANDLING

2. A bank shall acknowledge every customer complaint within seven days of receipt.

3. A bank shall resolve a customer complaint within 45 days of receipt.

4. Banks may publish complaint statistics on their website every year.

5. A bank shall preserve complaint records for at least five years after closure.
"""

COMPLAINTS_V2 = """TEST FIXTURE DIRECTIONS ON COMPLAINTS

CHAPTER I PRELIMINARY

1. These synthetic directions are invented for software testing and are not a real regulation.

CHAPTER II COMPLAINT HANDLING

2. A bank shall acknowledge every customer complaint within seven days of receipt.

3. A bank shall resolve a customer complaint within 30 days of receipt.

4. Banks shall publish complaint statistics on their website every year.

5. A bank shall appoint an internal ombudsman to review every rejected complaint.
"""

LOCKERS = """TEST FIXTURE DIRECTIONS ON SAFE DEPOSIT LOCKERS

CHAPTER I LOCKER ALLOTMENT

1. This synthetic text is invented for software testing and is not a real regulation.

2. A bank shall maintain a wait list for the allotment of safe deposit lockers.

3. The liability of the bank for locker contents lost to fire shall be one hundred times the annual rent.

4. A bank shall not insure the contents of a locker on behalf of the customer.
"""


def make_pdf(text: str, footer: str = "Synthetic test document") -> bytes:
    """Lay out paragraphs over pages, with a running footer and page numbers."""
    doc = pymupdf.open()
    paragraphs = [p for p in text.strip().split("\n\n") if p]
    for start in range(0, len(paragraphs), 4):
        page = doc.new_page()
        y = 90
        for para in paragraphs[start : start + 4]:
            bold = para.isupper()
            used = page.insert_textbox(
                pymupdf.Rect(60, y, 535, y + 120), para, fontsize=11, fontname="hebo" if bold else "helv"
            )
            y += 120 - used + 14
        page.insert_text((60, 815), footer, fontsize=8)
        page.insert_text((520, 815), str(page.number + 1), fontsize=8)
    return doc.tobytes()


def add(session, text, title, family, published, category="Customer Protection", **kw):
    data = make_pdf(text)
    return add_official_document(
        session,
        data=data,
        fmt="pdf",
        extracted=extract(data, "pdf"),
        title=title,
        family_key=family,
        doc_type="Directions",
        category=category,
        publication_date=published,
        source_url=f"https://example.invalid/{family}",
        file_url=f"https://example.invalid/{family}.pdf",
        **kw,
    )


@pytest.fixture(autouse=True)
def clean_database():
    Base.metadata.drop_all(get_engine())
    with get_engine().begin() as conn:
        conn.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
    migrate()
    yield


@pytest.fixture
def corpus():
    with session_scope() as s:
        old = add(
            s, COMPLAINTS_V1, "Test Complaint Directions 2020", "complaints", date(2020, 1, 1)
        ).document.id
        new = add(
            s, COMPLAINTS_V2, "Test Complaint Directions 2024", "complaints", date(2024, 1, 1)
        ).document.id
        locker = add(s, LOCKERS, "Test Locker Directions", "lockers", date(2021, 8, 1)).document.id
    return {"old": old, "new": new, "locker": locker}


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c
