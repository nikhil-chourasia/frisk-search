"""Live HTTP FetchAdapter with scheme safety, timeouts, and streaming byte cap."""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from agentsearch.adapters.base import FetchAdapter, FetchedPage

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def canonicalize_fetch_url(url: str) -> str:
    """Normalize fetch URLs: strip #fragment and resolve SEC iXBRL viewer to static HTML."""
    parsed = urlparse(url)
    # SEC EDGAR's /ix?doc=/Archives/... is a JS viewer wrapper around a public static HTML filing
    host = (parsed.hostname or "").lower()
    if host.endswith("sec.gov") and parsed.path.rstrip("/") == "/ix":
        qs = dict(part.split("=", 1) for part in parsed.query.split("&") if "=" in part)
        doc_path = qs.get("doc", "")
        if doc_path:
            from urllib.parse import unquote

            decoded = unquote(doc_path)
            if decoded.startswith("/"):
                return f"https://www.sec.gov{decoded}"
    if parsed.fragment:
        return parsed._replace(fragment="").geturl()
    return url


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
        url = canonicalize_fetch_url(url)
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

        host = (parsed.hostname or "").lower()
        # SEC EDGAR requires a contact-style UA; general sites block unknown bot UAs.
        ua = "AgentSearchResearch/1.0 (contact: research@example.org)" if host.endswith("sec.gov") else _BROWSER_UA
        headers = {
            "User-Agent": ua,
            "Accept": "text/html,application/xhtml+xml,application/pdf,application/json,text/plain;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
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

