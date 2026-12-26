"""Local FastAPI HTTP server exposing find, inspect, open, verify, and health."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException

from agentsearch import __version__
from agentsearch.benchmark_api import create_benchmark_router
from agentsearch.config import Settings, get_settings
from agentsearch.pipeline import AgentSearchPipeline, create_pipeline
from agentsearch.schemas import (
    FindRequest,
    FindResponse,
    HealthResponse,
    InspectRequest,
    InspectResponse,
    OpenRequest,
    OpenResponse,
    VerifyRequest,
    VerifyResponse,
)


def create_app(
    *,
    settings: Settings | None = None,
    pipeline: AgentSearchPipeline | None = None,
) -> FastAPI:
    cfg = settings or (pipeline.settings if pipeline else get_settings())
    state: dict[str, AgentSearchPipeline] = {}

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        p = pipeline or create_pipeline(cfg)
        state["pipeline"] = p
        try:
            yield
        finally:
            if pipeline is None:
                p.close()

    app = FastAPI(
        title="AgentSearch — Hack the Flame 2.0",
        version=__version__,
        description="Token-efficient search engine for AI agents exposing find, inspect, open, and verify.",
        lifespan=lifespan,
    )

    def _get_pipeline() -> AgentSearchPipeline:
        if "pipeline" not in state:
            state["pipeline"] = pipeline or create_pipeline(cfg)
        return state["pipeline"]

    @app.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        p = _get_pipeline()
        return HealthResponse(
            status="ok",
            version=__version__,
            search_provider=p.search_adapter.name,
            fetch_provider=p.fetch_adapter.name,
            embed_provider=p.embedder.name,
        )

    @app.post("/v1/find", response_model=FindResponse)
    async def find_endpoint(req: FindRequest) -> FindResponse:
        try:
            return await _get_pipeline().find(req)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/v1/inspect", response_model=InspectResponse)
    async def inspect_endpoint(req: InspectRequest) -> InspectResponse:
        return await _get_pipeline().inspect(req)

    @app.post("/v1/open", response_model=OpenResponse)
    async def open_endpoint(req: OpenRequest) -> OpenResponse:
        return await _get_pipeline().open(req)

    @app.post("/v1/verify", response_model=VerifyResponse)
    async def verify_endpoint(req: VerifyRequest) -> VerifyResponse:
        return _get_pipeline().verify(req)

    # Mount official Hack the Flame 2.0 `agent-search/1` benchmark routes at root
    app.include_router(create_benchmark_router(_get_pipeline))

    return app


app = create_app()
