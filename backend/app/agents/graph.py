"""LangGraph wiring: conditional routing, bounded loops, retries, tracing and persistence."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from functools import lru_cache
from typing import Any

import httpx
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from sqlalchemy.orm import Session

from ..llm.providers import LLMConfig, LLMError, get_llm, load_llm_config
from ..models import AgentRun
from . import nodes
from .state import Context, State

log = logging.getLogger(__name__)
TRANSIENT = (httpx.TransportError, ConnectionError, TimeoutError)


def _agent(name: str, fn: Callable[[State, Runtime[Context]], dict[str, Any]], describe) -> Callable:
    """Wrap an agent with one retry for transient faults, tracing and error capture."""

    def run(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
        start = time.perf_counter()
        attempts, error, update = 0, None, {}
        fallbacks = len(runtime.context.degraded)
        while attempts < 2:
            attempts += 1
            try:
                update = fn(state, runtime)
                error = None
                break
            except TRANSIENT as exc:
                error = f"{type(exc).__name__}: {exc}"
            except Exception as exc:
                log.exception("Agent %s failed", name)
                error = f"{type(exc).__name__} in {name}"
                break
        step = {
            "agent": name,
            "duration_ms": round((time.perf_counter() - start) * 1000),
            "attempts": attempts,
            "summary": error or describe(state | update),
            "status": "error" if error else "ok",
            "llm_fallback": len(runtime.context.degraded) > fallbacks,
        }
        return update | {"trace": [step]} | ({"failed": error} if error else {})

    return run


# ------------------------------------------------------------------ routing
def after_understanding(state: State) -> str:
    if state.get("failed") or state["analysis"]["intent"] == "out_of_scope":
        return "report"
    if state["task"] == "compliance" and not state["analysis"]["statements"]:
        return "report"
    return "change_analysis" if state["task"] == "change" else "retrieval"


def after_retrieval(state: State) -> str:
    if state.get("failed"):
        return "report"
    if state["task"] == "compliance":
        return "compliance_analysis"
    if state["analysis"].get("pair"):
        return "change_analysis"
    if state["strength"] < nodes.threshold():
        return "retrieval" if state["retrievals"] < nodes.MAX_RETRIEVALS else "report"
    return "research"


def after_research(state: State) -> str:
    return "verification" if state.get("sufficient") and not state.get("failed") else "report"


def after_verification(state: State) -> str:
    redo = (
        state["task"] == "question"
        and not state.get("failed")
        and not state.get("comparison")
        and state.get("feedback")
        and state["research_rounds"] < nodes.MAX_RESEARCH_ROUNDS
        and any(c["method"] == "llm" for c in state["claims"])
    )
    return "research" if redo else "report"


def _fail_to_report(state: State) -> str:
    return "report" if state.get("failed") else "verification"


@lru_cache
def build_graph():
    g = StateGraph(State, context_schema=Context)
    agents: dict[str, tuple[Callable, Callable[[Any], str]]] = {
        "query_understanding": (
            nodes.understand,
            lambda s: (
                f"intent={s['analysis']['intent']}; topics={', '.join(s['analysis']['topics']) or 'none'}"
            ),
        ),
        "retrieval": (
            nodes.retrieve,
            lambda s: (
                f"{len(s['evidence'])} passages, evidence strength {s['strength']:.2f}"
                + (" (broadened query)" if s["retrievals"] > 1 else "")
            ),
        ),
        "research": (
            nodes.research,
            lambda s: f"{len(s['claims'])} cited claims drafted (round {s['research_rounds']})",
        ),
        "change_analysis": (
            nodes.analyse_change,
            lambda s: ", ".join(f"{v} {k}" for k, v in s["comparison"]["counts"].items()),
        ),
        "compliance_analysis": (
            nodes.analyse_compliance,
            lambda s: f"{len(s['findings'])} findings",
        ),
        "verification": (
            nodes.verify,
            lambda s: (
                f"{s['verification']['claims_supported']}/{s['verification']['claims_checked']} supported, "
                f"{s['verification']['invalid_citations']} invalid citations"
            ),
        ),
        "report": (nodes.report, lambda s: f"status={s['output']['status']}"),
    }
    for name, (fn, describe) in agents.items():
        g.add_node(name, _agent(name, fn, describe))
    g.add_edge(START, "query_understanding")
    g.add_conditional_edges(
        "query_understanding", after_understanding, ["retrieval", "change_analysis", "report"]
    )
    g.add_conditional_edges(
        "retrieval",
        after_retrieval,
        ["retrieval", "research", "change_analysis", "compliance_analysis", "report"],
    )
    g.add_conditional_edges("research", after_research, ["verification", "report"])
    g.add_conditional_edges("change_analysis", _fail_to_report, ["verification", "report"])
    g.add_conditional_edges("compliance_analysis", _fail_to_report, ["verification", "report"])
    g.add_conditional_edges("verification", after_verification, ["research", "report"])
    g.add_edge("report", END)
    return g.compile()


def run_graph(
    session: Session, inputs: State, owner: str, llm_config: LLMConfig | None = None
) -> dict[str, Any]:
    """Execute the workflow and persist its trace. Returns output plus run metadata."""
    config = llm_config or load_llm_config(session)
    degraded: list[str] = []
    try:
        llm = get_llm(config)
    except LLMError as exc:
        llm = None
        degraded.append(str(exc))
    label = (
        config.label
        if llm or config.provider == "demo"
        else f"{config.label} unavailable; extractive fallback"
    )
    context = Context(session=session, llm=llm, label=label, degraded=degraded)
    start = time.perf_counter()
    final = build_graph().invoke(inputs, context=context, config={"recursion_limit": 20})
    elapsed = round((time.perf_counter() - start) * 1000)
    output = final["output"]
    run = AgentRun(
        owner=owner,
        task=inputs["task"],
        provider=label[:80],
        status=output["status"][:16] if output["status"] != "insufficient_evidence" else "insufficient",
        duration_ms=elapsed,
        steps=final["trace"],
    )
    session.add(run)
    session.flush()
    return output | {"run_id": run.id, "trace": final["trace"], "duration_ms": elapsed}
