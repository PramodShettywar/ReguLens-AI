"""Metadata extraction. Values come from the document or its landing page, or stay empty."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import urljoin

from bs4 import BeautifulSoup

_MONTHS = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
DATE_RE = re.compile(
    rf"\b({_MONTHS})\.?\s+(\d{{1,2}})\s*,?\s*(\d{{4}})\b"
    rf"|\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTHS})\.?,?\s+(\d{{4}})\b"
)
REFERENCE_RE = re.compile(
    r"\b((?:RBI|DNBS|DBOD|DBR|DOR|DoR|DPSS|CO\.DPSS|DCM|FMRD|FIDD|CEPD|CEPC|DoS|DOS|DBS|FMOD|IDMD|Ref|CSITE)"
    r"[./][A-Za-z0-9./()&\-]*(?:\s?No\.?\s?[A-Za-z0-9./()&\-]*)?\d{2,4}(?:-\d{2,4})?(?:/\d+)?"
    r"[A-Za-z0-9./()&\-]*)"
)


def parse_date(text: str) -> date | None:
    m = DATE_RE.search(text)
    if not m:
        return None
    month, day, year = (m[1], m[2], m[3]) if m[1] else (m[5], m[4], m[6])
    try:
        return datetime.strptime(f"{day} {month[:3].title()} {year}", "%d %b %Y").date()
    except ValueError:
        return None


_UPDATED = re.compile(r"updated as on\s+([A-Za-z]+\.?\s+\d{1,2}\s*,?\s*\d{4})", re.I)


def find_updated_date(text: str) -> date | None:
    """Latest "Updated as on <date>" stamp in the opening of a consolidated document."""
    dates = [d for m in _UPDATED.finditer(text[:3000]) if (d := parse_date(m.group(1)))]
    return max(dates, default=None)


_REPEAL = re.compile(
    r"[^.]*\b(?:has|have|had|is|are|stands?)\s+(?:been\s+)?(?:repealed|withdrawn|superseded)\b[^.]*"
    r"(?:\.\s*Please refer[^.]*)?\.?",
    re.I,
)


def find_repeal_notice(head: list[str]) -> str | None:
    """RBI's own banner saying the instrument has been repealed, withdrawn or superseded.

    Only short standalone lines above the document's own text count: a direction that
    repeals *other* instruments says so in its body, not in a banner.
    """
    for line in head[:6]:
        if len(line) < 500 and _REPEAL.search(line):
            return line
    return None


def find_issue_date(head: list[str]) -> date | None:
    """Date line of the letterhead; otherwise the first date that is not a stamp or notice."""
    for line in head:
        bare = _UPDATED.sub(" ", line).strip(" ()")
        if len(bare) <= 40 and (found := parse_date(bare)):
            return found
    rest = " ".join(line for line in head if not _REPEAL.search(line))
    return parse_date(_UPDATED.sub(" ", rest[:1500]))


def find_reference(text: str) -> str | None:
    refs: list[str] = []
    for m in REFERENCE_RE.finditer(text[:3000]):
        ref = re.sub(r"\s+", "", m.group(1)).rstrip(".,;-/(")
        if len(ref) >= 8 and ref not in refs:
            refs.append(ref)
        if len(refs) == 2:
            break
    return " | ".join(refs) or None


def find_effective_date(text: str) -> date | None:
    """Only an explicit "shall come into force/effect on <date>" style statement counts."""
    flat = re.sub(r"\s+", " ", text)
    pattern = re.compile(
        r"(?:come|comes|came|coming|brought) into (?:force|effect)\b|(?:shall be|is|are) effective "
        r"(?:from|on)\b|with effect from\b|effective from\b",
        re.I,
    )
    for m in pattern.finditer(flat[:20000]):
        window = flat[m.end() : m.end() + 90]
        if re.match(r"\s*(?:from|on|with)?\s*(?:the day|immediate)", window):
            return None  # any date that follows belongs to an exception
        found = DATE_RE.search(window)
        if found and "." not in window[: found.start()].rstrip():
            return parse_date(found.group(0))
    return None


@dataclass
class LandingPage:
    title: str | None
    publication_date: date | None
    pdf_url: str | None
    updated_date: date | None = None


def parse_landing_page(html: bytes, base_url: str) -> LandingPage:
    """Read title, date and PDF link from an RBI notification/direction/press-release page."""
    soup = BeautifulSoup(html, "lxml")
    title = None
    for node in soup.select("td.tableheader"):
        text = re.sub(r"\s+", " ", node.get_text(" ", strip=True))
        if len(text) > 12 and not re.match(r"(date\s*:|\(?\s*\d+(\.\d+)?\s*[km]b)", text, re.I):
            title = text
            break
    text = soup.get_text(" ", strip=True)
    stamped = re.search(r"\bDate\s*:\s*([A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4})", text)
    published = parse_date(stamped.group(1)) if stamped else None
    pdf = None
    for a in soup.find_all("a", href=True):
        if re.search(r"\.pdf(\?|$)", a["href"], re.I) and "rdocs" in a["href"].lower():
            candidate = urljoin(base_url, a["href"]).replace("http://", "https://", 1)
            if "utkarsh" not in candidate.lower():
                pdf = candidate
                break
    updated = find_updated_date(title or "")
    if title:  # the stamp is kept as a separate field, not as part of the name
        title = re.sub(r"\s*\(\s*updated as on[^)]*\)\s*", " ", title, flags=re.I).strip()
    return LandingPage(title, published, pdf, updated)
