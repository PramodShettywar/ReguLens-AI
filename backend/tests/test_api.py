import csv
import io
import time

import pymupdf
import pytest

from app.config import get_settings
from app.ingestion.fetcher import import_page
from app.ingestion.pipeline import load_sources
from app.main import app
from app.security import limiter

from .conftest import make_pdf
from .test_analysis import POLICY
from .test_ingestion import LANDING


def upload(client, data=POLICY, name="policy.md", **kw):
    return client.post("/api/compliance/analyze", files={"file": (name, data)}, **kw)


def test_dashboard_counts_match_database(client, corpus):
    d = client.get("/api/dashboard").json()
    assert d["totals"]["documents"] == 3 and d["totals"]["current"] == 2
    assert d["totals"]["version_pairs"] == 1
    assert sum(c["count"] for c in d["by_category"]) == 3
    assert {y["name"]: y["count"] for y in d["by_year"]} == {
        "2020": 1,
        "2021": 1,
        "2022": 0,
        "2023": 0,
        "2024": 1,
    }


def test_dashboard_on_empty_database(client):
    d = client.get("/api/dashboard").json()
    assert d["totals"]["documents"] == 0 and d["recent"] == []


def test_document_listing_filters_and_detail(client, corpus):
    assert client.get("/api/documents").json()["total"] == 3
    assert client.get("/api/documents", params={"status": "superseded"}).json()["total"] == 1
    assert client.get("/api/documents", params={"q": "locker"}).json()["total"] == 1
    assert client.get("/api/documents", params={"q": "%"}).json()["total"] == 0
    assert client.get("/api/documents", params={"date_from": "2023-01-01"}).json()["total"] == 1
    detail = client.get(f"/api/documents/{corpus['new']}").json()
    assert len(detail["versions"]) == 2 and detail["passages"][0]["page_start"] == 1
    original = client.get(f"/api/documents/{corpus['new']}/original")
    assert original.content.startswith(b"%PDF-")
    assert client.get("/api/documents/nope").status_code == 404


@pytest.mark.parametrize("mode", ["hybrid", "dense", "keyword"])
def test_search_modes_and_filters(client, corpus, mode):
    r = client.post("/api/search", json={"query": "locker wait list", "mode": mode}).json()
    assert r["hits"][0]["document_id"] == corpus["locker"]
    r = client.post(
        "/api/search",
        json={"query": "complaint days", "mode": mode, "filters": {"document_ids": [corpus["old"]]}},
    )
    assert {h["document_id"] for h in r.json()["hits"]} == {corpus["old"]}


def test_sql_metacharacters_are_data(client, corpus):
    evil = "'; DROP TABLE documents; --"
    assert client.get("/api/documents", params={"q": evil, "category": evil}).json()["total"] == 0
    assert client.post("/api/search", json={"query": evil}).status_code == 200
    assert client.get("/api/documents").json()["total"] == 3


def test_conversation_flow_and_reports(client, corpus):
    first = client.post(
        "/api/ask", json={"question": "Within how many days must a bank resolve a customer complaint?"}
    ).json()
    assert first["status"] == "answered"
    second = client.post(
        "/api/ask",
        json={
            "question": "Must it publish statistics about these?",
            "conversation_id": first["conversation_id"],
        },
    ).json()
    assert second["conversation_id"] == first["conversation_id"]
    assert "complaint" in second["standalone_question"]
    conv = client.get(f"/api/conversations/{first['conversation_id']}").json()
    assert [m["role"] for m in conv["messages"]] == ["user", "assistant"] * 2
    for fmt in ("pdf", "csv"):
        rep = client.post(
            "/api/reports", json={"kind": "answer", "source_id": str(first["message_id"]), "format": fmt}
        )
        assert rep.status_code == 201, rep.text
        body = client.get(f"/api/reports/{rep.json()['id']}/download").content
        assert len(body) == rep.json()["size_bytes"]
        if fmt == "pdf":
            text = "".join(p.get_text() for p in pymupdf.open(stream=body))
            assert "30 days" in text and "Demo mode" in text
    assert client.delete(f"/api/conversations/{first['conversation_id']}").status_code == 204
    assert client.get(f"/api/conversations/{first['conversation_id']}").status_code == 404


def test_change_comparison_and_report(client, corpus):
    assert len(client.get("/api/changes/families").json()) == 1
    r = client.post("/api/changes/compare", json={"old_id": corpus["old"], "new_id": corpus["new"]}).json()
    assert r["comparison"]["counts"]["added"] == 1
    assert r["interpretation"]["generated_by_llm"] is False
    for fmt in ("pdf", "csv"):
        assert (
            client.post(
                "/api/reports", json={"kind": "change", "source_id": r["analysis_id"], "format": fmt}
            ).status_code
            == 201
        )
    same = {"old_id": corpus["old"], "new_id": corpus["old"]}
    assert client.post("/api/changes/compare", json=same).status_code == 422


def test_compliance_upload_pdf_and_csv_injection_safety(client, corpus):
    text = POLICY.decode().replace("# Test Policy", "TEST POLICY")
    r = upload(client, make_pdf(text), "policy.pdf")
    assert r.status_code == 200, r.text
    assert r.json()["counts"]["Potential gap"] >= 1
    r = upload(
        client, b"=HYPERLINK(1) the bank shall resolve every complaint within 90 days of receipt."
    ).json()
    rep = client.post(
        "/api/reports", json={"kind": "compliance", "source_id": r["analysis_id"], "format": "csv"}
    ).json()
    rows = list(
        csv.reader(io.StringIO(client.get(f"/api/reports/{rep['id']}/download").content.decode("utf-8-sig")))
    )
    assert rows[1][3].startswith("'=")
    # Uploaded policies must never enter the official corpus.
    assert client.get("/api/documents").json()["total"] == 3


@pytest.mark.parametrize(
    ("data", "name", "status"),
    [(b"", "a.pdf", 422), (b"MZ\x90\x00binary", "a.pdf", 422), (b"%PDF-1.4 broken", "a.pdf", 422),
     (b"x" * (10 * 1024 * 1024 + 5), "a.txt", 413), (b"short", "a.txt", 422)],
)  # fmt: skip
def test_bad_uploads_rejected(client, data, name, status):
    assert upload(client, data, name).status_code == status


def test_path_traversal_filename_is_harmless(client, corpus):
    r = upload(client, name="../../etc/passwd.md")
    assert r.status_code == 200
    stored = list((get_settings().data_dir / "uploads").iterdir())
    assert all(len(p.stem) == 64 for p in stored)


@pytest.mark.parametrize("question", ["", "  ", "x" * 2001])
def test_empty_and_long_questions_rejected(client, question):
    assert client.post("/api/ask", json={"question": question}).status_code == 422


def test_longest_allowed_question(client, corpus):
    q = ("complaint resolution days " * 80)[:2000]
    assert client.post("/api/ask", json={"question": q}).status_code == 200


def test_settings_validation(client, monkeypatch):
    s = client.get("/api/settings").json()
    assert s["llm"]["provider"] == "demo"
    monkeypatch.setattr(get_settings(), "openai_api_key", None)
    assert client.put("/api/settings", json={"llm": {"provider": "openai"}}).status_code == 422
    r = client.put("/api/settings", json={"retrieval": {"top_k": 9}})
    assert r.json()["retrieval"]["top_k"] == 9
    assert client.put("/api/settings", json={"retrieval": {"top_k": 900}}).status_code == 422
    assert client.get("/api/audit").json()[0]["action"] == "settings.update"


def test_access_control_between_users(client, corpus, monkeypatch):
    from pydantic import SecretStr

    monkeypatch.setattr(
        get_settings(), "api_keys", SecretStr("ann:aaaaaaaaaaaaaaaa:admin,bob:bbbbbbbbbbbbbbbb:analyst")
    )
    ann, bob = {"X-API-Key": "a" * 16}, {"X-API-Key": "b" * 16}
    assert client.get("/api/documents").status_code == 401
    assert client.get("/api/documents", headers={"X-API-Key": "wrong"}).status_code == 401
    analysis = upload(client, headers=ann).json()["analysis_id"]
    assert client.get(f"/api/analyses/{analysis}", headers=ann).status_code == 200
    assert client.get(f"/api/analyses/{analysis}", headers=bob).status_code == 404
    report = {"kind": "compliance", "source_id": analysis}
    assert client.post("/api/reports", json=report, headers=bob).status_code == 404
    assert client.put("/api/settings", json={}, headers=bob).status_code == 403
    assert client.post("/api/ingestion/run", json={}, headers=bob).status_code == 403
    assert client.get("/api/health").status_code == 200


def test_rate_limit(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "rate_limit_per_minute", 3)
    limiter._hits.clear()
    codes = [client.get("/api/documents").status_code for _ in range(5)]
    limiter._hits.clear()
    assert codes == [200, 200, 200, 429, 429]


def test_openapi_lists_every_feature(client):
    paths = app.openapi()["paths"]
    for p in (
        "/api/search",
        "/api/ask",
        "/api/changes/compare",
        "/api/compliance/analyze",
        "/api/reports",
        "/api/dashboard",
        "/api/ingestion/run",
    ):
        assert p in paths


def test_saved_copies_load_through_the_api_without_the_network(client, monkeypatch):
    spec = load_sources()[0]
    monkeypatch.setattr("app.ingestion.pipeline.Fetcher", lambda: pytest.fail("the network was used"))
    r = client.post("/api/ingestion/run", json={"offline": True})
    assert r.status_code == 409 and "data/archive" in r.json()["detail"]
    import_page(spec.url, LANDING)
    assert client.post("/api/ingestion/run", json={"offline": True}).json()["sources"] == 1
    for _ in range(100):
        run = client.get("/api/ingestion/runs").json()["runs"][0]
        if run["status"] != "running":
            break
        time.sleep(0.05)
    assert run["counts"].get("new") == 1, run
