# AgentSearch — Hack the Flame 2.0

Token-efficient search engine for AI agents implementing the three-stage benchmark interface:

- `POST /v1/find` — role-aware, freshness-aware discovery with trust/quality scores
- `POST /v1/inspect` — lightweight outline, access status, and prompt-injection telemetry (no full DOM dump)
- `POST /v1/open` — exact slice/table extraction with verbatim quotes, character offsets, SHA-256 hash, and token counts
- `POST /v1/verify` — additive claim-to-passage verification helper

Also exposed as a **FastMCP** server sharing the exact same Python core.

## Quickstart (Phase 1 — In Progress)

```powershell
uv sync --extra dev
Copy-Item .env.example .env  # Add TAVILY_API_KEY only if running live search
uv run pytest
```

Full architecture, real benchmark results, and demo guide will be added in Phase 2.

