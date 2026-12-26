"""Query-aware freshness scoring and date-window filtering (#5)."""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone

_TIME_SENSITIVE_RE = re.compile(
    r"\b(latest|current|currently|today|recent|recently|new|newest|now|updated?|release|"
    r"changelog|version|cve-\d{4}-\d+|advisory|pricing|price|status|breaking|this\s+(?:year|month|week)|"
    r"2025|2026|2027|q[1-4]\s+202[5-7])\b",
    re.I,
)

_FRESHNESS_WINDOWS = {
    "day": timedelta(days=1),
    "week": timedelta(days=7),
    "month": timedelta(days=31),
    "year": timedelta(days=366),
}


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def get_reference_now(override_iso: str | None = None) -> datetime:
    dt = parse_dt(override_iso)
    return dt or datetime.now(timezone.utc)


def is_time_sensitive_query(query: str, freshness: str | None = None) -> bool:
    if freshness and freshness.lower() in _FRESHNESS_WINDOWS:
        return True
    return bool(_TIME_SENSITIVE_RE.search(query))


def best_date(published_at: str | None, updated_at: str | None) -> datetime | None:
    pd = parse_dt(published_at)
    ud = parse_dt(updated_at)
    if pd and ud:
        return max(pd, ud)
    return ud or pd


def compute_freshness_score(
    *,
    published_at: str | None,
    updated_at: str | None,
    reference_now: datetime,
    time_sensitive: bool,
) -> float:
    """Return freshness score in [0.0, 1.0] using smooth exponential decay."""
    dt = best_date(published_at, updated_at)
    if dt is None:
        # Unknown date gets mild penalty on time-sensitive queries, neutral otherwise.
        return 0.25 if time_sensitive else 0.50

    age_days = max(0.0, (reference_now - dt).total_seconds() / 86400.0)
    # Half-life: ~90 days for time-sensitive queries, ~730 days for evergreen queries.
    half_life = 90.0 if time_sensitive else 730.0
    score = math.exp(-math.log(2.0) * age_days / half_life)
    return round(max(0.02, min(1.0, score)), 3)


def within_date_filter(
    *,
    published_at: str | None,
    updated_at: str | None,
    reference_now: datetime,
    freshness: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> bool:
    """Return True if document satisfies freshness / explicit date range filters."""
    dt = best_date(published_at, updated_at)
    if freshness and freshness.lower() in _FRESHNESS_WINDOWS:
        if dt is None:
            return False
        if (reference_now - dt) > _FRESHNESS_WINDOWS[freshness.lower()]:
            return False
    if date_from:
        fdt = parse_dt(date_from)
        if fdt and (dt is None or dt < fdt):
            return False
    if date_to:
        tdt = parse_dt(date_to)
        if tdt and (dt is None or dt > tdt):
            return False
    return True

