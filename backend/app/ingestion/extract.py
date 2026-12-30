"""PDF, HTML, DOCX and text extraction into page- and heading-aware blocks."""

from __future__ import annotations

import io
import re
import zipfile
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any

import pymupdf
from bs4 import BeautifulSoup, Tag

from ..config import get_settings


class ExtractionError(Exception):
    """The file is malformed, unsafe, encrypted, or contains no extractable text."""


@dataclass
class Block:
    text: str
    kind: str = "para"  # heading | para | table
    page: int | None = None
    page_end: int | None = None


@dataclass
class Extracted:
    blocks: list[Block]
    page_count: int | None = None
    notes: dict[str, Any] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return "\n\n".join(b.text for b in self.blocks)

    def as_dicts(self) -> list[dict[str, Any]]:
        return [asdict(b) for b in self.blocks]


# Numbered provisions: "12.", "12.3", "(a)", "(iv)", "Q3."
CLAUSE_RE = re.compile(
    r"^\s*(?:para(?:graph)?\s+)?(\d{1,3}(?:\.\d{1,3}){0,4}\.?|\(\d{1,3}\)|\([a-zA-Z]{1,2}\)"
    r"|\([ivxlc]{1,6}\)|[ivx]{1,5}\.|[a-zA-Z]\.|Q\.?\s?\d{1,3}[.:]?)(?=\s+\S)"
)
HEADING_RE = re.compile(
    r"^\s*(chapter|part|section|annex(?:ure)?|appendix|schedule)\s*[-–—:]?\s*[\dIVXLA-Z]{1,6}\b",
    re.I,
)
SENTENCE_END = re.compile(r"[.;:?!”\"]\s*$")


def _clean(text: str) -> str:
    text = text.replace("\u00a0", " ").replace("\u00ad", "").replace("\u200b", "")
    text = "".join(c for c in text if c in "\n\t" or ord(c) >= 32)
    return re.sub(r"[ \t]+", " ", text).strip()


def _mostly_non_latin(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return len(letters) >= 3 and sum(ord(c) > 0x24F for c in letters) / len(letters) > 0.5


def is_heading(text: str, bold: bool = False) -> bool:
    words = text.split()
    if len(words) <= 40 and re.match(r"\d{1,3}[.)]\s", text) and text.endswith("?"):
        return True  # numbered FAQ question
    if not words or len(words) > 18 or len(text) > 160:
        return False
    if HEADING_RE.match(text):
        return True
    if text[-1] in ".;,:" and not bold:
        return False
    alpha = [c for c in text if c.isalpha()]
    if len(alpha) < 4:
        return False
    return bold or (text.isupper() and (len(words) >= 2 or len(text) >= 7))


# ------------------------------------------------------------------------------- PDF
def extract_pdf(data: bytes) -> Extracted:
    settings = get_settings()
    if not data[:1024].lstrip().startswith(b"%PDF-"):
        raise ExtractionError("Not a PDF file (missing %PDF header)")
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:  # PyMuPDF raises several unrelated types
        raise ExtractionError(f"Malformed PDF: {exc}") from exc
    with doc:
        if doc.needs_pass:
            raise ExtractionError("Encrypted PDFs are not supported")
        if not 0 < doc.page_count <= settings.max_pdf_pages:
            raise ExtractionError(f"PDF has {doc.page_count} pages; the limit is {settings.max_pdf_pages}")
        try:
            pages = [_page_lines(page) for page in doc]
        except Exception as exc:
            raise ExtractionError(f"Could not read PDF pages: {exc}") from exc
        count = doc.page_count

    furniture = _repeated_furniture(pages)
    blocks: list[Block] = []
    skipped = 0
    for number, lines in enumerate(pages, start=1):
        kept = []
        for line in lines:
            if _normal_line(line["text"]) in furniture and line["edge"]:
                continue
            if line["edge"] and re.fullmatch(r"(page\s*)?\d{1,4}(\s*(of|/)\s*\d+)?", line["text"], re.I):
                continue
            if _mostly_non_latin(line["text"]):
                skipped += 1
                continue
            kept.append(line)
        _append_page(blocks, kept, number)

    chars = sum(len(b.text) for b in blocks)
    if chars < 40 * count or chars < 80:
        raise ExtractionError(
            "Almost no extractable text: this looks like a scanned PDF and OCR is not supported"
        )
    notes: dict[str, Any] = {"extractor": f"PyMuPDF {pymupdf.__version__}"}
    if skipped:
        notes["non_english_lines_skipped"] = skipped
    return Extracted(blocks, count, notes)


def _page_lines(page: pymupdf.Page) -> list[dict[str, Any]]:
    height = page.rect.height or 1
    lines = []
    for block in page.get_text("dict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE)["blocks"]:
        for line in block.get("lines", []):
            spans = [s for s in line["spans"] if s["text"].strip()]
            text = _clean("".join(s["text"] for s in line["spans"]))
            if not text:
                continue
            size = sum(len(s["text"]) for s in spans) or 1
            bold = sum(len(s["text"]) for s in spans if s["flags"] & 16 or "bold" in s["font"].lower())
            x0, y0, x1, y1 = line["bbox"]
            lines.append(
                {
                    "text": text,
                    "bold": bold / size > 0.8,
                    "x0": x0,
                    "x1": x1,
                    "y0": y0,
                    "y1": y1,
                    "edge": y1 < height * 0.1 or y0 > height * 0.9,
                }
            )
    lines.sort(key=lambda item: (round(item["y0"] / 3), item["x0"]))
    # Merge fragments sharing a baseline (list markers, table cells) back into one line.
    merged: list[dict[str, Any]] = []
    for line in lines:
        prev = merged[-1] if merged else None
        if prev and abs(prev["y0"] - line["y0"]) < 3 and line["x0"] >= prev["x1"] - 1:
            prev["text"] += " " + line["text"]
            prev["x1"] = line["x1"]
            prev["bold"] = prev["bold"] and line["bold"]
        else:
            merged.append(dict(line))
    return merged


def _normal_line(text: str) -> str:
    return re.sub(r"\d+", "#", text.lower())


def _repeated_furniture(pages: list[list[dict[str, Any]]]) -> set[str]:
    """Running headers and footers: edge lines repeated on at least half the pages."""
    if len(pages) < 2:
        return set()
    seen: Counter[str] = Counter()
    for lines in pages:
        seen.update({_normal_line(item["text"]) for item in lines if item["edge"]})
    return {text for text, n in seen.items() if n >= max(2, len(pages) / 2)}


def _append_page(blocks: list[Block], lines: list[dict[str, Any]], page: int) -> None:
    prev: dict[str, Any] | None = None
    for line in lines:
        text = line["text"]
        heading = is_heading(text, line["bold"])
        last = blocks[-1] if blocks else None
        if last is None or heading or last.kind == "heading":
            joins_heading = (
                heading
                and last is not None
                and last.kind == "heading"
                and prev is not None
                and line["y0"] - prev["y1"] < 6
                and line["bold"] == prev["bold"]
                and not CLAUSE_RE.match(text)
                and not HEADING_RE.match(text)
                and len(last.text) + len(text) < 200
            )
            if joins_heading and last is not None:
                last.text += " " + text
            else:
                blocks.append(Block(text, "heading" if heading else "para", page, page))
            prev = line
            continue
        if prev is not None:
            gap = line["y0"] - prev["y1"]
            new_para = bool(CLAUSE_RE.match(text)) or (
                gap > 0.7 * (line["y1"] - line["y0"]) and bool(SENTENCE_END.search(last.text))
            )
        else:  # first line of a page continues the paragraph unless the last one ended
            new_para = bool(CLAUSE_RE.match(text)) or bool(SENTENCE_END.search(last.text))
        if new_para:
            blocks.append(Block(text, "para", page, page))
        else:
            hyphen = last.text.endswith("-") and text[:1].islower()
            last.text = last.text + ("" if hyphen else " ") + text
            last.page_end = page
        prev = line


# ------------------------------------------------------------------------------- HTML
_BLOCK_TAGS = {"p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "div", "td", "th", "tr", "table"}


def html_root(soup: BeautifulSoup) -> Tag:
    """Locate the document body on RBI pages, falling back to the whole <body>."""
    for selector in ("#pnlDetails", "#doublescroll", "table.tablebg", "td.tablebg", "main", "article"):
        found = soup.select(selector)
        if found:
            best = max(found, key=lambda t: len(t.get_text(" ", strip=True)))
            if len(best.get_text(" ", strip=True)) > 300:
                return best
    return soup.body or soup


def extract_html(data: bytes) -> Extracted:
    soup = BeautifulSoup(data, "lxml")
    for tag in soup.select(".page_title"):  # site section name, not document text
        tag.decompose()
    for tag in soup(["script", "style", "noscript", "iframe", "form", "nav", "header", "footer"]):
        # ASP.NET wraps whole pages in one <form>: unwrap it instead of dropping the content.
        if tag.name == "form":
            tag.unwrap()
        else:
            tag.decompose()
    for mark in soup.find_all("sup"):
        if re.fullmatch(r"\s*\[?\d{1,3}\]?\s*", mark.get_text()):
            mark.decompose()  # footnote markers otherwise fuse with the text: "8Where"
    blocks: list[Block] = []
    _walk(html_root(soup), blocks)
    if sum(len(b.text) for b in blocks) < 80:
        raise ExtractionError("No extractable text found in the HTML document")
    return Extracted(blocks, None, {"extractor": "BeautifulSoup/lxml"})


def _is_data_table(table: Tag) -> bool:
    rows = table.find_all("tr", recursive=True)
    if len(rows) < 2 or table.find("table") or len(table.find_all("p")) > 60:
        return False
    widths = [len(r.find_all(["td", "th"], recursive=False)) for r in rows]
    return sum(w >= 2 for w in widths) >= max(2, len(widths) * 0.5)


def _walk(node: Tag, blocks: list[Block]) -> None:
    if node.name == "table" and _is_data_table(node):
        rows = []
        for row in node.find_all("tr"):
            cells = [
                _clean(c.get_text(" ", strip=True)).replace("\n", " ") for c in row.find_all(["td", "th"])
            ]
            if any(cells):
                rows.append(" | ".join(cells))
        if rows:
            blocks.append(Block("\n".join(rows), "table"))
        return
    if node.name in _BLOCK_TAGS and node.find(list(_BLOCK_TAGS)) is None:
        for part in _split_breaks(node):
            _emit(part, node, blocks)
        return
    loose: list[str] = []

    def flush() -> None:
        text = _clean(" ".join(loose)).replace("\n", " ")
        loose.clear()
        if text:
            _emit(text, node, blocks, loose_text=True)

    for child in node.children:
        if isinstance(child, Tag):
            if child.name in _BLOCK_TAGS or child.find(list(_BLOCK_TAGS)) is not None:
                flush()
                _walk(child, blocks)
            elif child.name == "br":
                flush()
            else:
                loose.append(child.get_text(" "))
        elif child.__class__.__name__ == "NavigableString":
            loose.append(str(child))
    flush()


def _split_breaks(node: Tag) -> list[str]:
    for br in node.find_all("br"):
        br.replace_with("\u2028")
    text = re.sub(r"\s*\n\s*", " ", node.get_text(""))
    return [t for t in (_clean(p) for p in text.split("\u2028")) if t]


def _emit(text: str, node: Tag, blocks: list[Block], loose_text: bool = False) -> None:
    if _mostly_non_latin(text) or re.fullmatch(r"\(?\s*[\d.]+\s*[km]b\s*\)?", text, re.I):
        return
    heading = bool(re.fullmatch(r"h[1-6]", node.name or ""))
    if not heading and not loose_text:
        strong = _clean(" ".join(t.get_text(" ") for t in node.find_all(["b", "strong"])))
        classes = " ".join(node.get("class") or [])
        bold = len(strong) >= 0.9 * len(text) or "head" in classes
        heading = is_heading(text, bold)
    elif not heading:
        heading = is_heading(text)
    blocks.append(Block(text, "heading" if heading else "para"))


# ------------------------------------------------------------------------------- DOCX / text
def extract_docx(data: bytes) -> Extracted:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(i.file_size for i in archive.infolist()) > 100 * 1024 * 1024:
                raise ExtractionError("DOCX expands to an unsafe size")
            if "word/document.xml" not in archive.namelist():
                raise ExtractionError("Not a Word document")
        import docx

        document = docx.Document(io.BytesIO(data))
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError(f"Malformed DOCX: {exc}") from exc
    blocks: list[Block] = []
    for item in document.iter_inner_content():
        if hasattr(item, "rows"):
            rows = [" | ".join(_clean(c.text) for c in row.cells) for row in item.rows]
            blocks.append(Block("\n".join(rows), "table"))
            continue
        text = _clean(item.text)
        if text:
            style = (item.style.name or "").lower() if item.style else ""
            heading = style.startswith(("heading", "title")) or is_heading(
                text, bool(item.runs) and all(r.bold for r in item.runs if r.text.strip())
            )
            blocks.append(Block(text, "heading" if heading else "para"))
    return _require_text(blocks, "python-docx")


def extract_text(data: bytes) -> Extracted:
    if b"\x00" in data[:8192]:
        raise ExtractionError("Binary content is not a text document")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ExtractionError("Text files must be UTF-8 encoded") from exc
    blocks: list[Block] = []
    for para in re.split(r"\n\s*\n", text):
        buffer: list[str] = []
        for line in para.splitlines():
            line = _clean(line)
            if not line:
                continue
            md = re.match(r"^#{1,6}\s+(.*)", line)
            bare = md.group(1) if md else line
            if md or (is_heading(bare) and not buffer):
                if buffer:
                    blocks.append(Block(" ".join(buffer)))
                    buffer = []
                blocks.append(Block(bare, "heading"))
            elif (
                buffer and re.match(r"^([-*•]\s|\S+\s)", line) and (line[0] in "-*•" or CLAUSE_RE.match(line))
            ):
                blocks.append(Block(" ".join(buffer)))
                buffer = [line]
            else:
                buffer.append(line)
        if buffer:
            blocks.append(Block(" ".join(buffer)))
    return _require_text(blocks, "plain text")


def _require_text(blocks: list[Block], extractor: str) -> Extracted:
    if sum(len(b.text) for b in blocks) < 40:
        raise ExtractionError("The document contains almost no text")
    return Extracted(blocks, None, {"extractor": extractor})


def detect_format(data: bytes, filename: str = "", content_type: str = "") -> str:
    """Decide the format from the bytes; names and declared types are only a tie-breaker."""
    head = data[:2048].lstrip()
    if head.startswith(b"%PDF-"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        return "docx"
    lowered = head.lower()
    if b"<html" in lowered or b"<!doctype html" in lowered or "html" in content_type:
        return "html"
    if filename.lower().endswith((".txt", ".md")):
        return "txt"
    raise ExtractionError("Unsupported file type: only PDF, DOCX, HTML, TXT and MD are accepted")


def extract(data: bytes, fmt: str) -> Extracted:
    return {
        "pdf": extract_pdf,
        "html": extract_html,
        "docx": extract_docx,
        "txt": extract_text,
    }[fmt](data)
