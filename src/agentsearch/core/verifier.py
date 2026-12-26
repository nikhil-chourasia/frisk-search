"""Deterministic claim-to-passage verifier for Phase 1 (#2).

Checks:
1. Provenance integrity (SHA-256 content_hash + exact source[char_start:char_end] == verbatim_quote).
2. Sentence alignment between claim and passage.
3. Numeric/unit/code mismatch & negation-polarity flip detection for contradictions.
"""

from __future__ import annotations

import re

from agentsearch.core.chunker import compute_content_hash
from agentsearch.schemas import EvidenceSpan, VerifyRequest, VerifyResponse

_WORD_RE = re.compile(r"[a-z0-9][a-z0-9._-]*", re.I)
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_NUM_RE = re.compile(
    r"(?:(?P<prefix>[$€£¥])\s*)?(?<!\w)(?P<num>\d+(?:,\d{3})*(?:\.\d+)?)\s*"
    r"(?P<unit>%|[$€£]|(?:percent|ms|sec|seconds?|gb|mb|kb|tb|usd|eur|gbp|thousand|million|billion|[sxkmb])(?=\b))?",
    re.I,
)
_NEG_WORDS = frozenset({"not", "never", "no", "none", "without", "cannot", "can't", "doesn't", "don't", "isn't", "aren't", "wasn't", "weren't", "won't", "fails", "unsupported", "disabled", "deprecated", "false"})
_STOP = frozenset({"the", "a", "an", "is", "are", "was", "were", "be", "to", "of", "in", "on", "for", "with", "that", "this", "it", "as", "by", "at", "or", "and", "from"})
_ANTONYM_PAIRS: tuple[tuple[str, str], ...] = (
    ("increase", "decrease"),
    ("increased", "decreased"),
    ("rose", "fell"),
    ("higher", "lower"),
    ("above", "below"),
    ("enable", "disable"),
    ("enabled", "disabled"),
    ("allow", "prohibit"),
    ("allowed", "prohibited"),
    ("support", "unsupport"),
    ("supported", "unsupported"),
    ("active", "deprecated"),
    ("profit", "loss"),
    ("surplus", "deficit"),
)
_SCALE_NORM = {
    "thousand": "k",
    "million": "m",
    "billion": "b",
    "percent": "%",
    "$": "usd",
    "€": "eur",
    "£": "gbp",
}


def _stem(word: str) -> str:
    w = word.lower()
    if len(w) <= 3:
        return w
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("sses") and len(w) > 5:
        return w[:-2]
    if w.endswith("es") and len(w) > 4 and w[-3] in "sxzho":
        return w[:-2]
    if w.endswith("s") and not w.endswith(("ss", "us", "is")) and len(w) > 4:
        return w[:-1]
    if w.endswith("ed") and len(w) > 4:
        return w[:-2]
    if w.endswith("ing") and len(w) > 5:
        return w[:-3]
    return w


def _content_terms(text: str) -> set[str]:
    return {
        _stem(w)
        for w in _WORD_RE.findall(text)
        if len(w) >= 2 and w.lower() not in _STOP and w.lower() not in _NEG_WORDS
    }


def _has_negation(text: str) -> bool:
    tokens = {w.lower() for w in re.findall(r"[a-z']+", text.lower())}
    return bool(tokens & _NEG_WORDS)


def _extract_numbers(text: str) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for m in _NUM_RE.finditer(text):
        num = m.group("num").replace(",", "")
        # Normalize trailing .00 for exact matching (e.g. 12.0 == 12)
        if "." in num:
            stripped = num.rstrip("0").rstrip(".")
            num = stripped or "0"
        raw_unit = (m.group("unit") or "").lower().rstrip("s")
        raw_prefix = (m.group("prefix") or "").lower()
        unit = _SCALE_NORM.get(raw_unit, raw_unit)
        if not unit and raw_prefix:
            unit = _SCALE_NORM.get(raw_prefix, raw_prefix)
        out.add((num, unit))
    return out


def _num_val_eq(cn: str, cu: str, ev_nums: set[tuple[str, str]]) -> bool:
    """Return True if (cn, cu) matches any passage number directly or via %<->decimal."""
    for en, eu in ev_nums:
        if cn == en:
            if not cu or not eu or cu == eu or (cu in {"usd", "eur", "gbp"} and eu in {"usd", "eur", "gbp"} and cu == eu):
                return True
            if cu not in {"k", "m", "b", "%"} and eu not in {"k", "m", "b", "%"}:
                return True
        # Percent <-> decimal equivalence (e.g., 12% == 0.12)
        try:
            cf = float(cn)
            ef = float(en)
        except ValueError:
            continue
        if cu == "%" and not eu and abs((cf / 100.0) - ef) < 1e-6:
            return True
        if eu == "%" and not cu and abs((ef / 100.0) - cf) < 1e-6:
            return True
    return False


def _has_antonym_conflict(claim: str, evidence: str) -> tuple[str, str] | None:
    cw = {w.lower() for w in re.findall(r"[a-z]+", claim.lower())}
    ew = {w.lower() for w in re.findall(r"[a-z]+", evidence.lower())}
    for a, b in _ANTONYM_PAIRS:
        if (a in cw and b in ew and b not in cw and a not in ew):
            return (a, b)
        if (b in cw and a in ew and a not in cw and b not in ew):
            return (b, a)
    return None


def verify_claim(req: VerifyRequest) -> VerifyResponse:
    """Verify whether claim is supported, contradicted, or not_found in passage."""
    hash_match: bool | None = None
    quote_match: bool | None = None
    notes: list[str] = []

    if req.citation is not None and req.source_text is not None:
        expected_hash = compute_content_hash(req.source_text)
        hash_match = expected_hash == req.citation.content_hash
        if not hash_match:
            notes.append("content_hash_mismatch")

        c_start = req.citation.char_start
        c_end = req.citation.char_end
        if 0 <= c_start <= c_end <= len(req.source_text):
            extracted = req.source_text[c_start:c_end]
            quote_match = extracted == req.citation.verbatim_quote
            if not quote_match:
                notes.append("verbatim_quote_offset_mismatch")
        else:
            quote_match = False
            notes.append("citation_offset_out_of_bounds")

        if hash_match is False or quote_match is False:
            return VerifyResponse(
                verdict="not_found",
                method="hash_and_offset_check",
                confidence=0.98,
                hash_match=hash_match,
                quote_match=quote_match,
                notes="; ".join(notes),
            )

    claim_terms = _content_terms(req.claim)
    if not claim_terms:
        return VerifyResponse(
            verdict="not_found",
            method="lexical_and_numeric_check",
            confidence=0.5,
            hash_match=hash_match,
            quote_match=quote_match,
            notes="empty_claim_terms",
        )

    # Split passage into sentences with character offsets
    spans: list[tuple[int, int, str]] = []
    pos = 0
    for chunk in _SENT_SPLIT_RE.split(req.passage_text):
        c = chunk.strip()
        if not c:
            continue
        idx = req.passage_text.find(c, pos)
        if idx == -1:
            idx = req.passage_text.find(c)
        if idx >= 0:
            spans.append((idx, idx + len(c), c))
            pos = idx + len(c)
    if not spans:
        spans = [(0, len(req.passage_text), req.passage_text)]

    # Pick best matching sentence (excluding pure auxiliaries "do/does")
    _aux = {"do", "doe", "did", "have", "ha", "had"}
    claim_terms = claim_terms - _aux
    if not claim_terms:
        return VerifyResponse(
            verdict="not_found",
            method="lexical_and_numeric_check",
            confidence=0.5,
            hash_match=hash_match,
            quote_match=quote_match,
            notes="empty_claim_terms",
        )
    best_span = spans[0]
    best_overlap = -1.0
    for start, end, sent in spans:
        st = _content_terms(sent) - _aux
        ov = len(claim_terms & st) / max(len(claim_terms), 1)
        if ov > best_overlap:
            best_overlap = ov
            best_span = (start, end, sent)

    ev_start, ev_end, ev_text = best_span
    evidence = EvidenceSpan(char_start=ev_start, char_end=ev_end, excerpt=ev_text[:300])

    # Numeric terms shouldn't penalize overlap unfairly; check non-numeric overlap separately
    claim_nums = _extract_numbers(req.claim)
    ev_nums = _extract_numbers(ev_text)
    passage_nums = _extract_numbers(req.passage_text)

    # Unit tokens like "ms" match via numeric extraction rather than penalizing prose overlap
    _unit_words = {"ms", "sec", "second", "gb", "mb", "kb", "tb", "usd", "percent"}
    claim_non_num = {t for t in claim_terms if not any(ch.isdigit() for ch in t) and t not in _unit_words}
    ev_terms = _content_terms(ev_text) - _aux
    non_num_overlap = len(claim_non_num & ev_terms) / max(len(claim_non_num), 1) if claim_non_num else best_overlap
    shared_non_num = len(claim_non_num & ev_terms)

    # Also check whole-passage overlap for table rows / multi-line citations
    whole_terms = _content_terms(req.passage_text) - _aux
    whole_non_num_ov = len(claim_non_num & whole_terms) / max(len(claim_non_num), 1) if claim_non_num else 0.0

    # Contradiction 1: conflicting numbers (incl. scale/unit conflicts, allowing %<->decimal)
    if claim_nums and non_num_overlap >= 0.45 and ev_nums:
        unmatched = [(cn, cu) for cn, cu in claim_nums if not _num_val_eq(cn, cu, ev_nums)]
        if unmatched:
            # Distinguish pure numeric mismatch vs scale/unit conflict
            ev_num_vals = {n for n, _ in ev_nums}
            claim_num_vals = {n for n, _ in unmatched}
            if not claim_num_vals.issubset(ev_num_vals):
                missing = sorted(claim_num_vals)
                found = sorted(ev_num_vals)
                return VerifyResponse(
                    verdict="contradicted",
                    method="numeric_conflict_check",
                    confidence=0.88,
                    hash_match=hash_match,
                    quote_match=quote_match,
                    evidence_span=evidence,
                    notes=f"claim numbers {missing} conflict with passage numbers {found}",
                )
            cn, cu = unmatched[0]
            matching_units = sorted({eu for en, eu in ev_nums if en == cn and eu})
            return VerifyResponse(
                verdict="contradicted",
                method="numeric_unit_conflict_check",
                confidence=0.86,
                hash_match=hash_match,
                quote_match=quote_match,
                evidence_span=evidence,
                notes=f"unit conflict for {cn}: claim={cu} vs passage={matching_units}",
            )

    # Contradiction 2: polarity / negation flip (also supports coreference "It does not ..." and frequency vs "never")
    if (
        (non_num_overlap >= 0.55 or (shared_non_num >= 2 and (whole_non_num_ov >= 0.7 or "never" in req.claim.lower() or "never" in ev_text.lower())))
        and _has_negation(req.claim) != _has_negation(ev_text)
    ):
        return VerifyResponse(
            verdict="contradicted",
            method="polarity_conflict_check",
            confidence=0.82,
            hash_match=hash_match,
            quote_match=quote_match,
            evidence_span=evidence,
            notes="negation polarity mismatch between claim and passage",
        )

    # Contradiction 3: directional / status antonym conflict on aligned subject
    if non_num_overlap >= 0.45 and _has_negation(req.claim) == _has_negation(ev_text):
        ant = _has_antonym_conflict(req.claim, ev_text)
        if ant is not None:
            return VerifyResponse(
                verdict="contradicted",
                method="antonym_polarity_check",
                confidence=0.80,
                hash_match=hash_match,
                quote_match=quote_match,
                evidence_span=evidence,
                notes=f"directional/status conflict: claim '{ant[0]}' vs passage '{ant[1]}'",
            )

    # Support check: exact numbers (or %<->decimal equivalents) present + strong lexical alignment
    nums_supported = all(_num_val_eq(cn, cu, passage_nums) for cn, cu in claim_nums)
    cit_note = ""
    if req.citation is not None:
        cit_note = f"offsets={req.citation.char_start}:{req.citation.char_end} hash={req.citation.content_hash[:19]}"
    if nums_supported and (best_overlap >= 0.65 or (non_num_overlap >= 0.65 and claim_nums)):
        conf = min(0.96, 0.72 + 0.24 * max(best_overlap, non_num_overlap))
        note_parts = list(notes) + (["aligned terms and numbers"] if not notes else [])
        if cit_note:
            note_parts.append(cit_note)
        return VerifyResponse(
            verdict="supported",
            method="hash_and_verbatim_match" if hash_match else "lexical_and_numeric_check",
            confidence=round(conf, 3),
            hash_match=hash_match,
            quote_match=quote_match,
            evidence_span=evidence,
            notes="; ".join(note_parts),
        )

    if nums_supported and claim_nums and (
        whole_non_num_ov >= 0.65
        or (len(ev_nums) > 0 and all(n in {x for x, _ in ev_nums} for n, _ in claim_nums) and shared_non_num >= 1 and "|" in ev_text)
    ):
        return VerifyResponse(
            verdict="supported",
            method="table_or_multispan_match",
            confidence=0.80,
            hash_match=hash_match,
            quote_match=quote_match,
            evidence_span=evidence,
            notes="supported across passage/table tokens",
        )

    return VerifyResponse(
        verdict="not_found",
        method="lexical_and_numeric_check",
        confidence=round(max(0.55, 1.0 - max(best_overlap, whole_non_num_ov)), 3),
        hash_match=hash_match,
        quote_match=quote_match,
        evidence_span=evidence if best_overlap > 0.2 else None,
        notes="; ".join(notes) or f"insufficient overlap ({best_overlap:.2f})",
    )
