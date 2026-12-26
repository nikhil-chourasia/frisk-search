# Deferred Decisions & Later Problems

These items do **not** block Phase 1 development. We will revisit them when entering Phase 2 or before live demos.

| ID | Topic | Why It Can Wait | Options / Default Until Decided | When to Revisit |
|---|---|---|---|---|
| D-01 | **GPU / VRAM & System RAM** | Phase 1 uses lightweight CPU-friendly tools (`httpx`, `trafilatura`, `lxml`, `pdfplumber`, SQLite FTS5, optional tiny embeddings / TF-IDF fallback). | Assume **CPU-only** with small/optional ML extras. | Before Phase 2 ML adapters (`Docling`, `LLMLingua`, cross-encoder, NLI). |
| D-02 | **Vision / VLM provider for charts (#7)** | Phase 1 indexes chart regions with captions, `alt` text, and surrounding context (`vision_pending`). | No API cost in P1; compare `Gemini` / `OpenAI` / local `Ollama` / `Graphscribe` in P2. | Before `P2-09`. |
| D-03 | **LLM / NLI model for `verify` (#2) & reranking (#6)** | Phase 1 `verify` uses deterministic SHA-256 hash + verbatim/normalized quote alignment; quality scoring uses heuristics. | Start with local small NLI model (`DeBERTa` / MiniLM cross-encoder) or optional LLM API. | Before `P2-05`. |
| D-04 | **Live `Tavily` credit budget & caching policy** | Repeatable benchmarks use the zero-cost **Fixture Replay** adapter; Tavily is only invoked in live mode. | Strict opt-in flag (`--search tavily`) + aggressive SQLite URL/query caching + per-run call cap. | Before live web tests / demo rehearsal. |
| D-05 | **Adoption of doc-listed third-party repos** | Several repos in the Google Doc (`qsearch`, `AXguard`, `FCaptcha`, `openclaw`, `Graphscribe`, `Docling`, `LLMLingua`, `Crawl4AI`) need Windows/Python 3.12 compatibility and latency smoke tests. | Keep behind optional adapters & `pyproject.toml` extras; only keep ones that beat our baseline cleanly. | Start of Phase 2 (`P2-04`, `P2-06`, `P2-09`, `P2-10`). |
| D-06 | **Exact `LLMLingua` compression scope** | Token optimization is explicitly Phase 2. `LLMLingua` must never mutate verbatim quotes, offsets, URLs, or structured tables. | Prose-only summary/context mode with an A/B held-out accuracy guardrail. | `P2-10`. |
| D-07 | **Secret / Unseen Benchmark Problem (#8)** | Confirmed to be a hidden evaluation probe likely testing overall agentic capability and generalizability. | Keep core architecture domain-agnostic, self-describing, and free of fixture-specific hacks; add an out-of-distribution (OOD) surprise test suite in Phase 2. | Continuous + P2 OOD probe review. |
| D-08 | **Side-by-side Web UI hosting & polish** | UI is a Phase 2 deliverable; FastAPI already serves JSON + Swagger in Phase 1. | Lightweight HTML/JS served at `GET /ui` (no heavy frontend build chain). | `P2-11`. |
| D-09 | **GitHub remote / collaboration workflow** | Local `git init` is complete; commits stay local until a remote URL is chosen. | Commit cleanly per task ID locally (`P1-01: ...`). | Whenever you create/connect a GitHub repo. |
