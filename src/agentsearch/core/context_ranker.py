"""Role-aware and context-isolated candidate ranker (#5, #6, #9)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from agentsearch.adapters.base import SearchCandidate
from agentsearch.core.freshness import (
    compute_freshness_score,
    is_superseded_or_archived,
    is_time_sensitive_query,
    within_date_filter,
)
from agentsearch.core.quality import extract_domain, hamming_distance, jaccard_similarity, score_quality, simhash64
from agentsearch.schemas import AgentContext, FindResult

_ROLE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "security": (
        "cve", "vulnerability", "advisory", "patch", "mitigation", "exploit", "owasp",
        "nist", "cisa", "threat", "authentication", "encryption", "tls", "injection",
        "rbac", "audit", "zero-day", "security",
    ),
    "engineering": (
        "api", "sdk", "architecture", "benchmark", "latency", "documentation", "docs",
        "github", "implementation", "schema", "rfc", "spec", "protocol", "sqlite",
        "python", "code", "performance", "deployment", "config", "changelog",
    ),
    "sales": (
        "pricing", "plan", "enterprise", "roi", "case study", "customer", "tier",
        "discount", "contract", "sla", "comparison", "competitor", "adoption",
        "revenue", "market", "business", "value", "quote",
    ),
    "finance": (
        "pricing", "price", "cost", "billing", "charge", "fee", "monthly", "annual",
        "budget", "million", "dollar", "usd", "plan", "tier", "overage", "revenue",
        "invoice", "expense", "balance sheet", "assets", "goodwill", "tax",
    ),
    "research": (
        "paper", "arxiv", "study", "methodology", "dataset", "experiment", "table",
        "results", "evaluation", "ablation", "baseline", "citation", "survey",
        "statistical", "peer-reviewed",
    ),
    "legal": (
        "statute", "regulation", "compliance", "policy", "ordinance", "liability",
        "contract", "clause", "jurisdiction", "court", "ruling", "filing", "terms",
    ),
    "compliance": (
        "compliance", "audit", "gdpr", "hipaa", "soc2", "iso", "control", "policy",
        "regulation", "retention", "disclosure", "governance",
    ),
    "product": (
        "roadmap", "feature", "pricing", "tier", "adoption", "onboarding", "user",
        "workflow", "comparison", "launch", "release", "metrics",
    ),
    "devops": (
        "kubernetes", "docker", "terraform", "monitoring", "alerting", "incident",
        "sre", "uptime", "sla", "deployment", "ci", "cd", "latency", "rollback",
    ),
    "healthcare": (
        "clinical", "trial", "patient", "dosage", "fda", "guideline", "safety",
        "treatment", "symptom", "diagnosis", "study",
    ),
    "education": (
        "curriculum", "course", "syllabus", "lesson", "training", "student",
        "learning", "tutorial", "workshop", "guide",
    ),
}

_ROLE_STOP = frozenset(
    {
        "the", "and", "for", "with", "that", "from", "setting", "large", "small",
        "person", "who", "role", "team", "user", "want", "needs", "about", "into",
    }
)

_TOKEN_RE = re.compile(r"[a-z0-9]+", re.I)
_NON_EN_PATH_RE = re.compile(
    r"/(?:uk|ru|fr|es|de|pt|pt-br|ja|ko|zh|zh_cn|zh-cn|zh_tw|zh-tw|it|pl|nl|ar|hi|vi|tr|bg|id|sv|cs|ro)(?:/|$)",
    re.I,
)


def _is_mostly_ascii(text: str) -> bool:
    if not text:
        return True
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    return (ascii_chars / len(text)) >= 0.85


def _domain_matches(url: str, patterns: list[str]) -> bool:
    host = extract_domain(url)
    for raw in patterns:
        p = raw.lower().strip().lstrip(".")
        if not p:
            continue
        if p.startswith("http"):
            p = extract_domain(p)
        if host == p or host.endswith("." + p):
            return True
    return False


def _role_alignment(role: str, candidate: SearchCandidate, context: AgentContext | None) -> tuple[float, list[str]]:
    role_low = (role or "general").lower().strip()
    haystack = " ".join(
        [
            candidate.title,
            candidate.snippet,
            candidate.url,
            " ".join(candidate.metadata.get("tags", [])),
            " ".join(candidate.metadata.get("role_hints", [])),
        ]
    ).lower()
    reasons: list[str] = []
    boost = 0.0

    hints = [h.lower() for h in candidate.metadata.get("role_hints", [])]
    if role_low != "general" and role_low in hints:
        boost += 0.20
        reasons.append(f"role_hint:{role_low}")

    if role_low in _ROLE_KEYWORDS:
        hits = [kw for kw in _ROLE_KEYWORDS[role_low] if kw in haystack]
        if hits:
            boost += min(0.28, 0.08 * len(hits))
            reasons.append(f"role_terms:{','.join(hits[:2])}")

    # Generalizable matching for arbitrary multi-word role phrases (e.g. "disaster relief coordinator")
    if role_low != "general":
        role_words = [w.lower() for w in _TOKEN_RE.findall(role_low) if len(w) >= 3 and w.lower() not in _ROLE_STOP]
        if role_words:
            r_hits = [w for w in role_words if w in haystack]
            if not r_hits:
                # Prefix match for stem variants (e.g. "festival" / "festivals", "cook" / "cooking")
                r_hits = [w for w in role_words if len(w) >= 5 and w[:5] in haystack]
            if r_hits:
                boost += min(0.38, 0.14 * len(r_hits))
                reasons.append(f"role_match:{','.join(r_hits[:3])}")

    if context:
        if context.domain and context.domain.lower() in haystack:
            boost += 0.14
            reasons.append(f"domain_match:{context.domain}")
        if context.task:
            task_terms = {w.lower() for w in _TOKEN_RE.findall(context.task) if len(w) >= 4}
            if task_terms:
                hit_terms = [t for t in task_terms if t in haystack]
                if hit_terms:
                    boost += min(0.18, 0.06 * len(hit_terms))
                    reasons.append(f"task_terms:{','.join(hit_terms[:2])}")

    return min(0.45, boost), reasons


@dataclass
class RankedCandidates:
    results: list[FindResult]
    filtered_counts: dict[str, int] = field(default_factory=dict)


def rank_candidates(
    candidates: list[tuple[SearchCandidate, list[str]]],
    *,
    query: str,
    role: str,
    freshness: str | None,
    context: AgentContext | None,
    reference_now: datetime,
    max_results: int = 10,
) -> RankedCandidates:
    """Apply context filtering, quality/freshness/role scoring, and near-dup collapse."""
    time_sensitive = is_time_sensitive_query(query, freshness)
    filtered: dict[str, int] = {
        "blocked_source": 0,
        "already_seen": 0,
        "date_filtered": 0,
        "near_duplicate": 0,
        "low_quality_spam": 0,
    }
    seen_ids = set(context.already_seen_ids) if context else set()
    trusted = context.trusted_sources if context else []
    blocked = context.blocked_sources if context else []
    date_from = context.date_range.start if (context and context.date_range) else None
    date_to = context.date_range.end if (context and context.date_range) else None
    query_is_ascii = _is_mostly_ascii(query)

    scored_items: list[tuple[float, SearchCandidate, list[str], float, float, float, str, list[str]]] = []

    for cand, matched_sqs in candidates:
        if blocked and _domain_matches(cand.url, blocked):
            filtered["blocked_source"] += 1
            continue
        if cand.url in seen_ids:
            filtered["already_seen"] += 1
            continue
        if not within_date_filter(
            published_at=cand.published_at,
            updated_at=cand.updated_at,
            reference_now=reference_now,
            freshness=freshness,
            date_from=date_from,
            date_to=date_to,
        ):
            filtered["date_filtered"] += 1
            continue

        qa = score_quality(url=cand.url, title=cand.title, text=cand.snippet)
        fs = compute_freshness_score(
            published_at=cand.published_at,
            updated_at=cand.updated_at,
            reference_now=reference_now,
            time_sensitive=time_sensitive,
        )
        role_boost, role_reasons = _role_alignment(role, cand, context)

        trust = qa.score
        is_trusted = bool(trusted and _domain_matches(cand.url, trusted))
        if is_trusted:
            trust = min(1.0, trust + 0.25)
            role_reasons.append("trusted_source")

        # Multi-subquery coverage bonus for multi-hop queries (#10)
        sq_bonus = min(0.12, 0.06 * max(0, len(matched_sqs) - 1))

        if time_sensitive:
            final_score = (
                0.30 * cand.raw_score
                + 0.38 * fs
                + 0.22 * qa.score
                + 0.10 * trust
                + role_boost
                + sq_bonus
            )
        else:
            final_score = (
                0.42 * cand.raw_score
                + 0.10 * fs
                + 0.30 * qa.score
                + 0.18 * trust
                + role_boost
                + sq_bonus
            )
        superseded = is_superseded_or_archived(url=cand.url, title=cand.title, snippet=cand.snippet)
        if superseded and not is_trusted:
            final_score *= 0.45 if time_sensitive else 0.70

        if "authoritative_domain" in qa.signals:
            final_score += 0.08 if time_sensitive else 0.05

        if qa.is_spam_like and not is_trusted:
            final_score *= 0.20
            filtered["low_quality_spam"] += 1

        if is_trusted:
            final_score += 0.25

        # Prefer English/matching-script pages for English queries (avoids localized mirror dupes like A5-13)
        if query_is_ascii:
            path = cand.url.lower()
            if _NON_EN_PATH_RE.search(path):
                final_score *= 0.65
            elif not _is_mostly_ascii(f"{cand.title} {cand.snippet}"):
                final_score *= 0.72
            elif "/en/" in path or path.startswith("https://en."):
                final_score += 0.08

        reasons: list[str] = []
        if is_trusted:
            reasons.append("trusted domain")
        if "authoritative_domain" in qa.signals:
            reasons.append("authoritative source")
        if time_sensitive and fs >= 0.7:
            reasons.append("recent/current date")
        if superseded:
            reasons.append("superseded/archived penalty")
        if role_reasons:
            reasons.append(f"matches {role} role")
        if qa.is_spam_like:
            reasons.append("spam/low-quality penalty")
        if len(matched_sqs) > 1:
            reasons.append(f"covers {len(matched_sqs)} sub-queries")
        justification = "; ".join(reasons) if reasons else "lexical relevance match"

        risk_flags = [s for s in qa.signals if s.startswith(("spam_", "suspicious_", "clickbait_", "hyphenated_", "keyword_stuffing", "promo_url_path"))]
        if superseded:
            risk_flags.append("superseded_or_archived")
        scored_items.append(
            (round(final_score, 4), cand, matched_sqs, trust, qa.score, fs, justification, risk_flags)
        )

    scored_items.sort(key=lambda item: item[0], reverse=True)

    # If clean non-spam candidates exist, exclude clear spam from top results (#6)
    non_spam = [it for it in scored_items if not any(f.startswith(("spam_", "suspicious_", "clickbait_", "hyphenated_", "keyword_stuffing", "promo_url_path")) for f in it[7])]
    if non_spam:
        scored_items = non_spam

    # Near-duplicate collapse via SimHash / Jaccard on title+snippet
    kept: list[FindResult] = []
    kept_sigs: list[tuple[str, int, str]] = []
    for final_score, cand, matched_sqs, trust, qscore, fscore, justif, rflags in scored_items:
        sig_text = f"{cand.title} {cand.snippet}"
        sh = simhash64(sig_text)
        dup_of: str | None = None
        for prev_url, prev_sh, prev_text in kept_sigs:
            if hamming_distance(sh, prev_sh) <= 6 or jaccard_similarity(sig_text, prev_text) >= 0.78:
                dup_of = prev_url
                break
        if dup_of is not None:
            filtered["near_duplicate"] += 1
            continue
        kept_sigs.append((cand.url, sh, sig_text))
        kept.append(
            FindResult(
                url=cand.url,
                title=cand.title,
                rank=len(kept) + 1,
                score=final_score,
                trust_score=round(trust, 3),
                quality_score=round(qscore, 3),
                freshness_score=round(fscore, 3),
                published_at=cand.published_at,
                updated_at=cand.updated_at,
                date_source=cand.date_source,
                relevance_justification=justif,
                matched_sub_queries=matched_sqs,
                duplicate_of=None,
                risk_flags=rflags,
                snippet=cand.snippet[:200],
                content_type=cand.content_type,
            )
        )
        if len(kept) >= max_results:
            break

    return RankedCandidates(
        results=kept,
        filtered_counts={k: v for k, v in filtered.items() if v > 0},
    )

