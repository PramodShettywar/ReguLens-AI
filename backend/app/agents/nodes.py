"""The seven agents. Each owns one responsibility and one part of the shared state."""

from __future__ import annotations

import re
from typing import Any

import numpy as np
from langgraph.runtime import Runtime
from sqlalchemy import func, select

from ..ingestion.chunker import split_sentences
from ..llm.prompts import CHANGE, COMPLIANCE, RESEARCH, UNDERSTAND, evidence_block, neutralise
from ..models import Chunk, Document
from ..retrieval.models import get_embedder, get_reranker, tokenize
from ..retrieval.search import (
    SearchFilters,
    coverage,
    load_retrieval_config,
    make_hit,
    search,
)
from ..services import gap
from ..services.change import compare, materiality
from ..services.verify import verify_claim
from ..taxonomy import TOPICS, expand_abbreviations, impacted_functions, score_labels
from .state import Assessment, Context, Research, State, Understanding

MAX_RETRIEVALS = 2
MAX_RESEARCH_ROUNDS = 2
# Below these the evidence is treated as not answering the question (set on the dev split in eval/).
STRENGTH_THRESHOLD = {"cross-encoder": 0.60, "feature": 0.50}

DISCLAIMER = (
    "Research aid only, not legal advice or a compliance determination. "
    "Verify against the official RBI document."
)


# ============================================================ 1. query understanding
_FOLLOW_UP = re.compile(
    r"^(and|but|what about|how about|what if|also|why|then|so)\b"
    r"|\b(it|its|this|that|these|those|they|them|their|the same|such cases?|above)\b",
    re.I,
)
_CHANGE = re.compile(
    r"\bwhat(?:'s| is| has| have)?\s+(?:\w+\s+){0,3}(?:changed|new|different)\b|\bdiffer(?:s|ence|ences|ent)?\b"
    r"|\bchanges?\s+(?:in|to|between|made|from)\b|\bcompare\b|\b(?:old|earlier|previous)\b.*\b(?:new|latest|current)\b"
    r"|\bamend(?:ed|ment|ments)\b",
    re.I,
)


def understand(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    """Interpret the request: intent, standalone question, topics and entities."""
    ctx = runtime.context
    if state["task"] == "compliance":
        blocks = state["policy"]["blocks"]
        statements, flagged, omitted = gap.policy_statements(blocks)
        text = " ".join(s.text for s in statements)
        return {
            "analysis": {
                "intent": "compliance",
                "topics": [t for t, _ in score_labels(text, TOPICS).most_common(3)],
                "statements": [s.__dict__ for s in statements],
                "flagged": flagged,
                "omitted": omitted,
            }
        }
    if state["task"] == "change":
        return {"analysis": {"intent": "change", "topics": [], "pair": [state["old_id"], state["new_id"]]}}

    question = re.sub(r"\s+", " ", state["question"]).strip()
    history = state.get("history", [])
    result = ctx.try_llm(
        lambda llm: llm.generate_json(
            UNDERSTAND,
            "<history>\n"
            + "\n".join(f"{m['role']}: {neutralise(m['content'][:1500])}" for m in history[-6:])
            + f"\n</history>\n<question>{neutralise(question)}</question>",
            Understanding,
        )
    )
    if result:
        analysis = {
            "intent": result.intent,
            "standalone": result.standalone_question or question,
            "topics": result.topics[:4],
            "entities": result.entities[:8],
        }
    else:
        analysis = _understand_rules(question, history)
    return {
        "analysis": analysis | {"question": question},
        "queries": [analysis["standalone"]],
        "retrievals": 0,
        "research_rounds": 0,
    }


def _understand_rules(question: str, history: list[dict[str, str]]) -> dict[str, Any]:
    previous = next(
        (m.get("standalone") or m["content"] for m in reversed(history) if m["role"] == "user"), ""
    )
    is_follow_up = bool(previous) and (len(tokenize(question)) <= 3 or bool(_FOLLOW_UP.search(question)))
    standalone = f"{question} [in the context of: {previous}]" if is_follow_up else question
    topics = [t for t, _ in score_labels(expand_abbreviations(standalone), TOPICS).most_common(3)]
    entities = re.findall(
        r"\b[A-Z][A-Z\-]{1,}(?:s)?\b|\b\d+(?:\.\d+)?\s?(?:%|days?|years?|lakh|crore)\b", question
    )
    return {
        "intent": "change" if _CHANGE.search(question) else "question",
        "standalone": standalone,
        "topics": topics,
        "entities": entities[:8],
        "follow_up": is_follow_up,
    }


# ============================================================ 2. regulatory retrieval
def retrieve(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    """Hybrid search with metadata filters; broadens the query when evidence is weak."""
    session = runtime.context.session
    if state["task"] == "compliance":
        return _retrieve_for_policy(state, runtime)

    attempt = state.get("retrievals", 0)
    analysis = state["analysis"]
    filters = SearchFilters(**state.get("filters", {}))
    query = analysis["standalone"]
    if attempt:
        # Second pass: search the bare question without the caller's category filter.
        bare = analysis["question"]
        query = f"{bare} {' '.join(analysis.get('topics', [])[:1])}"
        filters = filters.model_copy(update={"category": None, "doc_type": None})
    if analysis["intent"] == "change":
        filters.include_superseded = True
    hits = search(session, query, filters)
    evidence = [h.as_dict() | {"id": f"E{i}"} for i, h in enumerate(hits, 1)]
    strength = evidence_strength(session, analysis["standalone"] if not attempt else query, evidence)
    if attempt and strength < state.get("strength", 0):
        evidence, strength = state["evidence"], state["strength"]  # keep the better first pass
    update: dict[str, Any] = {
        "evidence": evidence,
        "strength": strength,
        "retrievals": attempt + 1,
        "queries": [*state.get("queries", [])[: attempt or 1], *([query] if attempt else [])],
    }
    if analysis["intent"] == "change":
        update["analysis"] = analysis | {"pair": _version_pair(runtime.context, evidence)}
    return update


def threshold() -> float:
    return STRENGTH_THRESHOLD["cross-encoder" if get_reranker() else "feature"]


def evidence_strength(session, question: str, evidence: list[dict[str, Any]]) -> float:
    """0..1 estimate that the retrieved passages address the question."""
    if not evidence:
        return 0.0
    if get_reranker():
        return round(max(e["score"] for e in evidence), 3)
    terms = tokenize(question)
    pooled = frozenset(t for e in evidence[:4] for t in tokenize(f"{e['title']} {e['section']} {e['text']}"))
    best = max(e["cosine"] for e in evidence)
    return round(0.5 * best + 0.5 * coverage(session, terms, pooled), 3)


def _version_pair(ctx: Context, evidence: list[dict[str, Any]]) -> list[str] | None:
    """Two latest versions of the best-ranked document family that has more than one."""
    for item in evidence:
        doc = ctx.session.get(Document, item["document_id"])
        versions = list(
            ctx.session.scalars(
                select(Document)
                .where(Document.origin == "official", Document.family_key == doc.family_key)
                .order_by(Document.version_number.desc())
                .limit(2)
            )
        )
        if len(versions) == 2:
            return [versions[1].id, versions[0].id]
    return None


def _retrieve_for_policy(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    session = runtime.context.session
    filters = SearchFilters(**state.get("filters", {}))
    config = load_retrieval_config(session).model_copy(update={"top_k": 4, "candidates": 12})
    pool: dict[int, dict[str, Any]] = {}
    per_statement: list[list[str]] = []
    for statement in state["analysis"]["statements"]:
        ids = []
        for hit in search(session, statement["text"], filters, config):
            item = pool.setdefault(hit.chunk_id, hit.as_dict() | {"id": f"E{len(pool) + 1}"})
            ids.append(item["id"])
        per_statement.append(ids)
    return {
        "evidence": list(pool.values()),
        "analysis": state["analysis"] | {"evidence_map": per_statement},
        "strength": max((e["cosine"] for e in pool.values()), default=0.0),
        "retrievals": 1,
    }


# ============================================================ 3. regulatory research
def research(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    """Read the evidence and turn applicable provisions into individually cited claims."""
    ctx = runtime.context
    question = state["analysis"]["standalone"]
    evidence = state["evidence"]
    rounds = state.get("research_rounds", 0) + 1
    feedback = state.get("feedback") or []
    note = (
        "\n<reviewer_feedback>Earlier claims failed verification. Fix or drop them:\n- "
        + "\n- ".join(neutralise(f) for f in feedback)
        + "</reviewer_feedback>"
        if feedback
        else ""
    )
    result = ctx.try_llm(
        lambda llm: llm.generate_json(
            RESEARCH,
            f"{evidence_block(evidence)}\n\n<question>{neutralise(question)}</question>{note}",
            Research,
        )
    )
    if result:
        return {
            "claims": [c.model_dump() | {"method": "llm"} for c in result.claims],
            "sufficient": result.sufficient and bool(result.claims),
            "caveats": result.caveats,
            "research_rounds": rounds,
        }
    claims = extract_claims(question, evidence)
    return {
        "claims": claims,
        "sufficient": bool(claims),
        "caveats": [],
        "research_rounds": rounds,
    }


def join_lists(lines: list[str], max_words: int = 110) -> list[str]:
    """Keep "the following conditions:" together with the list it introduces."""
    out: list[str] = []
    i = 0
    while i < len(lines):
        unit = lines[i]
        i += 1
        if unit.rstrip().endswith((":", ":-", ": -")):
            unit = unit.rstrip(" -")
            while i < len(lines) and len(f"{unit} {lines[i]}".split()) <= max_words:
                if re.match(r"\d+\.\s", lines[i]):  # the next numbered clause starts here
                    break
                unit += "\n" + lines[i]
                i += 1
        out.append(unit)
    return out


def extract_claims(question: str, evidence: list[dict[str, Any]], limit: int = 4) -> list[dict[str, Any]]:
    """No-LLM path: select the provisions closest to the question, quoted verbatim."""
    rows: list[tuple[dict[str, Any], str]] = []
    for item in evidence:
        for line in join_lists(item["text"].split("\n")):
            for sentence in [line] if ":\n" in line else split_sentences(line):
                if 6 <= len(sentence.split()) <= 120 and not sentence.endswith("?"):
                    rows.append((item, sentence))
    if not rows:
        return []
    contextual = [f"{item['section']}: {s}" if item["section"] else s for item, s in rows]
    if reranker := get_reranker():
        scores = reranker.score(question, contextual)
    else:
        vectors = get_embedder().embed([expand_abbreviations(question), *contextual])
        terms = set(tokenize(expand_abbreviations(question)))
        cover = np.array([len(terms & set(tokenize(c))) / max(1, len(terms)) for c in contextual])
        scores = 0.6 * (vectors[1:] @ vectors[0]) + 0.4 * cover
    # The passage's own rank matters too: a good sentence in a poor passage is suspect.
    scores = 0.75 * scores + 0.25 * np.array([item["score"] for item, _ in rows])
    chosen: list[dict[str, Any]] = []
    for i in np.argsort(-scores):
        item, sentence = rows[int(i)]
        terms = set(tokenize(sentence))
        if any(len(terms & set(tokenize(c["text"]))) > 0.8 * max(1, len(terms)) for c in chosen):
            continue
        if chosen and scores[i] < 0.5 * chosen[0]["relevance"]:
            break
        chosen.append(
            {
                "text": sentence,
                "kind": "requirement" if chosen else "answer",
                "citations": [item["id"]],
                "method": "extract",
                "relevance": round(float(scores[i]), 3),
            }
        )
        if len(chosen) >= limit:
            break
    return chosen


# ============================================================ 4. change analysis
def analyse_change(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    """Diff two versions, then explain the most material edits."""
    ctx = runtime.context
    old, new = (ctx.session.get(Document, i) for i in state["analysis"]["pair"])
    comparison = compare(old, new)
    top = sorted(comparison["changes"], key=materiality, reverse=True)[:12]
    listing = "\n".join(
        f'<change id="{c["id"]}" type="{c["type"]}">\nOLD: '
        f"{neutralise(c['old']['text'][:900]) if c['old'] else '(none)'}\nNEW: "
        f"{neutralise(c['new']['text'][:900]) if c['new'] else '(none)'}\n</change>"
        for c in top
    )
    result = ctx.try_llm(
        lambda llm: llm.generate_json(CHANGE, f"Old: {old.title}\nNew: {new.title}\n{listing}", Research)
    )
    if result and result.claims:
        claims = [c.model_dump() | {"method": "llm"} for c in result.claims]
        caveats = result.caveats
    else:
        claims = [_describe_change(c) for c in top[:6]]
        caveats = []
    if comparison["overlap"] < 0.1:
        caveats = [
            *caveats,
            "The two texts share little identical wording, so clause matching is approximate: "
            "a rewritten clause can appear as one deletion plus one addition.",
        ]
    return {"comparison": comparison, "claims": claims, "caveats": caveats, "sufficient": bool(claims)}


def _describe_change(change: dict[str, Any]) -> dict[str, Any]:
    side = change["new"] or change["old"]
    words = side["text"].split()
    quote = " ".join(words[:45]) + (" …" if len(words) > 45 else "")
    lead = {"added": "Added", "deleted": "Deleted", "modified": "Modified"}[change["type"]]
    signals = f" ({'; '.join(change['signals'])})" if change["signals"] else ""
    where = f" under “{side['section'][:90]}”" if side["section"] else ""
    return {
        "text": f"{lead}{where}{signals}: “{quote}”",
        "kind": "requirement",
        "citations": [change["id"]],
        "method": "rules",
    }


# ============================================================ 5. compliance analysis
def analyse_compliance(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    """Judge each policy statement against its evidence, then look for silent omissions."""
    ctx = runtime.context
    analysis = state["analysis"]
    by_id = {e["id"]: e for e in state["evidence"]}
    findings: list[dict[str, Any]] = []
    for statement, ids in zip(analysis["statements"], analysis["evidence_map"], strict=True):
        evidence = [by_id[i] for i in ids]
        rules = gap.assess(statement["text"], evidence)
        judged = (
            ctx.try_llm(
                lambda llm, s=statement, e=evidence: llm.generate_json(
                    COMPLIANCE,
                    f"{evidence_block(e)}\n\n<policy>{neutralise(s['text'])}</policy>",
                    Assessment,
                )
            )
            # A provider outage should not cost one timeout per statement.
            if evidence and len(ctx.degraded) < 3
            else None
        )
        finding = rules | (judged.model_dump() | {"method": "llm"} if judged else {})
        findings.append(
            finding
            | {
                "kind": "statement",
                "statement": statement["text"],
                "section": statement["section"],
                "page": statement["page"],
            }
        )

    # Only documents that clearly govern this policy are searched for missing requirements.
    weight: dict[str, int] = {}
    for f in findings:
        for cid in f["citations"]:
            if f["similarity"] >= gap.CLOSE and cid in by_id:
                doc_id = by_id[cid]["document_id"]
                weight[doc_id] = weight.get(doc_id, 0) + 1
    governing = [d for d, n in sorted(weight.items(), key=lambda kv: -kv[1]) if n >= 2][:3]
    extra: list[dict[str, Any]] = []
    if governing:
        sections = {(e["document_id"], e["section"]) for e in state["evidence"]}
        provisions = [
            make_hit(c, d).as_dict()
            for c, d in ctx.session.execute(
                select(Chunk, Document).join(Document).where(Document.id.in_(governing))
            )
            if (d.id, c.section) in sections
        ]
        statements = [gap.Statement(**s) for s in analysis["statements"]]
        for row in gap.unaddressed(statements, provisions):
            item = row["item"]
            known = next((e for e in state["evidence"] if e["chunk_id"] == item["chunk_id"]), None)
            if known is None:
                known = item | {"id": f"E{len(state['evidence']) + len(extra) + 1}"}
                extra.append(known)
            findings.append(
                {
                    "kind": "omission",
                    "statement": "",
                    "section": item["section"],
                    "page": None,
                    "classification": gap.REVIEW,
                    "explanation": "No statement in the policy resembles this time- or amount-bound "
                    "requirement from a document that otherwise matches the policy.",
                    "provision": row["provision"],
                    "citations": [known["id"]],
                    "similarity": row["similarity"],
                    "review": "Decide whether this requirement is in scope and covered elsewhere.",
                    "method": "rules",
                }
            )
    return {"findings": findings, "evidence": [*state["evidence"], *extra]}


# ============================================================ 6. verification
def verify(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    """Independently check citations and factual support; never trusts the drafting agent."""
    if state["task"] == "compliance":
        return _verify_findings(state)
    if state.get("comparison"):
        lookup = {
            c["id"]: [side["text"] for side in (c["old"], c["new"]) if side]
            for c in state["comparison"]["changes"]
        }
    else:
        lookup = {e["id"]: [f"{e['title']}\n{e['section']}\n{e['text']}"] for e in state["evidence"]}
    kept, dropped = [], []
    invalid = 0
    for claim in state.get("claims", []):
        valid = [c for c in dict.fromkeys(claim["citations"]) if c in lookup]
        invalid += len(set(claim["citations"])) - len(valid)
        if claim["method"] == "rules":  # assembled from the diff itself, not free text
            kept.append(claim | {"support": "computed from the text comparison", "support_score": 1.0})
            continue
        verdict = verify_claim(claim["text"], [t for c in valid for t in lookup[c]])
        checked = claim | {
            "citations": valid,
            "support": verdict.reason,
            "support_score": verdict.score,
        }
        (kept if verdict.supported else dropped).append(checked)
    total = len(kept) + len(dropped)
    return {
        "verification": {
            "claims_checked": total,
            "claims_supported": len(kept),
            "invalid_citations": invalid,
            "unsupported": dropped,
            "kept": kept,
        },
        "feedback": [f"{d['text']} ({d['support']})" for d in dropped],
    }


def _verify_findings(state: State) -> dict[str, Any]:
    by_id = {e["id"]: e for e in state["evidence"]}
    checked, downgraded, invalid = [], 0, 0
    for finding in state["findings"]:
        valid = [c for c in dict.fromkeys(finding["citations"]) if c in by_id]
        invalid += len(set(finding["citations"])) - len(valid)
        finding = finding | {"citations": valid}
        if finding["classification"] in (gap.COMPLIANT, gap.GAP) and not valid:
            finding |= {
                "classification": gap.INSUFFICIENT,
                "explanation": "Downgraded by verification: the conclusion had no valid citation. "
                + finding["explanation"],
            }
            downgraded += 1
        elif finding["method"] == "llm" and finding["classification"] in (gap.COMPLIANT, gap.GAP):
            verdict = verify_claim(
                finding["explanation"],
                [by_id[c]["text"] for c in valid] + [finding["statement"]],
            )
            if verdict.reason.startswith("figures"):
                finding |= {
                    "classification": gap.REVIEW,
                    "explanation": f"{finding['explanation']} [Verification: {verdict.reason}.]",
                }
                downgraded += 1
        checked.append(finding)
    return {
        "findings": checked,
        "verification": {
            "claims_checked": len(checked),
            "claims_supported": len(checked) - downgraded,
            "invalid_citations": invalid,
            "downgraded": downgraded,
        },
    }


# ============================================================ 7. report generation
def report(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    """Assemble the final structured output from verified material only."""
    ctx = runtime.context
    common = {
        "mode": ctx.label,
        "generated_by_llm": ctx.llm is not None and not ctx.degraded,
        "disclaimer": DISCLAIMER,
        "warnings": [
            f"The language model was unavailable for a step, so the extractive method was used: {d}"
            for d in dict.fromkeys(ctx.degraded)
        ],
    }
    if state.get("failed"):
        return {"output": common | {"status": "error", "error": state["failed"]}}
    if state["task"] == "compliance":
        return {"output": common | _compliance_output(state, ctx)}
    if state["task"] == "change" or state.get("comparison"):
        return {"output": common | _change_output(state)}
    return {"output": common | _answer_output(state, ctx)}


def citation(e: dict[str, Any]) -> dict[str, Any]:
    url = e["file_url"] or e["source_url"]
    if url and e["page_start"] and url.lower().split("?")[0].endswith(".pdf"):
        url = f"{url}#page={e['page_start']}"
    keep = (
        "id", "chunk_id", "document_id", "title", "doc_type", "category", "reference_number",
        "section", "clause", "page_start", "page_end", "publication_date", "effective_date",
        "source_url", "is_current", "version_number", "text",
    )  # fmt: skip
    return {k: e[k] for k in keep} | {"link": url}


def _corpus_note(ctx: Context) -> str:
    n = ctx.session.scalar(select(func.count(Document.id)).where(Document.origin == "official"))
    return f"The search covers only the {n} documents currently indexed."


def _answer_output(state: State, ctx: Context) -> dict[str, Any]:
    analysis = state["analysis"]
    checks = state.get("verification", {})
    claims = checks.get("kept", [])
    base = {
        "question": analysis["question"],
        "standalone_question": analysis.get("standalone"),
        "topics": analysis.get("topics", []),
        "evidence_strength": state.get("strength", 0.0),
        "unsupported_removed": len(checks.get("unsupported", [])),
    }
    caveats = list(state.get("caveats", []))
    if analysis["intent"] == "change":
        caveats.append("No second version of a matching document is indexed, so no comparison was made.")
    if analysis["intent"] == "out_of_scope" or not state.get("sufficient") or not claims:
        related = [citation(e) for e in state.get("evidence", [])[:3]]
        return base | {
            "status": "insufficient_evidence",
            "answer": "I could not find enough evidence in the indexed RBI documents to answer this.",
            "claims": [],
            "citations": [],
            "related": related,
            "caveats": [*caveats, _corpus_note(ctx)],
            "follow_ups": [],
        }
    used = list(dict.fromkeys(c for claim in claims for c in claim["citations"]))
    cited = [citation(e) for e in state["evidence"] if e["id"] in used]
    for c in cited:
        if not c["is_current"]:
            caveats.append(f"{c['title']} [{c['id']}] is a superseded version.")
        elif note := (ctx.session.get(Document, c["document_id"]).provenance or {}).get("curator_note"):
            caveats.append(f"{c['title']} [{c['id']}]: {note}")
    if state["strength"] < threshold() + 0.15:
        caveats.append("The match between the question and the evidence is moderate; read the source.")
    if base["unsupported_removed"]:
        caveats.append(
            f"{base['unsupported_removed']} drafted statement(s) failed verification and were removed."
        )
    direct = [c for c in claims if c["kind"] == "answer"] or claims[:1]
    return base | {
        "status": "answered",
        "answer": " ".join(f"{c['text']} [{', '.join(c['citations'])}]" for c in direct),
        "claims": claims,
        "citations": cited,
        "caveats": list(dict.fromkeys(caveats)),
        "follow_ups": _follow_ups(state["evidence"], used),
    }


def _follow_ups(evidence: list[dict[str, Any]], used: list[str]) -> list[str]:
    out = []
    for e in evidence:
        section = re.sub(r"^[\W\dA-Z.()]{0,6}\s+", "", e["section"].split(" > ")[-1]).strip(" .:-")
        if e["id"] not in used and 2 <= len(section.split()) <= 12:
            out.append(f"What are the requirements on {section[0].lower() + section[1:]}?")
    return list(dict.fromkeys(out))[:3]


def _change_output(state: State) -> dict[str, Any]:
    comparison = state["comparison"]
    counts = comparison["counts"]
    claims = state["verification"]["kept"]
    summary = (
        f"{counts['modified']} clauses modified, {counts['added']} added and {counts['deleted']} "
        f"deleted; {counts['unchanged']} are identical."
    )
    by_id = {c["id"]: c for c in comparison["changes"]}
    question = state["analysis"].get("question")
    return {
        "status": "answered",
        "question": question,
        "standalone_question": state["analysis"].get("standalone"),
        "answer": summary,
        "claims": claims,
        "citations": [],
        "caveats": state.get("caveats", []),
        "follow_ups": [],
        "comparison": comparison
        if not question
        else comparison | {"changes": [by_id[i] for c in claims for i in c["citations"] if i in by_id]},
        "interpretation": {
            "generated_by_llm": any(c["method"] == "llm" for c in claims),
            "claims": claims,
        },
        "unsupported_removed": len(state["verification"]["unsupported"]),
    }


def _compliance_output(state: State, ctx: Context) -> dict[str, Any]:
    findings = state.get("findings", [])
    used = {c for f in findings for c in f["citations"]}
    counts = {label: 0 for label in gap.CLASSIFICATIONS}
    for f in findings:
        counts[f["classification"]] += 1
        f["functions"] = impacted_functions(f"{f['statement']} {f['provision']}", 2)
    analysis = state["analysis"]
    caveats = [_corpus_note(ctx)]
    if analysis["omitted"]:
        caveats.append(
            f"Only the first {gap.MAX_STATEMENTS} statements were analysed; {analysis['omitted']} were not."
        )
    if not findings:
        caveats.append("No checkable policy statements were found in the document.")
    return {
        "status": "answered" if findings else "insufficient_evidence",
        "policy": {k: state["policy"][k] for k in ("title", "document_id")},
        "topics": analysis["topics"],
        "counts": counts,
        "findings": findings,
        "citations": [citation(e) for e in state.get("evidence", []) if e["id"] in used],
        "security_flags": analysis["flagged"],
        "verification": state.get("verification", {}),
        "caveats": caveats,
    }
