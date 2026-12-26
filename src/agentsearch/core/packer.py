"""Token-budget greedy packer with near-duplicate suppression (#1, #10)."""

from __future__ import annotations

from dataclasses import dataclass

from agentsearch.core.quality import jaccard_similarity
from agentsearch.core.tokens import count_tokens, truncate_to_tokens
from agentsearch.store.sqlite_store import StoredSlice


@dataclass
class PackedResult:
    selected: list[tuple[StoredSlice, float, str, int]]  # (slice, rel_score, text, tokens)
    tokens_used: int
    truncated: bool
    skipped_duplicates: int


def pack_slices(
    ranked_slices: list[tuple[StoredSlice, float]],
    *,
    max_tokens: int,
    already_seen_ids: set[str] | None = None,
    include_flagged: bool = False,
    dup_threshold: float = 0.82,
) -> PackedResult:
    """Select top non-duplicate safe slices strictly within max_tokens."""
    seen_ids = already_seen_ids or set()
    selected: list[tuple[StoredSlice, float, str, int]] = []
    used = 0
    truncated = False
    skipped_dups = 0

    for sl, score in ranked_slices:
        if sl.slice_id in seen_ids or sl.content_hash in seen_ids:
            continue
        if not include_flagged and any(
            f in sl.risk_flags
            for f in (
                "instruction_override",
                "role_hijack",
                "exfiltration_directive",
                "tool_command_injection",
                "secrecy_directive",
                "forced_output_hijack",
                "ai_address_directive",
            )
        ):
            continue

        # Suppress near-duplicate text already packed
        if any(jaccard_similarity(sl.text, prev_txt) >= dup_threshold for _, _, prev_txt, _ in selected):
            skipped_dups += 1
            continue

        toks = sl.tokens or count_tokens(sl.text)
        remaining = max_tokens - used
        if remaining <= 0:
            truncated = True
            break

        if toks <= remaining:
            selected.append((sl, score, sl.text, toks))
            used += toks
        elif not selected and remaining >= 20:
            # First slice is bigger than entire budget: truncate cleanly
            trimmed, _ = truncate_to_tokens(sl.text, remaining)
            tcount = count_tokens(trimmed)
            selected.append((sl, score, trimmed, tcount))
            used += tcount
            truncated = True
            break
        else:
            truncated = True

    return PackedResult(
        selected=selected,
        tokens_used=used,
        truncated=truncated,
        skipped_duplicates=skipped_dups,
    )

