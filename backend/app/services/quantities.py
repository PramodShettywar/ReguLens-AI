"""Parsing of time limits, percentages and money amounts from regulatory prose."""

from __future__ import annotations

import re
from dataclasses import dataclass

_NUM_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "sixty": 60,
    "ninety": 90,
}  # fmt: skip
_TIME = {"hour": 1 / 24, "day": 1, "week": 7, "month": 30, "year": 365}
_QTY = re.compile(
    r"(?P<money>(?:₹|rs\.?|inr|rupees)\s*)?"
    rf"(?P<num>\d[\d,]*(?:\.\d+)?|\b(?:{'|'.join(_NUM_WORDS)})\b)"
    r"(?:\s*\(\s*\w+\s*\))?\s*"
    r"(?P<unit>per\s?cent|percent|%|lakh|crore|(?:working |business |calendar )?(?:hour|day|week|month|year)s?)?",
    re.I,
)
_LOWER = re.compile(
    r"\b(at least|minimum(?: of)?|not less than|no less than|for a period of|atleast)\s*(?:period of\s*)?$",
    re.I,
)
_UPPER = re.compile(
    r"\b(within|not exceed\w*|maximum(?: of)?|not more than|no more than|up ?to|not later than"
    r"|no later than|at least once in(?: every)?|once in(?: every)?|every|ceiling of|cap(?:ped)? (?:at|of)"
    r"|limited to)\s*(?:a (?:maximum )?period of\s*)?(?:a maximum of\s*)?$",
    re.I,
)


@dataclass(frozen=True)
class Quantity:
    kind: str  # time | percent | money
    value: float  # days, percent or rupees
    bound: str  # upper | lower | exact
    label: str


def quantities(text: str) -> list[Quantity]:
    out = []
    for m in _QTY.finditer(text):
        unit = (m["unit"] or "").lower().replace(" ", "")
        raw = m["num"].lower().replace(",", "")
        value = float(_NUM_WORDS.get(raw, 0) or 0) if raw.isalpha() else float(raw)
        unit = re.sub(r"^(working|business|calendar)", "", unit)
        base = unit.rstrip("s")
        if base in _TIME:
            kind, value = "time", value * _TIME[base]
        elif base in {"%", "percent"}:
            kind = "percent"
        elif m["money"] or base in {"lakh", "crore"}:
            kind, value = "money", value * {"lakh": 1e5, "crore": 1e7}.get(base, 1)
        else:
            continue
        before = text[max(0, m.start() - 45) : m.start()]
        bound = "upper" if _UPPER.search(before) else "lower" if _LOWER.search(before) else "exact"
        out.append(Quantity(kind, value, bound, m.group(0).strip()))
    return out
