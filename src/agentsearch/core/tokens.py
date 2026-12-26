"""Offline-safe token counter with tiktoken support and deterministic fallback."""

from __future__ import annotations

import math
import re
from functools import lru_cache

_WORD_SPLIT_RE = re.compile(r"\w+|[^\w\s]", re.UNICODE)


@lru_cache(maxsize=1)
def _load_tiktoken_encoder():  # type: ignore[no-untyped-def]
    import os

    if os.environ.get("USE_TIKTOKEN", "0") != "1":
        # Avoid blocking network downloads inside live HTTP requests.
        return None
    try:
        import tiktoken

        return tiktoken.get_encoding("cl100k_base")
    except Exception:
        return None


def count_tokens(text: str) -> int:
    """Count tokens using cl100k_base when available, else a deterministic estimate."""
    if not text:
        return 0
    enc = _load_tiktoken_encoder()
    if enc is not None:
        try:
            return len(enc.encode(text, disallowed_special=()))
        except Exception:
            pass
    # Fallback: approximates BPE token count for English + punctuation + UTF-8 CJK/symbols
    pieces = _WORD_SPLIT_RE.findall(text)
    if not pieces:
        return max(1, math.ceil(len(text) / 4))
    total = 0.0
    for p in pieces:
        n = len(p)
        if n <= 4:
            total += 1.0
        else:
            total += n / 3.8
    return max(1, math.ceil(total))


def truncate_to_tokens(text: str, max_tokens: int) -> tuple[str, bool]:
    """Deterministically truncate text to fit within max_tokens."""
    if max_tokens <= 0:
        return "", bool(text)
    if count_tokens(text) <= max_tokens:
        return text, False
    enc = _load_tiktoken_encoder()
    if enc is not None:
        try:
            toks = enc.encode(text, disallowed_special=())
            if len(toks) <= max_tokens:
                return text, False
            return enc.decode(toks[:max_tokens]).rstrip(), True
        except Exception:
            pass
    # Binary search on character index with fallback counter
    lo, hi = 0, len(text)
    best = ""
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = text[:mid]
        if count_tokens(cand) <= max_tokens:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best.rstrip(), True

