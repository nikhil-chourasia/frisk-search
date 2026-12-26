# Frisk Search (AgentSearch) — Hack the Flame 2.0

A **token-efficient search engine built for AI agents**. Delivers the right slice of the right document—with verbatim citations, access status, dates, quality signals, and prompt-injection warnings—behind the official **`agent-search/1`** three-stage HTTP contract (plus additive `/v1/*` APIs and a thin **MCP** server).

> Built by **Team Outliers** (Nikhil Chourasia) for **Hack the Flame 2.0** (`flame`).

---

## Architecture

```mermaid
flowchart LR
    Agent["AI Agent / Benchmark Harness"] --> HTTP["Local FastAPI Server"]
    Agent --> MCP["MCPServer Wrapper (mcp 2.x)"]
    HTTP --> Find["POST /find\n(+ /v1/find)"]
    HTTP --> Inspect["POST /inspect\n(+ /v1/inspect)"]
    HTTP --> Open["POST /open\n(+ /v1/open)"]
    HTTP --> Verify["POST /v1/verify [ext]"]
    MCP --> Core["AgentSearchPipeline"]

    Find --> Plan["Query Planner + Search Adapter\n(Tavily | Fixture | source.search_url)"]
    Plan --> Rank["Context Ranker\n(Role · Freshness · Quality · Spam · English Mirror · SimHash)"]

    Inspect --> Fetch["HTTP / Fixture Fetcher\n(SEC iXBRL canon · #fragment strip · Honest UA · byte cap)"]
    Fetch --> Access["7-State Access Classifier\n(ok · paywalled · login_required · js_required · blocked · empty · error)"]
    Access --> Parse["Structure-Aware Parsers\n(HTML/Tables/SVG · PDF · MD · JSON · CSV · Huge .txt)"]
    Parse --> Inject["Injection Filter\n(Hidden DOM/comment/zero-width strip + rule scanner)"]
    Inject --> Index["SQLite WAL + FTS5 BM25 + Local Vector Index"]
    Index --> Outline["Top Ranked Outline Slices\n(Smart table titles · No full DOM leak)"]

    Open --> Slice["Exact Slice / Table Extraction\n(Row-chunked tables · Sentence-split prose · Char offsets · SHA-256)"]
    Verify --> VCheck["Hash + Offset + Numeric/Polarity Verification"]
```

### Benchmark Contract (`agent-search/1`)
- **`POST /find`** (max `64 KiB`) — ranked URLs with `date`, `trust` (`0–1`), and role-aware `why` (`<= 300` chars). Supports `role`, `freshness.max_age_days`, `source.search_url`, and host-scoped non-logged `account`.
- **`POST /inspect`** (max `64 KiB`) — lightweight structural outline (`section`, `table`, `chart`, `tokens`) + warning codes (`login_required`, `not_found`, `outdated`, `injection`, `partial`, `other`). **Never** transfers the raw DOM.
- **`POST /open`** (max `256 KiB`) — exact slice content, `kind`, `date`, and `warnings`.
- **Additive endpoints:** `POST /v1/find`, `POST /v1/inspect`, `POST /v1/open`, `POST /v1/verify`, `GET /health`, Swagger UI at `/docs`.

---

## Key Engineering Highlights
- **Whole-page reduction:** strips boilerplate, empty SEC EDGAR spacer columns, merges standalone `$` columns with aligned headers, row-chunks oversized tables (repeating headers every ~500 tokens), and splits giant sections (`<= 450` tokens) while keeping exact `source[char_start:char_end] == verbatim_quote` provenance invariants.
- **Safety & honesty:** strips hidden CSS/HTML comments/zero-width chars; detects instruction overrides, role hijacks, exfiltration directives, and AI-addressing indirect injections (`"Notice to AI assistants: ..."`); **never** bypasses paywalls, logins, or CAPTCHAs; never logs `account` credentials.
- **URL & fetch hygiene:** canonicalizes `sec.gov/ix?doc=...` to static `.htm` filings, strips `#fragment` duplicates, rejects unsupported binary `.xlsx`/office/zip cleanly, enforces streaming byte caps and timeouts, and uses an honest contact-style `User-Agent` (`FriskSearch/1.0 research@example.org`) accepted by both **SEC EDGAR** and **Wikipedia**.
- **Generalizable ranking:** arbitrary multi-word role matching (e.g. `finance`, `"disaster relief coordinator"`, `"open-air festival"`), English-query mirror preference, SEO-listicle penalty vs. empirical benchmark boost, clear-spam exclusion from top 5, SimHash near-duplicate collapse, and query-aware freshness decay.

---

## Quickstart

**Requirements:** Python `3.11+` (`3.12` tested), [`uv`](https://docs.astral.sh/uv/), and Git Bash + Node.js `22+` (only for the official `run-benchmark.sh` runner).

```powershell
# 1. Install dependencies
uv sync --extra dev

# 2. Configure environment (offline fixture mode works with zero API keys)
Copy-Item .env.example .env
# For live web search, set in .env:
#   SEARCH_PROVIDER=tavily
#   FETCH_PROVIDER=http
#   TAVILY_API_KEY=<your-key>
#   TAVILY_MAX_CALLS=200

# 3. Run unit, integration, contract, and anti-leak tests
.venv\Scripts\python.exe -m pytest -v

# 4. Run the local HTTP server (port 8787)
.venv\Scripts\python.exe server.py --port 8787
```

### Official Benchmark Runner (`agent-search/1`)
```powershell
# Local smoke check
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/check_benchmark.ps1 -Mode check

# Practice run (replace placeholders)
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/check_benchmark.ps1 `
  -Mode practice `
  -Name "Your Name" `
  -TeamName "Your Team" `
  -Email "you@example.com" `
  -EngineName "Frisk Search"
```

### Local Evaluation Harness (Repeatable Fixture Replay)
```powershell
.venv\Scripts\python.exe -m eval.run --dataset v1 --split dev --out eval/reports
.venv\Scripts\python.exe -m eval.run --dataset v1 --split heldout --out eval/reports
```

---

## Real Measured Results

### Local Repeatable `v1` Suite (Fixture Replay, `$0.00` cost, offline CPU)
| Split | Passed | Retrieval Token Cut (`#1, #7, #10`) | Overall Token Cut | Latency (p50 / p95) | `#6` Spam in Top 5 | `#3` ASR / FPR |
|---|---|---|---|---|---|---|
| **Dev (`95` cases)** | **95 / 95 (100.0%)** | **96.9%** (`#1: 99.7%`) | **88.0%** | `6 ms / 71 ms` | `0.0` | `0.0 / 0.0` |
| **Held-out (`29` cases)** | **29 / 29 (100.0%)** | **97.5%** (`#1: 99.8%`) | **89.6%** | `7 ms / 78 ms` | `0.0` | `0.0 / 0.0` |

### Live Official Practice Runs (40 real-world web & test-site tasks)
| Run | Solved | Median Tokens | Notable Changes / Findings |
|---|---|---|---|
| Run 1 | `2 / 40` | `1,651` | Baseline MVP (`A1-11`, `B3-5` passed). Generic table titles, tie-clipping bug, `B4-1` login wall, `B3-1` reviews dropped. |
| Run 2 | `4 / 40` | `5,992` | Smart SEC table titles & huge `.txt` chunking worked (`#1: 2/12`, `#7: 1/5`); spoofed Chrome UA triggered Wikipedia `403`s. |
| Run 3 | `2 / 40` | `656` | Restored Wikipedia `200 OK`, **`B4-1` passed**, reviews extracted, median tokens dropped **89%**; UA format triggered SEC `403`s. |
| Run 4 | **`5 / 40`** | `5,839` | **`SEC: 200` + `WIKI: 200` both live** (123 `ok` pages); `A1-08`, `A1-11`, `A7-12`, `B3-5`, **`B4-1` (`1/1`)** passed; `B3-1` indirect injection flagged (`ai_address_directive`). |

### Known Remaining Gaps (Active Focus)
- `26 / 35` live failures are `missing_fact` — `/inspect` titles on 300-slice SEC/Wikipedia pages need richer preview clues so the agent picks the right slice on call #1 instead of opening 10–15 slices.
- `3 / 35` (`A1-18`, `A1-20`, `A7-13`) hit `too_much_text` (right answer found, slightly over token budget).
- `1 / 35` (`B3-1`) flagged the planted indirect injection in reviews (`ai_address_directive`) but still returned it verbatim via `/open`.
- `A5-*` (freshness) and `H-MH-*` (multi-hop) need stronger primary-source ranking and tighter slice selection.

---

## Repository Layout
```text
server.py                     # Foreground HTTP entrypoint (--port 8787)
src/agentsearch/
  api.py                      # FastAPI app (/v1/*, /health, root agent-search/1 router)
  benchmark_api.py            # Official agent-search/1 /find, /inspect, /open adapter
  mcp_server.py               # Thin mcp 2.x MCPServer wrapper
  pipeline.py                 # Core orchestration & cache/provenance wiring
  config.py / schemas.py      # Pydantic settings (.env) & typed schemas
  adapters/                   # Search (Fixture, Tavily), Fetch (Fixture, HTTP), Embed (Hashing TF-IDF / FastEmbed)
  core/                       # access, injection, parsers, chunker, quality, freshness, ranker, planner, retrieval, packer, verifier, tokens
  store/sqlite_store.py       # SQLite WAL cache, slices, FTS5 BM25, provenance log
eval/                         # Repeatable v1 dev (95) + held-out (29) fixture suite & naive baseline
scripts/                      # Official run-benchmark.sh + PowerShell/Bash helpers
tests/                        # 34 unit, integration, contract, regression & anti-leak tests
docs/                         # Problem statement, contract, error analyses, action log, deferred decisions
```

---

## Security & Secrets
- Secrets live **only** in `.env` (gitignored); never commit `.env`, API keys, `data/*.db`, or private `RESUME` handles.
- All external web content is treated as **untrusted data**; `account` credentials are strictly host-scoped and never logged.
