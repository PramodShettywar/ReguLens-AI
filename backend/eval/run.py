"""Evaluate retrieval, answers, verification and extraction on the ingested corpus.

    python -m eval.run --split dev      # for tuning
    python -m eval.run --split test     # for reporting

Every number in the report is computed here from the current database; none is typed in.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import time
from pathlib import Path
from typing import Any

import yaml
from bs4 import BeautifulSoup
from sqlalchemy import func, select
from sqlalchemy.orm import Session, undefer

from app.agents.graph import run_graph
from app.agents.nodes import threshold
from app.config import get_settings
from app.db import session_scope
from app.ingestion.extract import extract, html_root
from app.llm.providers import LLMConfig, load_llm_config
from app.models import Chunk, Document
from app.retrieval.models import get_embedder, get_reranker
from app.retrieval.search import RetrievalConfig, SearchFilters, search
from app.services.gap import COMPLIANT, GAP, INSUFFICIENT, REVIEW
from app.services.verify import verify_claim

from .metrics import (
    contains,
    mean,
    ndcg_at_k,
    normalise,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
    token_f1,
)

HERE = Path(__file__).parent
KS = (1, 3, 5, 10)
CONFIGS = {
    "keyword (BM25)": RetrievalConfig(mode="keyword", rerank=False, top_k=10, max_per_document=10),
    "dense (MiniLM)": RetrievalConfig(mode="dense", rerank=False, top_k=10, max_per_document=10),
    "hybrid": RetrievalConfig(mode="hybrid", rerank=False, top_k=10, max_per_document=10),
    "hybrid + reranker": RetrievalConfig(mode="hybrid", rerank=True, top_k=10, max_per_document=10),
}


def load_questions(split: str | None = None) -> list[dict[str, Any]]:
    items = yaml.safe_load((HERE / "questions.yaml").read_text("utf-8"))["questions"]
    return [q for q in items if split in (None, "all", q["split"])]


def filters_for(q: dict[str, Any]) -> SearchFilters:
    return SearchFilters(**q.get("filters", {}))


def expected_ids(session: Session, q: dict[str, Any]) -> set[str]:
    rows = session.scalars(
        select(Document).where(Document.origin == "official", Document.family_key.in_(q["families"]))
    )
    if q.get("filters", {}).get("include_superseded"):
        return {d.id for d in rows}
    return {d.id for d in rows if d.is_current}


def matched(q: dict[str, Any], document_id: str, text: str, wanted: set[str]) -> set[int]:
    """Indexes of the expected passages this text contains, from an expected document only."""
    if document_id not in wanted:
        return set()
    return {i for i, phrase in enumerate(q["passages"]) if contains(text, phrase)}


# ------------------------------------------------------------------------ dataset
def check_dataset(session: Session, questions: list[dict[str, Any]]) -> list[str]:
    """Every expected passage must really exist in an indexed chunk of an expected document."""
    problems = []
    for q in questions:
        if q["type"] == "out_of_kb":
            continue
        wanted = expected_ids(session, q)
        if not wanted:
            problems.append(f"{q['id']}: no eligible document for {q['families']}")
            continue
        texts = list(session.scalars(select(Chunk.text).where(Chunk.document_id.in_(wanted))))
        for phrase in q["passages"]:
            if not any(contains(t, phrase) for t in texts):
                problems.append(f"{q['id']}: passage not found in corpus: {phrase!r}")
    return problems


# ------------------------------------------------------------------------ retrieval
def evaluate_retrieval(session: Session, questions: list[dict[str, Any]]) -> dict[str, Any]:
    scored = [q for q in questions if q["type"] in {"lookup", "paraphrase"}]
    out: dict[str, Any] = {}
    for name, config in CONFIGS.items():
        rows, times = [], []
        for q in scored:
            wanted = expected_ids(session, q)
            start = time.perf_counter()
            hits = search(session, q["question"], filters_for(q), config)
            times.append(time.perf_counter() - start)
            found = [matched(q, h.document_id, h.text, wanted) for h in hits]
            relevant = [bool(f) for f in found]
            n = len(q["passages"])
            rows.append(
                {
                    **{f"precision@{k}": precision_at_k(relevant, k) for k in KS},
                    **{f"recall@{k}": recall_at_k(found, n, k) for k in KS},
                    "document_precision@5": precision_at_k([h.document_id in wanted for h in hits], 5),
                    "mrr@10": reciprocal_rank(relevant),
                    "ndcg@10": ndcg_at_k(found, n, 10),
                }
            )
        out[name] = {
            "questions": len(rows),
            **{m: mean(r[m] for r in rows) for m in rows[0]},
            "median_latency_ms": round(statistics.median(times) * 1000),
        }
    return out


# ------------------------------------------------------------------------ answers
def ask(session: Session, q: dict[str, Any], llm: LLMConfig) -> dict[str, Any]:
    """Run the real LangGraph workflow, replaying earlier turns for follow-up questions."""
    history: list[dict[str, str]] = []
    for earlier in q.get("history", []):
        out = run_graph(session, {"task": "question", "question": earlier, "history": history}, "eval", llm)
        history += [
            {"role": "user", "content": earlier, "standalone": out["standalone_question"] or earlier},
            {"role": "assistant", "content": out["answer"]},
        ]
    return run_graph(
        session,
        {
            "task": "question",
            "question": q["question"],
            "history": history,
            "filters": filters_for(q).model_dump(),
        },
        "eval",
        llm,
    )


def evaluate_answers(session: Session, questions: list[dict[str, Any]], llm: LLMConfig) -> dict[str, Any]:
    embedder = get_embedder()
    source_text = {
        d.id: normalise(" ".join(b["text"] for b in d.blocks))
        for d in session.scalars(
            select(Document).where(Document.origin == "official").options(undefer(Document.blocks))
        )
    }
    records = []
    for q in questions:
        if q["type"] == "change":
            continue
        out = ask(session, q, llm)
        record: dict[str, Any] = {
            "id": q["id"],
            "type": q["type"],
            "status": out["status"],
            "strength": out.get("evidence_strength"),
            "duration_ms": out["duration_ms"],
        }
        if q["type"] != "out_of_kb" and out["status"] == "answered":
            wanted = expected_ids(session, q)
            cited = {c["id"]: c for c in out["citations"]}
            pairs = [(c, cited.get(i)) for c in out["claims"] for i in c["citations"]]
            claims = out["claims"]
            quoted = [normalise(c["text"]) for c in claims]
            answer = " ".join(c["text"] for c in claims)
            vectors = embedder.embed([q["question"], answer])
            record |= {
                "claims": len(claims),
                # A citation is accurate when it points at an expected document...
                "citation_document": [bool(c) and c["document_id"] in wanted for _, c in pairs],
                # ...and exact when the cited passage holds an expected passage.
                "citation_passage": [
                    bool(c) and bool(matched(q, c["document_id"], c["text"], wanted)) for _, c in pairs
                ],
                # Cited text is re-read from the stored document, not taken from the answer.
                "citation_resolves": [
                    bool(c) and normalise(c["text"]) in source_text[c["document_id"]] for _, c in pairs
                ],
                "verbatim": [
                    any(c and t in source_text[c["document_id"]] for c in map(cited.get, claim["citations"]))
                    for claim, t in zip(claims, quoted, strict=True)
                ],
                "facts_found": [contains(answer, p) for p in q["passages"]],
                "first_claim_correct": any(contains(claims[0]["text"], p) for p in q["passages"]),
                "relevance_cosine": round(float(vectors[0] @ vectors[1]), 3),
                "removed": out["unsupported_removed"],
            }
        records.append(record)

    inside = [r for r in records if r["type"] != "out_of_kb"]
    outside = [r for r in records if r["type"] == "out_of_kb"]
    answered = [r for r in inside if r["status"] == "answered"]

    def pooled(key: str) -> float | None:
        return mean(v for r in answered for v in r[key])

    return {
        "summary": {
            "questions_with_an_answer": len(inside),
            "answered": len(answered),
            "wrongly_refused": len(inside) - len(answered),
            "claims": sum(r["claims"] for r in answered),
            "citation_accuracy_document": pooled("citation_document"),
            "citation_accuracy_passage": pooled("citation_passage"),
            "citation_resolves_to_source": pooled("citation_resolves"),
            "faithfulness_verbatim": pooled("verbatim"),
            "unsupported_claim_rate": round(1 - v, 3) if (v := pooled("verbatim")) is not None else None,
            "answer_contains_expected_passage": mean(
                any(r["facts_found"]) if r["status"] == "answered" else 0.0 for r in inside
            ),
            "first_statement_correct": mean(
                r["first_claim_correct"] if r["status"] == "answered" else 0.0 for r in inside
            ),
            "answer_relevance_cosine": mean(r["relevance_cosine"] for r in answered),
            "out_of_kb_questions": len(outside),
            "out_of_kb_refused": mean(r["status"] == "insufficient_evidence" for r in outside),
            "median_latency_ms": round(statistics.median(r["duration_ms"] for r in records)),
        },
        "records": records,
    }


# ------------------------------------------------------------------------ verifier
def _swap_number(text: str) -> str | None:
    found = re.search(r"(?<![\d.(])\b(\d{1,3})\b(?=\s*(?:days?|years?|months?|hours?|per cent|%))", text)
    if not found:
        return None
    return text[: found.start()] + str(int(found.group()) + 7) + text[found.end() :]


def _negate(text: str) -> str | None:
    changed = re.sub(r"\bshall not\b", "shall", text, count=1)
    if changed == text:
        changed = re.sub(r"\bshall\b(?! not)", "shall not", text, count=1)
    return changed if changed != text else None


def evaluate_verifier(session: Session, limit: int = 100) -> dict[str, Any]:
    """Feed the verifier true statements and deliberately corrupted ones from the corpus."""
    rng = random.Random(7)
    chunks = list(
        session.scalars(
            select(Chunk)
            .join(Document)
            .where(Document.origin == "official", Document.is_current.is_(True))
            .order_by(Chunk.id)
        )
    )
    rng.shuffle(chunks)
    tallies: dict[str, list[bool]] = {
        k: []
        for k in ("true_accepted", "changed_figure_rejected", "negated_rejected", "wrong_source_rejected")
    }
    for i, chunk in enumerate(chunks):
        if all(len(v) >= limit for v in tallies.values()):
            break
        sentences = [
            s
            for s in re.split(r"(?<=[.;])\s+|\n", chunk.text)
            if 10 <= len(s.split()) <= 60 and re.search(r"\bshall\b", s)
        ]
        if not sentences:
            continue

        def record(key: str, claim: str | None, source: str, expect: bool) -> None:
            if claim and len(tallies[key]) < limit:
                tallies[key].append(verify_claim(claim, [source]).supported == expect)

        sentence = rng.choice(sentences)
        record("true_accepted", sentence, chunk.text, True)
        other = chunks[(i + len(chunks) // 2) % len(chunks)]
        if other.document_id != chunk.document_id and not contains(other.text, sentence):
            record("wrong_source_rejected", sentence, other.text, False)
        changed = next((c for s in sentences if (c := _swap_number(s))), None)
        for key, candidate in (("changed_figure_rejected", changed), ("negated_rejected", _negate(sentence))):
            if candidate and not contains(chunk.text, candidate):
                record(key, candidate, chunk.text, False)
    return {k: {"cases": len(v), "rate": mean(v)} for k, v in tallies.items()}


# ------------------------------------------------------------------------ gap analysis
LABELS = {"compliant": COMPLIANT, "gap": GAP, "review": REVIEW, "none": INSUFFICIENT}


def evaluate_gaps(session: Session, llm: LLMConfig) -> dict[str, Any]:
    """Run compliance analysis on the sample policies and compare with the expected labels."""
    rows = []
    spec = yaml.safe_load((HERE / "policies.yaml").read_text("utf-8"))["policies"]
    for policy in spec:
        data = (HERE.parents[1] / "samples" / policy["file"]).read_bytes()
        blocks = extract(data, "txt").as_dicts()
        out = run_graph(
            session,
            {
                "task": "compliance",
                "policy": {"title": policy["file"], "document_id": "eval", "blocks": blocks},
                "filters": {},
            },
            "eval",
            llm,
        )
        for expected in policy["statements"]:
            finding = next(
                (f for f in out["findings"] if contains(f["statement"], expected["contains"])), None
            )
            got = finding["classification"] if finding else "statement not extracted"
            accept = [LABELS[a] for a in expected["accept"]]
            rows.append(
                {
                    "statement": expected["contains"],
                    "expected": accept,
                    "got": got,
                    "ok": got in accept,
                    "provision": finding["provision"][:300] if finding else "",
                }
            )
    gaps = [r for r in rows if r["expected"] == [GAP]]
    flagged = [r for r in rows if r["got"] == GAP]
    return {
        "statements": len(rows),
        "acceptable_label": mean(r["ok"] for r in rows),
        "planted_gaps": len(gaps),
        "planted_gaps_found": mean(r["got"] == GAP for r in gaps),
        "gap_precision": mean(GAP in r["expected"] for r in flagged),
        "gaps_wrongly_called_compliant": sum(r["got"] == COMPLIANT for r in gaps),
        "rows": rows,
    }


# ------------------------------------------------------------------------ extraction
def evaluate_extraction(session: Session) -> dict[str, Any]:
    """Compare stored text with an independent, structure-free reading of the same original.

    The baseline is every word in the page's content area. Low recall would mean the
    structured extractor lost text; low precision would mean it invented or repeated some.
    """
    root = get_settings().data_dir
    rows = []
    docs = session.scalars(
        select(Document).where(Document.origin == "official").options(undefer(Document.blocks))
    ).all()
    for doc in docs:
        if doc.file_format != "html":
            continue
        soup = BeautifulSoup((root / doc.raw_path).read_bytes(), "lxml")
        for tag in soup(["script", "style"]):
            tag.decompose()
        scores = token_f1(" ".join(b["text"] for b in doc.blocks), html_root(soup).get_text(" "))
        rows.append({"title": doc.title, **{k: round(v, 3) for k, v in scores.items()}})
    return {
        "documents": len(docs),
        "with_title": sum(bool(d.title) for d in docs),
        "with_publication_date": sum(bool(d.publication_date) for d in docs),
        "with_reference_number": sum(bool(d.reference_number) for d in docs),
        "with_effective_date": sum(bool(d.effective_date) for d in docs),
        "word_precision_against_page": mean(r["precision"] for r in rows),
        "word_recall_against_page": mean(r["recall"] for r in rows),
        "lowest_recall": sorted(rows, key=lambda r: r["recall"])[:3],
    }


def calibration(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Trade-off between wrongly refusing and wrongly answering, per evidence threshold."""
    inside = [r["strength"] for r in records if r["type"] != "out_of_kb"]
    outside = [r["strength"] for r in records if r["type"] == "out_of_kb"]
    return [
        {
            "threshold": t / 100,
            "in_kb_answered": mean(s >= t / 100 for s in inside),
            "out_of_kb_refused": mean(s < t / 100 for s in outside),
        }
        for t in range(10, 100, 10)
    ]


# ------------------------------------------------------------------------ report
def _table(rows: dict[str, dict[str, Any]], columns: list[str]) -> str:
    lines = ["| | " + " | ".join(columns) + " |", "|---" * (len(columns) + 1) + "|"]
    lines += [f"| {n} | " + " | ".join(str(r[c]) for c in columns) + " |" for n, r in rows.items()]
    return "\n".join(lines)


def to_markdown(r: dict[str, Any]) -> str:
    columns = [
        "precision@1", "precision@5", "recall@1", "recall@5", "recall@10",
        "mrr@10", "ndcg@10", "document_precision@5", "median_latency_ms",
    ]  # fmt: skip
    flat = "\n".join(f"| {k.replace('_', ' ')} | {v} |" for k, v in r["answers"]["summary"].items())
    verifier = "\n".join(
        f"| {k.replace('_', ' ')} | {v['cases']} | {v['rate']} |" for k, v in r["verifier"].items()
    )
    extraction = "\n".join(
        f"| {k.replace('_', ' ')} | {v} |" for k, v in r["extraction"].items() if k != "lowest_recall"
    )
    gaps = "\n".join(f"| {k.replace('_', ' ')} | {v} |" for k, v in r["gap_analysis"].items() if k != "rows")
    return (
        f"# Evaluation results: {r['split']} split\n\n"
        f"Generated by `python -m eval.run --split {r['split']}` on {r['corpus']['documents']} official "
        f"documents and {r['corpus']['passages']} passages. Answer mode: **{r['mode']}**. "
        f"Embedder: `{r['embedder']}`. Reranker: `{r['reranker']}`. "
        f"Evidence threshold: {r['threshold']}.\n\n"
        f"## Retrieval\n\n{r['retrieval']['hybrid']['questions']} questions.\n\n"
        f"{_table(r['retrieval'], columns)}\n\n"
        f"## Answers (full LangGraph workflow)\n\n| Metric | Value |\n|---|---|\n{flat}\n\n"
        f"## Verifier under attack\n\n| Check | Cases | Rate |\n|---|---|---|\n{verifier}\n\n"
        f"## Gap analysis on the sample policies\n\n| Measure | Value |\n|---|---|\n{gaps}\n\n"
        f"## Extraction\n\n| Measure | Value |\n|---|---|\n{extraction}\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument("--provider", help="use this LLM provider instead of the configured one")
    parser.add_argument("--check", action="store_true", help="only validate the dataset")
    args = parser.parse_args()
    questions = load_questions(args.split)
    with session_scope() as session:
        if problems := check_dataset(session, questions):
            raise SystemExit("Dataset does not match the corpus:\n" + "\n".join(problems))
        if args.check:
            print(f"{len(questions)} questions match the corpus")
            return
        llm = LLMConfig(provider=args.provider) if args.provider else load_llm_config(session)
        reranker = get_reranker()
        answers = evaluate_answers(session, questions, llm)
        result = {
            "split": args.split,
            "mode": llm.label,
            "embedder": get_embedder().name,
            "reranker": getattr(reranker, "name", "feature") if reranker else "feature",
            "threshold": threshold(),
            "corpus": {
                "documents": session.scalar(select(func.count(Document.id)).filter_by(origin="official")),
                "passages": session.scalar(
                    select(func.count(Chunk.id)).join(Document).where(Document.origin == "official")
                ),
            },
            "retrieval": evaluate_retrieval(session, questions),
            "answers": answers,
            "verifier": evaluate_verifier(session),
            "gap_analysis": evaluate_gaps(session, llm),
            "extraction": evaluate_extraction(session),
            "calibration": calibration(answers["records"]),
        }
    folder = HERE / "results"
    folder.mkdir(exist_ok=True)
    (folder / f"{args.split}.json").write_text(json.dumps(result, indent=2), "utf-8")
    markdown = to_markdown(result)
    (folder / f"{args.split}.md").write_text(markdown, "utf-8")
    print(markdown)


if __name__ == "__main__":
    main()
