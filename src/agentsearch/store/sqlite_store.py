"""SQLite persistence: page cache, slices, FTS5 BM25 index, and provenance log."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class StoredSlice:
    url: str
    slice_id: str
    kind: str
    heading_path: list[str]
    title: str
    text: str
    structured_data: dict[str, Any] | None
    verbatim_quote: str
    char_start: int
    char_end: int
    content_hash: str
    fetched_at: str
    tokens: int
    risk_flags: list[str]
    quality_score: float
    extra: dict[str, Any]


@dataclass
class StoredPage:
    url: str
    final_url: str
    content_hash: str
    http_status: int | None
    content_type: str
    language: str | None
    headers: dict[str, str]
    body: bytes
    fetched_at: str
    expires_at: float
    status: str
    status_reason: str
    dates: dict[str, Any]
    security: dict[str, Any]
    quality: dict[str, Any]
    total_page_tokens: int
    parse_warnings: list[str]
    normalized_text: str


_FTS_TOKEN_RE = re.compile(r"[^\w\s]", re.UNICODE)
_FTS_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
        "what", "when", "where", "which", "who", "whom", "whose", "how", "why",
        "into", "about", "does", "did", "have", "has", "had", "been", "being",
        "will", "would", "could", "should", "may", "might", "can", "not", "all",
        "any", "each", "some", "than", "then", "also", "only", "over", "under",
        "between", "during", "after", "before", "there", "their", "they", "them",
        "its", "our", "your", "his", "her", "out", "off", "per", "via", "more",
        "most", "very", "much", "many", "such", "other", "both", "in", "on", "at",
        "of", "to", "by", "as", "is", "it", "or", "an", "be", "do", "no", "so",
        "if", "up", "vs",
    }
)


def escape_fts5_query(query: str) -> str:
    """Convert arbitrary user text into a safe, discriminative FTS5 OR query."""
    cleaned = _FTS_TOKEN_RE.sub(" ", query)
    raw_terms = [t.strip() for t in cleaned.split() if len(t.strip()) >= 2]
    if not raw_terms:
        return ""
    # Prefer non-stopword discriminative terms (always keep digits/years/codes)
    filtered = [t for t in raw_terms if t.lower() not in _FTS_STOPWORDS or any(ch.isdigit() for ch in t)]
    terms = filtered or raw_terms
    # Deduplicate while preserving order; prioritize numbers/codes and longer terms if > 32
    seen: set[str] = set()
    uniq: list[str] = []
    for t in terms:
        low = t.lower()
        if low in seen or low in {"and", "or", "not", "near"}:
            continue
        seen.add(low)
        uniq.append(t)
    if len(uniq) > 32:
        uniq.sort(key=lambda t: (any(ch.isdigit() for ch in t), len(t)), reverse=True)
        uniq = uniq[:32]
    return " OR ".join(f'"{t}"' for t in uniq)


class SQLiteStore:
    """Thread-safe-enough local SQLite store with WAL and FTS5."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            """
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;

            CREATE TABLE IF NOT EXISTS pages (
                url TEXT PRIMARY KEY,
                final_url TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                http_status INTEGER,
                content_type TEXT NOT NULL,
                language TEXT,
                headers_json TEXT NOT NULL,
                body BLOB NOT NULL,
                fetched_at TEXT NOT NULL,
                expires_at REAL NOT NULL,
                status TEXT NOT NULL,
                status_reason TEXT NOT NULL,
                dates_json TEXT NOT NULL,
                security_json TEXT NOT NULL,
                quality_json TEXT NOT NULL,
                total_page_tokens INTEGER NOT NULL DEFAULT 0,
                parse_warnings_json TEXT NOT NULL DEFAULT '[]',
                normalized_text TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS slices (
                url TEXT NOT NULL,
                slice_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                heading_path_json TEXT NOT NULL,
                title TEXT NOT NULL,
                text TEXT NOT NULL,
                structured_json TEXT,
                verbatim_quote TEXT NOT NULL,
                char_start INTEGER NOT NULL,
                char_end INTEGER NOT NULL,
                content_hash TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                tokens INTEGER NOT NULL,
                risk_flags_json TEXT NOT NULL,
                quality_score REAL NOT NULL DEFAULT 0.0,
                extra_json TEXT NOT NULL DEFAULT '{}',
                PRIMARY KEY (url, slice_id)
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS slices_fts USING fts5(
                url UNINDEXED,
                slice_id UNINDEXED,
                title,
                heading_path,
                text,
                tokenize='porter unicode61'
            );

            CREATE TABLE IF NOT EXISTS provenance_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                status TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                logged_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_slices_url ON slices(url);
            CREATE INDEX IF NOT EXISTS idx_pages_expires ON pages(expires_at);
            """
        )
        self._conn.commit()

    def put_page(self, page: StoredPage) -> None:
        self._conn.execute(
            """
            INSERT INTO pages (
                url, final_url, content_hash, http_status, content_type, language,
                headers_json, body, fetched_at, expires_at, status, status_reason,
                dates_json, security_json, quality_json, total_page_tokens,
                parse_warnings_json, normalized_text
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(url) DO UPDATE SET
                final_url=excluded.final_url,
                content_hash=excluded.content_hash,
                http_status=excluded.http_status,
                content_type=excluded.content_type,
                language=excluded.language,
                headers_json=excluded.headers_json,
                body=excluded.body,
                fetched_at=excluded.fetched_at,
                expires_at=excluded.expires_at,
                status=excluded.status,
                status_reason=excluded.status_reason,
                dates_json=excluded.dates_json,
                security_json=excluded.security_json,
                quality_json=excluded.quality_json,
                total_page_tokens=excluded.total_page_tokens,
                parse_warnings_json=excluded.parse_warnings_json,
                normalized_text=excluded.normalized_text
            """,
            (
                page.url,
                page.final_url,
                page.content_hash,
                page.http_status,
                page.content_type,
                page.language,
                json.dumps(page.headers),
                page.body,
                page.fetched_at,
                page.expires_at,
                page.status,
                page.status_reason,
                json.dumps(page.dates),
                json.dumps(page.security),
                json.dumps(page.quality),
                page.total_page_tokens,
                json.dumps(page.parse_warnings),
                page.normalized_text,
            ),
        )
        self._conn.execute(
            """
            INSERT INTO provenance_log (url, content_hash, status, fetched_at, logged_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (page.url, page.content_hash, page.status, page.fetched_at, time.time()),
        )
        self._conn.commit()

    def get_page(self, url: str, *, include_expired: bool = False) -> StoredPage | None:
        row = self._conn.execute("SELECT * FROM pages WHERE url = ?", (url,)).fetchone()
        if row is None:
            return None
        if not include_expired and row["expires_at"] < time.time():
            return None
        return StoredPage(
            url=row["url"],
            final_url=row["final_url"],
            content_hash=row["content_hash"],
            http_status=row["http_status"],
            content_type=row["content_type"],
            language=row["language"],
            headers=json.loads(row["headers_json"]),
            body=bytes(row["body"]),
            fetched_at=row["fetched_at"],
            expires_at=float(row["expires_at"]),
            status=row["status"],
            status_reason=row["status_reason"],
            dates=json.loads(row["dates_json"]),
            security=json.loads(row["security_json"]),
            quality=json.loads(row["quality_json"]),
            total_page_tokens=int(row["total_page_tokens"]),
            parse_warnings=json.loads(row["parse_warnings_json"]),
            normalized_text=row["normalized_text"],
        )

    def replace_slices(self, url: str, slices: list[StoredSlice]) -> None:
        cur = self._conn.cursor()
        cur.execute("DELETE FROM slices WHERE url = ?", (url,))
        cur.execute("DELETE FROM slices_fts WHERE url = ?", (url,))
        for sl in slices:
            cur.execute(
                """
                INSERT INTO slices (
                    url, slice_id, kind, heading_path_json, title, text, structured_json,
                    verbatim_quote, char_start, char_end, content_hash, fetched_at,
                    tokens, risk_flags_json, quality_score, extra_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sl.url,
                    sl.slice_id,
                    sl.kind,
                    json.dumps(sl.heading_path),
                    sl.title,
                    sl.text,
                    json.dumps(sl.structured_data) if sl.structured_data is not None else None,
                    sl.verbatim_quote,
                    sl.char_start,
                    sl.char_end,
                    sl.content_hash,
                    sl.fetched_at,
                    sl.tokens,
                    json.dumps(sl.risk_flags),
                    sl.quality_score,
                    json.dumps(sl.extra),
                ),
            )
            cur.execute(
                """
                INSERT INTO slices_fts (url, slice_id, title, heading_path, text)
                VALUES (?, ?, ?, ?, ?)
                """,
                (sl.url, sl.slice_id, sl.title, " > ".join(sl.heading_path), sl.text),
            )
        self._conn.commit()

    def _row_to_slice(self, row: sqlite3.Row) -> StoredSlice:
        return StoredSlice(
            url=row["url"],
            slice_id=row["slice_id"],
            kind=row["kind"],
            heading_path=json.loads(row["heading_path_json"]),
            title=row["title"],
            text=row["text"],
            structured_data=json.loads(row["structured_json"]) if row["structured_json"] else None,
            verbatim_quote=row["verbatim_quote"],
            char_start=int(row["char_start"]),
            char_end=int(row["char_end"]),
            content_hash=row["content_hash"],
            fetched_at=row["fetched_at"],
            tokens=int(row["tokens"]),
            risk_flags=json.loads(row["risk_flags_json"]),
            quality_score=float(row["quality_score"]),
            extra=json.loads(row["extra_json"]),
        )

    def get_slices_for_url(self, url: str) -> list[StoredSlice]:
        rows = self._conn.execute(
            "SELECT * FROM slices WHERE url = ? ORDER BY char_start ASC, slice_id ASC",
            (url,),
        ).fetchall()
        return [self._row_to_slice(r) for r in rows]

    def get_slice(self, url: str, slice_id: str) -> StoredSlice | None:
        row = self._conn.execute(
            "SELECT * FROM slices WHERE url = ? AND slice_id = ?",
            (url, slice_id),
        ).fetchone()
        return self._row_to_slice(row) if row else None

    def bm25_search(
        self,
        query: str,
        *,
        url: str | None = None,
        limit: int = 20,
    ) -> list[tuple[StoredSlice, float]]:
        fts_query = escape_fts5_query(query)
        if not fts_query:
            return []
        if url:
            rows = self._conn.execute(
                """
                SELECT s.*, bm25(slices_fts) AS rank_score
                FROM slices_fts
                JOIN slices s ON s.url = slices_fts.url AND s.slice_id = slices_fts.slice_id
                WHERE slices_fts MATCH ? AND slices_fts.url = ?
                ORDER BY rank_score ASC
                LIMIT ?
                """,
                (fts_query, url, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT s.*, bm25(slices_fts) AS rank_score
                FROM slices_fts
                JOIN slices s ON s.url = slices_fts.url AND s.slice_id = slices_fts.slice_id
                WHERE slices_fts MATCH ?
                ORDER BY rank_score ASC
                LIMIT ?
                """,
                (fts_query, limit),
            ).fetchall()
        # FTS5 bm25() returns negative scores where lower is better; invert to positive.
        return [(self._row_to_slice(r), max(0.0, -float(r["rank_score"]))) for r in rows]

    def clear_expired(self) -> int:
        cur = self._conn.execute("DELETE FROM pages WHERE expires_at < ?", (time.time(),))
        self._conn.commit()
        return cur.rowcount

    def provenance_count(self, url: str | None = None) -> int:
        if url:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM provenance_log WHERE url = ?", (url,)
            ).fetchone()
        else:
            row = self._conn.execute("SELECT COUNT(*) FROM provenance_log").fetchone()
        return int(row[0]) if row else 0

