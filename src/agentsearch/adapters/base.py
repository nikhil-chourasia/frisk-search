"""Adapter abstractions for search, fetching, embeddings, and optional LLMs."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from agentsearch.schemas import AgentContext


@dataclass
class SearchCandidate:
    """Normalized candidate returned by any SearchAdapter."""

    url: str
    title: str
    snippet: str = ""
    raw_score: float = 0.0
    published_at: str | None = None
    updated_at: str | None = None
    date_source: str | None = None
    content_type: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class FetchedPage:
    """Normalized HTTP/fixture fetch output."""

    url: str
    final_url: str
    http_status: int | None
    headers: dict[str, str]
    content_type: str
    body: bytes
    fetched_at: str
    error: str | None = None
    truncated_bytes: bool = False
    redirected: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


class SearchAdapter(ABC):
    """Discovery backend used by find()."""

    name: str = "base"

    @abstractmethod
    async def search(
        self,
        query: str,
        *,
        max_results: int = 10,
        freshness: str | None = None,
        context: AgentContext | None = None,
    ) -> list[SearchCandidate]:
        """Return candidate documents for query."""


class FetchAdapter(ABC):
    """Document retrieval backend used by inspect() and open()."""

    name: str = "base"

    @abstractmethod
    async def fetch(self, url: str) -> FetchedPage:
        """Fetch raw document bytes and HTTP metadata."""


class EmbedAdapter(ABC):
    """Vector embedding backend for hybrid retrieval and similarity."""

    name: str = "base"

    @abstractmethod
    def embed(self, texts: list[str]) -> np.ndarray:
        """Return L2-normalized float32 matrix of shape (len(texts), dim)."""


class LLMAdapter(ABC):
    """Optional LLM interface (disabled in Phase 1; used in Phase 2)."""

    name: str = "noop"

    @abstractmethod
    async def complete(self, prompt: str, *, system: str = "", max_tokens: int = 256) -> str:
        """Generate completion text."""

