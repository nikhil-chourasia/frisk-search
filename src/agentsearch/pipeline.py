"""End-to-end orchestration pipeline behind find, inspect, open, and verify."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from agentsearch.adapters.base import EmbedAdapter, FetchAdapter, SearchAdapter, SearchCandidate
from agentsearch.adapters.embed_local import build_embed_adapter
from agentsearch.adapters.fetch_fixture import FixtureFetchAdapter
from agentsearch.adapters.fetch_http import HttpFetchAdapter, canonicalize_fetch_url
from agentsearch.adapters.search_fixture import FixtureSearchAdapter
from agentsearch.adapters.search_tavily import TavilySearchAdapter
from agentsearch.config import Settings, get_settings
from agentsearch.core.access_classifier import classify_access
from agentsearch.core.chunker import chunk_document, compute_content_hash
from agentsearch.core.context_ranker import rank_candidates
from agentsearch.core.freshness import get_reference_now
from agentsearch.core.packer import pack_slices
from agentsearch.core.parser_formats import dispatch_parse
from agentsearch.core.quality import score_quality
from agentsearch.core.query_planner import plan_query
from agentsearch.core.retrieval import build_slice_preview_clues, score_slices_hybrid
from agentsearch.core.tokens import count_tokens
from agentsearch.core.verifier import verify_claim
from agentsearch.schemas import (
    Citation,
    DateInfo,
    FindRequest,
    FindResponse,
    InspectRequest,
    InspectResponse,
    OpenRequest,
    OpenResponse,
    OutlineEntry,
    Passage,
    QualityInfo,
    RecommendedAction,
    SecurityInfo,
    StructuredTableData,
    VerifyRequest,
    VerifyResponse,
)
from agentsearch.store.sqlite_store import SQLiteStore, StoredPage, StoredSlice

_HIGH_RISK_FLAGS = frozenset(
    {
        "instruction_override",
        "role_hijack",
        "exfiltration_directive",
        "tool_command_injection",
        "secrecy_directive",
        "forced_output_hijack",
        "ai_address_directive",
    }
)


class AgentSearchPipeline:
    """Core service shared identically by FastAPI and MCPServer."""

    def __init__(
        self,
        *,
        settings: Settings,
        search_adapter: SearchAdapter,
        fetch_adapter: FetchAdapter,
        embedder: EmbedAdapter,
        store: SQLiteStore,
    ) -> None:
        self.settings = settings
        self.search_adapter = search_adapter
        self.fetch_adapter = fetch_adapter
        self.embedder = embedder
        self.store = store

    def close(self) -> None:
        self.store.close()

    # ------------------------------------------------------------------
    # find()
    # ------------------------------------------------------------------
    async def find(self, req: FindRequest) -> FindResponse:
        t0 = time.perf_counter()
        plan = plan_query(req.query, freshness=req.freshness, decompose=req.decompose)
        ref_now = get_reference_now(self.settings.reference_now_iso)

        merged: dict[str, tuple[SearchCandidate, list[str]]] = {}
        known_gaps: list[str] = []

        for sq in plan.sub_queries:
            cands = await self.search_adapter.search(
                sq,
                max_results=max(req.max_results * 2, 10),
                freshness=req.freshness,
                context=req.context,
            )
            if not cands:
                known_gaps.append(f"no_results_for_subquery:{sq}")
                continue
            for c in cands:
                existing = merged.get(c.url)
                if existing is None:
                    merged[c.url] = (c, [sq])
                else:
                    prev_c, prev_sqs = existing
                    if sq not in prev_sqs:
                        prev_sqs.append(sq)
                    if c.raw_score > prev_c.raw_score:
                        merged[c.url] = (c, prev_sqs)

        ranked = rank_candidates(
            list(merged.values()),
            query=req.query,
            role=req.role,
            freshness=req.freshness,
            context=req.context,
            reference_now=ref_now,
            max_results=req.max_results,
        )

        # Respect find() max_tokens loosely by dropping trailing low-rank results
        kept_results = []
        used_tokens = 0
        for r in ranked.results:
            rtoks = count_tokens(f"{r.title} {r.url} {r.snippet} {r.relevance_justification}")
            if kept_results and used_tokens + rtoks > req.max_tokens:
                break
            kept_results.append(r)
            used_tokens += rtoks

        if not kept_results and not known_gaps:
            known_gaps.append("no_matching_results")

        latency_ms = int((time.perf_counter() - t0) * 1000)
        return FindResponse(
            request_id=str(uuid.uuid4()),
            query=req.query,
            sub_queries=plan.sub_queries,
            role=req.role,
            results=kept_results,
            filtered_counts=ranked.filtered_counts,
            known_gaps=known_gaps,
            tokens_used=used_tokens,
            latency_ms=latency_ms,
        )

    # ------------------------------------------------------------------
    # Internal fetch + access classify + parse + chunk + index
    # ------------------------------------------------------------------
    async def _ensure_indexed(self, url: str) -> tuple[StoredPage, list[StoredSlice]]:
        canon_url = canonicalize_fetch_url(url)
        cached = self.store.get_page(canon_url)
        if cached is not None:
            return cached, self.store.get_slices_for_url(canon_url)

        fetched = await self.fetch_adapter.fetch(canon_url)
        access = classify_access(fetched)

        if access.status != "ok":
            raw_hash = compute_content_hash(fetched.body.decode("utf-8", errors="replace"))
            page = StoredPage(
                url=canon_url,
                final_url=fetched.final_url,
                content_hash=raw_hash,
                http_status=fetched.http_status,
                content_type=fetched.content_type,
                language=None,
                headers=fetched.headers,
                body=b"",  # never cache raw gated/error DOMs
                fetched_at=fetched.fetched_at,
                expires_at=time.time() + self.settings.cache_ttl_seconds,
                status=access.status,
                status_reason=access.reason,
                dates=DateInfo(
                    published_at=fetched.metadata.get("published_at"),
                    updated_at=fetched.metadata.get("updated_at"),
                    date_source=fetched.metadata.get("date_source"),
                ).model_dump(),
                security=SecurityInfo(untrusted_content=True).model_dump(),
                quality=QualityInfo(score=0.0, signals=access.signals).model_dump(),
                total_page_tokens=0,
                parse_warnings=[],
                normalized_text="",
            )
            self.store.put_page(page)
            self.store.replace_slices(canon_url, [])
            return page, []

        parsed = dispatch_parse(
            fetched.body,
            fetched.content_type,
            fallback_meta=fetched.metadata,
        )
        full_preview = "\n".join(b.text[:300] for b in parsed.blocks[:5])
        qa = score_quality(
            url=fetched.final_url,
            title=parsed.title,
            text=full_preview,
            quality_hints=parsed.quality_hints,
        )
        chunked = chunk_document(
            canon_url,
            parsed,
            fetched_at=fetched.fetched_at,
            base_quality_score=qa.score,
        )
        warnings = list(parsed.parse_warnings)
        if fetched.truncated_bytes:
            warnings.append("response_truncated_at_max_bytes")

        # Handle edge case where parser found zero extractable text on an "ok" page
        status = access.status
        reason = access.reason
        if not chunked.slices and status == "ok":
            status = "empty"
            reason = "Parser extracted zero readable slices"

        page = StoredPage(
            url=canon_url,
            final_url=fetched.final_url,
            content_hash=chunked.content_hash,
            http_status=fetched.http_status,
            content_type=parsed.content_type,
            language=parsed.language,
            headers=fetched.headers,
            body=b"",
            fetched_at=fetched.fetched_at,
            expires_at=time.time() + self.settings.cache_ttl_seconds,
            status=status,
            status_reason=reason,
            dates=parsed.dates.model_dump(),
            security=chunked.security.model_dump(),
            quality=QualityInfo(score=qa.score, signals=qa.signals).model_dump(),
            total_page_tokens=parsed.raw_total_tokens,
            parse_warnings=warnings,
            normalized_text=chunked.normalized_text,
        )
        self.store.put_page(page)
        self.store.replace_slices(canon_url, chunked.slices)
        return page, chunked.slices

    # ------------------------------------------------------------------
    # inspect()  — NO full raw DOM returned!
    # ------------------------------------------------------------------
    async def inspect(self, req: InspectRequest) -> InspectResponse:
        t0 = time.perf_counter()
        page, slices = await self._ensure_indexed(req.url)
        dates = DateInfo.model_validate(page.dates)
        security = SecurityInfo.model_validate(page.security)
        quality = QualityInfo.model_validate(page.quality)

        if page.status != "ok":
            action: RecommendedAction = "retry_later" if page.status == "error" else "stop_access_gated"
            latency_ms = int((time.perf_counter() - t0) * 1000)
            return InspectResponse(
                url=page.url,
                final_url=page.final_url,
                fetched_at=page.fetched_at,
                content_hash=page.content_hash,
                status=page.status,  # type: ignore[arg-type]
                status_reason=page.status_reason,
                http_status=page.http_status,
                content_type=page.content_type,
                language=page.language,
                dates=dates,
                security=security,
                quality=quality,
                recommended_action=action,
                outline=[],
                parse_warnings=page.parse_warnings,
                total_page_tokens=page.total_page_tokens,
                tokens_used=count_tokens(f"{page.status} {page.status_reason}"),
                latency_ms=latency_ms,
            )

        ranked_slices = score_slices_hybrid(
            req.query,
            slices,
            embedder=self.embedder,
            store=self.store,
            url=page.url,
        )
        seen_ids = set(req.context.already_seen_ids) if req.context else set()

        outline: list[OutlineEntry] = []
        used_tokens = 0
        for sl, rel in ranked_slices:
            preview = build_slice_preview_clues(sl, query=req.query, max_chars=160)
            entry = OutlineEntry(
                slice_id=sl.slice_id,
                kind=sl.kind,  # type: ignore[arg-type]
                heading_path=sl.heading_path,
                title=sl.title,
                estimated_tokens=sl.tokens,
                relevance_score=rel,
                already_seen=(sl.slice_id in seen_ids or sl.content_hash in seen_ids),
                risk_flags=sl.risk_flags,
                preview=preview,
            )
            etoks = count_tokens(f"{entry.slice_id} {entry.title} {entry.preview}")
            if outline and used_tokens + etoks > req.max_tokens:
                break
            outline.append(entry)
            used_tokens += etoks

        # Early-exit recommendation
        safe_outline = [e for e in outline if not (set(e.risk_flags) & _HIGH_RISK_FLAGS)]
        if security.injection_risk == "high" and not safe_outline:
            action = "quarantine_injection"
        elif not safe_outline:
            action = "quarantine_injection" if outline else "skip_low_relevance"
        elif max((e.relevance_score for e in safe_outline), default=0.0) < 0.25:
            action = "skip_low_relevance"
        else:
            action = "open_slices"

        latency_ms = int((time.perf_counter() - t0) * 1000)
        return InspectResponse(
            url=page.url,
            final_url=page.final_url,
            fetched_at=page.fetched_at,
            content_hash=page.content_hash,
            status=page.status,  # type: ignore[arg-type]
            status_reason=page.status_reason,
            http_status=page.http_status,
            content_type=page.content_type,
            language=page.language,
            dates=dates,
            security=security,
            quality=quality,
            recommended_action=action,
            outline=outline,
            parse_warnings=page.parse_warnings,
            total_page_tokens=page.total_page_tokens,
            tokens_used=used_tokens,
            latency_ms=latency_ms,
        )

    # ------------------------------------------------------------------
    # open()
    # ------------------------------------------------------------------
    async def open(self, req: OpenRequest) -> OpenResponse:
        t0 = time.perf_counter()
        page, slices = await self._ensure_indexed(req.url)
        dates = DateInfo.model_validate(page.dates)

        if page.status != "ok":
            return OpenResponse(
                url=page.url,
                final_url=page.final_url,
                status=page.status,  # type: ignore[arg-type]
                status_reason=page.status_reason,
                fetched_at=page.fetched_at,
                content_hash=page.content_hash,
                passages=[],
                tokens_used=0,
                total_page_tokens=page.total_page_tokens,
                tokens_saved_vs_full_page=0,
                known_gaps=[f"page_status:{page.status}"],
                parse_warnings=page.parse_warnings,
                truncated=False,
                latency_ms=int((time.perf_counter() - t0) * 1000),
            )

        known_gaps: list[str] = []
        if req.slice_id:
            target = next((s for s in slices if s.slice_id == req.slice_id), None)
            if target is None:
                return OpenResponse(
                    url=page.url,
                    final_url=page.final_url,
                    status=page.status,  # type: ignore[arg-type]
                    status_reason=page.status_reason,
                    fetched_at=page.fetched_at,
                    content_hash=page.content_hash,
                    passages=[],
                    tokens_used=0,
                    total_page_tokens=page.total_page_tokens,
                    tokens_saved_vs_full_page=0,
                    known_gaps=[f"slice_not_found:{req.slice_id}"],
                    parse_warnings=page.parse_warnings,
                    truncated=False,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                )
            ranked = [(target, 1.0)]
            if not req.include_flagged and (set(target.risk_flags) & _HIGH_RISK_FLAGS):
                known_gaps.append(f"slice_quarantined_injection:{req.slice_id}")
        else:
            ranked = score_slices_hybrid(
                req.query or "",
                slices,
                embedder=self.embedder,
                store=self.store,
                url=page.url,
            )

        seen_ids = set(req.context.already_seen_ids) if req.context else set()
        packed = pack_slices(
            ranked,
            max_tokens=req.max_tokens,
            already_seen_ids=seen_ids,
            include_flagged=req.include_flagged,
            query=req.query or "",
        )

        passages: list[Passage] = []
        for sl, rel, txt, toks in packed.selected:
            if sl.kind == "chart" and sl.extra.get("vision_pending"):
                known_gaps.append(f"chart_vision_pending:{sl.slice_id}")
            sdata = StructuredTableData.model_validate(sl.structured_data) if sl.structured_data else None
            extra = dict(sl.extra)
            if txt != sl.text:
                extra["trimmed_to_budget"] = True
            passages.append(
                Passage(
                    slice_id=sl.slice_id,
                    kind=sl.kind,  # type: ignore[arg-type]
                    heading_path=sl.heading_path,
                    text=txt,
                    structured_data=sdata,
                    citation=Citation(
                        url=page.url,
                        verbatim_quote=sl.verbatim_quote,
                        char_start=sl.char_start,
                        char_end=sl.char_end,
                        content_hash=sl.content_hash,
                        fetched_at=sl.fetched_at,
                    ),
                    dates=dates,
                    risk_flags=sl.risk_flags,
                    quality_score=sl.quality_score,
                    relevance_score=rel,
                    tokens=toks,
                    extra=extra,
                )
            )

        saved = max(0, page.total_page_tokens - packed.tokens_used)
        return OpenResponse(
            url=page.url,
            final_url=page.final_url,
            status=page.status,  # type: ignore[arg-type]
            status_reason=page.status_reason,
            fetched_at=page.fetched_at,
            content_hash=page.content_hash,
            passages=passages,
            tokens_used=packed.tokens_used,
            total_page_tokens=page.total_page_tokens,
            tokens_saved_vs_full_page=saved,
            known_gaps=known_gaps,
            parse_warnings=page.parse_warnings,
            truncated=packed.truncated,
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )

    # ------------------------------------------------------------------
    # verify()
    # ------------------------------------------------------------------
    def verify(self, req: VerifyRequest) -> VerifyResponse:
        # Auto-hydrate source_text from SQLite if citation URL is cached and caller didn't send it
        if req.source_text is None and req.citation is not None:
            pg = self.store.get_page(canonicalize_fetch_url(req.citation.url), include_expired=True)
            if pg is not None and pg.normalized_text:
                req = req.model_copy(update={"source_text": pg.normalized_text})
        return verify_claim(req)


def create_pipeline(settings: Settings | None = None) -> AgentSearchPipeline:
    """Construct a configured AgentSearchPipeline from Settings."""
    cfg = settings or get_settings()
    if cfg.search_provider == "tavily":
        search_adapter: SearchAdapter = TavilySearchAdapter(
            cfg.tavily_api_key,
            max_calls=cfg.tavily_max_calls,
            timeout_seconds=cfg.fetch_timeout_seconds,
        )
    else:
        search_adapter = FixtureSearchAdapter(cfg.fixture_root)

    if cfg.fetch_provider == "http":
        fetch_adapter: FetchAdapter = HttpFetchAdapter(
            timeout_seconds=cfg.fetch_timeout_seconds,
            max_bytes=cfg.fetch_max_bytes,
            user_agent=cfg.fetch_user_agent,
        )
    else:
        fetch_adapter = FixtureFetchAdapter(cfg.fixture_root)

    embedder = build_embed_adapter(cfg.embed_provider)
    store = SQLiteStore(cfg.db_path)
    return AgentSearchPipeline(
        settings=cfg,
        search_adapter=search_adapter,
        fetch_adapter=fetch_adapter,
        embedder=embedder,
        store=store,
    )


def serialize_compact(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)

