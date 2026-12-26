"""Hybrid slice retrieval using Reciprocal Rank Fusion (BM25 + vector cosine) (#1)."""

from __future__ import annotations

import re

import numpy as np

from agentsearch.adapters.base import EmbedAdapter
from agentsearch.store.sqlite_store import SQLiteStore, StoredSlice

_WORD_RE = re.compile(r"[a-z0-9]+", re.I)
_TABLE_QUERY_RE = re.compile(r"\b(table|row|column|compare|comparison|matrix|rate|price|pricing|score|latency|number|percent|metric|quarter|q[1-4]|revenue|benchmark)\b", re.I)
_CHART_QUERY_RE = re.compile(r"\b(chart|graph|plot|figure|diagram|trend|visual|infographic|bar|line|pie)\b", re.I)


def score_slices_hybrid(
    query: str,
    slices: list[StoredSlice],
    *,
    embedder: EmbedAdapter,
    store: SQLiteStore | None = None,
    url: str | None = None,
    rrf_k: int = 60,
) -> list[tuple[StoredSlice, float]]:
    """Rank candidate slices via RRF over FTS5 BM25 + cosine similarity + kind hint."""
    if not slices:
        return []
    if not query.strip():
        return [(s, 0.5) for s in slices]

    by_id: dict[str, StoredSlice] = {s.slice_id: s for s in slices}

    # 1. BM25 ranks (from SQLite FTS5 if available, else lexical overlap)
    bm25_ranks: dict[str, int] = {}
    if store is not None:
        hits = store.bm25_search(query, url=url, limit=len(slices))
        for rank, (sl, _sc) in enumerate(hits, start=1):
            if sl.slice_id in by_id:
                bm25_ranks[sl.slice_id] = rank
    if not bm25_ranks:
        qterms = {w.lower() for w in _WORD_RE.findall(query) if len(w) >= 2}
        lex = []
        for s in slices:
            st = {w.lower() for w in _WORD_RE.findall(f"{s.title} {' '.join(s.heading_path)} {s.text}") if len(w) >= 2}
            ov = len(qterms & st) / max(len(qterms), 1)
            lex.append((s.slice_id, ov))
        lex.sort(key=lambda x: x[1], reverse=True)
        for rank, (sid, ov) in enumerate(lex, start=1):
            if ov > 0:
                bm25_ranks[sid] = rank

    # 2. Vector cosine similarity ranks
    corpus_texts = [f"{s.title} {' '.join(s.heading_path)} {s.text}" for s in slices]
    qvec = embedder.embed([query])[0]
    dmat = embedder.embed(corpus_texts)
    sims = dmat @ qvec
    sim_by_id = {slices[i].slice_id: float(sims[i]) for i in range(len(slices))}
    vec_order = sorted(slices, key=lambda s: sim_by_id[s.slice_id], reverse=True)
    vec_ranks = {s.slice_id: r for r, s in enumerate(vec_order, start=1)}

    # 3. Reciprocal Rank Fusion + gentle table/chart intent bonus
    wants_table = bool(_TABLE_QUERY_RE.search(query))
    wants_chart = bool(_CHART_QUERY_RE.search(query))

    scored: list[tuple[StoredSlice, float]] = []
    max_possible = (1.0 / (rrf_k + 1)) * 2.0
    for s in slices:
        rrf = 0.0
        if s.slice_id in bm25_ranks:
            rrf += 1.0 / (rrf_k + bm25_ranks[s.slice_id])
        rrf += 1.0 / (rrf_k + vec_ranks[s.slice_id])
        norm_score = rrf / max_possible
        if wants_table and s.kind == "table":
            norm_score += 0.15
        if wants_chart and s.kind == "chart":
            norm_score += 0.15
        # Blend in raw cosine slightly to break ties cleanly
        norm_score += 0.08 * max(0.0, sim_by_id[s.slice_id])
        scored.append((s, round(min(1.0, norm_score), 4)))

    scored.sort(key=lambda x: x[1], reverse=True)
    return scored

