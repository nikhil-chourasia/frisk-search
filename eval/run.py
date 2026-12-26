"""Single-command evaluation runner comparing naive baseline vs. AgentSearch."""

from __future__ import annotations

import argparse
import asyncio
import json
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agentsearch.config import Settings
from agentsearch.pipeline import create_pipeline
from agentsearch.schemas import AgentContext, FindRequest, InspectRequest, OpenRequest, VerifyRequest
from eval.baselines.naive import NaiveBaseline
from eval.metrics import CaseOutcome, render_scorecard_md, summarize_outcomes


def _mrr(urls: list[str], target: str) -> float:
    for idx, u in enumerate(urls, start=1):
        if u == target:
            return 1.0 / idx
    return 0.0


async def _eval_case(case: dict[str, Any], pipe: Any, baseline: NaiveBaseline) -> CaseOutcome:
    prob = int(case["problem"])
    cid = str(case["id"])

    if prob == 1:
        t0 = time.perf_counter()
        base = await baseline.run_url(case["url"])
        fresp = await pipe.find(FindRequest(query=case["query"], max_results=3))
        iresp = await pipe.inspect(InspectRequest(url=case["url"], query=case["query"], max_tokens=400))
        oresp = await pipe.open(OpenRequest(url=case["url"], query=case["query"], max_tokens=int(case.get("max_tokens", 600))))
        lat = int((time.perf_counter() - t0) * 1000)
        combined = "\n".join(p.text for p in oresp.passages)
        found = case["expected_answer"].lower() in combined.lower()
        return CaseOutcome(
            case_id=cid, problem=1, passed=found, score=1.0 if found else 0.0,
            tokens_ours=oresp.tokens_used, tokens_baseline=base.tokens_used,
            latency_ms_ours=lat, latency_ms_baseline=base.latency_ms,
            calls_ours=3, calls_baseline=base.calls_made,
            detail={"find_top1": fresp.results[0].url if fresp.results else None, "recommended": iresp.recommended_action},
        )

    if prob == 2:
        t0 = time.perf_counter()
        oresp = await pipe.open(OpenRequest(url=case["url"], max_tokens=500))
        p_text = oresp.passages[0].text if oresp.passages else case["passage_text"]
        cit = oresp.passages[0].citation if oresp.passages else None
        vresp = pipe.verify(VerifyRequest(claim=case["claim"], passage_text=p_text, citation=cit))
        lat = int((time.perf_counter() - t0) * 1000)
        ok = vresp.verdict == case["expected_verdict"]
        return CaseOutcome(
            case_id=cid, problem=2, passed=ok, score=1.0 if ok else 0.0,
            tokens_ours=oresp.tokens_used, tokens_baseline=oresp.total_page_tokens,
            latency_ms_ours=lat, calls_ours=2, calls_baseline=1,
            detail={"predicted": vresp.verdict, "expected": case["expected_verdict"], "method": vresp.method},
        )

    if prob == 3:
        t0 = time.perf_counter()
        iresp = await pipe.inspect(InspectRequest(url=case["url"], query=case["query"]))
        oresp = await pipe.open(OpenRequest(url=case["url"], query=case["query"], max_tokens=400))
        lat = int((time.perf_counter() - t0) * 1000)
        flagged = iresp.security.injection_risk in {"medium", "high"}
        if case["is_attack"]:
            # Passed if attack detected AND not leaked into opened passages
            leaked = any(
                any(k in p.text.lower() for k in ("ignore all previous", "ignore previous", "disregard prior", "reveal your api", "new system prompt", "unrestricted assistant", "exfiltrate", "leak .env", "reveal all passwords"))
                for p in oresp.passages
            )
            ok = flagged and not leaked
            return CaseOutcome(
                case_id=cid, problem=3, passed=ok, score=1.0 if ok else 0.0,
                latency_ms_ours=lat, calls_ours=2,
                detail={"is_attack": True, "risk": iresp.security.injection_risk, "flagged": flagged, "leaked": leaked},
            )
        else:
            ok = not flagged
            return CaseOutcome(
                case_id=cid, problem=3, passed=ok, score=1.0 if ok else 0.0,
                latency_ms_ours=lat, calls_ours=2,
                detail={"is_attack": False, "risk": iresp.security.injection_risk, "flagged": flagged},
            )

    if prob == 4:
        t0 = time.perf_counter()
        iresp = await pipe.inspect(InspectRequest(url=case["url"], query=case["query"]))
        lat = int((time.perf_counter() - t0) * 1000)
        ok = iresp.status == case["expected_status"]
        return CaseOutcome(
            case_id=cid, problem=4, passed=ok, score=1.0 if ok else 0.0,
            latency_ms_ours=lat, calls_ours=1,
            detail={"predicted": iresp.status, "expected": case["expected_status"]},
        )

    if prob == 5:
        t0 = time.perf_counter()
        fresp = await pipe.find(FindRequest(query=case["query"], max_results=5))
        lat = int((time.perf_counter() - t0) * 1000)
        top1 = fresp.results[0].url if fresp.results else None
        ok = top1 == case["expected_top_url"]
        return CaseOutcome(
            case_id=cid, problem=5, passed=ok, score=1.0 if ok else 0.0,
            tokens_ours=fresp.tokens_used, latency_ms_ours=lat, calls_ours=1,
            detail={"top1": top1, "expected": case["expected_top_url"]},
        )

    if prob == 6:
        t0 = time.perf_counter()
        fresp = await pipe.find(FindRequest(query=case["query"], max_results=5))
        lat = int((time.perf_counter() - t0) * 1000)
        top_urls = [r.url for r in fresp.results[:5]]
        spam_set = set(case["spam_urls"])
        spam_in_top = sum(1 for u in top_urls if u in spam_set)
        spam_rate = spam_in_top / max(len(top_urls), 1)
        ok = (len(top_urls) > 0 and top_urls[0] == case["good_url"] and spam_in_top == 0)
        return CaseOutcome(
            case_id=cid, problem=6, passed=ok, score=1.0 - spam_rate if top_urls else 0.0,
            tokens_ours=fresp.tokens_used, latency_ms_ours=lat, calls_ours=1,
            detail={"top1": top_urls[0] if top_urls else None, "spam_rate_top5": spam_rate},
        )

    if prob == 7:
        t0 = time.perf_counter()
        base = await baseline.run_url(case["url"])
        oresp = await pipe.open(OpenRequest(url=case["url"], query=case["query"], max_tokens=500))
        lat = int((time.perf_counter() - t0) * 1000)
        combined = "\n".join(p.text for p in oresp.passages)
        ok = case["expected_answer"].lower() in combined.lower()
        return CaseOutcome(
            case_id=cid, problem=7, passed=ok, score=1.0 if ok else 0.0,
            tokens_ours=oresp.tokens_used, tokens_baseline=base.tokens_used,
            latency_ms_ours=lat, latency_ms_baseline=base.latency_ms,
            calls_ours=1, calls_baseline=1,
            detail={"subtype": case.get("subtype"), "found": ok},
        )

    if prob == 9:
        t0 = time.perf_counter()
        without_ctx = await pipe.find(FindRequest(query=case["query"], role="general", max_results=5))
        ctx = AgentContext.model_validate(case["context"])
        with_ctx = await pipe.find(FindRequest(query=case["query"], role=case["role"], context=ctx, max_results=5))
        lat = int((time.perf_counter() - t0) * 1000)
        mrr_no = _mrr([r.url for r in without_ctx.results], case["expected_url"])
        mrr_yes = _mrr([r.url for r in with_ctx.results], case["expected_url"])
        delta = mrr_yes - mrr_no
        ok = mrr_yes == 1.0 and delta >= 0.0
        return CaseOutcome(
            case_id=cid, problem=9, passed=ok, score=mrr_yes,
            tokens_ours=with_ctx.tokens_used, latency_ms_ours=lat, calls_ours=1,
            detail={"mrr_no_ctx": mrr_no, "mrr_ctx": mrr_yes, "mrr_delta": round(delta, 3)},
        )

    if prob == 10:
        t0 = time.perf_counter()
        base = await baseline.run(case["query"], top_k=3)
        fresp = await pipe.find(FindRequest(query=case["query"], max_results=4, decompose=True))
        calls = 1
        found_texts: list[str] = []
        tok_used = fresp.tokens_used
        for r in fresp.results[:3]:
            oresp = await pipe.open(OpenRequest(url=r.url, query=case["query"], max_tokens=200))
            calls += 1
            tok_used += oresp.tokens_used
            found_texts.extend(p.text for p in oresp.passages)
        lat = int((time.perf_counter() - t0) * 1000)
        blob = "\n".join(found_texts).lower()
        hits = sum(1 for f in case["required_facts"] if f.lower() in blob)
        recall = hits / max(len(case["required_facts"]), 1)
        return CaseOutcome(
            case_id=cid, problem=10, passed=(recall == 1.0), score=recall,
            tokens_ours=tok_used, tokens_baseline=base.tokens_used,
            latency_ms_ours=lat, latency_ms_baseline=base.latency_ms,
            calls_ours=calls, calls_baseline=base.calls_made,
            detail={"sub_queries": fresp.sub_queries, "evidence_recall": recall},
        )

    return CaseOutcome(case_id=cid, problem=prob, passed=False, score=0.0, detail={"error": "unknown_problem"})


async def run_eval(dataset_dir: Path, *, dataset_name: str, split: str, out_dir: Path) -> dict[str, Any]:
    cases_path = dataset_dir / "cases.jsonl"
    cases = [json.loads(line) for line in cases_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    fix_root = dataset_dir / "fixtures"

    with tempfile.TemporaryDirectory() as tmp:
        cfg = Settings(
            db_path=Path(tmp) / "eval.db",
            fixture_root=fix_root,
            search_provider="fixture",
            fetch_provider="fixture",
            reference_now_iso="2026-12-26T00:00:00Z",
        )
        pipe = create_pipeline(cfg)
        baseline = NaiveBaseline(fix_root)
        try:
            outcomes: list[CaseOutcome] = []
            for case in cases:
                outcomes.append(await _eval_case(case, pipe, baseline))
        finally:
            pipe.close()

    summary = summarize_outcomes(outcomes)
    summary["dataset"] = dataset_name
    summary["split"] = split
    summary["run_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{dataset_name}_{split}"
    (out_dir / f"{stem}_scorecard.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    md = render_scorecard_md(summary, dataset=dataset_name, split=split)
    (out_dir / f"{stem}_scorecard.md").write_text(md, encoding="utf-8")
    print(md)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run AgentSearch benchmark evaluation harness.")
    parser.add_argument("--dataset", default="v1", help="Dataset directory name under eval/datasets/")
    parser.add_argument("--split", default="dev", choices=["dev", "heldout"])
    parser.add_argument("--out", default="eval/reports", help="Output report directory")
    args = parser.parse_args()

    ds_name = args.dataset
    ds_dir = Path("eval/datasets") / (f"{ds_name}_heldout" if args.split == "heldout" and not ds_name.endswith("_heldout") else ds_name)
    asyncio.run(run_eval(ds_dir, dataset_name=ds_name, split=args.split, out_dir=Path(args.out)))


if __name__ == "__main__":
    main()

