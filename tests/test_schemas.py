"""Schema round-trip and validation tests (P1-01)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from agentsearch.config import Settings
from agentsearch.schemas import (
    AgentContext,
    Citation,
    DateInfo,
    FindRequest,
    FindResponse,
    FindResult,
    InspectRequest,
    InspectResponse,
    OpenRequest,
    OpenResponse,
    OutlineEntry,
    Passage,
    QualityInfo,
    SecurityInfo,
    StructuredTableData,
    VerifyRequest,
    VerifyResponse,
)


def test_find_roundtrip() -> None:
    req = FindRequest(
        query="CVE-2026-1234 mitigation",
        role="security",
        freshness="month",
        context=AgentContext(
            agent_id="sec-1",
            trusted_sources=["nvd.nist.gov"],
            blocked_sources=["spam.biz"],
            already_seen_ids=["sha256:abc"],
        ),
    )
    assert req.context is not None
    assert req.context.blocked_sources == ["spam.biz"]

    resp = FindResponse(
        request_id="req-1",
        query=req.query,
        sub_queries=[req.query],
        role=req.role,
        results=[
            FindResult(
                url="https://nvd.nist.gov/vuln/detail/CVE-2026-1234",
                title="NVD Advisory",
                rank=1,
                score=0.95,
                trust_score=0.98,
                quality_score=0.9,
                freshness_score=0.92,
                relevance_justification="Trusted security advisory",
            )
        ],
        tokens_used=120,
        latency_ms=42,
    )
    parsed = FindResponse.model_validate_json(resp.model_dump_json())
    assert parsed.results[0].rank == 1


def test_inspect_and_open_roundtrip() -> None:
    ireq = InspectRequest(url="https://example.org/doc", query="latency benchmarks")
    assert ireq.max_tokens == 500

    iresp = InspectResponse(
        url=ireq.url,
        final_url=ireq.url,
        fetched_at="2026-12-26T09:00:00Z",
        content_hash="sha256:deadbeef",
        status="ok",
        status_reason="HTTP 200",
        dates=DateInfo(published_at="2026-11-01T00:00:00Z", confidence=0.8),
        security=SecurityInfo(hidden_elements_stripped=2, injection_risk="low", risk_flags=["hidden_css_text"]),
        quality=QualityInfo(score=0.85, signals=["has_author"]),
        outline=[
            OutlineEntry(
                slice_id="s_01_table_0",
                kind="table",
                heading_path=["Results"],
                title="Benchmark Table",
                estimated_tokens=140,
                relevance_score=0.91,
                preview="Model | Latency",
            )
        ],
        total_page_tokens=12000,
        tokens_used=190,
        latency_ms=25,
    )
    assert InspectResponse.model_validate_json(iresp.model_dump_json()).outline[0].kind == "table"

    oreq = OpenRequest(url=ireq.url, slice_id="s_01_table_0")
    cit = Citation(
        url=ireq.url,
        verbatim_quote="Model A achieves 12 ms latency.",
        char_start=10,
        char_end=41,
        content_hash="sha256:deadbeef",
        fetched_at="2026-12-26T09:00:00Z",
    )
    oresp = OpenResponse(
        url=oreq.url,
        final_url=ireq.url,
        status="ok",
        fetched_at="2026-12-26T09:00:00Z",
        content_hash="sha256:deadbeef",
        passages=[
            Passage(
                slice_id="s_01_table_0",
                kind="table",
                text="| Model | Latency |\n| --- | --- |\n| A | 12 ms |",
                structured_data=StructuredTableData(headers=["Model", "Latency"], rows=[["A", "12 ms"]]),
                citation=cit,
                tokens=30,
            )
        ],
        tokens_used=30,
        total_page_tokens=12000,
        tokens_saved_vs_full_page=11970,
    )
    assert OpenResponse.model_validate_json(oresp.model_dump_json()).tokens_saved_vs_full_page == 11970


def test_verify_and_validation_errors() -> None:
    vreq = VerifyRequest(claim="A achieves 12 ms.", passage_text="Model A achieves 12 ms latency.")
    vresp = VerifyResponse(verdict="supported", method="verbatim_match", confidence=0.95)
    assert VerifyResponse.model_validate_json(vresp.model_dump_json()).verdict == "supported"

    with pytest.raises(ValidationError):
        FindRequest(query="")
    with pytest.raises(ValidationError):
        FindRequest(query="x", max_results=0)
    with pytest.raises(ValidationError):
        VerifyResponse(verdict="maybe", method="test", confidence=0.5)  # type: ignore[arg-type]


def test_settings_defaults() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.search_provider == "fixture"
    assert s.fetch_provider == "fixture"
    assert s.embed_provider == "tfidf"

