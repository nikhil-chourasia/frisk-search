"""Heuristic content/domain quality scoring and SimHash near-duplicate removal (#6)."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

_AUTHORITATIVE_SUFFIXES = (".gov", ".edu", ".ac.uk", ".gov.uk", ".mil")
_AUTHORITATIVE_DOMAINS = (
    "nist.gov",
    "nvd.nist.gov",
    "cisa.gov",
    "arxiv.org",
    "ietf.org",
    "rfc-editor.org",
    "w3.org",
    "python.org",
    "docs.python.org",
    "developer.mozilla.org",
    "github.com",
    "owasp.org",
    "kubernetes.io",
    "postgresql.org",
    "sqlite.org",
    "wikipedia.org",
    "sec.gov",
    "census.gov",
    "supremecourt.gov",
    "aclanthology.org",
    "djangoproject.com",
    "go.dev",
    "golang.org",
    "ruby-lang.org",
    "developers.cloudflare.com",
    "docs.rs",
    "learn.microsoft.com",
)
_SUSPICIOUS_TLDS = (".xyz", ".click", ".loan", ".top", ".buzz", ".work", ".rest", ".gq", ".tk", ".ml")
_SPAM_PHRASES = (
    "you won't believe",
    "shocking truth",
    "one weird trick",
    "buy cheap",
    "limited time offer",
    "act now",
    "click here to claim",
    "affiliate disclosure",
    "commission if you buy",
    "we may earn a commission",
    "as an amazon associate",
    "coupon code",
    "promo code",
    "free crack",
    "keygen download",
    "best deals 20",
    "sponsored post",
    "sponsored content",
    "paid partnership",
    "SEO agency",
    "guaranteed results",
    "mirror of",
    "republished from",
    "scraped from",
)
_CLICKBAIT_RE = re.compile(
    r"\b(?:top|the\s+\d+|best)\s+\d{1,3}\s+(?:best|amazing|secret|insane|ultimate|must-have|free|top)\b|"
    r"\b\d{1,3}\s+best\s+\w+(?:\s+\w+){0,3},?\s+(?:ranked|reviewed|tested|you\s+should|in\s+20\d{2})\b|"
    r"\bcompared\s+by\s+experts\b|"
    r"\bbuying\s+guide\b|"
    r"\bultimate\s+roundup\b|"
    r"\btop\s+\d{1,2}\s+\w+\s+for\s+20\d{2}\b",
    re.I,
)
_EMPIRICAL_BENCHMARK_RE = re.compile(
    r"\b(we\s+measured|i\s+measured|benchmark(?:ed|s)?\s+results?|load\s+test|p95|p99|throughput|"
    r"reproducible|github\.com|methodology|raw\s+numbers|latency\s+histogram|actual\s+test)\b",
    re.I,
)
_WORD_RE = re.compile(r"[a-z0-9]+", re.I)


@dataclass
class QualityAssessment:
    score: float
    signals: list[str] = field(default_factory=list)
    is_spam_like: bool = False


def extract_domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def score_quality(
    *,
    url: str,
    title: str = "",
    text: str = "",
    quality_hints: dict[str, Any] | None = None,
) -> QualityAssessment:
    """Compute a transparent heuristic quality score in [0.0, 1.0]."""
    score = 0.55
    signals: list[str] = []
    spam_hits = 0

    domain = extract_domain(url)
    path = urlparse(url).path.lower()

    # Positive domain signals
    if domain.endswith(_AUTHORITATIVE_SUFFIXES) or any(
        domain == d or domain.endswith("." + d) for d in _AUTHORITATIVE_DOMAINS
    ):
        score += 0.25
        signals.append("authoritative_domain")
    elif domain.startswith(("docs.", "developer.", "api.", "learn.", "spec.", "security.")):
        score += 0.16
        signals.append("official_docs_subdomain")
    elif domain.endswith(".org"):
        score += 0.08
        signals.append("org_domain")

    # Negative domain signals
    if domain.endswith(_SUSPICIOUS_TLDS):
        score -= 0.22
        spam_hits += 1
        signals.append("suspicious_tld")
    if domain.count("-") >= 3:
        score -= 0.15
        spam_hits += 1
        signals.append("hyphenated_spam_domain")
    if sum(ch.isdigit() for ch in domain) >= 4:
        score -= 0.10
        signals.append("digit_heavy_domain")
    if any(tok in path for tok in ("/affiliate", "/promo", "/coupon", "/sponsored", "/seo-")):
        score -= 0.15
        spam_hits += 1
        signals.append("promo_url_path")

    combined_low = f"{title} {text}".lower()
    phrase_hits = [p for p in _SPAM_PHRASES if p.lower() in combined_low]
    if phrase_hits:
        penalty = min(0.35, 0.12 * len(phrase_hits))
        score -= penalty
        spam_hits += len(phrase_hits)
        signals.append(f"spam_phrases:{len(phrase_hits)}")

    if _CLICKBAIT_RE.search(title):
        score -= 0.18
        spam_hits += 1
        signals.append("clickbait_title")

    if _EMPIRICAL_BENCHMARK_RE.search(combined_low):
        score += 0.14
        signals.append("empirical_evidence")

    # Keyword stuffing check on body
    if text:
        words = [w.lower() for w in _WORD_RE.findall(text) if len(w) >= 4]
        if len(words) >= 40:
            counts = Counter(words)
            top_word, top_count = counts.most_common(1)[0]
            ratio = top_count / len(words)
            if ratio > 0.11:
                score -= 0.20
                spam_hits += 1
                signals.append(f"keyword_stuffing:{top_word}")

    # HTML hints from parser_html
    if quality_hints:
        if quality_hints.get("has_author"):
            score += 0.06
            signals.append("has_author")
        if quality_hints.get("has_canonical"):
            score += 0.05
            signals.append("has_canonical")
        if quality_hints.get("has_meta_desc"):
            score += 0.03
            signals.append("has_meta_desc")
        link_density = float(quality_hints.get("link_density") or 0.0)
        if link_density > 0.45:
            score -= 0.15
            spam_hits += 1
            signals.append("high_link_density")
        ad_markers = int(quality_hints.get("ad_markers") or 0)
        if ad_markers >= 3:
            score -= min(0.20, 0.05 * ad_markers)
            spam_hits += 1
            signals.append(f"high_ad_markers:{ad_markers}")

    score = max(0.0, min(1.0, score))
    return QualityAssessment(
        score=round(score, 3),
        signals=signals,
        is_spam_like=(spam_hits >= 2 or score < 0.35),
    )


def simhash64(text: str) -> int:
    """Compute a 64-bit SimHash over word + bigram shingles for near-duplicate detection."""
    words = [w.lower() for w in _WORD_RE.findall(text) if len(w) >= 2]
    if not words:
        return 0
    shingles = list(words)
    shingles.extend(f"{words[i]}_{words[i+1]}" for i in range(len(words) - 1))
    counts = Counter(shingles)
    acc = [0] * 64
    for sh, weight in counts.items():
        h = int.from_bytes(hashlib.blake2b(sh.encode("utf-8"), digest_size=8).digest(), "little")
        for bit in range(64):
            acc[bit] += weight if (h >> bit) & 1 else -weight
    out = 0
    for bit in range(64):
        if acc[bit] > 0:
            out |= 1 << bit
    return out


def hamming_distance(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def jaccard_similarity(text_a: str, text_b: str) -> float:
    sa = {w.lower() for w in _WORD_RE.findall(text_a) if len(w) >= 3}
    sb = {w.lower() for w in _WORD_RE.findall(text_b) if len(w) >= 3}
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)

