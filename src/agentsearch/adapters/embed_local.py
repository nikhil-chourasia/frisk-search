"""Zero-download local embedding adapter (hashing TF-IDF w/ Unicode n-grams)."""

from __future__ import annotations

import hashlib
import math
import re

import numpy as np

from agentsearch.adapters.base import EmbedAdapter

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


class HashingEmbedAdapter(EmbedAdapter):
    """Fast, offline, language-agnostic feature-hashing embedder.

    Combines word unigrams and short character n-grams so it handles English,
    non-English UTF-8, code identifiers, CVEs, and exact version numbers without
    requiring model downloads or GPU.
    """

    name = "tfidf"

    def __init__(self, dim: int = 512) -> None:
        self.dim = dim

    def _bucket(self, feature: str) -> tuple[int, float]:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(digest, "little")
        idx = h % self.dim
        sign = 1.0 if ((h >> 63) & 1) == 0 else -1.0
        return idx, sign

    def embed(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)

        mat = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            counts: dict[str, float] = {}
            words = _TOKEN_RE.findall(text.lower())
            for w in words:
                if len(w) < 2:
                    continue
                kw = f"w:{w}"
                counts[kw] = counts.get(kw, 0.0) + 1.5
                if len(w) >= 4:
                    padded = f"<{w}>"
                    for i in range(len(padded) - 2):
                        kc = f"c:{padded[i : i + 3]}"
                        counts[kc] = counts.get(kc, 0.0) + 0.35
            for feat, weight in counts.items():
                idx, sign = self._bucket(feat)
                mat[row, idx] += sign * (1.0 + math.log(max(weight, 1e-6) + 1.0))

        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return mat / norms


def build_embed_adapter(provider: str = "tfidf") -> EmbedAdapter:
    """Factory that gracefully falls back to HashingEmbedAdapter if fastembed is missing."""
    if provider == "fastembed":
        try:
            from fastembed import TextEmbedding  # type: ignore[import-not-found]

            class _FastEmbedAdapter(EmbedAdapter):
                name = "fastembed"

                def __init__(self) -> None:
                    self._model = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")

                def embed(self, texts: list[str]) -> np.ndarray:
                    if not texts:
                        return np.zeros((0, 384), dtype=np.float32)
                    vecs = np.array(list(self._model.embed(texts)), dtype=np.float32)
                    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
                    norms[norms == 0] = 1.0
                    return vecs / norms

            return _FastEmbedAdapter()
        except Exception:
            return HashingEmbedAdapter()
    return HashingEmbedAdapter()
