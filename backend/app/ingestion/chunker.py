"""Split extracted blocks into passages that keep clause, heading and page references."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .extract import CLAUSE_RE, Block

TARGET_WORDS = 160
MAX_WORDS = 210  # MiniLM truncates at 256 word-pieces


@dataclass
class ChunkData:
    text: str
    section: str
    clause: str | None
    page_start: int | None
    page_end: int | None


_ABBREV = re.compile(
    r"\b(?:No|Nos|Rs|viz|i\.e|e\.g|etc|Ltd|Co|para|Para|Dr|Mr|Ms|St|Sec|Cl|vs|Art|cf|p|pp)\.$"
)


def split_sentences(text: str) -> list[str]:
    """Sentence splitter that does not break on clause numbers or common abbreviations."""
    out: list[str] = []
    start = 0
    for m in re.finditer(r"[.;?!]['\"”)]?\s+(?=[\"“(A-Z0-9])", text):
        candidate = text[start : m.end()].strip()
        if _ABBREV.search(candidate) or re.search(r"(?:^|\s)\(?\w{1,3}\.$", candidate):
            continue
        out.append(candidate)
        start = m.end()
    tail = text[start:].strip()
    if tail:
        out.append(tail)
    return out


def clause_label(text: str) -> str | None:
    m = CLAUSE_RE.match(text)
    return m.group(1).rstrip(".:") if m else None


def _pieces(block: Block) -> list[str]:
    if len(block.text.split()) <= MAX_WORDS:
        return [block.text]
    units = block.text.split("\n") if block.kind == "table" else split_sentences(block.text)
    pieces: list[str] = []
    current: list[str] = []
    size = 0
    for unit in units:
        words = unit.split()
        while len(words) > MAX_WORDS:  # pathological run-on text
            if current:
                pieces.append(" ".join(current))
                current, size = [], 0
            pieces.append(" ".join(words[:MAX_WORDS]))
            words = words[MAX_WORDS:]
        if size + len(words) > TARGET_WORDS and current:
            pieces.append(("\n" if block.kind == "table" else " ").join(current))
            current, size = [], 0
        if words:
            current.append(" ".join(words))
            size += len(words)
    if current:
        pieces.append(("\n" if block.kind == "table" else " ").join(current))
    return pieces


def chunk_blocks(blocks: list[Block]) -> list[ChunkData]:
    chunks: list[ChunkData] = []
    chapter = section = ""
    pending: list[tuple[str, Block]] = []
    major: str | None = None  # last top-level clause number, for citing sub-clauses

    def flush() -> None:
        nonlocal pending, section
        if not pending:
            return
        joined = " ".join(t for t, _ in pending)
        if len(joined.split()) < 6 and not re.search(r"\d", joined):
            section, pending = joined, []  # an unmarked heading, not a provision
            return
        label = " > ".join(p for p in (chapter, section) if p)
        starts = [b.page for _, b in pending if b.page is not None]
        ends = [b.page_end or b.page for _, b in pending if b.page is not None]
        first = clause_label(pending[0][0]) if pending[0][1].kind != "table" else None
        chunks.append(
            ChunkData(
                "\n".join(t for t, _ in pending),
                label[:400],
                first if first and first[0].isdigit() else major,
                min(starts, default=None),
                max((e for e in ends if e is not None), default=None),
            )
        )
        pending = []

    for block in blocks:
        if block.kind == "heading":
            flush()
            if re.match(r"\s*(chapter|part|annex|appendix|schedule)", block.text, re.I):
                chapter, section = block.text, ""
            else:
                section = block.text
            label = clause_label(block.text)
            if label and label[0].isdigit():
                major = label
            continue
        for piece in _pieces(block):
            label = clause_label(piece) if block.kind != "table" else None  # rows are not clauses
            size = sum(len(t.split()) for t, _ in pending)
            new_major = bool(label and label[0].isdigit())
            if pending and (
                size + len(piece.split()) > MAX_WORDS or (new_major and size >= TARGET_WORDS // 3)
            ):
                flush()
            if new_major:
                major = label
            pending.append((piece, block))
    flush()
    return chunks
