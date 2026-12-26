"""Hybrid slice retrieval using RRF (FTS5 BM25 + in-memory BM25 + vector cosine) (#1, #10)."""

from __future__ import annotations

import math
import re
from collections import Counter

from agentsearch.adapters.base import EmbedAdapter
from agentsearch.store.sqlite_store import SQLiteStore, StoredSlice

_WORD_RE = re.compile(r"[a-z0-9]+", re.I)
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
        "what", "when", "where", "which", "who", "whom", "how", "why", "into",
        "about", "does", "did", "have", "has", "had", "been", "being", "will",
        "would", "could", "should", "may", "might", "can", "all", "any", "each",
        "some", "than", "then", "also", "only", "over", "under", "between",
        "in", "on", "at", "of", "to", "by", "as", "is", "it", "or", "an", "be",
        "do", "so", "if", "up",
    }
)
_TABLE_QUERY_RE = re.compile(
    r"\b(table|row|column|compare|comparison|matrix|rate|price|pricing|score|latency|"
    r"number|percent|percentage|metric|quarter|q[1-4]|fy\d{2,4}|revenue|assets|liabilities|"
    r"income|cash|debt|equity|ebitda|margin|balance|sheet|population|medals?|total|benchmark|figure|amount|cost|sales)\b",
    re.I,
)
_CHART_QUERY_RE = re.compile(r"\b(chart|graph|plot|figure|diagram|trend|visual|infographic|bar|line|pie)\b", re.I)
_METRIC_RE = re.compile(
    r"(?:[$€£¥]\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:billion|million|thousand|B|M|K))?"
    r"|\b\d[\d,]*(?:\.\d+)?\s?%"
    r"|\b\d{1,3}(?:,\d{3})+(?:\.\d+)?\b)",
    re.I,
)
_PERIOD_MARKER_RE = re.compile(
    r"\b(?:FY\s?20\d{2}|FY\s?\d{2}|Q[1-4]\s?20\d{2}|10-[KQ]|20-F|8-K|20\d{2}|19\d{2}"
    r"|Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\b",
    re.I,
)
_TOC_LINE_RE = re.compile(
    r"^\s*(?:table of contents|contents|index|item\s+\d+[a-z]?\.?\s+[\w\s,&'-]{1,50}\s+\d{1,3}|see\s+note\s+\d+)\s*$",
    re.I,
)
_CODE_OR_YEAR_RE = re.compile(r"^(?:(?:19|20)\d{2}|fy\d{2,4}|q[1-4]|10[kq]|cve\d+|v\d+|\d[\d.]*)$", re.I)


def _tokenize_query(query: str) -> list[str]:
    terms: list[str] = []
    for w in _WORD_RE.findall(query.lower()):
        if len(w) < 2 and not w.isdigit():
            continue
        if w in _STOPWORDS and not any(ch.isdigit() for ch in w):
            continue
        terms.append(w)
    return terms


def _bm25_scores(query_terms: list[str], doc_texts: list[str], k1: float = 1.4, b: float = 0.72) -> list[float]:
    """Compute true Okapi BM25 over a slice list (fast O(N) for 300+ slices)."""
    n_docs = len(doc_texts)
    if n_docs == 0 or not query_terms:
        return [0.0] * n_docs

    uniq_q = list(dict.fromkeys(query_terms))
    doc_counters: list[Counter[str]] = []
    doc_lens: list[int] = []
    df: Counter[str] = Counter()

    for txt in doc_texts:
        toks = [w.lower() for w in _WORD_RE.findall(txt) if len(w) >= 2]
        c = Counter(toks)
        doc_counters.append(c)
        doc_lens.append(max(len(toks), 1))
        for qt in uniq_q:
            if c.get(qt, 0) > 0:
                df[qt] += 1

    avgdl = max(sum(doc_lens) / max(n_docs, 1), 1.0)
    idf: dict[str, float] = {}
    for qt in uniq_q:
        n_q = df.get(qt, 0)
        idf[qt] = math.log(1.0 + (n_docs - n_q + 0.5) / (n_q + 0.5))

    scores: list[float] = []
    for c, dl in zip(doc_counters, doc_lens):
        sc = 0.0
        denom_base = k1 * (1.0 - b + b * (dl / avgdl))
        for qt in uniq_q:
            tf = c.get(qt, 0)
            if tf <= 0:
                continue
            sc += idf[qt] * ((tf * (k1 + 1.0)) / (tf + denom_base))
        scores.append(sc)
    return scores


def _is_toc_or_stub(sl: StoredSlice) -> bool:
    txt = sl.text.strip()
    if sl.kind in {"table", "chart", "data"}:
        return False
    if len(txt) < 40 and _TOC_LINE_RE.match(txt):
        return True
    if sl.tokens <= 12:
        low = txt.lower()
        if any(k in low for k in ("table of contents", "back to top", "skip to content", "see note ", "page intentionally left blank")):
            return True
    return False


def build_slice_preview_clues(sl: StoredSlice, *, query: str = "", max_chars: int = 160) -> str:
    """Build compact, high-signal preview clues for /inspect outlines.

    Surfaces table column headers, key numeric/currency metrics, filing/period markers,
    and section lead terms (query-matched sentence when available) without raw DOM.
    """
    parts: list[str] = []

    if sl.kind == "table" and isinstance(sl.structured_data, dict):
        hdrs = [str(h).strip() for h in (sl.structured_data.get("headers") or []) if str(h).strip() and not str(h).startswith("col_")]
        if hdrs:
            parts.append("cols: " + ", ".join(hdrs[:5]))
        rows = sl.structured_data.get("rows") or []
        if rows:
            row_keys = [str(r[0]).strip() for r in rows[:4] if r and str(r[0]).strip() and len(str(r[0]).strip()) <= 32]
            if row_keys:
                parts.append("rows: " + ", ".join(row_keys[:3]))

    # Filing / period / year markers
    periods = list(dict.fromkeys(m.group(0).strip() for m in _PERIOD_MARKER_RE.finditer(f"{sl.title} {sl.text[:900]}")))
    if periods:
        parts.append("period: " + "/".join(periods[:3]))

    # Key numeric/currency metrics
    metrics = list(dict.fromkeys(m.group(0).strip() for m in _METRIC_RE.finditer(sl.text[:1400])))
    if metrics:
        parts.append("vals: " + ", ".join(metrics[:3]))

    # Lead terms: pick best query-matching line/snippet if query given, else opening text
    q_terms = set(_tokenize_query(query))
    clean_text = re.sub(r"\s+", " ", sl.text).strip()
    snippet = ""
    if q_terms and len(clean_text) > 80:
        best_sc = -1
        for seg in re.split(r"(?<=[.!?])\s+|\n+", sl.text):
            s = re.sub(r"\s+", " ", seg).strip()
            if len(s) < 15:
                continue
            st = set(_WORD_RE.findall(s.lower()))
            hits = len(q_terms & st)
            if hits > best_sc:
                best_sc = hits
                snippet = s
        if best_sc <= 0:
            snippet = clean_text
    else:
        snippet = clean_text

    if snippet:
        snippet_short = snippet[:90].rstrip(" ,;:-")
        if snippet_short and not any(snippet_short[:25].lower() in p.lower() for p in parts):
            parts.append(snippet_short)

    out = " | ".join(parts).strip()
    if len(out) > max_chars:
        out = out[: max_chars - 1].rstrip(" |,;:-") + "…"
    return out


def enrich_outline_title(base_title: str, clues: str, *, max_len: int = 200) -> str:
    """Append compact preview clues to an agent-search/1 outline title within 200 chars."""
    title = re.sub(r"\s+", " ", (base_title or "").strip())
    c = re.sub(r"\s+", " ", (clues or "").strip())
    if not c:
        return title[:max_len]
    # Avoid duplicating clues already present in the title
    if c.lower() in title.lower():
        return title[:max_len]
    if not title:
        return c[:max_len]
    budget = max_len - len(title) - 3
    if budget < 24:
        return title[:max_len]
    # Keep concise, non-redundant clue fragment
    frag = c[:budget].rstrip(" |,;:-…")
    if frag.lower() in title.lower():
        return title[:max_len]
    return f"{title} [{frag}]"[:max_len]


def score_slices_hybrid(
    query: str,
    slices: list[StoredSlice],
    *,
    embedder: EmbedAdapter,
    store: SQLiteStore | None = None,
    url: str | None = None,
    rrf_k: int = 60,
) -> list[tuple[StoredSlice, float]]:
    """Rank candidate slices via RRF over FTS5 BM25 + Okapi BM25 + cosine + structural signals."""
    if not slices:
        return []
    if not query.strip():
        return [(s, 0.5) for s in slices]

    by_id: dict[str, StoredSlice] = {s.slice_id: s for s in slices}
    q_terms = _tokenize_query(query)
    q_term_set = set(q_terms)
    q_bigrams = [f"{q_terms[i]} {q_terms[i+1]}" for i in range(len(q_terms) - 1)]
    rare_markers = [t for t in q_terms if _CODE_OR_YEAR_RE.match(t) or any(ch.isdigit() for ch in t)]

    # Build enriched slice text representation (includes table headers/caption & heading path)
    corpus_texts: list[str] = []
    title_texts: list[str] = []
    for s in slices:
        hdr_blob = ""
        if s.kind == "table" and isinstance(s.structured_data, dict):
            hdrs = s.structured_data.get("headers") or []
            cap = s.structured_data.get("caption") or ""
            hdr_blob = f"{cap} {' '.join(str(h) for h in hdrs)}"
        t_blob = f"{s.title} {' '.join(s.heading_path)} {hdr_blob}".strip()
        title_texts.append(t_blob)
        corpus_texts.append(f"{t_blob} {s.text}")

    # 1. FTS5 BM25 ranks (when SQLite store is attached)
    bm25_ranks: dict[str, int] = {}
    if store is not None:
        hits = store.bm25_search(query, url=url, limit=len(slices))
        for rank, (sl, _sc) in enumerate(hits, start=1):
            if sl.slice_id in by_id:
                bm25_ranks[sl.slice_id] = rank

    # 2. In-memory Okapi BM25 (always computed; crucial for 100-300+ slice docs & table headers)
    local_bm25 = _bm25_scores(q_terms, corpus_texts)
    max_bm25 = max(local_bm25) if local_bm25 else 0.0
    local_bm25_by_id = {slices[i].slice_id: local_bm25[i] for i in range(len(slices))}
    local_order = sorted(slices, key=lambda s: local_bm25_by_id[s.slice_id], reverse=True)
    local_ranks = {
        s.slice_id: r for r, s in enumerate(local_order, start=1) if local_bm25_by_id[s.slice_id] > 0
    }
    if not bm25_ranks:
        bm25_ranks = local_ranks

    # 3. Vector cosine similarity ranks
    qvec = embedder.embed([query])[0]
    dmat = embedder.embed(corpus_texts)
    sims = dmat @ qvec
    sim_by_id = {slices[i].slice_id: float(sims[i]) for i in range(len(slices))}
    vec_order = sorted(slices, key=lambda s: sim_by_id[s.slice_id], reverse=True)
    vec_ranks = {s.slice_id: r for r, s in enumerate(vec_order, start=1)}

    # 4. Reciprocal Rank Fusion + Okapi magnitude + structural/metric signals
    wants_table = bool(_TABLE_QUERY_RE.search(query))
    wants_chart = bool(_CHART_QUERY_RE.search(query))
    large_doc = len(slices) >= 60

    scored: list[tuple[StoredSlice, float]] = []
    max_possible = (1.0 / (rrf_k + 1)) * 3.0
    for idx, s in enumerate(slices):
        rrf = 0.0
        if s.slice_id in bm25_ranks:
            rrf += 1.0 / (rrf_k + bm25_ranks[s.slice_id])
        if s.slice_id in local_ranks:
            rrf += 1.0 / (rrf_k + local_ranks[s.slice_id])
        rrf += 1.0 / (rrf_k + vec_ranks[s.slice_id])
        norm_score = rrf / max_possible

        # Blend normalized Okapi BM25 magnitude (sharpens discrimination on 300-slice docs)
        if max_bm25 > 0.0:
            norm_score += 0.34 * (local_bm25_by_id[s.slice_id] / max_bm25)

        if wants_table and s.kind == "table":
            norm_score += 0.16
        elif wants_table and s.kind == "data":
            norm_score += 0.09
        if wants_chart and s.kind == "chart":
            norm_score += 0.16

        title_low = title_texts[idx].lower()
        body_low = s.text.lower()
        body_words = set(_WORD_RE.findall(body_low))
        title_words = set(_WORD_RE.findall(title_low))

        if q_term_set:
            body_hits = len(q_term_set & body_words) / len(q_term_set)
            title_hits = len(q_term_set & title_words) / len(q_term_set)
            norm_score += 0.24 * body_hits + 0.22 * title_hits
        if q_bigrams:
            bg_hits = sum(1 for bg in q_bigrams if bg in body_low or bg in title_low) / len(q_bigrams)
            norm_score += 0.20 * bg_hits
        if rare_markers:
            rm_hits = sum(1 for rm in rare_markers if rm in body_words or rm in title_words or rm in body_low) / len(rare_markers)
            norm_score += 0.16 * rm_hits

        # Structural numeric density bonus when user asks for metrics/figures/dates
        if wants_table and _METRIC_RE.search(s.text):
            norm_score += 0.07

        # Prevent RRF rank inflation on totally irrelevant noise slices (keeps #2 noise from scoring ~0.56)
        has_lex_hit = (s.slice_id in bm25_ranks) or (s.slice_id in local_ranks)
        if not has_lex_hit and sim_by_id[s.slice_id] < 0.12:
            norm_score *= 0.25

        # Down-rank TOC / boilerplate stubs on large documents so substantive answers lead
        if large_doc and _is_toc_or_stub(s):
            norm_score *= 0.35
        elif large_doc and s.tokens < 15 and s.kind == "section":
            norm_score *= 0.75

        # Gentle cosine tie-breaker
        norm_score += 0.06 * max(0.0, sim_by_id[s.slice_id])
        scored.append((s, round(norm_score, 6)))

    # Sort on UNCLAMPED scores so strong matches never tie-clip at 1.0!
    scored.sort(key=lambda x: x[1], reverse=True)
    top_raw = scored[0][1] if scored else 1.0
    if top_raw > 1.0:
        scored = [(s, round(min(1.0, sc / top_raw), 4)) for s, sc in scored]
    else:
        scored = [(s, round(min(1.0, max(0.0, sc)), 4)) for s, sc in scored]
    return scored


def merge_multi_hop_evidence(
    sub_queries: list[str],
    passages_by_subquery: list[tuple[str, str, float]],
    *,
    entity_hint_terms: list[str] | None = None,
) -> dict[str, object]:
    """Align cross-document passages against sub-queries and report explicit gaps (#10).

    `passages_by_subquery`: list of (url, text, relevance_score).
    Returns covered sub-queries, missing sub-queries, aligned entities, and gap strings.
    """
    covered: list[str] = []
    missing: list[str] = []
    gaps: list[str] = []
    entity_coverage: dict[str, list[str]] = {}

    for sq in sub_queries:
        sq_terms = set(_tokenize_query(sq))
        # Preserve proper-noun / entity / numeric markers so cross-entity swaps never false-match
        sq_entities = {
            w.lower()
            for w in re.findall(r"\b(?:[A-Z][a-zA-Z0-9_-]*|[A-Z]{2,}[0-9]*|\d[\d.]*)\b", sq)
            if w.lower() not in _STOPWORDS and len(w) >= 2
        }
        matched_urls: list[str] = []
        for url, text, _sc in passages_by_subquery:
            words = set(_WORD_RE.findall(text.lower()))
            if not sq_terms:
                continue
            ov = len(sq_terms & words) / len(sq_terms)
            ent_ok = (not sq_entities) or sq_entities.issubset(words)
            if ov >= 0.65 and ent_ok and url not in matched_urls:
                matched_urls.append(url)
        if matched_urls:
            covered.append(sq)
        else:
            missing.append(sq)
            gaps.append(f"uncovered_subquery:{sq}")

    if entity_hint_terms:
        for ent in entity_hint_terms:
            el = ent.lower()
            urls = list(dict.fromkeys(u for u, txt, _ in passages_by_subquery if el in txt.lower()))
            entity_coverage[ent] = urls
            if not urls:
                gaps.append(f"missing_entity:{ent}")

    return {
        "covered_sub_queries": covered,
        "missing_sub_queries": missing,
        "entity_coverage": entity_coverage,
        "gaps": gaps,
        "coverage_ratio": round(len(covered) / max(len(sub_queries), 1), 3),
    }

