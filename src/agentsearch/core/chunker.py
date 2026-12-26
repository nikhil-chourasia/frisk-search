"""Chunker producing stable slice_ids, exact char offsets, and SHA-256 hashes (#1, #2)."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from agentsearch.core.injection_filter import scan_text_for_injections
from agentsearch.core.parser_models import ParsedDocument
from agentsearch.core.tokens import count_tokens
from agentsearch.schemas import InjectionRisk, SecurityInfo
from agentsearch.store.sqlite_store import StoredSlice

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slug(text: str, max_len: int = 24) -> str:
    s = _SLUG_RE.sub("_", text.lower()).strip("_")
    return s[:max_len].strip("_") or "block"


def compute_content_hash(normalized_text: str) -> str:
    return "sha256:" + hashlib.sha256(normalized_text.encode("utf-8")).hexdigest()


@dataclass
class ChunkedDocument:
    normalized_text: str
    content_hash: str
    slices: list[StoredSlice]
    security: SecurityInfo


def chunk_document(
    url: str,
    doc: ParsedDocument,
    *,
    fetched_at: str,
    base_quality_score: float = 0.5,
) -> ChunkedDocument:
    """Convert a ParsedDocument into slices with byte-exact verbatim citations.

    Invariant: normalized_text[s.char_start:s.char_end] == s.verbatim_quote.
    """
    parts: list[str] = []
    cursor = 0
    slices: list[StoredSlice] = []
    flagged_ids: list[str] = []
    all_flags: set[str] = set(doc.hidden_flags)
    max_score = 0
    if doc.hidden_flags:
        # Hidden elements with injection flags contribute baseline risk
        hscan = scan_text_for_injections(" ".join(doc.hidden_texts), extra_flags=doc.hidden_flags)
        max_score = max(max_score, hscan.score)
        all_flags.update(hscan.flags)

    for idx, block in enumerate(doc.blocks):
        text = block.text.strip()
        if not text:
            continue
        sep = "\n\n" if parts else ""
        start = cursor + len(sep)
        end = start + len(text)
        parts.append(sep + text)
        cursor = end

        scan = scan_text_for_injections(text)
        risk_flags = scan.flags
        if scan.score >= 2:
            flagged_ids.append(f"s_{idx:02d}_{block.kind}_{_slug(block.title)}")
        max_score = max(max_score, scan.score)
        all_flags.update(risk_flags)

        slice_id = f"s_{idx:02d}_{block.kind}_{_slug(block.title)}"
        slices.append(
            StoredSlice(
                url=url,
                slice_id=slice_id,
                kind=block.kind,
                heading_path=block.heading_path,
                title=block.title,
                text=text,
                structured_data=block.structured_data,
                verbatim_quote=text,
                char_start=start,
                char_end=end,
                content_hash="",  # filled after joining normalized_text
                fetched_at=fetched_at,
                tokens=count_tokens(text),
                risk_flags=risk_flags,
                quality_score=base_quality_score,
                extra=dict(block.extra),
            )
        )

    normalized_text = "".join(parts)
    content_hash = compute_content_hash(normalized_text)
    for sl in slices:
        sl.content_hash = content_hash

    if max_score >= 3:
        risk: InjectionRisk = "high"
    elif max_score == 2:
        risk = "medium"
    elif max_score == 1:
        risk = "low"
    else:
        risk = "none"

    security = SecurityInfo(
        untrusted_content=True,
        hidden_elements_stripped=doc.hidden_elements_stripped,
        injection_risk=risk,
        risk_flags=sorted(all_flags),
        flagged_slice_ids=flagged_ids,
    )
    return ChunkedDocument(
        normalized_text=normalized_text,
        content_hash=content_hash,
        slices=slices,
        security=security,
    )

