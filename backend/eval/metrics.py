"""Metric definitions. Pure functions, so they can be tested without a corpus."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable


def normalise(text: str) -> str:
    return re.sub(r"\W+", " ", text).strip().lower()


def contains(text: str, phrase: str) -> bool:
    return f" {normalise(phrase)} " in f" {normalise(text)} "


def precision_at_k(relevant: list[bool], k: int) -> float:
    """Relevant results in the top k over k (missing results count as misses)."""
    return sum(relevant[:k]) / k


def recall_at_k(matches: list[set[int]], total: int, k: int) -> float:
    """Share of the expected passages found by at least one of the top k results."""
    return len(set().union(*matches[:k])) / total if total else 0.0


def reciprocal_rank(relevant: list[bool]) -> float:
    return next((1 / rank for rank, hit in enumerate(relevant, 1) if hit), 0.0)


def ndcg_at_k(matches: list[set[int]], total: int, k: int) -> float:
    """Binary gain, given once per expected passage so overlapping passages earn no extra."""
    seen: set[int] = set()
    gain = 0.0
    for rank, found in enumerate(matches[:k], 1):
        if found - seen:
            gain += 1 / math.log2(rank + 1)
            seen |= found
    ideal = sum(1 / math.log2(rank + 1) for rank in range(1, min(total, k) + 1))
    return min(1.0, gain / ideal) if ideal else 0.0


def token_f1(a: str, b: str) -> dict[str, float]:
    """Bag-of-words agreement of two texts."""
    x, y = Counter(normalise(a).split()), Counter(normalise(b).split())
    shared = sum((x & y).values())
    precision = shared / max(1, sum(x.values()))
    recall = shared / max(1, sum(y.values()))
    f1 = 2 * precision * recall / (precision + recall) if shared else 0.0
    return {"precision": precision, "recall": recall, "f1": f1}


def mean(values: Iterable[float]) -> float | None:
    values = list(values)
    return round(sum(values) / len(values), 3) if values else None
