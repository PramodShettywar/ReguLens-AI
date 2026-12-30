"""Deterministic comparison of two document versions.

Everything here is computed from the two texts. Interpretation (what a change means) is
added elsewhere and labelled separately.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import Any

import numpy as np

from ..ingestion.extract import CLAUSE_RE
from ..models import Document
from ..retrieval.models import get_embedder, tokenize
from ..taxonomy import impacted_functions
from .quantities import quantities
from .verify import numbers

MATCH_THRESHOLD = 0.62
MANDATORY = re.compile(r"\b(shall|must|required to|mandator\w+|has to|have to)\b", re.I)
PERMISSIVE = re.compile(
    r"\b(may|should|endeavou?r|where (?:possible|feasible)|as far as possible|advised to"
    r"|encouraged|at (?:its|their) discretion)\b",
    re.I,
)
PROHIBITION = re.compile(r"\b(shall not|must not|may not|not permitted|prohibited|no \w+ shall)\b", re.I)


@dataclass
class Clause:
    label: str | None
    section: str
    text: str
    page: int | None

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def clauses_of(doc: Document) -> list[Clause]:
    out: list[Clause] = []
    section = ""
    for block in doc.blocks:
        text = block["text"].strip()
        if block["kind"] == "heading":
            section = text
            continue
        if len(text.split()) < 4:
            continue
        m = CLAUSE_RE.match(text)
        out.append(Clause(m.group(1) if m else None, section, text, block.get("page")))
    return out


def _bare(clause: Clause) -> str:
    """Text without its number, so that pure renumbering is not reported as a change."""
    return re.sub(r"\W+", " ", CLAUSE_RE.sub("", clause.text, count=1)).strip().lower()


def _match(old: list[Clause], new: list[Clause]) -> tuple[dict[int, int], set[int]]:
    """Map old index -> new index. Second value: matches whose wording is identical."""
    pairs: dict[int, int] = {}
    by_text: dict[str, list[int]] = {}
    for j, clause in enumerate(new):
        by_text.setdefault(_bare(clause), []).append(j)
    for i, clause in enumerate(old):
        if candidates := by_text.get(_bare(clause)):
            pairs[i] = candidates.pop(0)
    identical = set(pairs)

    rest_old = [i for i in range(len(old)) if i not in pairs]
    used = set(pairs.values())
    rest_new = [j for j in range(len(new)) if j not in used]
    if not rest_old or not rest_new:
        return pairs, identical

    embed = get_embedder().embed
    cosine = embed([old[i].text for i in rest_old]) @ embed([new[j].text for j in rest_new]).T
    old_terms = [set(tokenize(old[i].text)) for i in rest_old]
    new_terms = [set(tokenize(new[j].text)) for j in rest_new]
    dice = np.array([[2 * len(a & b) / max(1, len(a) + len(b)) for b in new_terms] for a in old_terms])
    scores = 0.5 * cosine + 0.5 * dice
    # Best pairs first, each clause used once.
    for flat in np.argsort(-scores, axis=None):
        a, b = np.unravel_index(flat, scores.shape)
        if scores[a, b] < MATCH_THRESHOLD:
            break
        i, j = rest_old[int(a)], rest_new[int(b)]
        if i not in pairs and j not in used:
            pairs[i] = j
            used.add(j)
    return pairs, identical


def word_diff(old: str, new: str) -> list[dict[str, str]]:
    """Word-level edit script: equal | delete | insert segments, in reading order."""
    a, b = old.split(), new.split()
    matcher = difflib.SequenceMatcher(a=a, b=b, autojunk=False)

    def text(words: list[str]) -> str:
        return " ".join(words) + " "

    ops: list[dict[str, str]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            ops.append({"op": "equal", "text": text(b[j1:j2])})
            continue
        if i2 > i1:
            ops.append({"op": "delete", "text": text(a[i1:i2])})
        if j2 > j1:
            ops.append({"op": "insert", "text": text(b[j1:j2])})
    return ops


LIMIT = "Limit changed"


def _signals(old: str, new: str) -> list[str]:
    """Mechanical indicators that an edit may alter a requirement."""
    out = []
    old = CLAUSE_RE.sub("", old, count=1)
    new = CLAUSE_RE.sub("", new, count=1)
    removed, added = numbers(old) - numbers(new), numbers(new) - numbers(old)
    # Limits (time, percent, money) matter; other numbers are often statute years or cross-references.
    was = {(q.kind, q.value): q.label for q in quantities(old)}
    now = {(q.kind, q.value): q.label for q in quantities(new)}
    if limits_changed := was.keys() != now.keys():
        removed = {was[k] for k in was.keys() - now.keys()}
        added = {now[k] for k in now.keys() - was.keys()}
    if old and new and (removed or added):
        before = ", ".join(sorted(removed)) or "none"
        after = ", ".join(sorted(added)) or "none"
        out.append(f"{LIMIT if limits_changed else 'Numbers changed'} (removed: {before}; added: {after})")
    if old and new:
        if not MANDATORY.search(old) and MANDATORY.search(new):
            out.append("Mandatory wording introduced")
        if MANDATORY.search(old) and not MANDATORY.search(new):
            out.append("Mandatory wording removed")
        if bool(PROHIBITION.search(old)) != bool(PROHIBITION.search(new)):
            out.append("Prohibition added or removed")
    else:
        text = old or new
        if PROHIBITION.search(text):
            out.append("Contains a prohibition")
        elif MANDATORY.search(text):
            out.append("Contains a mandatory requirement")
    return out


def compare(old_doc: Document, new_doc: Document) -> dict[str, Any]:
    old, new = clauses_of(old_doc), clauses_of(new_doc)
    pairs, identical = _match(old, new)
    reverse = {j: i for i, j in pairs.items()}
    changes: list[dict[str, Any]] = []

    def add(kind: str, before: Clause | None, after: Clause | None) -> None:
        old_text = before.text if before else ""
        new_text = after.text if after else ""
        ops = word_diff(old_text, new_text) if before and after else []
        ratio = 0.0
        if ops:
            same = sum(len(o["text"].split()) for o in ops if o["op"] == "equal")
            ratio = 2 * same / max(1, len(old_text.split()) + len(new_text.split()))
        changes.append(
            {
                "id": f"C{len(changes) + 1}",
                "type": kind,
                "old": before.as_dict() if before else None,
                "new": after.as_dict() if after else None,
                "diff": ops,
                "similarity": round(ratio, 3),
                "signals": _signals(old_text, new_text),
                "functions": impacted_functions(f"{old_text} {new_text}"),
            }
        )

    renumbered = 0
    placed: set[int] = set()
    for j, clause in enumerate(new):  # report in the new document's reading order
        i = reverse.get(j)
        if i is None:
            add("added", None, clause)
            continue
        # Deleted clauses are emitted where they used to stand.
        for k in range(i):
            if k not in pairs and k not in placed:
                placed.add(k)
                add("deleted", old[k], None)
        if i in identical:
            renumbered += old[i].label != clause.label
        else:
            add("modified", old[i], clause)
    for k in range(len(old)):
        if k not in pairs and k not in placed:
            add("deleted", old[k], None)

    counts = {k: sum(c["type"] == k for c in changes) for k in ("added", "deleted", "modified")}
    functions: dict[str, int] = {}
    for change in changes:
        for name in change["functions"]:
            functions[name] = functions.get(name, 0) + 1
    unchanged = len(identical)
    return {
        "old_document": doc_ref(old_doc),
        "new_document": doc_ref(new_doc),
        "counts": counts | {"unchanged": unchanged, "renumbered": renumbered},
        "overlap": round(unchanged / max(1, len(old), len(new)), 3),
        "impacted_functions": sorted(
            ({"name": k, "changes": v} for k, v in functions.items()), key=lambda f: -f["changes"]
        ),
        "changes": changes,
    }


def materiality(change: dict[str, Any]) -> float:
    """Ranking only: limits and obligation shifts first, then longer provisions."""
    text = (change["new"] or change["old"])["text"]
    weight = {"modified": 1.0, "added": 0.8, "deleted": 0.8}[change["type"]]
    signals = [s for s in change["signals"] if not s.startswith("Numbers changed")]
    weight += 2.0 * any(s.startswith(LIMIT) for s in signals)
    return weight + 1.5 * len(signals) + min(len(text.split()), 80) / 160


def doc_ref(doc: Document) -> dict[str, Any]:
    return {
        "id": doc.id,
        "title": doc.title,
        "reference_number": doc.reference_number,
        "publication_date": doc.publication_date.isoformat() if doc.publication_date else None,
        "effective_date": doc.effective_date.isoformat() if doc.effective_date else None,
        "source_url": doc.source_url,
        "file_url": doc.file_url,
        "version_number": doc.version_number,
        "is_current": doc.is_current,
        "family_key": doc.family_key,
        "doc_type": doc.doc_type,
    }
