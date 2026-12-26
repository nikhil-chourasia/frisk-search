"""Deterministic fixture-backed SearchAdapter using real lexical scoring."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

from agentsearch.adapters.base import SearchAdapter, SearchCandidate
from agentsearch.schemas import AgentContext

_WORD_RE = re.compile(r"\w+", re.UNICODE)
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
        "what", "when", "where", "which", "who", "how", "why", "into", "about",
        "have", "has", "had", "does", "did", "can", "will", "would", "should",
        "your", "our", "their", "its", "not", "but", "all", "any", "been", "more",
        "than", "then", "also", "only", "just", "over", "under", "between",
    }
)


def _tokenize(text: str) -> list[str]:
    return [t.lower() for t in _WORD_RE.findall(text) if len(t) >= 2 and t.lower() not in _STOPWORDS]


class FixtureSearchAdapter(SearchAdapter):
    """Searches a local fixture corpus using BM25-like lexical scoring.

    Uses zero hardcoded query->answer mappings: candidates are indexed strictly
    from their title, snippet, tags, URL tokens, and optional extracted preview.
    """

    name = "fixture"

    def __init__(self, fixture_root: Path | str, *, corpus_file: str = "corpus.json") -> None:
        self.fixture_root = Path(fixture_root)
        self.corpus_path = self.fixture_root / corpus_file
        self._docs: list[dict[str, Any]] = []
        self._doc_tokens: list[Counter[str]] = []
        self._df: Counter[str] = Counter()
        self._avgdl: float = 1.0
        self._loaded = False

    def reload(self) -> None:
        self._loaded = False
        self._ensure_loaded()

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._docs = []
        self._doc_tokens = []
        self._df = Counter()
        if not self.corpus_path.exists():
            self._loaded = True
            return
        data = json.loads(self.corpus_path.read_text(encoding="utf-8"))
        docs = data.get("documents", data) if isinstance(data, dict) else data
        total_len = 0
        for doc in docs:
            if not doc.get("searchable", True):
                continue
            searchable_text = " ".join(
                [
                    str(doc.get("title", "")),
                    str(doc.get("title", "")),  # title double-weight
                    str(doc.get("snippet", "")),
                    " ".join(doc.get("tags", [])),
                    str(doc.get("url", "")).replace("/", " ").replace("-", " ").replace("_", " "),
                    str(doc.get("search_text", "")),
                ]
            )
            toks = _tokenize(searchable_text)
            counts = Counter(toks)
            self._docs.append(doc)
            self._doc_tokens.append(counts)
            total_len += len(toks)
            for term in counts:
                self._df[term] += 1
        self._avgdl = (total_len / max(len(self._docs), 1)) or 1.0
        self._loaded = True

    def _bm25(self, query_terms: list[str], doc_idx: int) -> float:
        counts = self._doc_tokens[doc_idx]
        doc_len = sum(counts.values()) or 1
        n_docs = max(len(self._docs), 1)
        k1 = 1.5
        b = 0.75
        score = 0.0
        for term in query_terms:
            tf = counts.get(term, 0)
            if tf == 0:
                continue
            df = self._df.get(term, 0)
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            score += idf * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * doc_len / self._avgdl))
        return score

    async def search(
        self,
        query: str,
        *,
        max_results: int = 10,
        freshness: str | None = None,
        context: AgentContext | None = None,
    ) -> list[SearchCandidate]:
        self._ensure_loaded()
        q_terms = _tokenize(query)
        if not q_terms or not self._docs:
            return []

        scored: list[tuple[float, dict[str, Any]]] = []
        for idx, doc in enumerate(self._docs):
            s = self._bm25(q_terms, idx)
            if s > 0:
                scored.append((s, doc))

        scored.sort(key=lambda item: item[0], reverse=True)
        max_s = scored[0][0] if scored else 1.0

        results: list[SearchCandidate] = []
        for raw, doc in scored[:max_results]:
            results.append(
                SearchCandidate(
                    url=doc["url"],
                    title=doc.get("title", doc["url"]),
                    snippet=doc.get("snippet", ""),
                    raw_score=round(raw / max(max_s, 1e-6), 4),
                    published_at=doc.get("published_at"),
                    updated_at=doc.get("updated_at"),
                    date_source=doc.get("date_source"),
                    content_type=doc.get("content_type"),
                    metadata={
                        "tags": doc.get("tags", []),
                        "role_hints": doc.get("role_hints", []),
                        "domain_category": doc.get("domain_category"),
                    },
                )
            )
        return results

