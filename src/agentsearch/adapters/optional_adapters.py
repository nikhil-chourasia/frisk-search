"""Optional heavy adapter wrappers (strictly disabled by default).

Covers Docling, Crawl4AI, LLMLingua, GPTCache, and AXguard behind Settings
feature flags using lazy imports so offline CPU runs never require them.

Safety invariant: compression adapters MUST NEVER mutate verbatim quotes,
numbers, or structured Markdown tables.
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from typing import Any

from agentsearch.config import Settings


@dataclass(frozen=True)
class OptionalAdapterStatus:
    name: str
    enabled: bool
    package_installed: bool
    module: str
    note: str


_ADAPTER_SPECS: tuple[tuple[str, str, str, str], ...] = (
    ("docling", "enable_docling", "docling", "Optional complex PDF/layout parser"),
    ("crawl4ai", "enable_crawl4ai", "crawl4ai", "Optional headless JS crawler"),
    ("llmlingua", "enable_llmlingua", "llmlingua", "Optional prose-only token compressor"),
    ("gptcache", "enable_gptcache", "gptcache", "Optional semantic query cache"),
    ("axguard", "enable_axguard", "axguard", "Optional secondary injection guard"),
)


def is_package_available(module_name: str) -> bool:
    """Check package availability without importing heavy modules."""
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ModuleNotFoundError, ValueError):
        return False


def get_optional_adapter_statuses(settings: Settings) -> list[OptionalAdapterStatus]:
    """Return status of all optional heavy adapters without loading them."""
    return [
        OptionalAdapterStatus(
            name=name,
            enabled=bool(getattr(settings, flag, False)),
            package_installed=is_package_available(mod),
            module=mod,
            note=note,
        )
        for name, flag, mod, note in _ADAPTER_SPECS
    ]


def can_compress_safely(kind: str, text: str, *, is_verbatim_quote: bool = False) -> bool:
    """Return False for verbatim quotes, tables, charts, or numeric-dense data."""
    if is_verbatim_quote:
        return False
    if kind in {"table", "chart", "data"}:
        return False
    if "\n| ---" in text or text.lstrip().startswith("|"):
        return False
    # Do not compress text containing significant numeric figures/currencies
    digit_count = sum(1 for ch in text if ch.isdigit())
    if digit_count >= 4 or any(sym in text for sym in ("$", "€", "£", "%")):
        return False
    return True


def maybe_compress_prose(
    text: str,
    *,
    kind: str,
    settings: Settings,
    is_verbatim_quote: bool = False,
    target_ratio: float = 0.6,
) -> tuple[str, dict[str, Any]]:
    """Optionally compress non-verbatim prose via LLMLingua when explicitly enabled.

    Falls back cleanly to the exact original text whenever disabled, unavailable,
    or unsafe (verbatim quotes, tables, or numeric content).
    """
    if not settings.enable_llmlingua:
        return text, {"adapter": "llmlingua", "used": False, "reason": "disabled"}
    if not can_compress_safely(kind, text, is_verbatim_quote=is_verbatim_quote):
        return text, {"adapter": "llmlingua", "used": False, "reason": "protected_content"}
    if not is_package_available("llmlingua"):
        return text, {"adapter": "llmlingua", "used": False, "reason": "not_installed"}

    try:
        from llmlingua import PromptCompressor  # type: ignore[import-not-found]

        compressor = PromptCompressor(model_name="microsoft/llmlingua-2-bert-base-multilingual-cased-meetingbank", device_map="cpu")
        res = compressor.compress_prompt(text, rate=target_ratio)
        compressed = str(res.get("compressed_prompt") or text).strip()
        if not compressed:
            return text, {"adapter": "llmlingua", "used": False, "reason": "empty_output"}
        return compressed, {"adapter": "llmlingua", "used": True, "target_ratio": target_ratio}
    except Exception as exc:
        return text, {"adapter": "llmlingua", "used": False, "reason": f"error:{type(exc).__name__}"}
