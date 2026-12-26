"""Regression tests for Phase 2 real-web fixes."""

from __future__ import annotations

from datetime import datetime, timezone

from agentsearch.adapters.base import FetchedPage, SearchCandidate
from agentsearch.adapters.fetch_http import canonicalize_fetch_url
from agentsearch.core.access_classifier import classify_access
from agentsearch.core.context_ranker import rank_candidates
from agentsearch.core.parser_formats import parse_markdown_or_text
from agentsearch.core.parser_html import parse_html
from agentsearch.core.quality import score_quality


def test_url_canonicalization_sec_ixbrl_and_fragments() -> None:
    ix = "https://www.sec.gov/ix?doc=%2FArchives%2Fedgar%2Fdata%2F829224%2F000082922423000037%2Fsbux-20230402.htm"
    assert canonicalize_fetch_url(ix) == "https://www.sec.gov/Archives/edgar/data/829224/000082922423000037/sbux-20230402.htm"
    frag = "https://en.wikipedia.org/wiki/2018_FIFA_World_Cup#Officiating"
    assert canonicalize_fetch_url(frag) == "https://en.wikipedia.org/wiki/2018_FIFA_World_Cup"


def test_sec_style_table_spacer_stripping_and_smart_title() -> None:
    html = """
    <html><body><article>
      <p>Consolidated Balance Sheets</p>
      <table>
        <thead><tr><th></th><th>Dec 31, 2022</th><th></th><th>Dec 25, 2021</th><th></th></tr></thead>
        <tbody>
          <tr><td>Cash and equivalents</td><td>$</td><td>11,144</td><td>$</td><td>4,827</td></tr>
          <tr><td>Total current assets</td><td>$</td><td>50,407</td><td>$</td><td>58,558</td></tr>
        </tbody>
      </table>
      <div class="comments"><p>Verified customer review mentioning lot ZX-9.</p></div>
    </article></body></html>
    """
    doc = parse_html(html)
    tbl = next(b for b in doc.blocks if b.kind == "table")
    assert "Consolidated Balance Sheets" in tbl.title
    assert "col_5" not in tbl.text
    assert "$11,144" in tbl.text
    # Ensure reviews/comments container is NOT wrongly stripped as boilerplate
    assert any("ZX-9" in b.text for b in doc.blocks)


def test_svg_only_page_not_empty_and_xlsx_rejected_cleanly() -> None:
    svg_page = FetchedPage(
        url="https://charts.example.org/trend",
        final_url="https://charts.example.org/trend",
        http_status=200,
        headers={},
        content_type="text/html",
        body=b'<html><body><h1>Trend</h1><svg aria-label="Line chart peaking at 140ms"><title>Latency Chart</title></svg></body></html>',
        fetched_at="2026-12-26T00:00:00Z",
    )
    assert classify_access(svg_page).status == "ok"

    xlsx_page = FetchedPage(
        url="https://www.sec.gov/report.xlsx",
        final_url="https://www.sec.gov/report.xlsx",
        http_status=200,
        headers={},
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        body=b"PK\x03\x04binarydata",
        fetched_at="2026-12-26T00:00:00Z",
    )
    assert classify_access(xlsx_page).status == "error"


def test_arbitrary_role_matching_and_listicle_vs_benchmark() -> None:
    now = datetime(2026, 12, 26, tzinfo=timezone.utc)
    cands = [
        (SearchCandidate(url="https://a.example.org/1", title="Mobile kitchen guide", snippet="Portable kitchens for disaster relief deployment.", raw_score=0.7), ["q"]),
        (SearchCandidate(url="https://b.example.org/2", title="Mobile kitchen guide", snippet="Rentals for outdoor open-air festival catering.", raw_score=0.7), ["q"]),
        (SearchCandidate(url="https://c.example.org/3", title="Mobile kitchen guide", snippet="Community cooking course curriculum setup.", raw_score=0.7), ["q"]),
    ]
    r_relief = rank_candidates(cands, query="what is a mobile kitchen", role="disaster relief coordinator", freshness=None, context=None, reference_now=now)
    r_fest = rank_candidates(cands, query="what is a mobile kitchen", role="planner of a large open-air festival", freshness=None, context=None, reference_now=now)
    r_comm = rank_candidates(cands, query="what is a mobile kitchen", role="community cooking course", freshness=None, context=None, reference_now=now)
    assert r_relief.results[0].url == "https://a.example.org/1"
    assert r_fest.results[0].url == "https://b.example.org/2"
    assert r_comm.results[0].url == "https://c.example.org/3"

    listicle = score_quality(url="https://blog.example.com/list", title="The 10 best job queues, ranked", text="Our experts compared every major queue.")
    bench = score_quality(url="https://eng.example.org/bench", title="Job queue load test results", text="We measured p95 latency and throughput on 10k jobs with reproducible methodology.")
    assert bench.score > listicle.score


def test_huge_plain_text_chunks_into_multiple_slices() -> None:
    huge = "\n".join(f"Line {i}: sample filing record value {i * 10}" for i in range(600))
    doc = parse_markdown_or_text(huge, content_type="text/plain")
    assert len(doc.blocks) >= 5
