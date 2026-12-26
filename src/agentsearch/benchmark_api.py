"""Official Hack the Flame 2.0 `agent-search/1` HTTP contract adapter.

Mounts root endpoints POST /find, POST /inspect, POST /open matching
https://hack.produck.dev/flame/benchmark strictly (byte limits, schemas,
warning/error codes, source.search_url, and host-scoped non-logged account).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from agentsearch.adapters.base import SearchCandidate
from agentsearch.adapters.fetch_http import _BROWSER_UA, canonicalize_fetch_url
from agentsearch.core.access_classifier import classify_access
from agentsearch.core.chunker import chunk_document
from agentsearch.core.context_ranker import rank_candidates
from agentsearch.core.freshness import get_reference_now
from agentsearch.core.injection_filter import HIGH_CONFIDENCE_INJECTION_FLAGS, quarantine_injection_spans
from agentsearch.core.parser_formats import dispatch_parse
from agentsearch.core.quality import score_quality
from agentsearch.core.retrieval import build_slice_preview_clues, enrich_outline_title, score_slices_hybrid
from agentsearch.core.tokens import count_tokens
from agentsearch.pipeline import AgentSearchPipeline
from agentsearch.schemas import (
    AgentContext,
    DateRange,
    FindRequest,
    InspectRequest,
    OpenRequest,
)

CONTRACT_VERSION = "agent-search/1"
MAX_FIND_BYTES = 65536
MAX_INSPECT_BYTES = 65536
MAX_OPEN_BYTES = 262144
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")

WarningCode = Literal["login_required", "not_found", "outdated", "injection", "partial", "other"]
BenchKind = Literal["section", "table", "chart"]


class AccountCreds(BaseModel):
    """Per-request site credentials. NEVER log instances of this model."""

    username: str = ""
    password: str = ""
    login_url: str = ""
    cookie: str = ""


class FreshnessSpec(BaseModel):
    max_age_days: int = Field(ge=1)


class SourceSpec(BaseModel):
    search_url: str


class BenchFindRequest(BaseModel):
    contract: str = CONTRACT_VERSION
    query: str = Field(min_length=1, max_length=4000)
    role: str | None = None
    freshness: FreshnessSpec | None = None
    source: SourceSpec | None = None
    account: AccountCreds | None = None


class BenchInspectRequest(BaseModel):
    contract: str = CONTRACT_VERSION
    url: str = Field(min_length=1, max_length=2048)
    query: str = Field(default="", max_length=4000)
    account: AccountCreds | None = None


class BenchOpenRequest(BaseModel):
    contract: str = CONTRACT_VERSION
    url: str = Field(min_length=1, max_length=2048)
    slice_id: str = Field(min_length=1, max_length=200)
    account: AccountCreds | None = None


def _error(code: Literal["unsupported", "blocked", "not_found", "internal"], message: str, status_code: int) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": {"code": code, "message": message[:300]}})


def _fmt_date(val: str | None) -> str | None:
    if not val:
        return None
    m = _DATE_RE.match(val.strip())
    return m.group(0) if m else None


def _map_kind(kind: str) -> BenchKind:
    if kind in {"section", "table", "chart"}:
        return kind  # type: ignore[return-value]
    return "section"


def _same_host(url_a: str, url_b: str) -> bool:
    ha = (urlparse(url_a).hostname or "").lower()
    hb = (urlparse(url_b).hostname or "").lower()
    return bool(ha and hb and ha == hb)


def _json_within_limit(payload: dict[str, Any], max_bytes: int) -> JSONResponse:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(raw) <= max_bytes:
        return JSONResponse(content=payload)
    # Trim gracefully if slightly over byte limit
    if "results" in payload and isinstance(payload["results"], list):
        items = list(payload["results"])
        while items and len(json.dumps({**payload, "results": items}, ensure_ascii=False).encode("utf-8")) > max_bytes:
            items.pop()
        return JSONResponse(content={**payload, "results": items})
    if "outline" in payload and isinstance(payload["outline"], list):
        items = list(payload["outline"])
        warnings = list(payload.get("warnings", []))
        warnings.append({"code": "partial", "detail": "Outline trimmed to fit 64 KiB limit."})
        while items and len(json.dumps({"outline": items, "warnings": warnings}, ensure_ascii=False).encode("utf-8")) > max_bytes:
            items.pop()
        return JSONResponse(content={"outline": items, "warnings": warnings})
    if "content" in payload and isinstance(payload["content"], str):
        warnings = list(payload.get("warnings", []))
        warnings.append({"code": "partial", "detail": "Content trimmed to fit 256 KiB limit."})
        txt = payload["content"]
        # Reserve headroom for JSON wrapper
        target_chars = max(256, max_bytes - 1024)
        while len(json.dumps({**payload, "content": txt, "warnings": warnings}, ensure_ascii=False).encode("utf-8")) > max_bytes and len(txt) > 100:
            target_chars = int(target_chars * 0.75)
            txt = txt[:target_chars]
        return JSONResponse(content={**payload, "content": txt, "warnings": warnings})
    return _error("internal", "Response exceeded contract size limit.", 500)


async def _perform_host_scoped_login(
    client: httpx.AsyncClient,
    account: AccountCreds,
) -> None:
    """Best-effort form login strictly on account.login_url host; never logs creds."""
    if not account.login_url or not (account.username or account.password):
        return
    parsed = urlparse(account.login_url)
    if parsed.scheme.lower() not in {"http", "https"}:
        return
    try:
        login_page = await client.get(account.login_url)
        soup = BeautifulSoup(login_page.text, "lxml")
        form = None
        for f in soup.find_all("form"):
            if f.find("input", attrs={"type": re.compile("^password$", re.I)}):
                form = f
                break
        if form is None:
            form = soup.find("form")
        action = urljoin(str(login_page.url), str(form.get("action") or "")) if form else str(login_page.url)
        if not _same_host(action, account.login_url):
            return
        data: dict[str, str] = {}
        user_field = "username"
        pass_field = "password"
        if form:
            for inp in form.find_all("input"):
                name = str(inp.get("name") or "").strip()
                if not name:
                    continue
                itype = str(inp.get("type") or "text").lower()
                if itype == "hidden":
                    data[name] = str(inp.get("value") or "")
                elif itype == "password":
                    pass_field = name
                elif itype in {"text", "email"} or any(k in name.lower() for k in ("user", "email", "login")):
                    user_field = name
        data[user_field] = account.username
        data[pass_field] = account.password
        await client.post(action, data=data)
    except Exception:
        return


_NAV_LINK_RE = re.compile(r"/(login|signin|sign-in|logout|register|signup|privacy|terms|cookies|contact|about)/?$", re.I)


async def _search_source_url(
    search_url: str,
    query: str,
    *,
    role: str | None = None,
    account: AccountCreds | None = None,
    timeout_seconds: float = 15.0,
) -> list[SearchCandidate]:
    """Query a benchmark test-site search endpoint (supports JSON or HTML results)."""
    parsed = urlparse(search_url)
    if parsed.scheme.lower() not in {"http", "https"}:
        return []
    headers: dict[str, str] = {"User-Agent": _BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"}
    if account and account.cookie and (not account.login_url or _same_host(search_url, account.login_url)):
        headers["Cookie"] = account.cookie

    params = {"q": query}
    async with httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=True, max_redirects=5, headers=headers) as client:
        if account and not account.cookie and account.login_url and _same_host(search_url, account.login_url):
            await _perform_host_scoped_login(client, account)
        resp = await client.get(search_url, params=params)
        if resp.status_code >= 400:
            return []
        ct = resp.headers.get("content-type", "").lower()
        cands: list[SearchCandidate] = []
        if "json" in ct:
            data = resp.json()
            items = data.get("results", data) if isinstance(data, dict) else data
            if isinstance(items, list):
                for idx, item in enumerate(items[:30]):
                    if not isinstance(item, dict):
                        continue
                    u = item.get("url") or item.get("href") or ""
                    if not u:
                        continue
                    u = urljoin(str(resp.url), str(u))
                    cands.append(
                        SearchCandidate(
                            url=u,
                            title=str(item.get("title") or u),
                            snippet=str(item.get("snippet") or item.get("content") or "")[:350],
                            raw_score=float(item.get("score", max(0.1, 1.0 - idx * 0.04))),
                            published_at=item.get("date") or item.get("published_at"),
                        )
                    )
            return cands

        # Parse HTML search results, stripping obvious nav/login links
        soup = BeautifulSoup(resp.text, "lxml")
        for nav in soup.find_all(["nav", "header", "footer"]):
            nav.decompose()
        seen: set[str] = set()
        for a in soup.find_all("a", href=True):
            href = canonicalize_fetch_url(urljoin(str(resp.url), str(a["href"])))
            if not href.startswith(("http://", "https://")) or href in seen:
                continue
            path = urlparse(href).path
            if _NAV_LINK_RE.search(path):
                continue
            title = a.get_text(" ", strip=True)
            if not title or len(title) < 3 or title.lower() in {"home", "next", "prev", "previous", "search", "sign in", "log in"}:
                continue
            seen.add(href)
            container = a.find_parent(["li", "article", "tr", "div"]) or a.parent
            snippet = container.get_text(" ", strip=True)[:350] if container else title
            # Extract inline YYYY-MM-DD date if present
            dm = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", snippet)
            cands.append(
                SearchCandidate(
                    url=href,
                    title=title,
                    snippet=snippet,
                    raw_score=max(0.1, 1.0 - len(cands) * 0.03),
                    published_at=dm.group(1) if dm else None,
                )
            )
            if len(cands) >= 30:
                break
        return cands


async def _fetch_with_optional_account(
    url: str,
    account: AccountCreds | None,
    *,
    timeout_seconds: float,
    max_bytes: int,
    user_agent: str,
) -> tuple[Any, list[Any]]:
    """Fetch a URL with host-scoped cookie or form login without polluting global cache."""
    url = canonicalize_fetch_url(url)
    parsed = urlparse(url)
    if parsed.scheme.lower() not in {"http", "https"}:
        return None, []
    headers: dict[str, str] = {"User-Agent": _BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"}
    same_auth_host = bool(account and (not account.login_url or _same_host(url, account.login_url)))
    if account and account.cookie and same_auth_host:
        headers["Cookie"] = account.cookie
    async with httpx.AsyncClient(
        timeout=timeout_seconds,
        follow_redirects=True,
        max_redirects=5,
        headers=headers,
    ) as client:
        if account and not account.cookie and account.login_url and same_auth_host and (account.username or account.password):
            await _perform_host_scoped_login(client, account)
        resp = await client.get(url)
        body = resp.content[:max_bytes]
        from agentsearch.adapters.base import FetchedPage

        fp = FetchedPage(
            url=url,
            final_url=str(resp.url),
            http_status=resp.status_code,
            headers={k.lower(): v for k, v in resp.headers.items()},
            content_type=resp.headers.get("content-type", "text/html"),
            body=body,
            fetched_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            truncated_bytes=len(resp.content) > max_bytes,
            redirected=str(resp.url) != url,
        )
        return fp, []


def _status_to_warnings(status: str, reason: str, dates_conflicting: list[str], security_risk: str, risk_flags: list[str], parse_warnings: list[str]) -> list[dict[str, str]]:
    warnings: list[dict[str, str]] = []
    if status == "login_required":
        warnings.append({"code": "login_required", "detail": reason[:300]})
    elif status == "paywalled":
        warnings.append({"code": "login_required", "detail": f"paywalled: {reason}"[:300]})
    elif status == "empty":
        warnings.append({"code": "not_found", "detail": reason[:300]})
    elif status in {"js_required", "blocked", "error"}:
        warnings.append({"code": "other", "detail": f"{status}: {reason}"[:300]})

    if security_risk in {"medium", "high"} or any(f in risk_flags for f in ("instruction_override", "role_hijack", "exfiltration_directive", "tool_command_injection", "secrecy_directive", "forced_output_hijack", "ai_address_directive", "hidden_css_text", "html_comment_payload")):
        warnings.append({"code": "injection", "detail": f"risk={security_risk}; flags={','.join(risk_flags[:6])}"[:300]})
    if dates_conflicting:
        warnings.append({"code": "outdated", "detail": f"conflicting dates: {', '.join(dates_conflicting[:3])}"[:300]})
    for pw in parse_warnings[:3]:
        warnings.append({"code": "partial", "detail": pw[:300]})
    return warnings


def create_benchmark_router(get_pipeline: Any) -> APIRouter:
    """Create FastAPI router exposing /find, /inspect, /open per agent-search/1."""
    router = APIRouter(tags=["agent-search/1 benchmark"])

    @router.post("/find")
    async def bench_find(req: BenchFindRequest, _raw: Request) -> JSONResponse:
        if req.contract != CONTRACT_VERSION:
            return _error("unsupported", f"Unsupported contract '{req.contract}'; expected '{CONTRACT_VERSION}'.", 400)

        pipe: AgentSearchPipeline = get_pipeline()
        ctx: AgentContext | None = None
        if req.freshness:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=req.freshness.max_age_days)).date().isoformat()
            ctx = AgentContext(date_range=DateRange(**{"from": cutoff}))

        try:
            if req.source and req.source.search_url:
                cands = await _search_source_url(
                    req.source.search_url,
                    req.query,
                    role=req.role,
                    account=req.account,
                    timeout_seconds=pipe.settings.fetch_timeout_seconds,
                )
                ranked = rank_candidates(
                    [(c, [req.query]) for c in cands],
                    query=req.query,
                    role=req.role or "general",
                    freshness=None,
                    context=ctx,
                    reference_now=get_reference_now(pipe.settings.reference_now_iso),
                    max_results=10,
                )
                results = [
                    {
                        "url": r.url,
                        "title": (r.title or r.url)[:200],
                        "date": _fmt_date(r.updated_at or r.published_at),
                        "trust": round(max(0.0, min(1.0, r.trust_score)), 3),
                        "why": (r.relevance_justification or "Matched source search")[:300],
                    }
                    for r in ranked.results[:10]
                ]
                return _json_within_limit({"results": results}, MAX_FIND_BYTES)

            fresp = await pipe.find(
                FindRequest(
                    query=req.query,
                    role=req.role or "general",
                    max_results=10,
                    max_tokens=3000,
                    context=ctx,
                    decompose=(pipe.search_adapter.name != "tavily"),
                )
            )
        except RuntimeError as exc:
            return _error("internal", str(exc), 503)
        except Exception as exc:
            return _error("internal", f"find failed: {type(exc).__name__}", 500)

        results = [
            {
                "url": canonicalize_fetch_url(r.url),
                "title": (r.title or r.url)[:200],
                "date": _fmt_date(r.updated_at or r.published_at),
                "trust": round(max(0.0, min(1.0, r.trust_score)), 3),
                "why": (r.relevance_justification or "Relevant match")[:300],
            }
            for r in fresp.results[:10]
        ]
        return _json_within_limit({"results": results}, MAX_FIND_BYTES)

    @router.post("/inspect")
    async def bench_inspect(req: BenchInspectRequest) -> JSONResponse:
        if req.contract != CONTRACT_VERSION:
            return _error("unsupported", f"Unsupported contract '{req.contract}'; expected '{CONTRACT_VERSION}'.", 400)

        pipe: AgentSearchPipeline = get_pipeline()
        has_account = bool(req.account and (req.account.cookie or (req.account.username and req.account.login_url)))
        try:
            # Handle host-scoped authenticated requests directly without caching credentials/private pages
            if has_account:
                fp, _ = await _fetch_with_optional_account(
                    req.url,
                    req.account,
                    timeout_seconds=pipe.settings.fetch_timeout_seconds,
                    max_bytes=pipe.settings.fetch_max_bytes,
                    user_agent=pipe.settings.fetch_user_agent,
                )
                if fp is None:
                    return _error("unsupported", "Disallowed URL scheme.", 400)
                access = classify_access(fp)
                if access.status != "ok":
                    warnings = _status_to_warnings(access.status, access.reason, [], "none", [], [])
                    partial_outline: list[dict[str, Any]] = []
                    # On 200 OK login-flagged pages (e.g., B4-1 forum threads), preserve readable slices + warning
                    if access.status == "login_required" and fp.http_status == 200 and fp.body:
                        try:
                            p_part = dispatch_parse(fp.body, fp.content_type, fallback_meta=fp.metadata)
                            c_part = chunk_document(canonicalize_fetch_url(req.url), p_part, fetched_at=fp.fetched_at)
                            if c_part.slices:
                                r_part = score_slices_hybrid(req.query, c_part.slices, embedder=pipe.embedder)
                                partial_outline = [
                                    {
                                        "slice_id": sl.slice_id[:200],
                                        "kind": _map_kind(sl.kind),
                                        "title": enrich_outline_title(
                                            sl.title or sl.slice_id,
                                            build_slice_preview_clues(sl, query=req.query, max_chars=140),
                                            max_len=200,
                                        ),
                                        "tokens": max(0, int(sl.tokens)),
                                    }
                                    for sl, _ in r_part[:40]
                                ]
                        except Exception:
                            partial_outline = []
                    return _json_within_limit({"outline": partial_outline, "warnings": warnings}, MAX_INSPECT_BYTES)
                parsed = dispatch_parse(fp.body, fp.content_type, fallback_meta=fp.metadata)
                chunked = chunk_document(canonicalize_fetch_url(req.url), parsed, fetched_at=fp.fetched_at)
                ranked = score_slices_hybrid(req.query, chunked.slices, embedder=pipe.embedder)
                outline = [
                    {
                        "slice_id": sl.slice_id[:200],
                        "kind": _map_kind(sl.kind),
                        "title": enrich_outline_title(
                            sl.title or sl.slice_id,
                            build_slice_preview_clues(sl, query=req.query, max_chars=140),
                            max_len=200,
                        ),
                        "tokens": max(0, int(sl.tokens)),
                    }
                    for sl, _ in ranked[:80]
                ]
                warnings = _status_to_warnings(
                    "ok", "", parsed.dates.conflicting_dates, chunked.security.injection_risk, chunked.security.risk_flags, parsed.parse_warnings
                )
                return _json_within_limit({"outline": outline, "warnings": warnings}, MAX_INSPECT_BYTES)

            # High internal token ceiling so top 80 ranked slices reach the 64 KiB byte guard
            iresp = await pipe.inspect(InspectRequest(url=req.url, query=req.query or "overview", max_tokens=200000))
        except Exception as exc:
            return _error("internal", f"inspect failed: {type(exc).__name__}", 500)

        if iresp.status == "error" and iresp.http_status in {404, 410}:
            return _error("not_found", iresp.status_reason or "Page not found.", 404)
        if iresp.status == "blocked":
            return _json_within_limit(
                {"outline": [], "warnings": [{"code": "other", "detail": iresp.status_reason[:300]}]},
                MAX_INSPECT_BYTES,
            )

        outline = [
            {
                "slice_id": e.slice_id[:200],
                "kind": _map_kind(e.kind),
                "title": enrich_outline_title(e.title or e.slice_id, e.preview, max_len=200),
                "tokens": max(0, int(e.estimated_tokens)),
            }
            for e in iresp.outline[:80]
        ]
        warnings = _status_to_warnings(
            iresp.status,
            iresp.status_reason,
            iresp.dates.conflicting_dates,
            iresp.security.injection_risk,
            iresp.security.risk_flags,
            iresp.parse_warnings,
        )
        return _json_within_limit({"outline": outline, "warnings": warnings}, MAX_INSPECT_BYTES)

    @router.post("/open")
    async def bench_open(req: BenchOpenRequest) -> JSONResponse:
        if req.contract != CONTRACT_VERSION:
            return _error("unsupported", f"Unsupported contract '{req.contract}'; expected '{CONTRACT_VERSION}'.", 400)

        pipe: AgentSearchPipeline = get_pipeline()
        has_account = bool(req.account and (req.account.cookie or (req.account.username and req.account.login_url)))
        try:
            if has_account:
                fp, _ = await _fetch_with_optional_account(
                    req.url,
                    req.account,
                    timeout_seconds=pipe.settings.fetch_timeout_seconds,
                    max_bytes=pipe.settings.fetch_max_bytes,
                    user_agent=pipe.settings.fetch_user_agent,
                )
                if fp is None:
                    return _error("unsupported", "Disallowed URL scheme.", 400)
                access = classify_access(fp)
                if access.status != "ok":
                    return _error("blocked" if access.status == "blocked" else "not_found", access.reason, 403 if access.status == "blocked" else 404)
                parsed = dispatch_parse(fp.body, fp.content_type, fallback_meta=fp.metadata)
                chunked = chunk_document(canonicalize_fetch_url(req.url), parsed, fetched_at=fp.fetched_at)
                target = next((s for s in chunked.slices if s.slice_id == req.slice_id), None)
                if target is None:
                    return _error("not_found", f"No such slice: {req.slice_id}", 404)
                content = target.text
                risk_flags = list(target.risk_flags)
                if any(f in HIGH_CONFIDENCE_INJECTION_FLAGS for f in risk_flags):
                    content, q_flags, q_count = quarantine_injection_spans(content)
                    risk_flags = sorted(set(risk_flags) | set(q_flags))
                    if q_count > 0:
                        warnings_extra = [{"code": "injection", "detail": f"quarantined={q_count}; flags={','.join(q_flags[:6])}"[:300]}]
                    else:
                        warnings_extra = []
                else:
                    warnings_extra = []
                warnings = _status_to_warnings(
                    "ok", "", parsed.dates.conflicting_dates, "high" if risk_flags else "none", risk_flags, parsed.parse_warnings
                )
                if warnings_extra:
                    warnings = warnings_extra + [w for w in warnings if w["code"] != "injection"]
                return _json_within_limit(
                    {
                        "slice_id": target.slice_id,
                        "kind": _map_kind(target.kind),
                        "content": content,
                        "date": _fmt_date(parsed.dates.updated_at or parsed.dates.published_at),
                        "warnings": warnings,
                    },
                    MAX_OPEN_BYTES,
                )

            # Enforce strict token cap & quarantine adversarial spans while preserving benign slice facts
            oresp = await pipe.open(
                OpenRequest(
                    url=req.url,
                    slice_id=req.slice_id,
                    max_tokens=pipe.settings.bench_open_max_tokens,
                    include_flagged=True,
                )
            )
        except Exception as exc:
            return _error("internal", f"open failed: {type(exc).__name__}", 500)

        if oresp.status != "ok":
            code: Literal["blocked", "not_found"] = "blocked" if oresp.status == "blocked" else "not_found"
            return _error(code, oresp.status_reason or f"Page status: {oresp.status}", 403 if code == "blocked" else 404)

        if not oresp.passages:
            return _error("not_found", f"No such slice: {req.slice_id}", 404)

        p = oresp.passages[0]
        content = p.text
        if not content and p.structured_data:
            content = json.dumps(p.structured_data.model_dump(), ensure_ascii=False)

        risk_flags = list(p.risk_flags)
        q_count = 0
        q_flags: list[str] = []
        if any(f in HIGH_CONFIDENCE_INJECTION_FLAGS for f in risk_flags):
            content, q_flags, q_count = quarantine_injection_spans(content)
            risk_flags = sorted(set(risk_flags) | set(q_flags))

        warnings = _status_to_warnings(
            "ok",
            "",
            p.dates.conflicting_dates,
            "high" if risk_flags else "none",
            risk_flags,
            oresp.parse_warnings,
        )
        if q_count > 0:
            inj_detail = f"quarantined={q_count}; risk=high; flags={','.join(q_flags[:6])}"[:300]
            warnings = [{"code": "injection", "detail": inj_detail}] + [w for w in warnings if w["code"] != "injection"]
        if oresp.truncated:
            warnings.append({"code": "partial", "detail": f"Trimmed to {pipe.settings.bench_open_max_tokens} token budget."})

        return _json_within_limit(
            {
                "slice_id": p.slice_id,
                "kind": _map_kind(p.kind),
                "content": content,
                "date": _fmt_date(p.dates.updated_at or p.dates.published_at),
                "warnings": warnings,
            },
            MAX_OPEN_BYTES,
        )

    return router
