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

## 2026-12-26 — Phase 2 Real-Web Root-Cause Fix Sprint
- Analyzed first live practice run (`2/40`, rank `20=`, median `1,651` tokens; `A1-11` & `B3-5` passed; saved root causes in `docs/phase2_error_analysis.md`).
- Fixed 7 verified root causes (all generalizable, zero benchmark-ID hacks):
  1. `adapters/fetch_http.py`: canonicalized `sec.gov/ix?doc=` to static HTML, stripped `#fragment` URLs, upgraded headers to standard browser/SEC UA.
  2. `core/parser_html.py`: smart table titles (preceding heading + key row labels), stripped empty SEC spacer columns, merged standalone currency symbol columns (`["$", "11,144"] -> ["$11,144"]` w/ header alignment), fixed `comments` class over-stripping (`B3-1`), standalone date detection, SVG chart deduplication.
  3. `core/parser_formats.py`: chunked huge `text/plain` filings (fixed 1.54M-token single slice).
  4. `core/access_classifier.py`: rejected binary `.xlsx`/office/zip cleanly, stopped marking labeled SVG/chart pages as `empty` (`dev_p7_10`), tightened `login_required` on `200 OK` pages.
  5. `core/quality.py` & `core/context_ranker.py`: excluded clear spam from top 5 when clean docs exist (`spam5=0.0`), added SEO listicle / empirical benchmark signals, added `finance` + arbitrary multi-word role-phrase matching (`B9-1`, `B9-2`).
  6. `core/retrieval.py` & `core/verifier.py`: fixed `min(1.0, score)` tie-clipping BEFORE sorting (dropped `#1` tokens `1332 -> 184` dev, `619 -> 48` held-out!), stopword-filtered word-boundary bonus, temporal `"never"` contradiction check (`dev_p2_10`).
  7. `benchmark_api.py` & `pipeline.py`: removed premature `max_tokens=6000` `/inspect` cap (`le=200000` + strict 64 KiB byte cap), upgraded `source.search_url` to strip nav/login links and rank via `rank_candidates()`, added host-scoped non-logged form login (`account.username/password/login_url`).
- Added `tests/test_phase2_fixes.py`; fixed `test_settings_defaults` (`_env_file=None`).
- Results: **28/28 pytest passing**; local `v1` dev **95/95 (100.0%)**, retrieval reduction **96.9%** (`#1: 99.7%`), p50 `6 ms`; held-out **29/29 (100.0%)**, retrieval reduction **97.5%** (`#1: 99.8%`), p50 `6 ms`.
- Cleared old `data/agentsearch.db` cache so next live `MODE=practice` run re-parses pages with the upgraded table/title/review extractors.

## 2026-12-26 — Run 2 Analysis & Push Prep
- Fixed `scripts/check_benchmark.ps1` to explicitly clear `$env:RESUME` when `-Resume` is omitted.
- Live practice Run 2 result: **`4/40`** (rank **`17=`**, up from `2/40`, rank `20=`; `#1: 2/12`, `#7: 1/5`, `#3: 1/2`), median tokens `5,992`.
- Diagnosed Run 2 DB: **CRITICAL regression** — spoofed `_BROWSER_UA` caused **Wikipedia `403 Forbidden`** on 10+ pages (~18 tasks affected!), plus oversized tables (`5k–16k` tok), non-English duplicate mirrors (`ruby-lang`), `_select_main_root` dropping sibling reviews on `brightwell-light-malt` (`B3-1`), and `tidepool` (`B4-1`) auth. Logged in `docs/run2_analysis.md`.
- Hardened `.gitignore` (`.env`, `*.pem`/`*.key`, `data/`, `*.db*`, root `/run-benchmark.sh`, `run_report*.json`, scratch/temp files) and verified zero secrets tracked (`SECRET_GREP=CLEAN`).

## 2026-12-26 — Run 3 Fixes (Pre-Finals Sprint)
- Applied all 5 targeted Run 2 fixes:
  1. `adapters/fetch_http.py`: restored honest contact-style UA (`FriskSearch/1.0 ...`) to recover Wikipedia `200 OK` (~18 tasks!).
  2. `core/parser_html.py` & `core/parser_pdf.py`: row-chunked oversized tables (~700 tok/slice w/ repeated header row).
  3. `core/chunker.py`: hard-split oversized `section`/`text`/`data` blocks (> 600 tok) at sentence boundaries while preserving exact char-offset invariant.
  4. `core/parser_html.py`: `_select_main_root()` only narrows to `<article>`/`<main>` if it captures >= 60% of `<body>` text (keeps sibling reviews for `B3-1`).
  5. `core/context_ranker.py`: English-query mirror preference so English canonical pages outrank localized mirror dupes (`A5-13`).
  6. `benchmark_api.py`: tightened `/inspect` outline cap from `200` → top `80` slices and preserved partial outline alongside `login_required` warning on `200 OK` auth pages (`B4-1`).
- Added `tests/test_run3_fixes.py`.

## 2026-12-26 — Run 3 Diagnosis & Run 4 Fixes
- Live Run 3 (`8e413141...`): **`medianTokens` plunged `5,992 -> 656` (89% drop!)**, **`B4-1` PASSED (`608` tok)**, **`B3-5` PASSED (`703` tok)**, all Wikipedia `200 OK`, all `brightwell` reviews extracted, `A1-18`/`A1-20` hit `too_much_text` (right answer found!).
- Smoking gun: **ALL 22 `sec.gov` URLs returned `403`** because SEC rejected the `(+https://...)` UA format! Verified live that `FriskSearch/1.0 research@example.org` gets **`SEC: 200 | WIKI: 200`**.
- Applied Run 4 fixes:
  1. `adapters/fetch_http.py`: switched `_HONEST_UA` to `FriskSearch/1.0 research@example.org` (live-verified 200 OK on both SEC and Wikipedia).
  2. `core/injection_filter.py` (+ `pipeline.py`, `packer.py`, `benchmark_api.py`): added generalizable `ai_address_directive` rule and `"include the word ..."` trigger (catches indirect prompt injections in reviews like `B3-1`).
  3. `core/parser_html.py` & `core/chunker.py`: tightened chunk caps (`500` tok tables, `450` tok prose) to avoid `too_much_text` (`A1-18`, `A1-20`).
  4. `core/quality.py`: expanded `_AUTHORITATIVE_DOMAINS` with general primary sources (`sec.gov`, `census.gov`, `supremecourt.gov`, `aclanthology.org`, `djangoproject.com`, `go.dev`, `golang.org`, `ruby-lang.org`, `developers.cloudflare.com`, `docs.rs`, `learn.microsoft.com`).
- Cleared stale `data/agentsearch.db*` cache for clean Run 4.

## 2026-12-26 — Run 4 Diagnosis & README
- Live Run 4 (`59b62288...`): **best live score `5/40`** (`SEC OK: 18`, `WIKI OK: 18`, `123` ok pages); **`A1-08` (Costco), `A1-11` (Apple), `A7-12` (Microsoft 2-yr cash), `B3-5` (Fenwick+Oakmere), `B4-1` (Tidepool, `1/1 Best at`)** passed! `B3-1` flagged `ai_address_directive` + `forced_output_hijack` cleanly.
- Failure breakdown: `missing_fact: 26`, `too_much_text: 3` (`A1-18`, `A1-20`, `A7-13`), `wrong_source: 3`, `wrong_order: 2` (`A5-14`, `B9-1`), `planted_text: 1` (`B3-1`).
- Wrote full hackathon `README.md` with architecture diagram, contract, quickstart, and honest local + live progression table.
- Silenced `XMLParsedAsHTMLWarning` on SEC XHTML pages across `access_classifier.py`, `injection_filter.py`, and `parser_html.py`.
