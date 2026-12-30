"""PDF (ReportLab) and CSV rendering of stored analyses and answers."""

from __future__ import annotations

import csv
import io
from html import escape
from typing import Any

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from ..models import utcnow

NAVY = colors.HexColor("#12305a")
RULE = colors.HexColor("#d5dbe5")
_BODY = ParagraphStyle("body", fontName="Helvetica", fontSize=9, leading=12.5, alignment=TA_LEFT)
_SMALL = ParagraphStyle("small", parent=_BODY, fontSize=7.5, leading=10, textColor=colors.HexColor("#52607a"))
_CELL = ParagraphStyle("cell", parent=_BODY, fontSize=7.5, leading=9.5)
_H1 = ParagraphStyle("h1", parent=_BODY, fontName="Helvetica-Bold", fontSize=16, leading=20, textColor=NAVY)
_H2 = ParagraphStyle(
    "h2",
    parent=_BODY,
    fontName="Helvetica-Bold",
    fontSize=11,
    leading=15,
    spaceBefore=9,
    spaceAfter=3,
    textColor=NAVY,
)

_REPLACE = {
    "₹": "Rs. ",
    "–": "-",
    "—": "-",
    "“": '"',
    "”": '"',
    "‘": "'",
    "’": "'",
    "…": "...",
    "•": "-",
    "‹": "<",
    "›": ">",
}


def _t(value: Any, limit: int | None = None) -> str:
    """Escape for ReportLab markup, limited to what the built-in fonts can draw."""
    text = str(value if value is not None else "")
    for a, b in _REPLACE.items():
        text = text.replace(a, b)
    text = text.encode("latin-1", "replace").decode("latin-1")
    if limit and len(text) > limit:
        text = text[:limit].rstrip() + " ..."
    return escape(text).replace("\n", "<br/>")


def _p(value: Any, style: ParagraphStyle = _BODY, limit: int | None = None) -> Paragraph:
    return Paragraph(_t(value, limit), style)


def _table(header: list[str], rows: list[list[Any]], widths: list[float]) -> Table:
    head = ParagraphStyle("th", parent=_CELL, fontName="Helvetica-Bold", textColor=colors.white)
    data = [[Paragraph(_t(h), head) for h in header]]
    data += [[c if isinstance(c, Paragraph) else _p(c, _CELL, 1100) for c in row] for row in rows]
    table = Table(data, colWidths=[w * mm for w in widths], repeatRows=1, splitInRow=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("GRID", (0, 0), (-1, -1), 0.4, RULE),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    return table


def _link(url: str | None, label: str) -> str:
    return f'<link href="{escape(url, quote=True)}" color="#1b64be">{_t(label)}</link>' if url else _t(label)


def _where(c: dict[str, Any]) -> str:
    bits = []
    if c.get("page_start"):
        same = c["page_end"] in (None, c["page_start"])
        bits.append(f"p. {c['page_start']}" if same else f"pp. {c['page_start']}-{c['page_end']}")
    if c.get("clause"):
        bits.append(f"para {c['clause']}")
    if c.get("section"):
        bits.append(c["section"])
    return ", ".join(bits)


def _sources(citations: list[dict[str, Any]]) -> list[Any]:
    story: list[Any] = [_p("Official sources cited", _H2)]
    for c in citations:
        meta = "; ".join(x for x in (c.get("reference_number"), c.get("publication_date"), _where(c)) if x)
        story.append(
            Paragraph(
                f"<b>[{_t(c['id'])}]</b> {_link(c.get('link') or c.get('source_url'), c['title'])}<br/>{_t(meta, 400)}",
                _SMALL,
            )
        )
        story.append(Spacer(1, 3))
    return story


def _answer_story(r: dict[str, Any]) -> list[Any]:
    story: list[Any] = [_p("Question", _H2), _p(r["question"]), _p("Answer", _H2), _p(r["answer"])]
    if r["claims"]:
        story.append(_p("Provisions and supporting evidence", _H2))
        rows = [[c["text"], ", ".join(c["citations"]), c.get("support", "")] for c in r["claims"]]
        story.append(_table(["Statement", "Source", "Verification"], rows, [120, 18, 36]))
    if r["citations"]:
        story += _sources(r["citations"])
    return story


def _change_story(r: dict[str, Any]) -> list[Any]:
    c = r["comparison"]
    story: list[Any] = [_p("Versions compared", _H2)]
    for label, d in (("Previous", c["old_document"]), ("Updated", c["new_document"])):
        meta = "; ".join(x for x in (d["reference_number"], d["publication_date"]) if x)
        story.append(Paragraph(f"<b>{label}:</b> {_link(d['source_url'], d['title'])} ({_t(meta)})", _BODY))
    story += [_p("Summary (computed from the texts)", _H2), _p(r["answer"])]
    if c["impacted_functions"]:
        names = "; ".join(f"{f['name']} ({f['changes']})" for f in c["impacted_functions"][:8])
        story.append(_p(f"Potentially impacted functions (keyword heuristic): {names}"))
    by = "AI-generated" if r["interpretation"]["generated_by_llm"] else "rule-based, not AI-generated"
    story.append(_p(f"Interpretation ({by})", _H2))
    story += [_p(f"- {x['text']} [{', '.join(x['citations'])}]") for x in r["interpretation"]["claims"]]
    story.append(_p("Text changes", _H2))
    rows = [
        [
            x["id"],
            x["type"],
            x["old"]["text"] if x["old"] else "-",
            x["new"]["text"] if x["new"] else "-",
            "; ".join(x["signals"]),
        ]
        for x in c["changes"][:150]
    ]
    story.append(
        _table(["Id", "Type", "Previous text", "Updated text", "Indicators"], rows, [10, 16, 60, 60, 28])
    )
    if len(c["changes"]) > 150:
        story.append(_p(f"{len(c['changes']) - 150} further changes are in the CSV export.", _SMALL))
    return story


def _compliance_story(r: dict[str, Any]) -> list[Any]:
    counts = ", ".join(f"{k}: {v}" for k, v in r["counts"].items())
    story: list[Any] = [_p("Policy analysed", _H2), _p(r["policy"]["title"]), _p("Result", _H2), _p(counts)]
    if r["security_flags"]:
        story.append(_p("Text excluded as possible prompt injection", _H2))
        story += [_p(f"- {f}", _SMALL) for f in r["security_flags"]]
    story.append(_p("Findings", _H2))
    order = {
        "Potential gap": 0,
        "Needs human review": 1,
        "Insufficient evidence": 2,
        "Potentially compliant": 3,
    }
    rows = [
        [
            f["classification"],
            f["statement"] or "(not addressed in the policy)",
            f"{f['provision']} [{', '.join(f['citations'])}]" if f["citations"] else "-",
            f"{f['explanation']} Review: {f['review']}",
        ]
        for f in sorted(r["findings"], key=lambda f: order[f["classification"]])
    ]
    story.append(
        _table(
            ["Classification", "Policy statement", "Closest provision", "Reasoning and review"],
            rows,
            [24, 48, 54, 48],
        )
    )
    return story + (_sources(r["citations"]) if r["citations"] else [])


_STORY = {"answer": _answer_story, "change": _change_story, "compliance": _compliance_story}


def render_pdf(kind: str, title: str, result: dict[str, Any]) -> bytes:
    story: list[Any] = [
        _p("ReguLens AI", _SMALL),
        _p(title, _H1),
        _p(f"Generated {utcnow():%d %b %Y %H:%M} UTC. Method: {result['mode']}.", _SMALL),
        Spacer(1, 4),
        _p(result["disclaimer"], _SMALL),
        *_STORY[kind](result),
    ]
    if result.get("caveats"):
        story += [_p("Limitations", _H2), *[_p(f"- {c}") for c in result["caveats"]]]

    def footer(canvas, doc) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#52607a"))
        canvas.drawString(18 * mm, 10 * mm, "Generated analysis. Not an official RBI document.")
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {doc.page}")
        canvas.restoreState()

    buffer = io.BytesIO()
    SimpleDocTemplate(
        buffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
        bottomMargin=18 * mm, title=_t(title), author="ReguLens AI",
    ).build(story, onFirstPage=footer, onLaterPages=footer)  # fmt: skip
    return buffer.getvalue()


def _safe_cell(value: Any) -> str:
    """Neutralise spreadsheet formulas: uploaded text must not execute when opened."""
    text = str(value if value is not None else "")
    return "'" + text if text[:1] in "=+-@\t\r" else text


def render_csv(kind: str, result: dict[str, Any]) -> bytes:
    rows: list[list[Any]]
    if kind == "answer":
        cites = {c["id"]: c for c in result["citations"]}
        rows = [
            [
                "kind",
                "statement",
                "citation",
                "document",
                "reference",
                "published",
                "location",
                "url",
                "verification",
            ]
        ]
        for claim in result["claims"]:
            for cid in claim["citations"]:
                c = cites[cid]
                rows.append(
                    [
                        claim["kind"],
                        claim["text"],
                        cid,
                        c["title"],
                        c["reference_number"],
                        c["publication_date"],
                        _where(c),
                        c["link"],
                        claim.get("support"),
                    ]
                )
    elif kind == "change":
        rows = [
            [
                "id",
                "type",
                "old_label",
                "old_page",
                "old_text",
                "new_label",
                "new_page",
                "new_text",
                "indicators",
                "functions",
            ]
        ]
        for x in result["comparison"]["changes"]:
            old, new = x["old"] or {}, x["new"] or {}
            rows.append(
                [
                    x["id"],
                    x["type"],
                    old.get("label"),
                    old.get("page"),
                    old.get("text"),
                    new.get("label"),
                    new.get("page"),
                    new.get("text"),
                    "; ".join(x["signals"]),
                    "; ".join(x["functions"]),
                ]
            )
    else:
        cites = {c["id"]: c for c in result["citations"]}
        rows = [
            [
                "classification",
                "kind",
                "policy_section",
                "policy_statement",
                "provision",
                "document",
                "location",
                "url",
                "explanation",
                "review",
                "similarity",
            ]
        ]
        for f in result["findings"]:
            c = cites.get(f["citations"][0]) if f["citations"] else None
            rows.append(
                [
                    f["classification"],
                    f["kind"],
                    f["section"],
                    f["statement"],
                    f["provision"],
                    c and c["title"],
                    c and _where(c),
                    c and c["link"],
                    f["explanation"],
                    f["review"],
                    f["similarity"],
                ]
            )
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerows([[_safe_cell(v) for v in row] for row in rows])
    return buffer.getvalue().encode("utf-8-sig")
