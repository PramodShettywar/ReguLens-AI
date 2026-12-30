"""Deterministic claim verification, independent of whichever model wrote the claim."""

from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np

from ..ingestion.extract import CLAUSE_RE
from ..retrieval.models import get_embedder, tokenize
from .quantities import quantities

_WORD_NUMBERS = {
    w: str(i)
    for i, w in enumerate(
        [
            "zero",
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
            "thirteen",
            "fourteen",
            "fifteen",
            "sixteen",
            "seventeen",
            "eighteen",
            "nineteen",
            "twenty",
        ]
    )
} | {"thirty": "30", "forty": "40", "forty-five": "45", "fifty": "50", "sixty": "60", "ninety": "90"}

_NEGATION = re.compile(r"\b(not|no|never|without|prohibit\w*|cannot|neither|nor)\b", re.I)


def numbers(text: str) -> set[str]:
    """Numeric facts in canonical form: digits without separators, number words as digits."""
    found = {n.replace(",", "").rstrip(".") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}
    for word in re.findall(r"[a-z]+(?:-[a-z]+)?", text.lower()):
        if word in _WORD_NUMBERS and word not in {"one", "zero"}:  # "one" is usually a pronoun
            found.add(_WORD_NUMBERS[word])
    return found


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", text).strip().lower()


@dataclass
class Verdict:
    supported: bool
    score: float
    reason: str


def verify_claim(claim: str, sources: list[str]) -> Verdict:
    """Check a claim against the passages it cites.

    A verbatim quote passes. Otherwise every number must occur in the cited text and the
    claim's content words must largely be present. This catches fabricated figures and
    off-topic citations; subtle logical distortions still need a human reader.
    """
    if not sources:
        return Verdict(False, 0.0, "no valid citation")
    # Clause numbers are labels, not facts: "5." must not vouch for a claim of "5 days".
    joined = "\n".join(CLAUSE_RE.sub("", line, count=1) for source in sources for line in source.split("\n"))
    if _norm(claim) and _norm(claim) in _norm("\n".join(sources)):
        return Verdict(True, 1.0, "verbatim")
    missing = numbers(claim) - numbers(joined)
    if missing:
        return Verdict(False, 0.0, f"figures not in the cited text: {', '.join(sorted(missing))}")
    stated = {(q.kind, q.value) for q in quantities(joined)}
    wrong = [q.label for q in quantities(claim) if (q.kind, q.value) not in stated]
    if wrong:
        return Verdict(False, 0.0, f"figures not in the cited text: {', '.join(wrong)}")
    terms = set(tokenize(claim))
    if not terms:
        return Verdict(False, 0.0, "claim has no checkable content")
    overlap = len(terms & set(tokenize(joined))) / len(terms)
    sentences = [s for src in sources for s in re.split(r"(?<=[.;])\s+|\n", src) if len(s) > 20]
    vectors = get_embedder().embed([claim, *(sentences or [joined])])
    cosines = vectors[1:] @ vectors[0]
    cosine = float(np.max(cosines))
    score = round(0.5 * overlap + 0.5 * max(cosine, 0.0), 3)
    if overlap < 0.35 or score < 0.5:
        return Verdict(False, score, "cited text does not clearly support this statement")
    closest = (sentences or [joined])[int(np.argmax(cosines))]
    if bool(_NEGATION.search(claim)) != bool(_NEGATION.search(closest)) and cosine > 0.75:
        return Verdict(False, score, "possible contradiction (negation differs from the source)")
    return Verdict(True, score, "supported by the cited text")
