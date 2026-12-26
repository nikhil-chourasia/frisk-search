"""Naive baseline: top-K search results with raw full-page extracted text."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from agentsearch.adapters.fetch_fixture import FixtureFetchAdapter
from agentsearch.adapters.search_fixture import FixtureSearchAdapter
from agentsearch.core.tokens import count_tokens


@dataclass
class NaiveResult:
    urls: list[str]
    combined_text: str
    per_url_text: dict[str, str]
    tokens_used: int
    calls_made: int
    latency_ms: int
    statuses: dict[str, str] = field(default_factory=dict)


def _naive_extract(body: bytes, content_type: str) -> str:
    ct = (content_type or "").lower()
    if "pdf" in ct or body[:4] == b"%PDF":
        try:
            import io
            import pdfplumber

            with pdfplumber.open(io.BytesIO(body)) as pdf:
                return "\n\n".join((p.extract_text() or "") for p in pdf.pages)
        except Exception:
            return ""
    raw = body.decode("utf-8", errors="replace")
    if "html" in ct or "<html" in raw[:500].lower():
        soup = BeautifulSoup(raw, "lxml")
        for t in soup(["script", "style"]):
            t.decompose()
        return soup.get_text(" ", strip=True)
    return raw


class NaiveBaseline:
    """Traditional search: no chunking, no early-exit, no security/date/role/spam logic."""

    def __init__(self, fixture_root: Path) -> None:
        self.search = FixtureSearchAdapter(fixture_root)
        self.fetch = FixtureFetchAdapter(fixture_root)

    async def run(self, query: str, *, top_k: int = 3) -> NaiveResult:
        t0 = time.perf_counter()
        cands = await self.search.search(query, max_results=top_k)
        calls = 1
        urls = [c.url for c in cands]
        per_url: dict[str, str] = {}
        statuses: dict[str, str] = {}
        chunks: list[str] = []

        for u in urls:
            pg = await self.fetch.fetch(u)
            calls += 1
            txt = _naive_extract(pg.body, pg.content_type) if not pg.error else ""
            per_url[u] = txt
            statuses[u] = "ok" if txt.strip() else "empty"
            if txt.strip():
                chunks.append(txt)

        combined = "\n\n---\n\n".join(chunks)
        return NaiveResult(
            urls=urls,
            combined_text=combined,
            per_url_text=per_url,
            tokens_used=count_tokens(combined),
            calls_made=calls,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            statuses=statuses,
        )

    async def run_url(self, url: str) -> NaiveResult:
        t0 = time.perf_counter()
        pg = await self.fetch.fetch(url)
        txt = _naive_extract(pg.body, pg.content_type) if not pg.error else ""
        return NaiveResult(
            urls=[url],
            combined_text=txt,
            per_url_text={url: txt},
            tokens_used=count_tokens(txt),
            calls_made=1,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            statuses={url: "ok" if txt.strip() else "empty"},
        )

