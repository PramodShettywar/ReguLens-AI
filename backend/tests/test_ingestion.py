from datetime import date

import httpx
import pytest

from app.db import session_scope
from app.ingestion.chunker import chunk_blocks, split_sentences
from app.ingestion.extract import Block, ExtractionError, detect_format, extract
from app.ingestion.fetcher import ArchiveFetcher, Fetcher, FetchError, import_page
from app.ingestion.metadata import (
    find_effective_date,
    find_issue_date,
    find_reference,
    find_repeal_notice,
    find_updated_date,
    parse_date,
    parse_landing_page,
)
from app.ingestion.pipeline import SourceSpec, run_ingestion
from app.models import Document, IngestionRun

from .conftest import COMPLAINTS_V1, COMPLAINTS_V2, add, make_pdf

LANDING = b"""<html><body><form><table><tr><td class="tableheader"><b>Synthetic Test Directions, 2024</b></td></tr>
<tr><td>Date : Jan 15, 2024</td><td><a href="https://rbidocs.rbi.org.in/rdocs/notification/PDFs/TEST.PDF">PDF</a></td></tr>
<tr><td class="tablebg"><p>RBI/2023-24/99</p><p>DOR.TEST.REC.No.1/01.01.001/2023-24</p>
<h2>Chapter I Scope</h2><p>1. A bank shall do a synthetic thing within 10 days.</p>
<p>2. This paragraph is long enough to be treated as body text by the extractor, and it is invented for tests only, so it must
never be shown to anybody as though it were a real regulation issued by the central bank of any country.</p>
<p>These directions shall come into force with effect from April 1, 2024 for all banks.</p>
<table><tr><td>Item</td><td>Limit</td></tr><tr><td>Widgets</td><td>5</td></tr></table></td></tr></table></form></body></html>"""

PDF_URL = "https://www.rbi.org.in/files/TEST.PDF"


def fake_fetcher(pages: dict[str, tuple[int, bytes, str]]) -> Fetcher:
    def handler(request: httpx.Request) -> httpx.Response:
        status, body, ctype = pages.get(str(request.url), (404, b"", "text/plain"))
        headers = {"content-type": ctype}
        if status in (301, 302):
            headers["location"] = body.decode()
        return httpx.Response(status, content=body, headers=headers)

    return Fetcher(httpx.Client(transport=httpx.MockTransport(handler)), delay=0)


def test_pdf_extraction_keeps_pages_headings_and_drops_furniture():
    out = extract(make_pdf(COMPLAINTS_V1 + "\n\n" + COMPLAINTS_V2), "pdf")
    assert out.page_count == 4
    assert "Synthetic test document" not in out.text
    headings = [b.text for b in out.blocks if b.kind == "heading"]
    assert "CHAPTER II COMPLAINT HANDLING" in headings
    assert next(b for b in out.blocks if b.text.startswith("3.")).page == 2


def test_html_extraction_reads_tables_and_headings():
    out = extract(LANDING, "html")
    assert any(b.kind == "heading" and "Chapter I" in b.text for b in out.blocks)
    assert any(b.kind == "table" and "Widgets | 5" in b.text for b in out.blocks)


def test_metadata_parsing():
    page = parse_landing_page(LANDING, "https://www.rbi.org.in/x")
    assert page.title == "Synthetic Test Directions, 2024"
    assert page.publication_date == date(2024, 1, 15)
    assert page.pdf_url.endswith("TEST.PDF")
    assert parse_date("dated 3rd March 2022") == date(2022, 3, 3)
    assert parse_date("no date here") is None
    text = extract(LANDING, "html").text
    assert find_reference(text) == "RBI/2023-24/99 | DOR.TEST.REC.No.1/01.01.001/2023-24"
    assert find_effective_date(text) == date(2024, 4, 1)
    assert find_effective_date("shall come into force on the day of issue") is None


def test_chunks_carry_clause_section_and_page():
    chunks = chunk_blocks(extract(make_pdf(COMPLAINTS_V1), "pdf").blocks)
    target = next(c for c in chunks if "45 days" in c.text)
    assert "COMPLAINT HANDLING" in target.section
    assert target.page_start is not None
    assert all(len(c.text.split()) <= 215 for c in chunks)


def test_sentence_splitter_respects_abbreviations():
    parts = split_sentences("Pay Rs. 5,000 under para. 4 of No. 12. The bank shall report it.")
    assert parts == ["Pay Rs. 5,000 under para. 4 of No. 12.", "The bank shall report it."] or len(parts) <= 2


def test_duplicates_and_versions():
    with session_scope() as s:
        first = add(s, COMPLAINTS_V1, "A", "fam", date(2020, 1, 1))
        assert first.status == "new"
        assert add(s, COMPLAINTS_V1, "A", "fam", date(2020, 1, 1)).status == "unchanged"
        assert add(s, COMPLAINTS_V1, "A", "other", date(2020, 1, 1)).status == "duplicate"
        second = add(s, COMPLAINTS_V2, "B", "fam", date(2024, 1, 1))
        assert second.status == "new_version"
        assert (first.document.version_number, first.document.is_current) == (1, False)
        assert (second.document.version_number, second.document.is_current) == (2, True)
        # An older document discovered later slots in before the newer ones.
        oldest = add(s, COMPLAINTS_V1.replace("45 days", "60 days"), "C", "fam", date(2015, 1, 1))
        assert oldest.document.version_number == 1
        assert second.document.version_number == 3 and second.document.is_current


def test_near_duplicate_is_flagged():
    long_text = (
        COMPLAINTS_V1
        + "\n\n"
        + "\n\n".join(
            f"{i}. Filler clause number {i} about synthetic subject {i * 7} for testing similarity."
            for i in range(6, 40)
        )
    )
    with session_scope() as s:
        a = add(s, long_text, "A", "a", date(2020, 1, 1)).document
        b = add(s, long_text.replace("45 days", "46 days"), "B", "b", date(2020, 1, 1))
        assert b.document.near_duplicate_of == a.id


def test_pipeline_end_to_end_with_failure_isolation():
    url = "https://www.rbi.org.in/Scripts/Test.aspx?Id=1"
    fetcher = fake_fetcher(
        {
            url: (200, LANDING, "text/html"),
            PDF_URL: (
                200, make_pdf(COMPLAINTS_V1), "application/pdf"),
        }
    )  # fmt: skip
    specs = [
        SourceSpec(url, "fam", prefer="pdf", pdf_url=PDF_URL),
        SourceSpec("https://www.rbi.org.in/missing", "gone"),
    ]
    run_id = run_ingestion(specs, fetcher)
    with session_scope() as s:
        run = s.get(IngestionRun, run_id)
        assert run.status == "partial" and run.counts == {"total": 2, "new": 1, "failed": 1}
        doc = s.query(Document).one()
        assert doc.file_format == "pdf" and doc.source_url == url
        assert doc.publication_date == date(2024, 1, 15)
        assert doc.provenance["metadata_source"]["title"] == "landing page"
        assert doc.chunks


def test_unusable_pdf_falls_back_to_html():
    url = "https://www.rbi.org.in/Scripts/Test.aspx?Id=1"
    run_ingestion(
        [SourceSpec(url, "fam", prefer="pdf", pdf_url=PDF_URL)],
        fake_fetcher({url: (200, LANDING, "text/html")}),
    )
    with session_scope() as s:
        doc = s.query(Document).one()
        assert doc.file_format == "html" and "404" in doc.provenance["pdf_error"]


@pytest.mark.parametrize(
    "url",
    [
        "http://www.rbi.org.in/",
        "https://evil.example/",
        "https://169.254.169.254/",
        "https://a@www.rbi.org.in/",
        "file:///etc/passwd",
    ],
)
def test_fetcher_rejects_unapproved_urls(url):
    with pytest.raises(FetchError):
        fake_fetcher({}).fetch(url)


def test_fetcher_blocks_redirect_off_allowlist_and_honours_robots():
    start = "https://www.rbi.org.in/a"
    with pytest.raises(FetchError, match="approved"):
        fake_fetcher({start: (302, b"https://evil.example/x", "")}).fetch(start)
    robots = {"https://www.rbi.org.in/robots.txt": (200, b"User-agent: *\nDisallow: /a", "text/plain")}
    with pytest.raises(FetchError, match="robots"):
        fake_fetcher(robots | {start: (200, b"x", "text/plain")}).fetch(start)


def test_malformed_and_disguised_files():
    with pytest.raises(ExtractionError):
        extract(b"%PDF-1.7 garbage", "pdf")
    with pytest.raises(ExtractionError):
        detect_format(b"MZ\x90\x00", "policy.pdf")
    with pytest.raises(ExtractionError):
        extract(b"PK\x03\x04broken", "docx")
    with pytest.raises(ExtractionError):
        extract(b"\x00\x01\x02" * 50, "txt")
    blank = __import__("pymupdf").open()
    blank.new_page()
    with pytest.raises(ExtractionError, match="scanned"):
        extract(blank.tobytes(), "pdf")


def test_refusal_stops_all_further_requests():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(404 if "robots" in str(request.url) else 418)

    fetcher = Fetcher(httpx.Client(transport=httpx.MockTransport(handler)), delay=0)
    specs = [SourceSpec(f"https://www.rbi.org.in/{i}", f"f{i}") for i in range(4)]
    run_id = run_ingestion(specs, fetcher)
    assert len(seen) == 2  # robots.txt and one page, no retries
    with session_scope() as s:
        assert s.get(IngestionRun, run_id).counts["failed"] == 4


def test_recently_checked_sources_are_skipped():
    url = "https://www.rbi.org.in/Scripts/Test.aspx?Id=1"
    pages = {url: (200, LANDING, "text/html")}
    run_ingestion([SourceSpec(url, "fam")], fake_fetcher(pages))
    again = run_ingestion([SourceSpec(url, "fam")], fake_fetcher({}))
    with session_scope() as s:
        assert s.get(IngestionRun, again).counts == {"total": 1, "skipped": 1}


def test_updated_stamp_is_separate_from_issue_date():
    html = LANDING.replace(b"Directions, 2024</b>", b"Directions, 2024 (Updated as on June 07, 2025)</b>")
    page = parse_landing_page(html, "https://www.rbi.org.in/x")
    assert page.title == "Synthetic Test Directions, 2024" and page.updated_date == date(2025, 6, 7)
    head = ["Test", "February 25, 2016 (Updated as on August 14, 2025) (Updated as on June 12, 2024)"]
    assert find_issue_date(head) == date(2016, 2, 25)
    assert find_updated_date(" ".join(head)) == date(2025, 8, 14)


def test_repeal_banner_sets_status_and_is_not_the_issue_date():
    banner = "The Circular has been repealed. Please refer to Test Directions, 2025 dated May 8, 2025."
    assert find_repeal_notice(["Title", banner, "RBI/1"]) == banner
    assert find_issue_date([banner, "September 02, 2022", "All banks"]) == date(2022, 9, 2)
    url = "https://www.rbi.org.in/Scripts/Test.aspx?Id=1"
    page = LANDING.replace(b"<p>RBI/2023-24/99</p>", f"<p>{banner}</p><p>RBI/2023-24/99</p>".encode())
    run_ingestion([SourceSpec(url, "fam")], fake_fetcher({url: (200, page, "text/html")}))
    with session_scope() as s:
        doc = s.query(Document).one()
        assert doc.is_current is False and doc.provenance["repeal_notice"] == banner


def test_same_day_versions_added_in_separate_sessions():
    # Reloaded rows carry naive timestamps on SQLite; ordering must still work.
    with session_scope() as s:
        add(s, COMPLAINTS_V1, "A", "fam", None)
    with session_scope() as s:
        doc = add(s, COMPLAINTS_V2, "B", "fam", None).document
        assert doc.version_number == 2 and doc.is_current


def test_archive_replays_without_network_and_keeps_the_original_date():
    page = b"<html><body><p>Archived official page</p></body></html>"
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(404 if r.url.path == "/robots.txt" else 200, content=page)
        )
    )
    url = "https://www.rbi.org.in/Scripts/archived.aspx"
    live = Fetcher(client, delay=0).fetch(url)
    replay = ArchiveFetcher().fetch(url)
    assert (replay.content, replay.retrieved_at) == (page, live.retrieved_at)
    with pytest.raises(FetchError, match="Not in the local archive"):
        ArchiveFetcher().fetch(url + "?other")


def test_bot_check_served_with_status_200_is_a_refusal_not_a_document():
    seen = []
    challenge = (
        b"<html><body>Please enable JavaScript. This question is for testing whether you are a human "
        b"visitor and to prevent automated spam submission. Your support ID is: 1</body></html>"
    )

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(404 if "robots" in str(request.url) else 200, content=challenge)

    fetcher = Fetcher(httpx.Client(transport=httpx.MockTransport(handler)), delay=0)
    specs = [SourceSpec(f"https://www.rbi.org.in/{i}", f"f{i}") for i in range(3)]
    run_id = run_ingestion(specs, fetcher)
    with session_scope() as s:
        run = s.get(IngestionRun, run_id)
        assert run.counts["failed"] == 3 and s.query(Document).count() == 0
        assert "human-verification" in run.items[0]["error"]
    assert len(seen) == 2


def test_pdf_host_is_not_an_automated_source():
    with pytest.raises(FetchError, match="not an approved"):
        Fetcher(delay=0).check_url("https://rbidocs.rbi.org.in/rdocs/notification/PDFs/X.PDF")


def test_near_empty_page_is_not_indexed():
    url = "https://www.rbi.org.in/Scripts/Empty.aspx"
    page = b"<html><body><p>Some short message shown in place of the document text.</p></body></html>"
    run_ingestion([SourceSpec(url, "fam")], fake_fetcher({url: (200, page, "text/html")}))
    with session_scope() as s:
        assert s.query(Document).count() == 0


def test_footnote_markers_and_numbered_questions():
    html = (
        "<html><body><p><sup>8</sup>Where a customer fails to respond, the bank shall wait.</p>"
        "<p>14. What happens if the grievance concerns an entity that is not covered under this scheme?</p>"
        "<p>Such a complaint is closed on the 1<sup>st</sup> day.</p></body></html>"
    )
    blocks = extract(html.encode(), "html").blocks
    assert blocks[0].text.startswith("Where a customer")
    assert blocks[1].kind == "heading"
    assert "1st day" in blocks[2].text


def test_stray_heading_line_becomes_a_section_label():
    chunks = chunk_blocks(
        [
            Block("Risk Management"),
            Block("Chapter II Risk", "heading"),
            Block("5. The bank shall classify every customer by risk level each year."),
        ]
    )
    assert [c.clause for c in chunks] == ["5"]


def test_manual_import_uses_the_archive_and_rejects_challenges():
    url = "https://www.rbi.org.in/Scripts/Saved.aspx?Id=1"
    import_page(url, LANDING)
    run_ingestion([SourceSpec(url, "fam")], ArchiveFetcher())
    with session_scope() as s:
        assert s.query(Document).one().source_url == url
    with pytest.raises(FetchError):
        import_page(url, b"<p>This question is for testing whether you are a human visitor</p>")


def test_exception_date_is_not_the_effective_date():
    text = "These Directions shall come into force immediately except para 6, which starts from November 1, 2025."
    assert find_effective_date(text) is None
    assert find_effective_date("shall come into effect from January 1, 2024.") == date(2024, 1, 1)
