"""Shared parsed document models."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agentsearch.schemas import DateInfo, SliceKind


@dataclass
class ParsedBlock:
    kind: SliceKind
    heading_path: list[str]
    title: str
    text: str
    structured_data: dict[str, Any] | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParsedDocument:
    title: str
    language: str | None
    dates: DateInfo
    blocks: list[ParsedBlock]
    raw_total_tokens: int
    content_type: str
    hidden_elements_stripped: int = 0
    hidden_flags: list[str] = field(default_factory=list)
    hidden_texts: list[str] = field(default_factory=list)
    parse_warnings: list[str] = field(default_factory=list)
    quality_hints: dict[str, Any] = field(default_factory=dict)

