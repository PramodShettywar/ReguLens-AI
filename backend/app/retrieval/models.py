"""Local ONNX models: MiniLM sentence embeddings and an MS MARCO cross-encoder."""

from __future__ import annotations

import hashlib
import io
import logging
import re
import tarfile
import threading
import zlib
from functools import lru_cache
from pathlib import Path
from typing import Protocol

import httpx
import numpy as np

from ..config import get_settings

log = logging.getLogger(__name__)

# all-MiniLM-L6-v2 (Apache-2.0), ONNX export published by the Chroma project.
MINILM_URL = "https://chroma-onnx-models.s3.amazonaws.com/all-MiniLM-L6-v2/onnx.tar.gz"
MINILM_SHA256 = "913d7300ceae3b2dbc2c50d1de4baacab4be7b9380491c27fab7418616a16ec3"
# cross-encoder/ms-marco-MiniLM-L-6-v2 (Apache-2.0), quantised ONNX export.
RERANK_BASE = "https://huggingface.co/Xenova/ms-marco-MiniLM-L-6-v2/resolve/main/"
RERANK_FILES = {"model.onnx": "onnx/model_quantized.onnx", "tokenizer.json": "tokenizer.json"}


class Embedder(Protocol):
    name: str
    dim: int

    def embed(self, texts: list[str]) -> np.ndarray: ...


def _session(path: Path):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.log_severity_level = 3
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def _model_inputs(session, encodings) -> dict[str, np.ndarray]:
    candidates = {
        "input_ids": np.array([e.ids for e in encodings], dtype=np.int64),
        "attention_mask": np.array([e.attention_mask for e in encodings], dtype=np.int64),
        "token_type_ids": np.array([e.type_ids for e in encodings], dtype=np.int64),
    }
    wanted = {i.name for i in session.get_inputs()}
    return {k: v for k, v in candidates.items() if k in wanted}


class MiniLMEmbedder:
    name = "all-MiniLM-L6-v2"
    dim = 384

    def __init__(self) -> None:
        from tokenizers import Tokenizer

        folder = get_settings().subdir("models") / "all-MiniLM-L6-v2"
        if not (folder / "model.onnx").exists():
            self._download(folder)
        self._tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self._tokenizer.enable_truncation(max_length=256)
        self._tokenizer.enable_padding()
        self._model = _session(folder / "model.onnx")

    @staticmethod
    def _download(folder: Path) -> None:
        log.info("Downloading embedding model (~80 MB)")
        resp = httpx.get(MINILM_URL, timeout=300, follow_redirects=True)
        resp.raise_for_status()
        if hashlib.sha256(resp.content).hexdigest() != MINILM_SHA256:
            raise RuntimeError("Embedding model checksum mismatch")
        folder.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(resp.content)) as tar:
            # model.onnx is written last: its presence marks a complete download.
            for name in ("tokenizer.json", "model.onnx"):
                source = tar.extractfile(f"onnx/{name}")
                assert source is not None
                temp = folder / f"{name}.part"
                temp.write_bytes(source.read())
                temp.rename(folder / name)

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))  # similar lengths batch well
        for start in range(0, len(order), 32):
            idx = order[start : start + 32]
            encodings = self._tokenizer.encode_batch([texts[i] for i in idx])
            hidden = self._model.run(None, _model_inputs(self._model, encodings))[0]
            mask = np.array([e.attention_mask for e in encodings], dtype=np.float32)[..., None]
            pooled = (hidden * mask).sum(1) / np.clip(mask.sum(1), 1e-9, None)
            out[idx] = pooled / np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9, None)
        return out


class HashingEmbedder:
    """Deterministic bag-of-words hashing vectors. For offline tests, not for quality."""

    name = "hashing-384"
    dim = 384

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            for token in tokenize(text):
                out[row, zlib.crc32(token.encode()) % self.dim] += 1.0
        return out / np.clip(np.linalg.norm(out, axis=1, keepdims=True), 1e-9, None)


class CrossEncoder:
    name = "ms-marco-MiniLM-L-6-v2"

    def __init__(self) -> None:
        from tokenizers import Tokenizer

        folder = get_settings().subdir("models") / self.name
        if not (folder / "model.onnx").exists():
            folder.mkdir(parents=True, exist_ok=True)
            for name in ("tokenizer.json", "model.onnx"):
                resp = httpx.get(RERANK_BASE + RERANK_FILES[name], timeout=120, follow_redirects=True)
                resp.raise_for_status()
                temp = folder / f"{name}.part"
                temp.write_bytes(resp.content)
                temp.rename(folder / name)
        self._tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self._tokenizer.enable_truncation(max_length=384)
        self._tokenizer.enable_padding()
        self._model = _session(folder / "model.onnx")

    def score(self, query: str, passages: list[str]) -> np.ndarray:
        """Relevance probability in 0..1 for each passage."""
        if not passages:
            return np.zeros(0, dtype=np.float32)
        logits = []
        for start in range(0, len(passages), 16):
            encodings = self._tokenizer.encode_batch([(query, p) for p in passages[start : start + 16]])
            logits.append(self._model.run(None, _model_inputs(self._model, encodings))[0][:, 0])
        return 1.0 / (1.0 + np.exp(-np.concatenate(logits)))


STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "being",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "may",
        "me",
        "my",
        "of",
        "on",
        "or",
        "our",
        "shall",
        "she",
        "he",
        "should",
        "so",
        "such",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "to",
        "under",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "whom",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
        "about",
        "any",
        "all",
        "not",
        "no",
        "per",
        "via",
        "also",
        "other",
        "must",
        "within",
        "upon",
        "rbi",
        "reserve",
        "bank",
        "india",
        "tell",
        "explain",
        "please",
        "need",
        "needs",
        "want",
        "know",
        "say",
        "says",
    ]
)


def _stem(token: str) -> str:
    for suffix, keep in (
        ("ations", 4),
        ("ation", 4),
        ("ings", 4),
        ("ing", 4),
        ("ies", 3),
        ("ed", 4),
        ("es", 4),
        ("s", 3),
    ):
        if token.endswith(suffix) and len(token) - len(suffix) >= keep and not token.endswith("ss"):
            return token[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return token


def tokenize(text: str) -> list[str]:
    """Lower-cased, lightly stemmed content words; hyphenated terms are also split."""
    tokens: list[str] = []
    for raw in re.findall(r"[a-z0-9]+(?:[-./][a-z0-9]+)*", text.lower()):
        parts = [raw] if raw.isalnum() else [raw, *re.split(r"[-./]", raw)]
        tokens += [_stem(p) for p in parts if p and p not in STOPWORDS]
    return tokens


_lock = threading.Lock()


@lru_cache
def _load_embedder() -> Embedder:
    return HashingEmbedder() if get_settings().embedding_backend == "hashing" else MiniLMEmbedder()


def get_embedder() -> Embedder:
    with _lock:
        return _load_embedder()


_reranker: CrossEncoder | None = None
_reranker_failed: str | None = None


def get_reranker() -> CrossEncoder | None:
    """The cross-encoder, or None when disabled or unavailable (callers then use features)."""
    global _reranker, _reranker_failed
    if get_settings().reranker_backend != "cross-encoder" or _reranker_failed:
        return None
    with _lock:
        if _reranker is None and not _reranker_failed:
            try:
                _reranker = CrossEncoder()
            except (httpx.HTTPError, OSError, RuntimeError) as exc:
                _reranker_failed = f"{type(exc).__name__}: {exc}"
                log.warning("Cross-encoder unavailable, using feature reranker: %s", exc)
    return _reranker


def reranker_status() -> dict[str, str | None]:
    configured = get_settings().reranker_backend
    if configured == "none":
        return {"active": "none", "error": None}
    active = CrossEncoder.name if get_reranker() else "feature (term coverage + cosine)"
    return {"active": active, "error": _reranker_failed}
