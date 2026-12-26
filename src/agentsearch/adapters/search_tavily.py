"""Tavily live SearchAdapter with strict call cap and clean error handling."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from agentsearch.adapters.base import SearchAdapter, SearchCandidate
from agentsearch.schemas import AgentContext

logger = logging.getLogger(__name__)

_FRESHNESS_MAP = {
    "day": "day",
    "week": "week",
    "month": "month",
    "year": "year",
}


class TavilySearchAdapter(SearchAdapter):
    """Calls Tavily's REST /search endpoint using httpx."""

    name = "tavily"
    ENDPOINT = "https://api.tavily.com/search"

    def __init__(
        self,
        api_key: str,
        *,
        max_calls: int = 50,
        timeout_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_key = api_key.strip()
        self.max_calls = max_calls
        self.timeout_seconds = timeout_seconds
        self._transport = transport
        self.calls_made = 0

    async def search(
        self,
        query: str,
        *,
        max_results: int = 10,
        freshness: str | None = None,
        context: AgentContext | None = None,
    ) -> list[SearchCandidate]:
        if not self.api_key:
            raise RuntimeError("TAVILY_API_KEY is not set; configure it in .env or use SEARCH_PROVIDER=fixture.")
        if self.calls_made >= self.max_calls:
            raise RuntimeError(f"Tavily call cap reached ({self.max_calls}).")

        payload: dict[str, Any] = {
            "api_key": self.api_key,
            "query": query,
            "max_results": min(max_results, 20),
            "search_depth": "basic",
            "include_raw_content": False,
        }
        if freshness and freshness.lower() in _FRESHNESS_MAP:
            payload["time_range"] = _FRESHNESS_MAP[freshness.lower()]
        if context and context.trusted_sources:
            payload["include_domains"] = context.trusted_sources[:20]
        if context and context.blocked_sources:
            payload["exclude_domains"] = context.blocked_sources[:20]

        self.calls_made += 1
        async with httpx.AsyncClient(timeout=self.timeout_seconds, transport=self._transport) as client:
            resp = await client.post(self.ENDPOINT, json=payload)
            resp.raise_for_status()
            data = resp.json()

        candidates: list[SearchCandidate] = []
        for item in data.get("results", []):
            candidates.append(
                SearchCandidate(
                    url=item.get("url", ""),
                    title=item.get("title") or item.get("url", ""),
                    snippet=item.get("content", "")[:400],
                    raw_score=float(item.get("score", 0.5)),
                    published_at=item.get("published_date"),
                    date_source="tavily:published_date" if item.get("published_date") else None,
                    metadata={"provider": "tavily"},
                )
            )
        return [c for c in candidates if c.url]

