# Hack the Flame 2.0: Search Engine for AI Agents (Source of Truth Snapshot)

> Snapshot captured from the official Google Doc (`https://docs.google.com/document/d/1jhsFwLzCquCJj4jE9xLWVA1TXdHKmaws7o9-3hB3A2g/edit?tab=t.0`) and uploaded benchmark screenshot.

## 1. Core Objective & Official Target
- Deliver the right slice of the right document directly to an autonomous agent with minimal latency and token footprint.
- Eliminate the "whole-page dump" (40,000-token web pages returned for atomic questions; cites OpenRouter *State of AI 2026*: 99% of agent tokens read vs. generated).
- **Official target metric:** **>= 70% reduction in token usage** compared to standard web retrieval baselines, while sustaining **deterministic answer accuracy** and **zero hallucination drift**.

## 2. Required Three-Stage Benchmark Interface
1. `find(query, role, freshness)` — discovery gateway returning ranked candidate URLs, verified timestamp, trust/provenance score, and role-tailored relevance justification (e.g., `engineering`, `sales`, `security`).
2. `inspect(url, query)` — low-overhead reconnaissance probe returning a lightweight structural outline (sections, headers, tables, charts) plus security/access telemetry (paywall/login flags, bot walls, detected prompt injection threats). **Must NOT transfer the full page DOM.** Enables early exit.
3. `open(url, slice_id)` — precision extraction returning only the requested slice (discrete section, structured table, or transcribed chart), decoupled from adjacent boilerplate.

*(We also expose `verify(claim, passage)` as an additive helper endpoint/tool for Problem #2.)*

## 3. Benchmark Problems (from Screenshot)
1. The whole page comes back
2. The link doesn't back the claim
3. Pages can give orders
4. Locked pages look empty
5. Old pages win
6. Spam looks like an answer
7. Charts and tables get lost
8. *(Secret / hidden problem — not listed; design for generalizability & track latency cross-cuttingly)*
9. Everyone gets the same results
10. One answer needs many pages

## 4. Known Retrieval Blockers in Doc
- Unverified claims & citations
- Hidden prompt injections ("pages can give orders")
- Locked & login-walled pages
- Outdated page traps
- Low-quality SEO/affiliate/spam content
- Complex media loss (tables, multi-column PDFs, infographics)
- Slow full-browser lookups causing query timeouts
- Role agnosticism (failing to adjust ranking by agent role)

## 5. Open-Source Stack Listed in Doc
- Discovery (`find`): Qsearch, SearXNG Websearch, XERJ
- Inspection outline: Crawl4AI, Firecrawl
- Injection shield: AXguard, Hol-Guard (pipelock)
- Access probing: FCaptcha, native status detection
- Harness: OpenClaw, Custom FastMCP Server
- Extraction / layout: IBM Docling, Unstructured.io, SLICEmyPDF
- Visual / charts: Graphscribe, ChartAI
- Token reduction: LLMLingua, RECOMP, GPTCache

