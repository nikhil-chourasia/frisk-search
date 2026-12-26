"""Strict token/byte-budget packer with sentence/row trimming and MMR dedup (#1, #10)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from agentsearch.core.injection_filter import HIGH_CONFIDENCE_INJECTION_FLAGS
from agentsearch.core.quality import jaccard_similarity
from agentsearch.core.tokens import count_tokens, truncate_to_tokens
from agentsearch.store.sqlite_store import StoredSlice

_WORD_RE = re.compile(r"[a-z0-9]+", re.I)
_SENT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_STOP = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
        "what", "when", "where", "which", "who", "how", "why", "into", "about",
        "in", "on", "at", "of", "to", "by", "as", "is", "it", "or", "an",
    }
)


@dataclass
class PackedResult:
    selected: list[tuple[StoredSlice, float, str, int]]  # (slice, rel_score, text, tokens)
    tokens_used: int
    truncated: bool
    skipped_duplicates: int


def _query_terms(query: str) -> set[str]:
    return {w.lower() for w in _WORD_RE.findall(query) if (len(w) >= 2 and w.lower() not in _STOP) or w.isdigit()}


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def trim_table_to_budget(text: str, max_tokens: int, *, query: str = "", max_bytes: int | None = None) -> tuple[str, bool]:
    """Keep table caption, header, separator, and highest-relevance rows within budget."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    header_idx = next((i for i, ln in enumerate(lines) if ln.lstrip().startswith("|")), -1)
    if header_idx < 0 or header_idx + 1 >= len(lines):
        return trim_prose_to_budget(text, max_tokens, query=query, max_bytes=max_bytes)

    prefix = lines[: header_idx + 2]  # optional "Table: ..." + header + separator
    data_rows = lines[header_idx + 2 :]
    prefix_text = "\n".join(prefix)
    prefix_toks = count_tokens(prefix_text)
    if prefix_toks > max_tokens or (max_bytes is not None and _utf8_len(prefix_text) > max_bytes):
        out, _ = truncate_to_tokens(prefix_text, max_tokens)
        if max_bytes is not None and _utf8_len(out) > max_bytes:
            out = out.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore").rstrip()
        return out, True

    q_terms = _query_terms(query)
    scored_rows: list[tuple[float, int, str]] = []
    for idx, row in enumerate(data_rows):
        if q_terms:
            rw = set(_WORD_RE.findall(row.lower()))
            ov = len(q_terms & rw) / max(len(q_terms), 1)
            # Slight bonus for rows containing numbers/currencies when query asks for metrics
            num_bonus = 0.05 if any(ch.isdigit() for ch in row) else 0.0
            sc = ov + num_bonus
        else:
            sc = 0.0
        scored_rows.append((sc, idx, row))

    if q_terms:
        scored_rows.sort(key=lambda x: (x[0], -x[1]), reverse=True)

    chosen: list[tuple[int, str]] = []
    cur_text = prefix_text
    truncated = False
    for _sc, idx, row in scored_rows:
        cand_lines = prefix + [r for _, r in sorted(chosen + [(idx, row)], key=lambda x: x[0])]
        cand_text = "\n".join(cand_lines)
        if count_tokens(cand_text) <= max_tokens and (max_bytes is None or _utf8_len(cand_text) <= max_bytes):
            chosen.append((idx, row))
            cur_text = cand_text
        else:
            truncated = True

    if not chosen and data_rows:
        # Fallback if single row exceeds remaining budget
        out, _ = truncate_to_tokens(f"{prefix_text}\n{data_rows[0]}", max_tokens)
        if max_bytes is not None and _utf8_len(out) > max_bytes:
            out = out.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore").rstrip()
        return out, True

    if len(chosen) < len(data_rows):
        truncated = True
    return cur_text, truncated


def trim_prose_to_budget(text: str, max_tokens: int, *, query: str = "", max_bytes: int | None = None) -> tuple[str, bool]:
    """Select highest-relevance sentences in original document order strictly within budget."""
    if max_tokens <= 0 or (max_bytes is not None and max_bytes <= 0):
        return "", bool(text)
    if count_tokens(text) <= max_tokens and (max_bytes is None or _utf8_len(text) <= max_bytes):
        return text, False

    sents = [s.strip() for s in _SENT_RE.split(text) if s.strip()]
    if len(sents) <= 1:
        out, trunc = truncate_to_tokens(text, max_tokens)
        if max_bytes is not None and _utf8_len(out) > max_bytes:
            out = out.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore").rstrip()
            trunc = True
        return out, trunc

    q_terms = _query_terms(query)
    scored: list[tuple[float, int, str]] = []
    for idx, sent in enumerate(sents):
        if q_terms:
            sw = set(_WORD_RE.findall(sent.lower()))
            ov = len(q_terms & sw) / max(len(q_terms), 1)
            # Mild positional preference for opening context when tied
            sc = ov + (0.04 if idx == 0 else 0.0)
        else:
            sc = 1.0 / (1.0 + idx * 0.1)
        scored.append((sc, idx, sent))

    if q_terms:
        scored.sort(key=lambda x: (x[0], -x[1]), reverse=True)

    chosen: list[tuple[int, str]] = []
    for _sc, idx, sent in scored:
        cand_list = sorted(chosen + [(idx, sent)], key=lambda x: x[0])
        cand_text = " ".join(s for _, s in cand_list)
        if count_tokens(cand_text) <= max_tokens and (max_bytes is None or _utf8_len(cand_text) <= max_bytes):
            chosen.append((idx, sent))

    if not chosen:
        # Even single best sentence exceeds budget -> hard truncate best sentence
        best_sent = scored[0][2]
        out, _ = truncate_to_tokens(best_sent, max_tokens)
        if max_bytes is not None and _utf8_len(out) > max_bytes:
            out = out.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore").rstrip()
        return out, True

    final_text = " ".join(s for _, s in sorted(chosen, key=lambda x: x[0]))
    return final_text, len(chosen) < len(sents)


def trim_slice_to_budget(
    sl: StoredSlice,
    max_tokens: int,
    *,
    query: str = "",
    max_bytes: int | None = None,
) -> tuple[str, bool]:
    """Dispatch table-row or sentence-level trimming preserving numbers/headers."""
    if sl.kind == "table" or "\n| ---" in sl.text or sl.text.lstrip().startswith("|"):
        return trim_table_to_budget(sl.text, max_tokens, query=query, max_bytes=max_bytes)
    return trim_prose_to_budget(sl.text, max_tokens, query=query, max_bytes=max_bytes)


def pack_slices(
    ranked_slices: list[tuple[StoredSlice, float]],
    *,
    max_tokens: int,
    already_seen_ids: set[str] | None = None,
    include_flagged: bool = False,
    dup_threshold: float = 0.80,
    query: str = "",
    max_bytes: int | None = None,
    mmr_lambda: float = 0.78,
) -> PackedResult:
    """Select top non-duplicate safe slices using MMR strictly within max_tokens/max_bytes."""
    seen_ids = already_seen_ids or set()
    candidates: list[tuple[StoredSlice, float]] = []

    for sl, score in ranked_slices:
        if sl.slice_id in seen_ids or sl.content_hash in seen_ids:
            continue
        if not include_flagged and any(f in HIGH_CONFIDENCE_INJECTION_FLAGS for f in sl.risk_flags):
            continue
        candidates.append((sl, score))

    selected: list[tuple[StoredSlice, float, str, int]] = []
    remaining_pool = list(candidates)
    used_tokens = 0
    used_bytes = 0
    truncated = False
    skipped_dups = 0

    while remaining_pool:
        rem_toks = max_tokens - used_tokens
        rem_bytes = (max_bytes - used_bytes) if max_bytes is not None else None
        if rem_toks <= 0 or (rem_bytes is not None and rem_bytes <= 0):
            truncated = True
            break

        # MMR selection: balance relevance against max similarity to already-selected slices
        best_idx = 0
        if selected:
            best_mmr = -1e9
            for idx, (sl, rel) in enumerate(remaining_pool):
                max_sim = max(jaccard_similarity(sl.text, prev_txt) for _, _, prev_txt, _ in selected)
                mmr_score = mmr_lambda * rel - (1.0 - mmr_lambda) * max_sim
                if mmr_score > best_mmr:
                    best_mmr = mmr_score
                    best_idx = idx

        sl, score = remaining_pool.pop(best_idx)

        # Do not pad a crisp top answer with low-relevance filler slices
        if selected and query and score < max(0.30, 0.58 * selected[0][1]):
            continue

        if any(jaccard_similarity(sl.text, prev_txt) >= dup_threshold for _, _, prev_txt, _ in selected):
            skipped_dups += 1
            continue

        toks = count_tokens(sl.text)
        b_len = _utf8_len(sl.text)
        fits_toks = toks <= rem_toks
        fits_bytes = rem_bytes is None or b_len <= rem_bytes

        if fits_toks and fits_bytes:
            selected.append((sl, score, sl.text, toks))
            used_tokens += toks
            used_bytes += b_len
        elif not selected and rem_toks >= 12:
            # First slice is larger than the entire budget: trim cleanly at sentence/row level
            trimmed, was_trunc = trim_slice_to_budget(sl, rem_toks, query=query, max_bytes=rem_bytes)
            if trimmed:
                tcount = count_tokens(trimmed)
                selected.append((sl, score, trimmed, tcount))
                used_tokens += tcount
                used_bytes += _utf8_len(trimmed)
            truncated = truncated or was_trunc or True
            break
        elif rem_toks >= 45 and score >= 0.72:
            # Allow only genuinely high-relevance trailing slices to fill remaining budget
            trimmed, was_trunc = trim_slice_to_budget(sl, rem_toks, query=query, max_bytes=rem_bytes)
            if trimmed and not any(jaccard_similarity(trimmed, prev_txt) >= dup_threshold for _, _, prev_txt, _ in selected):
                tcount = count_tokens(trimmed)
                if tcount <= rem_toks and (rem_bytes is None or _utf8_len(trimmed) <= rem_bytes):
                    selected.append((sl, score, trimmed, tcount))
                    used_tokens += tcount
                    used_bytes += _utf8_len(trimmed)
            truncated = truncated or was_trunc or True
            break
        else:
            truncated = True

    return PackedResult(
        selected=selected,
        tokens_used=used_tokens,
        truncated=truncated,
        skipped_duplicates=skipped_dups,
    )

