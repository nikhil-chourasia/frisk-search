"""Application settings loaded from environment / .env."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central runtime configuration. Secrets live only in .env or env vars."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    search_provider: Literal["fixture", "tavily"] = "fixture"
    fetch_provider: Literal["fixture", "http"] = "fixture"
    embed_provider: Literal["tfidf", "fastembed"] = "tfidf"

    tavily_api_key: str = ""
    tavily_max_calls: int = 50

    db_path: Path = Path("data/agentsearch.db")
    fixture_root: Path = Path("eval/datasets/v1/fixtures")

    fetch_timeout_seconds: float = 12.0
    fetch_max_bytes: int = 5 * 1024 * 1024
    fetch_user_agent: str = "AgentSearch/0.1 (+https://example.local/agentsearch)"

    default_find_max_tokens: int = Field(default=600, ge=50, le=8000)
    default_inspect_max_tokens: int = Field(default=500, ge=50, le=8000)
    default_open_max_tokens: int = Field(default=600, ge=50, le=16000)
    bench_open_max_tokens: int = Field(default=2400, ge=100, le=16000)

    # Optional heavy adapters (all disabled by default; never break offline CPU runs)
    enable_docling: bool = False
    enable_crawl4ai: bool = False
    enable_llmlingua: bool = False
    enable_gptcache: bool = False
    enable_axguard: bool = False

    cache_ttl_seconds: int = 3600
    host: str = "127.0.0.1"
    port: int = 8000
    reference_now_iso: str | None = None  # optional override for deterministic evals


def get_settings() -> Settings:
    """Return a fresh Settings instance."""
    return Settings()

