"""Rule-based query planner for sub-query decomposition (#10) and role/date cues."""

from __future__ import annotations

import re
from dataclasses import dataclass

from agentsearch.core.freshness import is_time_sensitive_query

_SPLIT_MARKERS_RE = re.compile(
    r"\s+(?:and\s+also|as\s+well\s+as|versus|vs\.?|compared\s+to|compared\s+with)\s+|;\s*|\?\s+(?=[A-Za-z])",
    re.I,
)
_DIFF_BETWEEN_RE = re.compile(
    r"^(?:what\s+(?:is|are)\s+the\s+)?(?:difference|differences|comparison)\s+between\s+(.{4,}?)\s+and\s+(.{4,})$",
    re.I,
)
_BOTH_AND_RE = re.compile(
    r"^(.{0,30}?)\bboth\s+(.{4,}?)\s+and\s+(.{4,}?)(?:\s+(?:in|for|on|during|of|as|when|after|before)\b(.*))?$",
    re.I,
)
_WH_MULTI_RE = re.compile(
    r"^((?:who|what|when|where|which|how)\b.{8,}?)\s+and\s+((?:who|what|when|where|which|how)\b.{8,})$",
    re.I,
)
_AND_COMPOUND_RE = re.compile(r"^(.{12,}?)\s+and\s+(?:the\s+|what\s+|how\s+|does\s+|whether\s+)?(.{12,})$", re.I)


@dataclass
class QueryPlan:
    original_query: str
    sub_queries: list[str]
    time_sensitive: bool


def _clean(q: str) -> str:
    return re.sub(r"\s+", " ", q).strip(" \t\n;?,.")


def plan_query(query: str, *, freshness: str | None = None, decompose: bool = True, max_subqueries: int = 4) -> QueryPlan:
    """Decompose compound multi-hop queries into distinct sub-queries (<= max_subqueries)."""
    orig = _clean(query)
    ts = is_time_sensitive_query(orig, freshness)
    if not decompose or len(orig) < 20:
        return QueryPlan(original_query=orig, sub_queries=[orig], time_sensitive=ts)

    parts = [_clean(p) for p in _SPLIT_MARKERS_RE.split(orig)]
    parts = [p for p in parts if len(p) >= 6]

    if len(parts) == 1:
        dm = _DIFF_BETWEEN_RE.match(orig)
        if dm:
            parts = [_clean(dm.group(1)), _clean(dm.group(2))]

    if len(parts) == 1:
        bm = _BOTH_AND_RE.match(orig)
        if bm:
            prefix = _clean(bm.group(1))
            suffix = _clean(bm.group(4) or "")
            p1 = _clean(f"{prefix} {bm.group(2)} {suffix}")
            p2 = _clean(f"{prefix} {bm.group(3)} {suffix}")
            if len(p1.split()) >= 2 and len(p2.split()) >= 2:
                parts = [p1, p2]

    if len(parts) == 1:
        wm = _WH_MULTI_RE.match(orig)
        if wm:
            parts = [_clean(wm.group(1)), _clean(wm.group(2))]

    # Secondary check for "Compare X and Y" / "A and B" when explicit marker didn't split
    if len(parts) == 1:
        m = _AND_COMPOUND_RE.match(orig)
        if m:
            left = _clean(m.group(1))
            right = _clean(m.group(2))
            # Avoid splitting tight noun phrases like "pros and cons"
            if len(left.split()) >= 2 and len(right.split()) >= 2:
                parts = [left, right]

    # Prefix context preservation for "Compare A vs B"
    if len(parts) >= 2 and parts[0].lower().startswith("compare "):
        parts[0] = parts[0][8:].strip()

    dedup: list[str] = []
    seen: set[str] = set()
    for p in parts:
        low = p.lower()
        if low not in seen and len(p) >= 4:
            seen.add(low)
            dedup.append(p)

    # Always keep the original query too only if no split occurred
    sub_queries = dedup[:max_subqueries] if len(dedup) >= 2 else [orig]
    return QueryPlan(original_query=orig, sub_queries=sub_queries, time_sensitive=ts)

