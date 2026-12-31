"""Policy statement extraction and transparent rule-based comparison with regulation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import numpy as np

from ..ingestion.chunker import split_sentences
from ..ingestion.extract import CLAUSE_RE
from ..retrieval.models import get_embedder, tokenize
from ..security import looks_like_injection
from .change import MANDATORY, PERMISSIVE, PROHIBITION
from .quantities import NUMBER_WORDS, quantities

COMPLIANT = "Potentially compliant"
GAP = "Potential gap"
REVIEW = "Needs human review"
INSUFFICIENT = "Insufficient evidence"
CLASSIFICATIONS = (COMPLIANT, GAP, REVIEW, INSUFFICIENT)

MAX_STATEMENTS = 40
RELATED = 0.50  # cosine below which the closest provision is treated as off-topic
CLOSE = 0.62

_POLICY_VERB = re.compile(
    r"\b(shall|must|will|may|should|required|within|at least|not exceed|every|ensure|maintain"
    r"|charge[sd]?|obtain|verif\w+|report\w*|review\w*|retain\w*|preserve\w*|compensat\w+|is|are)\b",
    re.I,
)


@dataclass
class Statement:
    index: int
    text: str
    section: str
    page: int | None


def policy_statements(blocks: list[dict[str, Any]]) -> tuple[list[Statement], list[str], int]:
    """Return (statements, text flagged as prompt injection, number omitted by the cap)."""
    found: list[Statement] = []
    flagged: list[str] = []
    section = ""
    for block in blocks:
        if block["kind"] == "heading":
            if looks_like_injection(block["text"]):
                flagged.append(block["text"][:300])
            else:
                section = block["text"]
            continue
        units = block["text"].split("\n") if block["kind"] == "table" else [block["text"]]
        for unit in units:
            for sentence in split_sentences(unit):
                if looks_like_injection(sentence):
                    flagged.append(sentence[:300])
                    continue
                bare = CLAUSE_RE.sub("", sentence, count=1).strip(" -•*")
                if len(bare.split()) >= 6 and _POLICY_VERB.search(bare):
                    found.append(Statement(len(found), bare, section, block.get("page")))
    kept = found[:MAX_STATEMENTS]
    return kept, flagged, len(found) - len(kept)


# ------------------------------------------------------------------ comparison rules
def matching_tier(policy: str, rule: str, kind: str) -> str:
    """The part of a multi-figure rule about the policy's own case, or "" when unclear."""
    parts = [
        p for p in re.split(r"[,;:|\n]|\band\b|\bor\b", rule) if any(q.kind == kind for q in quantities(p))
    ]

    def words(text: str) -> set[str]:
        # "medium-risk" and "medium risk" are the same; figures cannot tell the tiers apart.
        found = tokenize(text.replace("-", " "))
        return {t for t in found if not t.isdigit() and t not in NUMBER_WORDS}

    def after_figure(part: str) -> str:
        label = next(q.label for q in quantities(part) if q.kind == kind)
        return " ".join(part.split(label, 1)[-1].split()[:5])  # "for high-risk customers"

    # Only the words after each figure count: the first part also carries the sentence's
    # subject, which would otherwise win every comparison.
    ours = words(policy)
    tokens = [words(after_figure(p)) for p in parts]
    common = set.intersection(*tokens) if tokens else set()
    scores = [len((t - common) & ours) for t in tokens]
    best = max(scores, default=0)
    return parts[scores.index(best)] if best and scores.count(best) == 1 else ""


def compare_quantities(policy: str, rule: str) -> tuple[str, str] | None:
    """Compare a single like-for-like figure; None when the pairing would be a guess."""
    for kind in ("time", "percent", "money"):
        ours = [q for q in quantities(policy) if q.kind == kind]
        theirs = [q for q in quantities(rule) if q.kind == kind]
        if not ours or not theirs:
            continue
        if len({q.value for q in ours}) == 1 and len({q.value for q in theirs}) > 1:
            # "two years for high-risk, eight for medium-risk": use only the matching tier.
            theirs = [q for q in quantities(matching_tier(policy, rule, kind)) if q.kind == kind]
        if theirs and {q.value for q in ours} == {q.value for q in theirs}:
            return COMPLIANT, f"Both texts state the same figure ({ours[0].label})."
        if len({q.value for q in ours}) > 1 or len({q.value for q in theirs}) != 1:
            return REVIEW, "The texts contain several different figures that need manual mapping."
        p, r = ours[0], theirs[0]
        bound = r.bound if r.bound != "exact" else p.bound
        detail = f"The policy states {p.label}; the closest provision states {r.label}."
        if bound == "upper":
            return (GAP, detail) if p.value > r.value else (COMPLIANT, detail + " The policy is stricter.")
        if bound == "lower":
            return (GAP, detail) if p.value < r.value else (COMPLIANT, detail + " The policy exceeds it.")
        return REVIEW, detail
    return None


def closest_provision(statement: str, evidence: list[dict[str, Any]]) -> tuple[dict | None, str, float]:
    """Best matching sentence across the retrieved passages."""
    candidates: list[tuple[dict[str, Any], str]] = []
    for item in evidence:
        for line in item["text"].split("\n"):
            candidates += [(item, s) for s in split_sentences(line) if len(s.split()) >= 5]
    if not candidates:
        return None, "", 0.0
    vectors = get_embedder().embed([statement, *(s for _, s in candidates)])
    scores = vectors[1:] @ vectors[0]
    best = int(np.argmax(scores))
    return candidates[best][0], candidates[best][1], float(scores[best])


def assess(statement: str, evidence: list[dict[str, Any]]) -> dict[str, Any]:
    """Rule-based classification with the reason spelled out. Deliberately conservative."""
    item, provision, cosine = closest_provision(statement, evidence)
    base = {
        "provision": provision,
        "citations": [item["id"]] if item else [],
        "similarity": round(cosine, 3),
        "method": "rules",
    }

    def result(label: str, why: str, review: str) -> dict[str, Any]:
        return base | {"classification": label, "explanation": why, "review": review}

    if item is None or cosine < RELATED:
        return base | {
            "classification": INSUFFICIENT,
            "explanation": "No sufficiently similar provision was found in the indexed documents.",
            "review": "Check whether a regulation outside the indexed collection applies.",
            "citations": [],
            "provision": "",
        }
    figures = compare_quantities(statement, provision)
    if figures and figures[0] != REVIEW:
        label, why = figures
        if label == COMPLIANT and cosine < CLOSE:
            label, why = REVIEW, why + " The match is not close enough to rely on."
        elif label == GAP and cosine < CLOSE:
            why += " The provisions are related but not closely matched; confirm they cover the same case."
        return result(label, why, "Confirm the cited provision governs this process and customer segment.")
    if figures:
        return result(REVIEW, figures[1], "Map each figure in the policy to its regulatory limit.")
    if PROHIBITION.search(provision) and not re.search(r"\b(not|no|never|without)\b", statement, re.I):
        label = GAP if cosine >= CLOSE else REVIEW
        return result(
            label,
            "The closest provision contains a prohibition that the policy statement does not reflect.",
            "Check whether the policy permits something the provision forbids.",
        )
    if MANDATORY.search(provision) and PERMISSIVE.search(statement) and not MANDATORY.search(statement):
        return result(
            GAP if cosine >= CLOSE else REVIEW,
            "The provision is mandatory, while the policy uses permissive wording.",
            "Consider whether the policy should make this obligation mandatory.",
        )
    if cosine >= 0.72 and MANDATORY.search(statement):
        return result(
            COMPLIANT,
            "The policy statement closely tracks the wording of the cited provision.",
            "Confirm conditions and exceptions in the full provision are also covered.",
        )
    return result(
        REVIEW,
        "A related provision was found, but the comparison is not conclusive.",
        "Read the cited provision alongside the policy statement.",
    )


def unaddressed(
    statements: list[Statement], provisions: list[dict[str, Any]], limit: int = 8
) -> list[dict[str, Any]]:
    """Mandatory, time- or amount-bound provisions that no policy statement resembles."""
    rows = []
    for item in provisions:
        for line in item["text"].split("\n"):
            for sentence in split_sentences(line):
                if 10 <= len(sentence.split()) <= 90 and MANDATORY.search(sentence) and quantities(sentence):
                    rows.append((item, sentence))
    if not rows or not statements:
        return []
    embed = get_embedder().embed
    scores = (embed([s for _, s in rows]) @ embed([s.text for s in statements]).T).max(axis=1)
    out, seen = [], set()
    # Nearest-but-uncovered first: these are the ones most likely to be in the policy's scope.
    for i in np.argsort(-scores):
        item, sentence = rows[int(i)]
        if scores[i] >= RELATED or sentence in seen:
            continue
        if scores[i] < 0.3 or len(out) >= limit:
            break
        seen.add(sentence)
        out.append({"item": item, "provision": sentence, "similarity": round(float(scores[i]), 3)})
    return out
