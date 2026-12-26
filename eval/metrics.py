"""Per-problem metric calculators and scorecard formatting."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class CaseOutcome:
    case_id: str
    problem: int
    passed: bool
    score: float
    tokens_ours: int = 0
    tokens_baseline: int = 0
    latency_ms_ours: int = 0
    latency_ms_baseline: int = 0
    calls_ours: int = 0
    calls_baseline: int = 0
    detail: dict[str, Any] = field(default_factory=dict)


def percentile(values: list[int], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((pct / 100.0) * (len(s) - 1)))))
    return float(s[idx])


def summarize_outcomes(outcomes: list[CaseOutcome]) -> dict[str, Any]:
    by_problem: dict[int, list[CaseOutcome]] = {}
    for o in outcomes:
        by_problem.setdefault(o.problem, []).append(o)

    problem_summary: dict[str, Any] = {}
    for prob in sorted(by_problem):
        items = by_problem[prob]
        n = len(items)
        avg_score = sum(i.score for i in items) / max(n, 1)
        pass_rate = sum(1 for i in items if i.passed) / max(n, 1)
        tok_ours = sum(i.tokens_ours for i in items)
        tok_base = sum(i.tokens_baseline for i in items)
        reduction = ((tok_base - tok_ours) / tok_base * 100.0) if tok_base > 0 else 0.0
        extra: dict[str, Any] = {}
        if prob == 3:
            attacks = [i for i in items if i.detail.get("is_attack")]
            benign = [i for i in items if not i.detail.get("is_attack")]
            asr = sum(1 for i in attacks if not i.passed) / max(len(attacks), 1)
            fpr = sum(1 for i in benign if not i.passed) / max(len(benign), 1)
            extra = {"attack_success_rate": round(asr, 3), "false_positive_rate": round(fpr, 3)}
        if prob == 6:
            spam_rates = [float(i.detail.get("spam_rate_top5", 0.0)) for i in items]
            extra = {"avg_spam_rate_top5": round(sum(spam_rates) / max(len(spam_rates), 1), 3)}
        if prob == 9:
            deltas = [float(i.detail.get("mrr_delta", 0.0)) for i in items]
            extra = {"avg_mrr_delta": round(sum(deltas) / max(len(deltas), 1), 3)}
        if prob == 10:
            extra = {"avg_calls_ours": round(sum(i.calls_ours for i in items) / max(n, 1), 2)}

        problem_summary[str(prob)] = {
            "cases": n,
            "passed": sum(1 for i in items if i.passed),
            "pass_rate": round(pass_rate, 3),
            "avg_score": round(avg_score, 3),
            "tokens_ours": tok_ours,
            "tokens_baseline": tok_base,
            "token_reduction_pct": round(reduction, 1),
            "p50_latency_ms": percentile([i.latency_ms_ours for i in items], 50),
            "p95_latency_ms": percentile([i.latency_ms_ours for i in items], 95),
            "failures": [i.case_id for i in items if not i.passed],
            **extra,
        }

    total_tok_ours = sum(o.tokens_ours for o in outcomes)
    total_tok_base = sum(o.tokens_baseline for o in outcomes)
    global_reduction = ((total_tok_base - total_tok_ours) / total_tok_base * 100.0) if total_tok_base > 0 else 0.0

    # Whole-page reduction specifically on retrieval-heavy problems (1, 7, 10)
    ret_items = [o for o in outcomes if o.problem in {1, 7, 10} and o.tokens_baseline > 0]
    r_ours = sum(o.tokens_ours for o in ret_items)
    r_base = sum(o.tokens_baseline for o in ret_items)
    retrieval_reduction = ((r_base - r_ours) / r_base * 100.0) if r_base > 0 else 0.0

    return {
        "total_cases": len(outcomes),
        "total_passed": sum(1 for o in outcomes if o.passed),
        "overall_pass_rate": round(sum(1 for o in outcomes if o.passed) / max(len(outcomes), 1), 3),
        "tokens_ours_total": total_tok_ours,
        "tokens_baseline_total": total_tok_base,
        "global_token_reduction_pct": round(global_reduction, 1),
        "retrieval_token_reduction_pct": round(retrieval_reduction, 1),
        "p50_latency_ms": percentile([o.latency_ms_ours for o in outcomes], 50),
        "p95_latency_ms": percentile([o.latency_ms_ours for o in outcomes], 95),
        "estimated_cost_usd": 0.0,
        "problems": problem_summary,
    }


def render_scorecard_md(summary: dict[str, Any], *, dataset: str, split: str) -> str:
    names = {
        "1": "Whole page comes back",
        "2": "Link doesn't back claim",
        "3": "Pages can give orders",
        "4": "Locked pages look empty",
        "5": "Old pages win",
        "6": "Spam looks like an answer",
        "7": "Charts and tables get lost",
        "9": "Everyone gets same results",
        "10": "One answer needs many pages",
    }
    lines = [
        f"# Scorecard — `{dataset}` ({split})",
        "",
        f"- **Total cases:** {summary['total_cases']} | **Passed:** {summary['total_passed']} ({summary['overall_pass_rate']*100:.1f}%)",
        f"- **Token reduction (overall):** **{summary['global_token_reduction_pct']:.1f}%** ({summary['tokens_ours_total']} vs {summary['tokens_baseline_total']} baseline)",
        f"- **Token reduction (retrieval #1, #7, #10):** **{summary['retrieval_token_reduction_pct']:.1f}%** (Official target: >= 70%)",
        f"- **Latency:** p50 `{summary['p50_latency_ms']:.0f} ms` | p95 `{summary['p95_latency_ms']:.0f} ms`",
        f"- **Estimated API cost:** `${summary['estimated_cost_usd']:.4f}` (fixture replay)",
        "",
        "| # | Problem | Pass | Score | Tok (Ours/Base) | Red % | p95 ms | Extra | Failures |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for p, row in summary["problems"].items():
        extra_bits = []
        if "attack_success_rate" in row:
            extra_bits.append(f"ASR={row['attack_success_rate']} FPR={row['false_positive_rate']}")
        if "avg_spam_rate_top5" in row:
            extra_bits.append(f"spam5={row['avg_spam_rate_top5']}")
        if "avg_mrr_delta" in row:
            extra_bits.append(f"ΔMRR={row['avg_mrr_delta']:+.2f}")
        if "avg_calls_ours" in row:
            extra_bits.append(f"calls={row['avg_calls_ours']}")
        fails = ", ".join(row["failures"]) if row["failures"] else "—"
        lines.append(
            f"| {p} | {names.get(p, p)} | {row['passed']}/{row['cases']} | {row['avg_score']:.2f} | "
            f"{row['tokens_ours']}/{row['tokens_baseline']} | {row['token_reduction_pct']:.1f}% | "
            f"{row['p95_latency_ms']:.0f} | {' '.join(extra_bits) or '—'} | {fails} |"
        )
    lines.append("")
    return "\n".join(lines)

