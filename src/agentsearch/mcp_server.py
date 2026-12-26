"""Thin MCP Server wrapper (mcp 2.x MCPServer) sharing AgentSearchPipeline."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from agentsearch.pipeline import AgentSearchPipeline, create_pipeline
from agentsearch.schemas import (
    AgentContext,
    Citation,
    FindRequest,
    InspectRequest,
    OpenRequest,
    VerifyRequest,
)


def build_mcp_server(pipeline: AgentSearchPipeline | None = None) -> MCPServer:
    """Create an MCPServer exposing find, inspect, open, and verify."""
    svc = pipeline or create_pipeline()
    mcp = MCPServer("agentsearch")

    @mcp.tool()
    async def find(
        query: str,
        role: str = "general",
        freshness: str | None = None,
        max_results: int = 10,
        max_tokens: int = 600,
        context: dict[str, Any] | None = None,
        decompose: bool = True,
    ) -> dict[str, Any]:
        """Discover ranked candidate URLs with trust, freshness, and role-aware justifications."""
        ctx = AgentContext.model_validate(context) if context else None
        resp = await svc.find(
            FindRequest(
                query=query,
                role=role,
                freshness=freshness,
                max_results=max_results,
                max_tokens=max_tokens,
                context=ctx,
                decompose=decompose,
            )
        )
        return resp.model_dump()

    @mcp.tool()
    async def inspect(
        url: str,
        query: str,
        max_tokens: int = 500,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Probe a URL and return lightweight outline, access status, and injection alerts (no full DOM)."""
        ctx = AgentContext.model_validate(context) if context else None
        resp = await svc.inspect(InspectRequest(url=url, query=query, max_tokens=max_tokens, context=ctx))
        return resp.model_dump()

    @mcp.tool()
    async def open(
        url: str,
        slice_id: str | None = None,
        query: str | None = None,
        max_tokens: int = 600,
        context: dict[str, Any] | None = None,
        include_flagged: bool = False,
    ) -> dict[str, Any]:
        """Extract exact slice(s) or structured tables with verbatim citations and token counts."""
        ctx = AgentContext.model_validate(context) if context else None
        resp = await svc.open(
            OpenRequest(
                url=url,
                slice_id=slice_id,
                query=query,
                max_tokens=max_tokens,
                context=ctx,
                include_flagged=include_flagged,
            )
        )
        return resp.model_dump()

    @mcp.tool()
    async def verify(
        claim: str,
        passage_text: str,
        citation: dict[str, Any] | None = None,
        source_text: str | None = None,
    ) -> dict[str, Any]:
        """Verify whether claim is supported, contradicted, or not_found in a passage."""
        cit = Citation.model_validate(citation) if citation else None
        resp = svc.verify(
            VerifyRequest(
                claim=claim,
                passage_text=passage_text,
                citation=cit,
                source_text=source_text,
            )
        )
        return resp.model_dump()

    return mcp


def main() -> None:
    server = build_mcp_server()
    server.run()


if __name__ == "__main__":
    main()

