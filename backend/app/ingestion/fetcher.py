"""Polite HTTP fetcher restricted to an allowlist of official hosts."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from ..config import get_settings

log = logging.getLogger(__name__)


class FetchError(Exception):
    pass


class SourceRefused(FetchError):
    """The site is refusing automated requests. Stop: never retry around it."""


REFUSALS = {401, 403, 418, 429}
_CHALLENGE = re.compile(
    rb"whether you are a human|verify you are (?:a )?human|your support ID is|<title>\s*Just a moment", re.I
)


def is_challenge(content: bytes) -> bool:
    """True for a bot check served with status 200, which must never be indexed as a document."""
    return len(content) < 200_000 and bool(_CHALLENGE.search(content))


def _refusal_detail(resp: httpx.Response) -> str:
    """What the site said, kept in the run record so an operator can act on the real reason."""
    said = " ".join(BeautifulSoup(resp.content[:20_000], "lxml").get_text(" ").split())[:300]
    retry_after = resp.headers.get("retry-after")
    return f"Site said: {said or '(empty response)'}" + (
        f" Retry-After: {retry_after}" if retry_after else ""
    )


@dataclass
class Fetched:
    requested_url: str
    final_url: str
    content: bytes
    content_type: str
    retrieved_at: datetime = field(default_factory=lambda: datetime.now(UTC))


def _archive_dir() -> Path:
    return get_settings().subdir("archive")


def _read_index() -> dict[str, dict[str, str]]:
    path = _archive_dir() / "index.json"
    return json.loads(path.read_text("utf-8")) if path.exists() else {}


def archive(item: Fetched) -> None:
    """Keep every response so the corpus can be rebuilt without asking the source again."""
    digest = hashlib.sha256(item.content).hexdigest()
    (_archive_dir() / digest).write_bytes(item.content)
    index = _read_index()
    index[item.requested_url] = {
        "sha256": digest,
        "final_url": item.final_url,
        "content_type": item.content_type,
        "retrieved_at": item.retrieved_at.isoformat(),
    }
    temporary = _archive_dir() / "index.json.tmp"
    temporary.write_text(json.dumps(index, indent=1, sort_keys=True), "utf-8")
    temporary.replace(_archive_dir() / "index.json")


def import_page(url: str, content: bytes) -> None:
    """Archive a page that a person saved from their own browser."""
    if is_challenge(content):
        raise FetchError("The saved file is a verification page, not the document")
    kind = "application/pdf" if content.startswith(b"%PDF") else "text/html"
    archive(Fetched(url, url, content, kind))


class ArchiveFetcher:
    """Replays archived responses, with their original retrieval dates. Never uses the network."""

    def __init__(self) -> None:
        self._index = _read_index()

    def __contains__(self, url: str) -> bool:
        return url in self._index

    def close(self) -> None:
        pass

    def fetch(self, url: str) -> Fetched:
        entry = self._index.get(url)
        if entry is None:
            raise FetchError(f"Not in the local archive: {url}")
        content = (_archive_dir() / entry["sha256"]).read_bytes()
        if hashlib.sha256(content).hexdigest() != entry["sha256"]:
            raise FetchError(f"The archived copy is corrupt: {url}")
        return Fetched(
            url,
            entry["final_url"],
            content,
            entry["content_type"],
            datetime.fromisoformat(entry["retrieved_at"]),
        )


class Fetcher:
    """Sequential fetcher: host allowlist, robots.txt, fixed delay, size cap, few retries."""

    MAX_REDIRECTS = 5

    def __init__(self, client: httpx.Client | None = None, delay: float | None = None) -> None:
        self.settings = get_settings()
        self.delay = self.settings.fetch_delay_seconds if delay is None else delay
        self._client = client or httpx.Client(
            timeout=self.settings.fetch_timeout_seconds,
            headers={"User-Agent": self.settings.user_agent},
            follow_redirects=False,
        )
        self._last = 0.0
        self._refused: str | None = None
        self._robots: dict[str, RobotFileParser | None] = {}
        self._lock = threading.Lock()

    def close(self) -> None:
        self._client.close()

    def check_url(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.port not in (None, 443) or parts.username:
            raise FetchError(f"Only plain https URLs are allowed: {url}")
        if (parts.hostname or "").lower() not in self.settings.source_hosts:
            raise FetchError(f"Host is not an approved official source: {parts.hostname}")

    def _get(self, url: str) -> httpx.Response:
        with self._lock:
            wait = self.delay - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
        limit = self.settings.fetch_max_mb * 1024 * 1024
        with self._client.stream("GET", url) as resp:
            body = bytearray()
            for part in resp.iter_bytes():
                body += part
                if len(body) > limit:
                    raise FetchError(f"Response exceeds {self.settings.fetch_max_mb} MB: {url}")
            headers = {
                k: v
                for k, v in resp.headers.items()
                if k.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
            }
            return httpx.Response(
                resp.status_code, headers=headers, content=bytes(body), request=resp.request
            )

    def _robots_allows(self, url: str) -> bool:
        parts = urlsplit(url)
        host = parts.netloc
        if host not in self._robots:
            parser: RobotFileParser | None = None
            try:
                resp = self._get(f"https://{host}/robots.txt")
                if resp.status_code == 200 and "html" not in resp.headers.get("content-type", ""):
                    parser = RobotFileParser()
                    parser.parse(resp.text.splitlines())
            except httpx.HTTPError as exc:
                raise FetchError(f"Could not read robots.txt for {host}: {exc}") from exc
            self._robots[host] = parser
        parser = self._robots[host]
        return parser is None or parser.can_fetch(self.settings.user_agent, url)

    def fetch(self, url: str, retries: int = 2) -> Fetched:
        if self._refused:
            raise SourceRefused(f"Not requested: earlier {self._refused}")
        current = url
        for _ in range(self.MAX_REDIRECTS + 1):
            self.check_url(current)  # re-checked per hop so redirects cannot leave the allowlist
            if not self._robots_allows(current):
                raise FetchError(f"robots.txt disallows {current}")
            resp = self._with_retry(current, retries)
            if resp.is_redirect:
                current = urljoin(current, resp.headers["location"])
                continue
            challenged = is_challenge(resp.content)
            if challenged or resp.status_code in REFUSALS:
                reason = "human-verification page" if challenged else f"HTTP {resp.status_code}"
                self._refused = f"{reason} from {urlsplit(current).hostname}"
                raise SourceRefused(
                    f"{self._refused}: the site is refusing requests, so the run stopped. "
                    f"{_refusal_detail(resp)}"
                )
            if resp.status_code != 200:
                raise FetchError(f"HTTP {resp.status_code} for {current}")
            fetched = Fetched(url, current, resp.content, resp.headers.get("content-type", ""))
            archive(fetched)
            return fetched
        raise FetchError(f"Too many redirects: {url}")

    def _with_retry(self, url: str, retries: int) -> httpx.Response:
        for attempt in range(retries + 1):
            try:
                resp = self._get(url)
                if resp.status_code < 500:
                    return resp
                error: Exception = FetchError(f"HTTP {resp.status_code} for {url}")
            except httpx.TransportError as exc:
                error = FetchError(f"{type(exc).__name__} for {url}: {exc}")
            if attempt < retries:
                log.warning("Retrying %s after: %s", url, error)
                time.sleep(max(self.delay, 1.0) * 2**attempt)
        raise error
