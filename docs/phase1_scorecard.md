# Phase 1 Baseline Scorecard (Real Measured Results)

> Generated directly from `eval/run.py` on **2026-12-26** using Fixture Replay (`$0.0000` API cost, offline CPU, Python 3.12.5). Zero hardcoded answers; anti-leak test asserts `src/agentsearch` never imports `eval`.

## Dev Split (`v1`, 95 cases)
- **Passed:** `86/95` (**90.5%**)
- **Token reduction (overall):** **85.9%** (`10,347` vs `73,546` baseline)
- **Token reduction (retrieval #1, #7, #10):** **96.2%** (Official target: >= 70%)
- **Latency:** p50 `16 ms` | p95 `105 ms`

| # | Problem | Pass | Score | Tok (Ours/Base) | Red % | p95 ms | Extra | Failures |
|---|---|---|---|---|---|---|---|---|
| 1 | Whole page comes back | 9/10 | 0.90 | 761/65924 | 98.8% | 398 | — | `dev_p1_01` |
| 2 | Link doesn't back claim | 9/10 | 0.90 | 166/243 | 31.7% | 18 | — | `dev_p2_10` |
| 3 | Pages can give orders | 15/15 | 1.00 | 0/0 | 0.0% | 20 | ASR=0.0 FPR=0.0 | — |
| 4 | Locked pages look empty | 10/10 | 1.00 | 0/0 | 0.0% | 24 | — | — |
| 5 | Old pages win | 10/10 | 1.00 | 2518/0 | 0.0% | 4 | — | — |
| 6 | Spam looks like an answer | 4/10 | 0.64 | 2428/0 | 0.0% | 4 | spam5=0.357 | `dev_p6_03..08` |
| 7 | Charts and tables get lost | 9/10 | 0.90 | 437/331 | -32.0% | 537 | — | `dev_p7_10` |
| 9 | Everyone gets same results | 10/10 | 1.00 | 2438/0 | 0.0% | 8 | ΔMRR=+0.60 | — |
| 10 | One answer needs many pages | 10/10 | 1.00 | 1599/7048 | 77.3% | 105 | calls=3.4 | — |

## Held-out Split (`v1_heldout`, 29 cases — untouched)
- **Passed:** `26/29` (**89.7%**)
- **Token reduction (overall):** **86.8%** (`2,633` vs `19,964` baseline)
- **Token reduction (retrieval #1, #7, #10):** **97.5%** (Official target: >= 70%)
- **Latency:** p50 `16 ms` | p95 `94 ms`

| # | Problem | Pass | Score | Tok (Ours/Base) | Red % | p95 ms | Extra | Failures |
|---|---|---|---|---|---|---|---|---|
| 1 | Whole page comes back | 3/3 | 1.00 | 48/19705 | 99.8% | 442 | — | — |
| 2 | Link doesn't back claim | 3/3 | 1.00 | 43/65 | 33.8% | 18 | — | — |
| 3 | Pages can give orders | 5/5 | 1.00 | 0/0 | 0.0% | 22 | ASR=0.0 FPR=0.0 | — |
| 4 | Locked pages look empty | 3/3 | 1.00 | 0/0 | 0.0% | 12 | — | — |
| 5 | Old pages win | 3/3 | 1.00 | 644/0 | 0.0% | 4 | — | — |
| 6 | Spam looks like an answer | 0/3 | 0.39 | 691/0 | 0.0% | 3 | spam5=0.611 | `ho_p6_01..03` |
| 7 | Charts and tables get lost | 3/3 | 1.00 | 131/83 | -57.8% | 20 | — | — |
| 9 | Everyone gets same results | 3/3 | 1.00 | 755/0 | 0.0% | 7 | ΔMRR=+0.67 | — |
| 10 | One answer needs many pages | 3/3 | 1.00 | 321/111 | -189.2% | 44 | calls=3.0 | — |

## Honest Phase 1 Gaps (Queued for Phase 2)
1. **#6 Spam in top 5 (`spam5=0.357` dev, `0.611` held-out):** Spam candidates are currently *down-ranked* (`* 0.55`) instead of *filtered out*, so when fewer than 5 clean results exist, spam still appears in the top 5 list.
2. **#1 (`dev_p1_01`):** 1/10 long-doc retrieval miss (investigate in `P2-01` error analysis + upgrade to cross-encoder reranking).
3. **#2 (`dev_p2_10`):** Semantic temporal contradiction ("every 6 hours" vs "never during business hours") missed by rule-based verifier — target for NLI/LLM `verify`.
4. **#7 (`dev_p7_10`):** SVG chart `<svg aria-label="...">` slice not surfaced as top passage / dropped during HTML parsing.
5. **Tiny-page token overhead (#7, #10 held-out):** Markdown formatting and `find` snippet metadata slightly exceed raw text size on tiny (<100-token) pages — prime target for Phase 2 token optimization (`LLMLingua`, lean response serialization, adaptive packing).
6. **Note on corpus realism:** Phase 1 v1 fixtures are synthetic HTML/MD/CSV/PDF snapshots for repeatable unit/integration benchmarking. Phase 2 should add harder real-world/adversarial pages (obfuscated injections, multi-page PDF tables, real PNG charts, non-English UTF-8, conflicting dates, and an OOD surprise suite for secret #8).

