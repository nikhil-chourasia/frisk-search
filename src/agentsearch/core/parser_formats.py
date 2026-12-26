"""Generic parsers for Markdown, JSON, CSV, XML, and plain text (generalizability)."""

from __future__ import annotations

import csv
import io
import json
import re
from typing import Any

from agentsearch.core.injection_filter import neutralize_injection_text
from agentsearch.core.parser_models import ParsedBlock, ParsedDocument
from agentsearch.core.tokens import count_tokens
from agentsearch.schemas import DateInfo

_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


def _dates_from_meta(meta: dict[str, Any] | None) -> DateInfo:
    if not meta:
        return DateInfo()
    pub = meta.get("published_at")
    upd = meta.get("updated_at")
    return DateInfo(
        published_at=str(pub) if pub else None,
        updated_at=str(upd) if upd else None,
        date_source=str(meta.get("date_source") or "metadata") if (pub or upd) else None,
        confidence=0.75 if (pub or upd) else 0.0,
    )


def parse_markdown_or_text(
    text: str,
    *,
    content_type: str = "text/plain",
    fallback_meta: dict[str, Any] | None = None,
    max_section_tokens: int = 260,
) -> ParsedDocument:
    clean = neutralize_injection_text(text).replace("\r\n", "\n").strip()
    title = (fallback_meta or {}).get("title") or "Document"
    blocks: list[ParsedBlock] = []
    heading_stack: list[tuple[int, str]] = []
    buf: list[str] = []
    buf_tokens = 0

    def cur_path() -> list[str]:
        return [h for _, h in heading_stack]

    def cur_title() -> str:
        return heading_stack[-1][1] if heading_stack else title

    def flush() -> None:
        nonlocal buf, buf_tokens
        if not buf:
            return
        body = "\n".join(buf).strip()
        if body:
            # Detect simple markdown pipe table
            lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
            if len(lines) >= 2 and lines[0].startswith("|") and re.match(r"^\|[\s:\-\|]+\|$", lines[1]):
                headers = [c.strip() for c in lines[0].strip("|").split("|")]
                rows = [[c.strip() for c in ln.strip("|").split("|")] for ln in lines[2:] if ln.startswith("|")]
                blocks.append(
                    ParsedBlock(
                        kind="table",
                        heading_path=cur_path(),
                        title=f"{cur_title()} (Table)",
                        text=body,
                        structured_data={"headers": headers, "rows": rows, "caption": cur_title()},
                    )
                )
            else:
                blocks.append(
                    ParsedBlock(
                        kind="section",
                        heading_path=cur_path(),
                        title=cur_title(),
                        text=body,
                    )
                )
        buf = []
        buf_tokens = 0

    # Expand huge paragraphs (e.g., 2MB SEC .txt filings) cleanly by line/size
    chunks: list[str] = []
    for raw_p in re.split(r"\n{2,}", clean):
        rp = raw_p.strip()
        if not rp:
            continue
        if count_tokens(rp) > max_section_tokens * 2:
            cur_lines: list[str] = []
            cur_t = 0
            for ln in rp.splitlines():
                lt = count_tokens(ln)
                if cur_lines and cur_t + lt > max_section_tokens:
                    chunks.append("\n".join(cur_lines))
                    cur_lines = []
                    cur_t = 0
                cur_lines.append(ln[:4000])
                cur_t += min(lt, 1000)
            if cur_lines:
                chunks.append("\n".join(cur_lines))
        else:
            chunks.append(rp)

    for para in chunks[:400]:
        p = para.strip()
        if not p:
            continue
        first_line = p.splitlines()[0]
        hm = _MD_HEADING_RE.match(first_line)
        if hm:
            flush()
            level = len(hm.group(1))
            htext = hm.group(2).strip()
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, htext))
            if title == "Document" and level == 1:
                title = htext
            rest = "\n".join(p.splitlines()[1:]).strip()
            if rest:
                buf.append(rest)
                buf_tokens += count_tokens(rest)
            continue

        # Flush pipe tables standalone
        lines = p.splitlines()
        if len(lines) >= 2 and lines[0].strip().startswith("|") and "|" in lines[1] and "---" in lines[1]:
            flush()
            buf.append(p)
            flush()
            continue

        tc = count_tokens(p)
        if buf and buf_tokens + tc > max_section_tokens:
            flush()
        buf.append(p)
        buf_tokens += tc

    flush()

    return ParsedDocument(
        title=title,
        language=None,
        dates=_dates_from_meta(fallback_meta),
        blocks=blocks,
        raw_total_tokens=max(count_tokens(clean), 1),
        content_type=content_type,
    )


def parse_json_doc(raw: str, *, fallback_meta: dict[str, Any] | None = None) -> ParsedDocument:
    title = (fallback_meta or {}).get("title") or "JSON Data"
    warnings: list[str] = []
    blocks: list[ParsedBlock] = []
    try:
        data = json.loads(raw)
    except Exception as exc:
        warnings.append(f"invalid_json:{exc}")
        return parse_markdown_or_text(raw, content_type="application/json", fallback_meta=fallback_meta)

    if isinstance(data, dict):
        for k, v in list(data.items())[:50]:
            rendered = json.dumps(v, ensure_ascii=False, indent=2)
            blocks.append(
                ParsedBlock(
                    kind="data",
                    heading_path=[title, str(k)],
                    title=str(k),
                    text=neutralize_injection_text(f"{k}: {rendered}"),
                )
            )
    elif isinstance(data, list) and data and isinstance(data[0], dict):
        headers = list(dict.fromkeys(k for row in data[:200] if isinstance(row, dict) for k in row.keys()))
        rows = [[str(row.get(h, "")) for h in headers] for row in data[:200] if isinstance(row, dict)]
        lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join(["---"] * len(headers)) + " |"]
        lines.extend("| " + " | ".join(r) + " |" for r in rows)
        blocks.append(
            ParsedBlock(
                kind="table",
                heading_path=[title],
                title=title,
                text="\n".join(lines),
                structured_data={"headers": headers, "rows": rows, "caption": title},
            )
        )
    else:
        blocks.append(
            ParsedBlock(
                kind="data",
                heading_path=[title],
                title=title,
                text=json.dumps(data, ensure_ascii=False, indent=2),
            )
        )

    return ParsedDocument(
        title=title,
        language=None,
        dates=_dates_from_meta(fallback_meta),
        blocks=blocks,
        raw_total_tokens=max(count_tokens(raw), 1),
        content_type="application/json",
        parse_warnings=warnings,
    )


def parse_csv_doc(raw: str, *, fallback_meta: dict[str, Any] | None = None) -> ParsedDocument:
    title = (fallback_meta or {}).get("title") or "CSV Table"
    reader = csv.reader(io.StringIO(raw))
    all_rows = [row for row in reader if any(c.strip() for c in row)]
    if not all_rows:
        return ParsedDocument(
            title=title,
            language=None,
            dates=_dates_from_meta(fallback_meta),
            blocks=[],
            raw_total_tokens=1,
            content_type="text/csv",
            parse_warnings=["empty_csv"],
        )
    headers = [neutralize_injection_text(c.strip()) for c in all_rows[0]]
    rows = [[neutralize_injection_text(c.strip()) for c in r] for r in all_rows[1:201]]
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join(["---"] * len(headers)) + " |"]
    lines.extend("| " + " | ".join(r) + " |" for r in rows)
    return ParsedDocument(
        title=title,
        language=None,
        dates=_dates_from_meta(fallback_meta),
        blocks=[
            ParsedBlock(
                kind="table",
                heading_path=[title],
                title=title,
                text="\n".join(lines),
                structured_data={"headers": headers, "rows": rows, "caption": title},
            )
        ],
        raw_total_tokens=max(count_tokens(raw), 1),
        content_type="text/csv",
    )


def dispatch_parse(
    body: bytes,
    content_type: str,
    *,
    fallback_meta: dict[str, Any] | None = None,
) -> ParsedDocument:
    """Route raw bytes to the right structure-aware parser by content type."""
    from agentsearch.core.parser_html import parse_html
    from agentsearch.core.parser_pdf import parse_pdf

    ct = (content_type or "").lower()
    if "pdf" in ct or body[:4] == b"%PDF":
        return parse_pdf(body, fallback_meta=fallback_meta)

    m = re.search(r"charset=([\w-]+)", ct)
    encodings = [m.group(1)] if m else []
    encodings.extend(["utf-8", "latin-1"])
    text = ""
    for enc in encodings:
        try:
            text = body.decode(enc)
            break
        except (LookupError, UnicodeDecodeError):
            continue
    if not text and body:
        text = body.decode("utf-8", errors="replace")

    if "html" in ct or "<html" in text[:500].lower() or "<!doctype html" in text[:500].lower():
        return parse_html(text, fallback_meta=fallback_meta)
    if "json" in ct or (text.lstrip()[:1] in {"{", "["} and "text/plain" in ct):
        return parse_json_doc(text, fallback_meta=fallback_meta)
    if "csv" in ct:
        return parse_csv_doc(text, fallback_meta=fallback_meta)
    return parse_markdown_or_text(text, content_type=ct.split(";")[0] or "text/plain", fallback_meta=fallback_meta)

