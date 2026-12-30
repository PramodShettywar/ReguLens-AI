"""Parsing of time limits, percentages and money amounts from regulatory prose."""

from __future__ import annotations

import re
from dataclasses import dataclass

_ONES = [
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
]
_TENS = {
    w: 10 * i
    for i, w in enumerate(["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"], 2)
}
NUMBER_WORDS = (
    {w: i for i, w in enumerate(_ONES)}
    | _TENS
    | {f"{t}-{o}": n + i for t, n in _TENS.items() for i, o in enumerate(_ONES[1:10], 1)}
    | {"hundred": 100}
)
_MULTIPLE = {"thousand": 1e3, "lakh": 1e5, "crore": 1e7}
_TIME = {"hour": 1 / 24, "day": 1, "week": 7, "month": 30, "year": 365}
_QTY = re.compile(
    r"(?P<money>(?:₹|rs\.?|inr|rupees)\s*)?"
    rf"(?P<num>\d[\d,]*(?:\.\d+)?|\b(?:{'|'.join(sorted(NUMBER_WORDS, key=len, reverse=True))})\b)"
    r"(?:\s*\(\s*\w+\s*\))?\s*"
    r"(?P<unit>per\s?cent|percent|%|thousand|lakhs?|crores?|(?:working |business |calendar )?(?:hour|day|week|month|year)s?)?",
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
        value = float(NUMBER_WORDS.get(raw, 0)) if raw[0].isalpha() else float(raw)
        unit = re.sub(r"^(working|business|calendar)", "", unit)
        base = unit.rstrip("s")
        if base in _TIME:
            kind, value = "time", value * _TIME[base]
        elif base in {"%", "percent"}:
            kind = "percent"
        elif m["money"] or base in _MULTIPLE and base != "thousand":
            kind, value = "money", value * _MULTIPLE.get(base, 1)
        else:
            continue
        before = text[max(0, m.start() - 45) : m.start()]
        bound = "upper" if _UPPER.search(before) else "lower" if _LOWER.search(before) else "exact"
        out.append(Quantity(kind, value, bound, m.group(0).strip(" ,")))
    return out
