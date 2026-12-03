"""Embedding providers: Ollama (/api/embed) with a deterministic local fallback.

Vectors from different providers have different sizes; cosine() returns 0 for a
size mismatch, and retrieval also scores keyword overlap, so mixing degrades
gracefully instead of failing.
"""

import hashlib
import time
from typing import List, Optional

import httpx

from app.config import settings

HASH_DIM = 384


def _hash_vector(text: str, dim: int = HASH_DIM) -> List[float]:
    """Deterministic bag-of-words hashing vector (matches words, not meaning)."""
    vec = [0.0] * dim
    for tok in text.lower().replace("_", " ").split():
        idx = int.from_bytes(hashlib.sha256(tok.encode("utf-8")).digest()[:4], "big") % dim
        vec[idx] += 1.0
    norm = sum(v * v for v in vec) ** 0.5
    return [v / norm for v in vec] if norm > 0 else vec


def cosine(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return 0.0 if na == 0 or nb == 0 else dot / (na * nb)


class EmbeddingProvider:
    _RETRY_AFTER_S = 300

    def __init__(self, provider: str):
        self.provider = provider
        self._ollama_down_until = 0.0

    def embed(self, text: str) -> List[float]:
        if self.provider in ("ollama", "auto") and time.time() >= self._ollama_down_until:
            vec = self._embed_ollama(text)
            if vec is not None:
                return vec
            self._ollama_down_until = time.time() + self._RETRY_AFTER_S
        return _hash_vector(text)

    def _embed_ollama(self, text: str) -> Optional[List[float]]:
        try:
            r = httpx.post(
                f"{settings.OLLAMA_BASE_URL}/api/embed",
                json={"model": settings.OLLAMA_EMBEDDING_MODEL, "input": text},
                timeout=15.0,
            )
            if r.status_code != 200:
                return None
            embs = r.json().get("embeddings") or []
            return [float(x) for x in embs[0]] if embs and embs[0] else None
        except Exception:
            return None


_embedding_provider: Optional[EmbeddingProvider] = None


def get_embedding_provider() -> EmbeddingProvider:
    global _embedding_provider
    if _embedding_provider is None:
        _embedding_provider = EmbeddingProvider(settings.EMBEDDING_PROVIDER)
    return _embedding_provider
