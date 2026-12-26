"""Live HTTP FetchAdapter with scheme safety, timeouts, and streaming byte cap."""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from agentsearch.adapters.base import FetchAdapter, FetchedPage

_ALLOWED_SCHEMES = frozenset({"http", "https"})


class HttpFetchAdapter(FetchAdapter):
    """Fetches live web resources safely without running a headless browser."""

    name = "http"

    def __init__(
        self,
        *,
        timeout_seconds: float = 12.0,
        max_bytes: int = 5 * 1024 * 1024,
        user_agent: str = "AgentSearch/0.1 (+https://example.local/agentsearch)",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.max_bytes = max_bytes
        self.user_agent = user_agent
        self._transport = transport

    async def fetch(self, url: str) -> FetchedPage:
        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        parsed = urlparse(url)
        if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
            return FetchedPage(
                url=url,
                final_url=url,
                http_status=None,
                headers={},
                content_type="",
                body=b"",
                fetched_at=now_iso,
                error=f"Disallowed URL scheme: {parsed.scheme or 'none'}",
            )

        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/pdf,application/json,text/plain;q=0.9,*/*;q=0.5",
        }
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds,
                follow_redirects=True,
                max_redirects=5,
                headers=headers,
                transport=self._transport,
            ) as client:
                async with client.stream("GET", url) as resp:
                    chunks: list[bytes] = []
                    total = 0
                    truncated = False
                    async for chunk in resp.aiter_bytes():
                        remaining = self.max_bytes - total
                        if len(chunk) > remaining:
                            chunks.append(chunk[:remaining])
                            total += remaining
                            truncated = True
                            break
                        chunks.append(chunk)
                        total += len(chunk)
                    final_url = str(resp.url)
                    resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                    return FetchedPage(
                        url=url,
                        final_url=final_url,
                        http_status=resp.status_code,
                        headers=resp_headers,
                        content_type=resp_headers.get("content-type", "application/octet-stream"),
                        body=b"".join(chunks),
                        fetched_at=now_iso,
                        truncated_bytes=truncated,
                        redirected=final_url != url,
                    )
        except httpx.TimeoutException as exc:
            return FetchedPage(
                url=url,
                final_url=url,
                http_status=None,
                headers={},
                content_type="",
                body=b"",
                fetched_at=now_iso,
                error=f"timeout: {exc}",
            )
        except httpx.HTTPError as exc:
            return FetchedPage(
                url=url,
                final_url=url,
                http_status=None,
                headers={},
                content_type="",
                body=b"",
                fetched_at=now_iso,
                error=f"http_error: {exc}",
            )

