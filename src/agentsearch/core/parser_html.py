"""Structure-aware HTML parser with date, table, and chart-stub extraction."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from bs4 import BeautifulSoup, Tag, XMLParsedAsHTMLWarning
import warnings

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

from agentsearch.core.injection_filter import neutralize_injection_text, strip_hidden_html
from agentsearch.core.parser_models import ParsedBlock, ParsedDocument
from agentsearch.core.tokens import count_tokens
from agentsearch.schemas import DateInfo

_HEADING_TAGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
_BOILERPLATE_TAGS = {"nav", "footer", "aside", "header", "form"}
_BOILERPLATE_CLASS_RE = re.compile(
    r"(?:^|[\s_-])(nav|navbar|sidebar|footer|cookie|consent|banner|breadcrumb|social|share|newsletter|popup|modal|ads?|advert|promo)(?:$|[\s_-])",
    re.I,
)
_CHART_HINT_RE = re.compile(
    r"\b(chart|graph|plot|figure|fig\.?|diagram|histogram|scatter|bar\s+chart|line\s+chart|pie\s+chart|heatmap|sparkline|trend|benchmark|infographic|dashboard)\b",
    re.I,
)
_ISO_DATE_RE = re.compile(
    r"\b(20\d{2}|19\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?:[T ]([01]\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?(?:Z|[+-]\d{2}:?\d{2})?)?\b"
)
_TEXT_DATE_RE = re.compile(
    r"(?:last\s+updated|updated\s+on|updated|published\s+on|published|modified\s+on|modified|"
    r"effective\s+date|effective\s+as\s+of|effective|revised\s+on|revised|filed\s+on|filed|"
    r"as\s+of|for\s+the\s+fiscal\s+year\s+ended|period\s+ended)?\s*[:\-]?\s*"
    r"([A-Z][a-z]{2,8}\s+\d{1,2},?\s+(?:20\d{2}|19\d{2})|(?:20\d{2}|19\d{2})-\d{2}-\d{2}|\d{1,2}\s+[A-Z][a-z]{2,8}\s+(?:20\d{2}|19\d{2}))",
    re.I,
)
_FINANCIAL_LABEL_RE = re.compile(
    r"\b(balance\s+sheets?|statements?\s+of\s+(?:financial\s+position|operations|income|cash\s+flows)|"
    r"consolidated\s+statements?|property,\s*plant|total\s+assets|goodwill|inventories|deferred\s+tax|"
    r"medal\s+table|population\s+by|supported\s+versions|release\s+history|ordinances?)\b",
    re.I,
)


def _normalize_date(raw: str | None) -> str | None:
    if not raw:
        return None
    s = raw.strip()
    m = _ISO_DATE_RE.search(s)
    if m:
        date_part = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        if m.group(4):
            sec = m.group(6) or "00"
            return f"{date_part}T{m.group(4)}:{m.group(5)}:{sec}Z"
        return f"{date_part}T00:00:00Z"
    for fmt in ("%B %d, %Y", "%B %d %Y", "%b %d, %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y"):
        try:
            dt = datetime.strptime(s.replace("Sept ", "Sep "), fmt).replace(tzinfo=timezone.utc)
            return dt.isoformat().replace("+00:00", "Z")
        except ValueError:
            continue
    return None


def _parse_iso_dt(val: str | None) -> datetime | None:
    if not val:
        return None
    try:
        return datetime.fromisoformat(val.replace("Z", "+00:00"))
    except ValueError:
        return None


def _extract_dates(soup: BeautifulSoup, raw_html: str, fallback_meta: dict[str, Any] | None) -> DateInfo:
    published: str | None = None
    updated: str | None = None
    source: str | None = None
    confidence = 0.0
    found_dates: list[tuple[str, str]] = []

    # 1. JSON-LD (parse from raw_html because strip_hidden_html removed <script>)
    raw_soup = BeautifulSoup(raw_html, "lxml")
    for script in raw_soup.find_all("script", attrs={"type": re.compile("ld\\+json", re.I)}):
        txt = script.string or script.get_text() or ""
        if not txt.strip():
            continue
        try:
            data = json.loads(txt)
        except Exception:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            graph = item.get("@graph")
            subitems = graph if isinstance(graph, list) else [item]
            for obj in subitems:
                if not isinstance(obj, dict):
                    continue
                dp = _normalize_date(obj.get("datePublished"))
                dm = _normalize_date(obj.get("dateModified"))
                if dp:
                    found_dates.append(("jsonld:datePublished", dp))
                    if not published:
                        published = dp
                        source = "jsonld:datePublished"
                        confidence = 0.95
                if dm:
                    found_dates.append(("jsonld:dateModified", dm))
                    if not updated:
                        updated = dm
                        source = "jsonld:dateModified"
                        confidence = 0.95

    # 2. Meta tags
    pub_keys = {"article:published_time", "og:article:published_time", "pubdate", "publishdate", "dc.date.issued", "date"}
    upd_keys = {"article:modified_time", "og:updated_time", "last-modified", "revised", "dc.date.modified"}
    for meta in raw_soup.find_all("meta"):
        key = str(meta.get("property") or meta.get("name") or meta.get("http-equiv") or "").lower().strip()
        content = meta.get("content")
        if not key or not content:
            continue
        nd = _normalize_date(str(content))
        if not nd:
            continue
        if key in upd_keys:
            found_dates.append((f"meta:{key}", nd))
            if not updated:
                updated = nd
                if confidence < 0.9:
                    source = f"meta:{key}"
                    confidence = 0.9
        elif key in pub_keys:
            found_dates.append((f"meta:{key}", nd))
            if not published:
                published = nd
                if confidence < 0.85:
                    source = f"meta:{key}"
                    confidence = 0.85

    # 3. <time datetime="...">
    for t in soup.find_all("time"):
        nd = _normalize_date(str(t.get("datetime") or t.get_text(" ", strip=True)))
        if nd:
            found_dates.append(("time_tag", nd))
            if not published:
                published = nd
                if confidence < 0.7:
                    source = "time_tag"
                    confidence = 0.7

    # 4. Visible text date cues ("Updated: ...")
    visible = soup.get_text(" ", strip=True)
    for m in _TEXT_DATE_RE.finditer(visible):
        nd = _normalize_date(m.group(1))
        if nd:
            label = m.group(0).lower()
            found_dates.append(("text_cue", nd))
            if any(k in label for k in ("updat", "modif", "revis", "effective", "as of")) and not updated:
                updated = nd
                if confidence < 0.65:
                    source = "text:updated"
                    confidence = 0.65
            elif not published:
                published = nd
                if confidence < 0.6:
                    source = "text:filed" if ("filed" in label or "fiscal" in label or "period" in label) else "text:published"
                    confidence = 0.6

    # 5. Sidecar fixture metadata fallback
    if fallback_meta:
        if not published and fallback_meta.get("published_at"):
            published = _normalize_date(str(fallback_meta["published_at"])) or str(fallback_meta["published_at"])
            source = source or fallback_meta.get("date_source") or "metadata"
            confidence = max(confidence, 0.75)
        if not updated and fallback_meta.get("updated_at"):
            updated = _normalize_date(str(fallback_meta["updated_at"])) or str(fallback_meta["updated_at"])
            source = source or fallback_meta.get("date_source") or "metadata"
            confidence = max(confidence, 0.75)

    # Detect conflicts (dates differing by > 30 days across same type or contradictory meta)
    distinct = sorted({d for _, d in found_dates})
    conflicts: list[str] = []
    if len(distinct) >= 2:
        dts = [(d, _parse_iso_dt(d)) for d in distinct]
        dts = [(d, dt) for d, dt in dts if dt is not None]
        if len(dts) >= 2:
            span_days = (max(dt for _, dt in dts) - min(dt for _, dt in dts)).days
            if span_days > 30:
                conflicts = [d for d, _ in dts]

    return DateInfo(
        published_at=published,
        updated_at=updated,
        date_source=source,
        confidence=confidence,
        conflicting_dates=conflicts,
    )


def _table_to_structured_and_md(table: Tag) -> tuple[dict[str, Any], str]:
    caption_tag = table.find("caption")
    caption = neutralize_injection_text(caption_tag.get_text(" ", strip=True)) if caption_tag else None

    headers: list[str] = []
    rows: list[list[str]] = []

    thead = table.find("thead")
    if thead:
        tr = thead.find("tr")
        if tr:
            for cell in tr.find_all(["th", "td"]):
                headers.append(neutralize_injection_text(cell.get_text(" ", strip=True)).replace("|", "\\|"))

    body_trs = table.find("tbody").find_all("tr", recursive=False) if table.find("tbody") else table.find_all("tr")
    for tr in body_trs:
        if thead and tr.parent == thead:
            continue
        cells = tr.find_all(["th", "td"], recursive=False)
        if not cells:
            continue
        vals = [neutralize_injection_text(c.get_text(" ", strip=True)).replace("|", "\\|") for c in cells]
        if not any(vals):
            continue
        if not headers and all(c.name == "th" for c in cells):
            headers = vals
            continue
        if not headers and not rows:
            headers = vals
            continue
        rows.append(vals)

    col_count = max([len(headers)] + [len(r) for r in rows] + [0])
    if col_count == 0:
        return {"headers": [], "rows": [], "caption": caption}, ""

    if len(headers) < col_count:
        headers = headers + [""] * (col_count - len(headers))
    norm_rows = [r + [""] * (col_count - len(r)) for r in rows]

    # Strip completely empty spacer columns (huge win for SEC EDGAR filings: 50-65% fewer tokens!)
    keep_cols = [
        ci
        for ci in range(col_count)
        if headers[ci].strip() or any(r[ci].strip() for r in norm_rows)
    ]
    if not keep_cols:
        return {"headers": [], "rows": [], "caption": caption}, ""
    headers = [headers[ci].strip() for ci in keep_cols]
    norm_rows = [[r[ci] for ci in keep_cols] for r in norm_rows]

    # Merge standalone currency symbol columns like ["$", "23,446"] -> ["$23,446"]
    if len(headers) >= 3:
        for ci in range(len(headers) - 1):
            vals = [r[ci].strip() for r in norm_rows if r[ci].strip()]
            if vals and all(v in {"$", "€", "£", "¥"} for v in vals):
                for r in norm_rows:
                    if r[ci].strip() in {"$", "€", "£", "¥"}:
                        r[ci + 1] = f"{r[ci].strip()}{r[ci + 1]}".strip()
                        r[ci] = ""
                if headers[ci] and not headers[ci + 1]:
                    headers[ci + 1] = headers[ci]
                    headers[ci] = ""
        # Re-drop any columns emptied by currency merge
        keep2 = [ci for ci in range(len(headers)) if headers[ci] or any(r[ci].strip() for r in norm_rows)]
        if keep2:
            headers = [headers[ci] for ci in keep2]
            norm_rows = [[r[ci] for ci in keep2] for r in norm_rows]

    # Give any remaining unlabeled first column a clean name; drop trailing unlabeled empties
    headers = [h if h else (f"col_{i+1}" if i > 0 else "Item") for i, h in enumerate(headers)]

    # Synthesize a descriptive title when caption is absent (crucial for 200+ table SEC 10-Ks!)
    inferred_label = caption
    if not inferred_label:
        row_labels = [r[0].strip() for r in norm_rows[:6] if r and r[0].strip() and len(r[0].strip()) <= 45]
        hdr_preview = ", ".join(h for h in headers[:3] if h and not h.startswith("col_"))
        if row_labels:
            label_str = ", ".join(row_labels[:3])
            inferred_label = f"{hdr_preview} | {label_str}" if hdr_preview else label_str
        elif hdr_preview:
            inferred_label = hdr_preview

    col_count = len(headers)
    lines: list[str] = []
    if inferred_label:
        lines.append(f"Table: {inferred_label[:120]}")
    lines.append("| " + " | ".join(headers) + " |")
    lines.append("| " + " | ".join(["---"] * col_count) + " |")
    for r in norm_rows:
        lines.append("| " + " | ".join(r) + " |")

    return {"headers": headers, "rows": norm_rows, "caption": inferred_label}, "\n".join(lines)


def _extract_quality_hints(raw_soup: BeautifulSoup, soup: BeautifulSoup, raw_html: str) -> dict[str, Any]:
    has_author = bool(
        raw_soup.find("meta", attrs={"name": re.compile("^author$", re.I)})
        or raw_soup.find(attrs={"rel": "author"})
        or raw_soup.find(attrs={"class": re.compile("byline|author", re.I)})
    )
    has_canonical = bool(raw_soup.find("link", attrs={"rel": "canonical"}))
    link_text_len = sum(len(a.get_text(" ", strip=True)) for a in soup.find_all("a"))
    total_text_len = max(len(soup.get_text(" ", strip=True)), 1)
    ad_markers = len(raw_soup.find_all(attrs={"class": re.compile(r"\b(ad|ads|ad-slot|sponsor|affiliate|promo)\b", re.I)}))
    meta_desc = raw_soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    has_meta_desc = bool(meta_desc and str(meta_desc.get("content", "")).strip())
    return {
        "has_author": has_author,
        "has_canonical": has_canonical,
        "has_meta_desc": has_meta_desc,
        "link_density": round(link_text_len / total_text_len, 3),
        "ad_markers": ad_markers,
        "raw_html_chars": len(raw_html),
    }


def _select_main_root(soup: BeautifulSoup) -> Tag:
    body = soup.body or soup
    body_len = len(body.get_text(" ", strip=True))
    for selector in ("article", "main", '[role="main"]'):
        found = soup.select_one(selector)
        if not found:
            continue
        found_len = len(found.get_text(" ", strip=True))
        # Only narrow to <article>/<main> if it captures >= 60% of body text;
        # avoids dropping sibling reviews/replies on product & forum pages (e.g. B3-1).
        if found_len >= 40 and (body_len == 0 or found_len / body_len >= 0.60):
            return found
    return body


def _is_boilerplate(tag: Tag) -> bool:
    if tag.name in _BOILERPLATE_TAGS:
        return True
    cls = " ".join(tag.get("class") or []) if isinstance(tag.get("class"), list) else str(tag.get("class") or "")
    tid = str(tag.get("id") or "")
    combined = f"{cls} {tid}".strip()
    if combined and _BOILERPLATE_CLASS_RE.search(combined):
        # Never drop if it looks like the primary container holding lots of paragraphs
        if len(tag.find_all("p")) >= 4:
            return False
        return True
    return False


def parse_html(
    html: str,
    *,
    fallback_meta: dict[str, Any] | None = None,
    max_section_tokens: int = 260,
) -> ParsedDocument:
    """Parse HTML safely into structured blocks, dates, tables, and chart stubs."""
    raw_soup = BeautifulSoup(html, "lxml")
    title = (
        raw_soup.title.get_text(" ", strip=True)
        if raw_soup.title and raw_soup.title.get_text(strip=True)
        else (fallback_meta or {}).get("title") or ""
    )
    html_tag = raw_soup.find("html")
    lang = str(html_tag.get("lang")).split("-")[0].lower() if html_tag and html_tag.get("lang") else None

    # Full raw visible token estimate (baseline comparison)
    full_visible_soup = BeautifulSoup(html, "lxml")
    for t in full_visible_soup(["script", "style", "template"]):
        t.decompose()
    raw_full_text = full_visible_soup.get_text(" ", strip=True)
    raw_total_tokens = max(count_tokens(raw_full_text), 1)

    # Strip hidden elements/scripts/comments BEFORE extracting any slices
    san = strip_hidden_html(html)
    soup = BeautifulSoup(san.cleaned_html, "lxml")
    dates = _extract_dates(soup, html, fallback_meta)
    quality_hints = _extract_quality_hints(raw_soup, soup, html)

    root = _select_main_root(soup)
    # Remove obvious boilerplate inside non-article root
    if root.name == "body":
        for child in list(root.find_all(True)):
            if child.parent is None or child is root:
                continue
            if _is_boilerplate(child):
                child.decompose()

    blocks: list[ParsedBlock] = []
    heading_stack: list[tuple[int, str]] = []
    prose_buf: list[str] = []
    prose_tokens = 0
    seen_tables: set[int] = set()
    seen_charts: set[int] = set()

    def current_path() -> list[str]:
        return [h for _, h in heading_stack]

    def current_title() -> str:
        return heading_stack[-1][1] if heading_stack else (title or "Overview")

    def flush_prose() -> None:
        nonlocal prose_buf, prose_tokens
        if not prose_buf:
            return
        text = "\n\n".join(prose_buf).strip()
        if text:
            blocks.append(
                ParsedBlock(
                    kind="section",
                    heading_path=current_path(),
                    title=current_title(),
                    text=text,
                )
            )
        prose_buf = []
        prose_tokens = 0

    def walk(node: Tag) -> None:
        nonlocal prose_tokens
        for child in node.children:
            if not isinstance(child, Tag):
                continue
            if _is_boilerplate(child):
                continue
            name = child.name.lower()

            if name in _HEADING_TAGS:
                flush_prose()
                level = _HEADING_TAGS[name]
                htext = neutralize_injection_text(child.get_text(" ", strip=True))
                if not htext:
                    continue
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, htext))
                continue

            if name == "table":
                if id(child) in seen_tables:
                    continue
                seen_tables.add(id(child))
                # Grab nearest short preceding prose line if it looks like a table heading
                prev_label = prose_buf[-1].strip() if prose_buf and len(prose_buf[-1].strip()) <= 120 else ""
                flush_prose()
                struct, md = _table_to_structured_and_md(child)
                if md:
                    cap = struct.get("caption") or ""
                    if prev_label and (_FINANCIAL_LABEL_RE.search(prev_label) or len(prev_label) <= 60):
                        tbl_title = f"{prev_label} — {cap}"[:140] if cap and cap not in prev_label else prev_label[:140]
                    else:
                        tbl_title = (cap or f"{current_title()} (Table)")[:140]

                    headers = struct.get("headers") or []
                    all_rows = struct.get("rows") or []
                    if count_tokens(md) <= 550 or not headers or len(all_rows) <= 3:
                        blocks.append(
                            ParsedBlock(
                                kind="table",
                                heading_path=current_path(),
                                title=tbl_title,
                                text=md,
                                structured_data=struct,
                            )
                        )
                    else:
                        # Row-chunk oversized tables repeating header row every ~500 tokens
                        hdr_md = "| " + " | ".join(headers) + " |"
                        sep_md = "| " + " | ".join(["---"] * len(headers)) + " |"
                        prefix_lines = ([f"Table: {cap[:120]}"] if cap else []) + [hdr_md, sep_md]
                        prefix_toks = count_tokens("\n".join(prefix_lines))
                        chunks: list[list[list[str]]] = []
                        cur_rows: list[list[str]] = []
                        cur_toks = prefix_toks
                        for r in all_rows:
                            rt = count_tokens("| " + " | ".join(r) + " |")
                            if cur_rows and cur_toks + rt > 500:
                                chunks.append(cur_rows)
                                cur_rows = []
                                cur_toks = prefix_toks
                            cur_rows.append(r)
                            cur_toks += rt
                        if cur_rows:
                            chunks.append(cur_rows)
                        total_parts = len(chunks)
                        for p_idx, part_rows in enumerate(chunks, start=1):
                            body_lines = list(prefix_lines)
                            body_lines.extend("| " + " | ".join(r) + " |" for r in part_rows)
                            part_title = f"{tbl_title[:125]} (part {p_idx}/{total_parts})" if total_parts > 1 else tbl_title
                            blocks.append(
                                ParsedBlock(
                                    kind="table",
                                    heading_path=current_path(),
                                    title=part_title,
                                    text="\n".join(body_lines),
                                    structured_data={"headers": headers, "rows": part_rows, "caption": cap},
                                )
                            )
                continue

            if name == "figure":
                if id(child) in seen_charts:
                    continue
                cap = child.find("figcaption")
                cap_text = neutralize_injection_text(cap.get_text(" ", strip=True)) if cap else ""
                img = child.find("img")
                svg = child.find("svg")
                alt = neutralize_injection_text(str(img.get("alt", ""))) if img else ""
                src = str(img.get("src", "")) if img else ""
                svg_title = ""
                if svg:
                    st = svg.find(["title", "desc"])
                    svg_title = neutralize_injection_text(st.get_text(" ", strip=True)) if st else ""
                hint_blob = f"{cap_text} {alt} {src} {svg_title}"
                if img or svg or child.find("canvas"):
                    seen_charts.add(id(child))
                    flush_prose()
                    desc_parts = [p for p in (cap_text, alt, svg_title) if p]
                    desc = " — ".join(desc_parts) or "Embedded figure/chart (no alt text)"
                    blocks.append(
                        ParsedBlock(
                            kind="chart",
                            heading_path=current_path(),
                            title=cap_text or alt or svg_title or f"{current_title()} (Figure)",
                            text=f"[Chart/Figure] {desc}",
                            extra={
                                "vision_pending": True,
                                "src": src or None,
                                "alt": alt or None,
                                "caption": cap_text or None,
                                "is_chart_hint": bool(_CHART_HINT_RE.search(hint_blob)),
                            },
                        )
                    )
                    continue

            if name == "svg" or name == "canvas":
                if id(child) in seen_charts:
                    continue
                aria = neutralize_injection_text(str(child.get("aria-label", "")))
                st_tag = child.find(["title", "desc"])
                st_text = neutralize_injection_text(st_tag.get_text(" ", strip=True)) if st_tag else ""
                svg_txt = neutralize_injection_text(child.get_text(" ", strip=True))
                parts = [p for p in (st_text, aria, svg_txt[:180]) if p]
                dedup_parts: list[str] = []
                for p in parts:
                    if not any(p.lower() in d.lower() for d in dedup_parts):
                        dedup_parts.append(p)
                label = " — ".join(dedup_parts)
                if label and (_CHART_HINT_RE.search(label) or name == "canvas" or aria or st_text):
                    seen_charts.add(id(child))
                    flush_prose()
                    blocks.append(
                        ParsedBlock(
                            kind="chart",
                            heading_path=current_path(),
                            title=(st_text or aria or f"{current_title()} (Chart)")[:140],
                            text=f"[Chart/Visual] {label}",
                            extra={"vision_pending": True, "element": name, "aria_label": aria or None},
                        )
                    )
                continue

            if name == "img":
                alt = neutralize_injection_text(str(child.get("alt", "")))
                src = str(child.get("src", ""))
                if _CHART_HINT_RE.search(f"{alt} {src}"):
                    flush_prose()
                    blocks.append(
                        ParsedBlock(
                            kind="chart",
                            heading_path=current_path(),
                            title=alt or "Chart Image",
                            text=f"[Chart Image] {alt or src}",
                            extra={"vision_pending": True, "src": src or None, "alt": alt or None},
                        )
                    )
                continue

            if name in {"p", "blockquote", "pre", "li"}:
                txt = neutralize_injection_text(child.get_text(" ", strip=True))
                if not txt:
                    continue
                tcount = count_tokens(txt)
                if prose_buf and prose_tokens + tcount > max_section_tokens:
                    flush_prose()
                prose_buf.append(txt)
                prose_tokens += tcount
                continue

            if name in {"ul", "ol"}:
                items = [
                    neutralize_injection_text(li.get_text(" ", strip=True))
                    for li in child.find_all("li", recursive=False)
                ]
                items = [it for it in items if it]
                if items:
                    txt = "\n".join(f"- {it}" for it in items)
                    tcount = count_tokens(txt)
                    if prose_buf and prose_tokens + tcount > max_section_tokens:
                        flush_prose()
                    prose_buf.append(txt)
                    prose_tokens += tcount
                continue

            walk(child)

    walk(root)
    flush_prose()

    # Fallback: if structured walk produced nothing, use trafilatura on sanitized HTML
    warnings: list[str] = []
    if not blocks:
        try:
            import trafilatura

            extracted = trafilatura.extract(san.cleaned_html, include_tables=True, include_comments=False) or ""
            extracted = neutralize_injection_text(extracted).strip()
            if extracted:
                blocks.append(
                    ParsedBlock(
                        kind="section",
                        heading_path=[title] if title else [],
                        title=title or "Content",
                        text=extracted,
                    )
                )
                warnings.append("fallback_trafilatura_used")
        except Exception as exc:
            warnings.append(f"trafilatura_failed:{type(exc).__name__}")

    if not blocks:
        txt = neutralize_injection_text(root.get_text(" ", strip=True))
        if txt:
            blocks.append(
                ParsedBlock(
                    kind="section",
                    heading_path=[title] if title else [],
                    title=title or "Content",
                    text=txt,
                )
            )
            warnings.append("fallback_raw_text_used")

    if not title and heading_stack:
        title = heading_stack[0][1]

    return ParsedDocument(
        title=title or "Untitled",
        language=lang,
        dates=dates,
        blocks=blocks,
        raw_total_tokens=raw_total_tokens,
        content_type="text/html",
        hidden_elements_stripped=san.hidden_elements_stripped,
        hidden_flags=san.hidden_flags,
        hidden_texts=san.hidden_texts,
        parse_warnings=warnings,
        quality_hints=quality_hints,
    )

