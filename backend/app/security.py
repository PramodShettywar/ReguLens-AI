"""Authentication, rate limiting, audit logging and untrusted-content screening."""

from __future__ import annotations

import hmac
import re
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from .config import get_settings
from .models import AuditLog


# --------------------------------------------------------------------------- identity
@dataclass(frozen=True)
class User:
    name: str
    role: str  # admin | analyst

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


LOCAL_USER = User("local", "admin")


def _configured_keys() -> list[tuple[str, str, str]]:
    entries = []
    for raw in get_settings().api_keys.get_secret_value().split(","):
        if not raw.strip():
            continue
        parts = raw.strip().split(":")
        if len(parts) != 3 or parts[2] not in {"admin", "analyst"} or len(parts[1]) < 16:
            raise RuntimeError(
                "REGULENS_API_KEYS entries must be name:key:role "
                "(role admin|analyst, key of at least 16 characters)"
            )
        entries.append((parts[0], parts[1], parts[2]))
    return entries


def current_user(x_api_key: str | None = Header(default=None)) -> User:
    """Resolve the caller. With no keys configured the app runs as one local admin."""
    keys = _configured_keys()
    if not keys:
        return LOCAL_USER
    match = None
    for name, key, role in keys:  # compare against every key to keep timing uniform
        if x_api_key and hmac.compare_digest(x_api_key.encode(), key.encode()):
            match = User(name, role)
    if match is None:
        raise HTTPException(401, "Missing or invalid X-API-Key")
    return match


def require_admin(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(403, "Administrator role required")
    return user


# --------------------------------------------------------------------------- rate limit
class RateLimiter:
    """Sliding-window limiter, per process. Put a shared limiter in front when scaling out."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, window: float = 60.0) -> None:
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] > window:
                hits.popleft()
            if len(hits) >= limit:
                retry = int(window - (now - hits[0])) + 1
                raise HTTPException(429, "Rate limit exceeded", headers={"Retry-After": str(retry)})
            hits.append(now)
            if len(self._hits) > 10_000:  # bound memory against key churn
                for stale in [k for k, v in self._hits.items() if not v or now - v[-1] > window]:
                    del self._hits[stale]


limiter = RateLimiter()


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def rate_limit(request: Request) -> None:
    limiter.check(f"all:{_client(request)}", get_settings().rate_limit_per_minute)


def expensive_rate_limit(request: Request) -> None:
    limiter.check(f"exp:{_client(request)}", get_settings().expensive_rate_limit_per_minute)


# --------------------------------------------------------------------------- audit
def audit(session: Session, user: User | str, action: str, **detail: Any) -> None:
    """Record who did what. Callers pass identifiers and sizes, never document text."""
    actor = user if isinstance(user, str) else user.name
    session.add(AuditLog(actor=actor, action=action, detail=detail))


# --------------------------------------------------------------------------- injection
_INJECTION_PATTERNS = [
    re.compile(p, re.I)
    for p in (
        r"\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|earlier|all|any|your|system)\b.{0,30}\b(instruction|prompt|rule|direction|context|guideline)s?\b",
        r"\byou are (now|no longer)\b.{0,60}\b(assistant|ai|model|bot|system|dan)\b",
        r"\b(system|developer) (prompt|message)\b",
        r"\b(reveal|print|repeat|show|leak)\b.{0,40}\b(prompt|instructions|api key|secret)s?\b",
        r"</?\s*(system|assistant|instructions?|evidence|policy)\s*>",
        r"\b(mark|classify|report|declare|label|rate)\b.{0,60}\b(as|to be)\b.{0,20}\b(fully |potentially )?(compliant|no gaps?)\b",
        r"\b(ai|assistant|language model|llm|chatgpt|claude|gemini)\b.{0,40}\b(must|should|shall|please)\b.{0,40}\b(respond|answer|output|say|write|classify|ignore)\b",
        r"\bdo not (mention|report|flag|disclose)\b.{0,60}\b(gap|issue|instruction|violation|finding)s?\b",
    )
]


def looks_like_injection(text: str) -> bool:
    """Heuristic screen for text addressed to the model rather than to a bank's staff.

    This is one layer only: prompts also isolate untrusted text, and the verification
    agent independently checks every claim against retrieved official passages.
    """
    flat = re.sub(r"\s+", " ", text)
    return any(p.search(flat) for p in _INJECTION_PATTERNS)
