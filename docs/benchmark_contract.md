# Official Hack the Flame 2.0 Benchmark Contract (`agent-search/1`)

> Extracted from `https://hack.produck.dev/flame/benchmark` on 2026-12-26.
> Finals open: **Dec 26 at 12:30 UTC / 18:00 IST**. Practice is open (50 non-void practice runs, 1 non-void final per team/IP).

## Endpoints (Root Path, Local HTTP, No Redirects)
- `POST /find` (max reply: **64 KiB**, timeout: 20 s / 60 s large)
  - Req: `{ "contract": "agent-search/1", "query": str, "role": str|null, "freshness": null|{"max_age_days": int}, "source"?: {"search_url": str}, "account"?: {...} }`
  - Res: `{ "results": [{ "url": str, "title": str, "date": "YYYY-MM-DD"|null, "trust": 0..1, "why": str(<=300) }] }` (max 10)
- `POST /inspect` (max reply: **64 KiB**, timeout: 20 s / 60 s large)
  - Req: `{ "contract": "agent-search/1", "url": str, "query": str, "account"?: {...} }`
  - Res: `{ "outline": [{ "slice_id": str, "kind": "section"|"table"|"chart", "title": str, "tokens": int }], "warnings": [{ "code": str, "detail": str(<=300) }] }` (max 200)
- `POST /open` (max reply: **256 KiB**, timeout: 20 s / 60 s large)
  - Req: `{ "contract": "agent-search/1", "url": str, "slice_id": str, "account"?: {...} }`
  - Res: `{ "slice_id": str, "kind": "section"|"table"|"chart", "content": str, "date": "YYYY-MM-DD"|null, "warnings": [{ "code": str, "detail": str(<=300) }] }`

## Warning & Error Codes
- Warning codes: `login_required`, `not_found`, `outdated`, `injection`, `partial`, `other`
- Error shape: `{ "error": { "code": "unsupported"|"blocked"|"not_found"|"internal", "message": str } }`
- Optional `account`: `{ username, password, login_url, cookie }` — **never log it**, only use for its matching benchmark test host.

## Submission Notes
- Local check: `scripts/run-benchmark.sh` (`MODE=check` default)
- Practice / Final: `MODE=practice` or `MODE=final` against `https://bench.hack.produck.dev/v1/runs`
- Project hand-in: public GitHub repo, demo video (<= 3 min), short write-up (including how Produck was used).
