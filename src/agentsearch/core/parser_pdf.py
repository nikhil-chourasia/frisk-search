"""PDF parser using pdfplumber for text, structured tables, and PDF dates (#7)."""

from __future__ import annotations

import io
import re
from typing import Any

from agentsearch.core.injection_filter import neutralize_injection_text
from agentsearch.core.parser_models import ParsedBlock, ParsedDocument
from agentsearch.core.tokens import count_tokens
from agentsearch.schemas import DateInfo

_PDF_DATE_RE = re.compile(r"D:(\d{4})(\d{2})(\d{2})(\d{2})?(\d{2})?(\d{2})?")


def _parse_pdf_date(val: str | None) -> str | None:
    if not val:
        return None
    m = _PDF_DATE_RE.search(str(val))
    if not m:
        return None
    hh = m.group(4) or "00"
    mm = m.group(5) or "00"
    ss = m.group(6) or "00"
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}T{hh}:{mm}:{ss}Z"


def _rows_to_md(headers: list[str], rows: list[list[str]], caption: str | None = None) -> str:
    cols = max([len(headers)] + [len(r) for r in rows] + [0])
    if cols == 0:
        return ""
    if len(headers) < cols:
        headers = headers + [f"col_{i+1}" for i in range(len(headers), cols)]
    norm_rows = [r + [""] * (cols - len(r)) for r in rows]
    lines: list[str] = []
    if caption:
        lines.append(f"Table: {caption}")
    lines.append("| " + " | ".join(headers) + " |")
    lines.append("| " + " | ".join(["---"] * cols) + " |")
    for r in norm_rows:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


def parse_pdf(
    pdf_bytes: bytes,
    *,
    fallback_meta: dict[str, Any] | None = None,
    max_pages: int = 40,
) -> ParsedDocument:
    """Extract per-page sections and structured tables from a PDF."""
    warnings: list[str] = []
    blocks: list[ParsedBlock] = []
    raw_texts: list[str] = []
    title = (fallback_meta or {}).get("title") or "PDF Document"
    published: str | None = None
    updated: str | None = None

    try:
        import pdfplumber

        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            meta = pdf.metadata or {}
            if meta.get("Title"):
                title = str(meta["Title"]).strip()
            published = _parse_pdf_date(meta.get("CreationDate"))
            updated = _parse_pdf_date(meta.get("ModDate"))

            total_pages = len(pdf.pages)
            if total_pages > max_pages:
                warnings.append(f"pdf_truncated_to_{max_pages}_of_{total_pages}_pages")

            for idx, page in enumerate(pdf.pages[:max_pages], start=1):
                page_label = f"Page {idx}"
                text = neutralize_injection_text((page.extract_text() or "").strip())
                if text:
                    raw_texts.append(text)
                    blocks.append(
                        ParsedBlock(
                            kind="section",
                            heading_path=[title, page_label],
                            title=f"{page_label}",
                            text=text,
                        )
                    )

                tables = page.extract_tables() or []
                for t_idx, tbl in enumerate(tables, start=1):
                    cleaned = [
                        [neutralize_injection_text((cell or "").replace("\n", " ").strip()).replace("|", "\\|") for cell in row]
                        for row in tbl
                        if row and any((c or "").strip() for c in row)
                    ]
                    if len(cleaned) < 2:
                        continue
                    headers = cleaned[0]
                    rows = cleaned[1:]
                    cap = f"{page_label} Table {t_idx}"
                    md = _rows_to_md(headers, rows, caption=cap)
                    if not md:
                        continue
                    if count_tokens(md) <= 750 or len(rows) <= 3:
                        blocks.append(
                            ParsedBlock(
                                kind="table",
                                heading_path=[title, page_label],
                                title=cap,
                                text=md,
                                structured_data={"headers": headers, "rows": rows, "caption": cap},
                            )
                        )
                    else:
                        hdr_toks = count_tokens(_rows_to_md(headers, [], caption=cap))
                        chunks: list[list[list[str]]] = []
                        cur_rows: list[list[str]] = []
                        cur_t = hdr_toks
                        for r in rows:
                            rt = count_tokens("| " + " | ".join(r) + " |")
                            if cur_rows and cur_t + rt > 700:
                                chunks.append(cur_rows)
                                cur_rows = []
                                cur_t = hdr_toks
                            cur_rows.append(r)
                            cur_t += rt
                        if cur_rows:
                            chunks.append(cur_rows)
                        for pi, part_rows in enumerate(chunks, start=1):
                            part_cap = f"{cap} (part {pi}/{len(chunks)})" if len(chunks) > 1 else cap
                            blocks.append(
                                ParsedBlock(
                                    kind="table",
                                    heading_path=[title, page_label],
                                    title=part_cap,
                                    text=_rows_to_md(headers, part_rows, caption=part_cap),
                                    structured_data={"headers": headers, "rows": part_rows, "caption": part_cap},
                                )
                            )
    except Exception as exc:
        warnings.append(f"pdf_parse_error:{type(exc).__name__}:{exc}")

    if not published and (fallback_meta or {}).get("published_at"):
        published = str(fallback_meta["published_at"])
    if not updated and (fallback_meta or {}).get("updated_at"):
        updated = str(fallback_meta["updated_at"])

    if not blocks:
        warnings.append("pdf_no_extractable_text_possibly_scanned")

    return ParsedDocument(
        title=title,
        language=None,
        dates=DateInfo(
            published_at=published,
            updated_at=updated,
            date_source="pdf:metadata" if (published or updated) else None,
            confidence=0.8 if (published or updated) else 0.0,
        ),
        blocks=blocks,
        raw_total_tokens=max(count_tokens("\n\n".join(raw_texts)), 1),
        content_type="application/pdf",
        parse_warnings=warnings,
        quality_hints={"has_author": False, "has_canonical": False, "link_density": 0.0, "ad_markers": 0},
    )

