"""Deterministic fixture-backed FetchAdapter for repeatable evaluations."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agentsearch.adapters.base import FetchAdapter, FetchedPage


class FixtureFetchAdapter(FetchAdapter):
    """Serves saved HTML/PDF/JSON/MD/TXT snapshots with simulated HTTP metadata."""

    name = "fixture"

    def __init__(
        self,
        fixture_root: Path | str,
        *,
        corpus_file: str = "corpus.json",
        default_fetched_at: str = "2026-12-26T00:00:00Z",
    ) -> None:
        self.fixture_root = Path(fixture_root)
        self.corpus_path = self.fixture_root / corpus_file
        self.default_fetched_at = default_fetched_at
        self._by_url: dict[str, dict[str, Any]] = {}
        self._loaded = False

    def reload(self) -> None:
        self._loaded = False
        self._ensure_loaded()

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._by_url = {}
        if not self.corpus_path.exists():
            self._loaded = True
            return
        data = json.loads(self.corpus_path.read_text(encoding="utf-8"))
        docs = data.get("documents", data) if isinstance(data, dict) else data
        for doc in docs:
            url = doc.get("url")
            if url:
                self._by_url[url] = doc
        self._loaded = True

    async def fetch(self, url: str) -> FetchedPage:
        self._ensure_loaded()
        now_iso = self.default_fetched_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        doc = self._by_url.get(url)
        if doc is None:
            return FetchedPage(
                url=url,
                final_url=url,
                http_status=404,
                headers={},
                content_type="text/plain",
                body=b"",
                fetched_at=now_iso,
                error=f"Fixture not found for URL: {url}",
            )

        error = doc.get("fetch_error")
        body = b""
        rel_file = doc.get("file")
        if rel_file and not error:
            fpath = self.fixture_root / rel_file
            if fpath.exists():
                body = fpath.read_bytes()
            else:
                error = f"Fixture file missing: {fpath}"
        elif "inline_body" in doc and not error:
            body = str(doc["inline_body"]).encode("utf-8")

        final_url = doc.get("final_url", url)
        return FetchedPage(
            url=url,
            final_url=final_url,
            http_status=doc.get("http_status", 200 if not error else 500),
            headers={str(k).lower(): str(v) for k, v in doc.get("headers", {}).items()},
            content_type=doc.get("content_type", "text/html; charset=utf-8"),
            body=body,
            fetched_at=doc.get("fetched_at", now_iso),
            error=error,
            redirected=final_url != url,
            metadata={
                "published_at": doc.get("published_at"),
                "updated_at": doc.get("updated_at"),
                "date_source": doc.get("date_source"),
                "title": doc.get("title"),
            },
        )

