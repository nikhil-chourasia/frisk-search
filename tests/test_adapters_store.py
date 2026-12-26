"""Tests for SQLite store, FTS5 BM25, fixture/Tavily/HTTP adapters, and embedder."""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
import numpy as np
import pytest

from agentsearch.adapters.embed_local import HashingEmbedAdapter
from agentsearch.adapters.fetch_fixture import FixtureFetchAdapter
from agentsearch.adapters.fetch_http import HttpFetchAdapter
from agentsearch.adapters.search_fixture import FixtureSearchAdapter
from agentsearch.adapters.search_tavily import TavilySearchAdapter
from agentsearch.store.sqlite_store import SQLiteStore, StoredPage, StoredSlice, escape_fts5_query


def test_sqlite_store_pages_slices_fts5_and_expiry(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "test.db")
    try:
        page = StoredPage(
            url="https://example.org/guide",
            final_url="https://example.org/guide",
            content_hash="sha256:aaa",
            http_status=200,
            content_type="text/html",
            language="en",
            headers={"content-type": "text/html"},
            body=b"<html>hello</html>",
            fetched_at="2026-12-26T00:00:00Z",
            expires_at=time.time() + 3600,
            status="ok",
            status_reason="ok",
            dates={"published_at": "2026-10-01"},
            security={"injection_risk": "none"},
            quality={"score": 0.9},
            total_page_tokens=500,
            parse_warnings=[],
            normalized_text="Latency benchmarks show 12 ms p95.",
        )
        store.put_page(page)
        assert store.get_page(page.url) is not None
        assert store.provenance_count(page.url) == 1

        store.replace_slices(
            page.url,
            [
                StoredSlice(
                    url=page.url,
                    slice_id="s_0",
                    kind="section",
                    heading_path=["Perf"],
                    title="Latency",
                    text="Latency benchmarks show 12 ms p95 using SQLite FTS5.",
                    structured_data=None,
                    verbatim_quote="12 ms p95",
                    char_start=24,
                    char_end=33,
                    content_hash="sha256:aaa",
                    fetched_at="2026-12-26T00:00:00Z",
                    tokens=12,
                    risk_flags=[],
                    quality_score=0.9,
                    extra={},
                ),
                StoredSlice(
                    url=page.url,
                    slice_id="s_1",
                    kind="section",
                    heading_path=["About"],
                    title="History",
                    text="Founded in 2019 in Berlin.",
                    structured_data=None,
                    verbatim_quote="Founded in 2019",
                    char_start=0,
                    char_end=15,
                    content_hash="sha256:aaa",
                    fetched_at="2026-12-26T00:00:00Z",
                    tokens=6,
                    risk_flags=[],
                    quality_score=0.7,
                    extra={},
                ),
            ],
        )
        hits = store.bm25_search("FTS5 latency benchmarks (p95)!")
        assert hits
        assert hits[0][0].slice_id == "s_0"
        assert store.get_slice(page.url, "s_1") is not None

        # Expiry check
        page.expires_at = time.time() - 10
        store.put_page(page)
        assert store.get_page(page.url) is None
        assert store.get_page(page.url, include_expired=True) is not None
        assert store.clear_expired() == 1
        assert escape_fts5_query("!!! ???") == ""
    finally:
        store.close()


@pytest.mark.asyncio
async def test_fixture_search_and_fetch(tmp_path: Path) -> None:
    (tmp_path / "doc1.html").write_text("<h1>Security Advisory</h1><p>CVE-2026-9999</p>", encoding="utf-8")
    corpus = {
        "documents": [
            {
                "url": "https://sec.example.org/cve-9999",
                "title": "Security Advisory CVE-2026-9999",
                "snippet": "Patch remote execution flaw in widget server.",
                "tags": ["security", "cve"],
                "file": "doc1.html",
                "http_status": 200,
                "content_type": "text/html",
            },
            {
                "url": "https://food.example.org/pasta",
                "title": "Pasta Recipe",
                "snippet": "Boil water and add salt.",
                "tags": ["cooking"],
                "inline_body": "Pasta recipe body",
                "http_status": 200,
                "content_type": "text/plain",
            },
        ]
    }
    (tmp_path / "corpus.json").write_text(json.dumps(corpus), encoding="utf-8")

    search = FixtureSearchAdapter(tmp_path)
    res = await search.search("CVE-2026-9999 patch")
    assert res and res[0].url == "https://sec.example.org/cve-9999"

    fetch = FixtureFetchAdapter(tmp_path)
    pg = await fetch.fetch("https://sec.example.org/cve-9999")
    assert pg.http_status == 200
    assert b"CVE-2026-9999" in pg.body

    miss = await fetch.fetch("https://missing.example.org/none")
    assert miss.http_status == 404
    assert miss.error is not None


@pytest.mark.asyncio
async def test_tavily_adapter_mock_and_cap() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        assert body["time_range"] == "week"
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://docs.python.org/3/",
                        "title": "Python Docs",
                        "content": "Official Python docs",
                        "score": 0.92,
                        "published_date": "2026-12-20",
                    }
                ]
            },
        )

    adapter = TavilySearchAdapter("test-key", max_calls=1, transport=httpx.MockTransport(handler))
    out = await adapter.search("python docs", freshness="week")
    assert len(out) == 1
    assert out[0].url == "https://docs.python.org/3/"

    with pytest.raises(RuntimeError, match="cap"):
        await adapter.search("python docs again")

    with pytest.raises(RuntimeError, match="TAVILY_API_KEY"):
        await TavilySearchAdapter("").search("x")


@pytest.mark.asyncio
async def test_http_fetch_adapter_safety_and_cap() -> None:
    adapter = HttpFetchAdapter(max_bytes=10)
    bad = await adapter.fetch("file:///etc/passwd")
    assert bad.error and "Disallowed URL scheme" in bad.error

    def big_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"0123456789ABCDEFGH", headers={"Content-Type": "text/plain"})

    capped = HttpFetchAdapter(max_bytes=10, transport=httpx.MockTransport(big_handler))
    pg = await capped.fetch("https://example.org/big")
    assert pg.body == b"0123456789"
    assert pg.truncated_bytes is True


def test_hashing_embed_adapter() -> None:
    emb = HashingEmbedAdapter(dim=256)
    vecs = emb.embed(
        [
            "SQLite FTS5 full text search benchmarks",
            "SQLite FTS5 search latency benchmark",
            "Chocolate cake baking recipe flour sugar",
        ]
    )
    assert vecs.shape == (3, 256)
    sim_related = float(np.dot(vecs[0], vecs[1]))
    sim_unrelated = float(np.dot(vecs[0], vecs[2]))
    assert sim_related > sim_unrelated

