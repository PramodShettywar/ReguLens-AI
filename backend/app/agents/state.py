"""Shared LangGraph state and the per-run context handed to every agent."""

from __future__ import annotations

import operator
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..llm.providers import LLM, LLMError

Task = Literal["question", "change", "compliance"]


class State(TypedDict, total=False):
    # inputs
    task: Task
    question: str
    history: list[dict[str, str]]
    filters: dict[str, Any]
    old_id: str
    new_id: str
    policy: dict[str, Any]
    # working memory, each key written by one agent and read by later ones
    analysis: dict[str, Any]
    queries: list[str]
    evidence: list[dict[str, Any]]
    strength: float
    retrievals: int
    comparison: dict[str, Any]
    claims: list[dict[str, Any]]
    sufficient: bool
    caveats: list[str]
    findings: list[dict[str, Any]]
    research_rounds: int
    feedback: list[str]
    verification: dict[str, Any]
    output: dict[str, Any]
    failed: str
    # append-only
    trace: Annotated[list[dict[str, Any]], operator.add]


@dataclass
class Context:
    """Runtime resources. Kept out of the state so the state stays serialisable."""

    session: Session
    llm: LLM | None
    label: str
    degraded: list[str] = field(default_factory=list)

    def try_llm(self, call):
        """Run an LLM step; on failure note it and return None so the caller falls back."""
        if self.llm is None:
            return None
        try:
            return call(self.llm)
        except LLMError as exc:
            self.degraded.append(str(exc))
            return None


# ---------------------------------------------------------------- structured LLM outputs
class Understanding(BaseModel):
    intent: Literal["question", "change", "out_of_scope"]
    standalone_question: str
    topics: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)


class Claim(BaseModel):
    text: str
    kind: Literal["answer", "requirement"] = "requirement"
    citations: list[str] = Field(default_factory=list)


class Research(BaseModel):
    sufficient: bool
    claims: list[Claim] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)


class Assessment(BaseModel):
    classification: Literal[
        "Potentially compliant", "Potential gap", "Needs human review", "Insufficient evidence"
    ]
    explanation: str
    citations: list[str] = Field(default_factory=list)
    review: str = ""
