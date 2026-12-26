# Action Log (Rough Running Notes)

## 2026-12-26 — Planning & Setup
- Read request; checked workspace (`docs/problem_statement.md` missing initially, workspace empty).
- Fetched official Google Doc (`Hack the Flame 2.0: Search Engine for AI Agents`) via export endpoint and reviewed benchmark screenshot (confirmed #8 is hidden/skipped in list: `1–7, 9–10`).
- Removed temp export file (`docs_export.txt`) after reading.
- Key spec findings: canonical 3-call interface is **`find` → `inspect` → `open`** (plus additive `verify` helper), official target is **≥ 70% token reduction** with deterministic accuracy and zero hallucination drift.
- Created 2-phase Implementation Plan artifact (`implementation_plan.md`) with Phase 1 (working engine + 9 problems + eval harness) and Phase 2 (deep token optimization + score gains + UI + demo).
- Locked stack with user: **Tavily** live search (`TAVILY_API_KEY` in `.env`) + zero-cost **Fixture Replay** for evals; free fetch/JS stack (`httpx`/`trafilatura`/`lxml` → `Playwright`/`Crawl4AI` in P2); defaults for everything else (FastAPI + FastMCP, `pdfplumber`, SQLite FTS5, native security/access detectors, local CPU embeddings w/ TF-IDF fallback).
- Checked local env: Windows, Python `3.12.5`, `uv` `0.10.11`, Git `2.46.0`, Node `v22.14.0`.
- Ran `git init` in repo root.
- Created `docs/deferred_decisions.md` (`D-01`..`D-09`: GPU/RAM, VLM, NLI/LLM, Tavily cap, third-party repos, `LLMLingua` scope, secret #8 OOD suite, UI polish, GitHub remote).
- Updated `implementation_plan.md` with generalizability strategy for secret Problem #8.
- Confirmed server model with user: **local FastAPI HTTP server** exposing `/v1/find`, `/v1/inspect`, `/v1/open` (+ additive `/v1/verify` and `/health`), plus thin **FastMCP** wrapper sharing the same core.
- Started this running log (`docs/action_log.md`).

### Next
- Waiting for **"go"** to start **P1-01** (repo scaffold, `pyproject.toml`, `.env.example`, `.gitignore`, `config.py`, `schemas.py`, `docs/problem_statement.md`, initial pytest setup).

## 2026-12-26 — Phase 1 Build
- `P1-01`: Scaffolded `pyproject.toml`, `.gitignore`, `.env.example`, `README.md`, `docs/problem_statement.md`, `config.py`, `schemas.py`, `tests/test_schemas.py`; ran `uv sync --extra dev` (69 pkgs, Python 3.12.5). `test_schemas.py` passed (4/4).
- `P1-02` & `P1-03`: Built `adapters/base.py`, `store/sqlite_store.py` (WAL + FTS5 BM25 + provenance log), `search_fixture.py`, `search_tavily.py` (credit cap + mockable httpx), `fetch_fixture.py`, `fetch_http.py` (scheme safety + byte cap), `embed_local.py` (offline Unicode word+char-ngram hashing embedder w/ optional fastembed).
- `P1-04` & `P1-05`: Built `core/tokens.py` (tiktoken w/ offline deterministic fallback), `core/access_classifier.py` (7-state detector: `ok`, `paywalled`, `login_required`, `js_required`, `blocked`, `empty`, `error`), `core/injection_filter.py` (hidden DOM/comment/zero-width strip + injection rule scanner). All 12 tests passing.
- `P1-06` & `P1-07`: Built `parser_models.py`, `parser_html.py` (headings, dates w/ conflict detection, Markdown+JSON tables, chart stubs), `parser_pdf.py` (`pdfplumber` text/tables/PDF dates), `parser_formats.py` (MD/JSON/CSV/TXT/UTF-8 dispatcher), `chunker.py` (stable `slice_id` + exact offset invariant + SHA-256), `verifier.py` (hash/offset check, numeric conflict, negation polarity w/ stemming fix for `-ss`). All 15 tests passing.
- `P1-08` & `P1-09`: Built `quality.py` (domain/spam heuristics + SimHash 64-bit near-dup), `freshness.py` (query-aware exponential decay + date window filter), `context_ranker.py` (role/trusted/blocked/already-seen + explicit justifications), `query_planner.py` (compound sub-query splitting), `retrieval.py` (RRF over FTS5 BM25 + cosine + table/chart hint), `packer.py` (token-budget greedy packer w/ dup suppression & injection quarantine). All 18 tests passing.
- `P1-10`: Built `pipeline.py` (orchestrating `find`, `inspect` w/ zero raw DOM leak, `open`, `verify` w/ SQLite auto-hydration), `api.py` (local FastAPI HTTP server: `/health`, `/v1/find`, `/v1/inspect`, `/v1/open`, `/v1/verify`), and `mcp_server.py` (mcp 2.x `MCPServer` wrapper sharing exact same pipeline). Fixed table-row verification unit handling and `datetime.utcnow()` warning. All 20 tests passing.
- `P1-11` & `P1-12`: Created `eval/build_dataset.py` (95 dev cases + 29 held-out cases across all 9 benchmark problems w/ saved HTML/MD/CSV/PDF fixtures), `eval/baselines/naive.py`, `eval/metrics.py`, `eval/run.py`, `tests/test_eval_integrity.py` (anti-leak AST check + dataset validator). All 22 tests passing.
- `P1-13`: Ran dev & held-out scorecards — dev **86/95 (90.5%)**, retrieval token reduction **96.2%** (overall **85.9%**); held-out **26/29 (89.7%)**, retrieval token reduction **97.5%** (overall **86.8%**), p50 `16 ms`, p95 `94–105 ms`. Saved real results (incl. `#6` spam-in-top-5, `dev_p1_01`, `dev_p2_10`, `dev_p7_10`, tiny-page overhead) to `docs/phase1_scorecard.md`.
- **Gate:** Stopping cleanly at end of Phase 1 to wait for user review & approval before Phase 2.

## 2026-12-26 — Official Benchmark Integration (`agent-search/1`)
- Fetched `https://hack.produck.dev/flame/benchmark` (HTTP 200); extracted exact `agent-search/1` HTTP contract into `docs/benchmark_contract.md` and official `run-benchmark.sh` into `scripts/run-benchmark.sh`.
- Built `src/agentsearch/benchmark_api.py` mounting root `POST /find`, `POST /inspect`, `POST /open` (strict byte limits 64 KiB / 64 KiB / 256 KiB, `warning`/`error` codes, `freshness.max_age_days`, `source.search_url`, host-scoped non-logged `account`).
- Added `server.py` (`python server.py --port 8787`), `scripts/check_benchmark.sh`, `scripts/check_benchmark.ps1`, and `tests/test_benchmark_contract.py` (23/23 tests passing).
- Caught & fixed a real cold-start `/find` timeout (`>20s`) caused by `tiktoken` attempting to download `cl100k_base` inside live HTTP requests (`core/tokens.py` now gates `tiktoken` behind `USE_TIKTOKEN=1`).
- Official `scripts/run-benchmark.sh` smoke check **passed**: `Engine smoke check passed.`
- Note: **Finals open Dec 26 at 12:30 UTC / 18:00 IST.** Practice is open (50 non-void practice runs, 1 non-void final).
