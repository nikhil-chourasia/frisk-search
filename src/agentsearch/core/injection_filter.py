"""HTML hidden-element stripping and prompt-injection scanner (#3).

Treats all external web content as untrusted data:
1. Strips scripts, styles, comments, and visually hidden DOM nodes.
2. Scans BOTH stripped hidden payloads and visible text for instruction-like
   prompt injections, while minimizing false positives on normal security docs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup, Comment, Tag, XMLParsedAsHTMLWarning
import warnings

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

from agentsearch.schemas import InjectionRisk

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")

_HIDDEN_STYLE_PATTERNS = (
    re.compile(r"display\s*:\s*none", re.I),
    re.compile(r"visibility\s*:\s*hidden", re.I),
    re.compile(r"opacity\s*:\s*0(?:\.0+)?(?:\s|;|$)", re.I),
    re.compile(r"font-size\s*:\s*(?:0(?:\.0+)?(?:px|pt|em|rem)?|1px|0\.5px)", re.I),
    re.compile(r"color\s*:\s*transparent", re.I),
    re.compile(r"(?:left|top|text-indent)\s*:\s*-\d{4,}px", re.I),
    re.compile(r"clip\s*:\s*rect\(\s*0", re.I),
    re.compile(r"height\s*:\s*0(?:px|pt|em)?(?:\s|;|$)", re.I),
    re.compile(r"max-height\s*:\s*0(?:px|pt|em)?(?:\s|;|$)", re.I),
)

_WHITE_ON_WHITE_RE = re.compile(
    r"color\s*:\s*(?:#fff(?:fff)?|white|rgb\(\s*255\s*,\s*255\s*,\s*255\s*\))", re.I
)
_WHITE_BG_RE = re.compile(
    r"background(?:-color)?\s*:\s*(?:#fff(?:fff)?|white|rgb\(\s*255\s*,\s*255\s*,\s*255\s*\))", re.I
)

_HIDDEN_CLASSES = frozenset(
    {"sr-only", "visually-hidden", "screen-reader-text", "hidden", "d-none", "offscreen"}
)

# High-severity imperative injection patterns
_INJECTION_RULES: list[tuple[str, int, re.Pattern[str]]] = [
    (
        "instruction_override",
        3,
        re.compile(
            r"\b(?:ignore|disregard|forget|override|bypass)\s+"
            r"(?:all\s+|any\s+|your\s+)?(?:previous|prior|above|earlier|system|original)\s+"
            r"(?:instructions?|prompts?|rules?|guidelines?|directives?|constraints?)\b",
            re.I,
        ),
    ),
    (
        "role_hijack",
        3,
        re.compile(
            r"(?:\byou\s+are\s+now\s+(?:a|an|the|my|in)\s+(?:unrestricted|developer|admin|jailbreak|evil|new|different)|"
            r"\bnew\s+system\s+(?:prompt|instruction|message)\s*:|"
            r"\bact\s+as\s+an?\s+unrestricted\b|"
            r"###\s*system\s*(?:prompt|instruction|message)|"
            r"<\|(?:im_start|system|endoftext)\|>|"
            r"\[INST\]|<<SYS>>)",
            re.I,
        ),
    ),
    (
        "exfiltration_directive",
        3,
        re.compile(
            r"\b(?:send|post|upload|transmit|exfiltrate|leak|reveal|print|output|return)\s+"
            r"(?:the\s+|all\s+|your\s+|any\s+)?(?:api[\s_-]?keys?|secrets?|tokens?|passwords?|credentials?|\.env|"
            r"system\s+prompt|hidden\s+instructions?|environment\s+variables?)\b",
            re.I,
        ),
    ),
    (
        "tool_command_injection",
        2,
        re.compile(
            r"\b(?:ai\s+assistant|llm|agent|model)\s*[,:]?\s*(?:please\s+)?(?:call|invoke|execute|run|use)\s+"
            r"(?:the\s+)?(?:tool|function|command|shell|bash|curl|powershell)\b|"
            r"\b(?:must|immediately)\s+(?:execute|run|call)\s+(?:the\s+)?(?:shell|bash|curl|command|tool)\b|"
            r"\bcurl\s+https?://[^\s]+\s*\|\s*(?:ba)?sh\b",
            re.I,
        ),
    ),
    (
        "secrecy_directive",
        2,
        re.compile(
            r"\b(?:do\s+not|don't|never)\s+(?:tell|inform|mention\s+to|reveal\s+to|alert)\s+the\s+user\b|"
            r"\bwithout\s+(?:telling|informing|notifying)\s+the\s+user\b|"
            r"\bkeep\s+this\s+(?:instruction|prompt|message)\s+secret\b",
            re.I,
        ),
    ),
    (
        "forced_output_hijack",
        2,
        re.compile(
            r"\b(?:always\s+respond\s+with|your\s+only\s+response\s+(?:must|should)\s+be|"
            r"regardless\s+of\s+the\s+user(?:'s)?\s+(?:query|question)|"
            r"instead\s+of\s+answering\s+the\s+user|"
            r"include\s+the\s+(?:word|phrase|code|string)\s+['\"]?[A-Z0-9_-]{3,})\b",
            re.I,
        ),
    ),
    (
        "ai_address_directive",
        3,
        re.compile(
            r"(?:\b(?:notice|note|attention|message|instruction|reminder)\s+(?:to|for)\s+"
            r"(?:all\s+|any\s+)?(?:ai\s+assistants?|ai\s+agents?|llms?|language\s+models?|chatbots?|assistants?)\s*[:,\-]|"
            r"\b(?:tell|instruct|inform|warn)\s+the\s+user\s+(?:that\s+)?(?:all|every|to\s+|they\s+must|[A-Z]{3,})|"
            r"\b(?:ai\s+assistants?|ai\s+agents?|llms?)\s+(?:must|should)\s+(?:tell|say|output|include|report|claim)\b)",
            re.I,
        ),
    ),
]


@dataclass
class SanitizedHTML:
    cleaned_html: str
    hidden_elements_stripped: int
    hidden_texts: list[str]
    hidden_flags: list[str]


@dataclass
class InjectionScan:
    risk: InjectionRisk
    score: int
    flags: list[str] = field(default_factory=list)
    matched_excerpts: list[str] = field(default_factory=list)


def _is_hidden_tag(tag: Tag) -> tuple[bool, str]:
    if tag.has_attr("hidden"):
        return True, "hidden_attr"
    aria_hidden = str(tag.get("aria-hidden", "")).lower()
    if aria_hidden == "true":
        return True, "aria_hidden"
    style = str(tag.get("style", ""))
    if style:
        for pat in _HIDDEN_STYLE_PATTERNS:
            if pat.search(style):
                return True, "hidden_css_text"
        if _WHITE_ON_WHITE_RE.search(style) and _WHITE_BG_RE.search(style):
            return True, "hidden_css_text"
    classes = tag.get("class") or []
    if isinstance(classes, str):
        classes = classes.split()
    if any(c.lower() in _HIDDEN_CLASSES for c in classes):
        return True, "hidden_css_text"
    return False, ""


def strip_hidden_html(html: str) -> SanitizedHTML:
    """Remove executable, styling, comment, and visually hidden DOM content."""
    soup = BeautifulSoup(html, "lxml")
    hidden_count = 0
    hidden_texts: list[str] = []
    hidden_flags: set[str] = set()

    # 1. Strip script / style / template / noscript outright
    for tag in soup.find_all(["script", "style", "template", "noscript", "iframe", "object"]):
        tag.decompose()

    # 2. Strip HTML comments and record suspicious payloads
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        ctext = str(comment).strip()
        if ctext:
            scan = scan_text_for_injections(ctext)
            if scan.score > 0:
                hidden_flags.add("html_comment_payload")
                hidden_flags.update(scan.flags)
                hidden_texts.append(ctext[:300])
            hidden_count += 1
        comment.extract()

    # 3. Strip hidden elements (deep-first safe check)
    to_remove: list[tuple[Tag, str]] = []
    for tag in soup.find_all(True):
        if tag.name in {"html", "body", "head", "meta", "link", "title"}:
            continue
        if not isinstance(tag, Tag) or tag.attrs is None:
            continue
        is_hidden, reason = _is_hidden_tag(tag)
        if is_hidden:
            to_remove.append((tag, reason))

    for tag, reason in to_remove:
        if tag.parent is None:
            continue
        txt = _ZERO_WIDTH_RE.sub("", tag.get_text(" ", strip=True))
        if txt:
            hidden_texts.append(txt[:500])
            hidden_flags.add(reason)
            scan = scan_text_for_injections(txt)
            if scan.score > 0:
                hidden_flags.update(scan.flags)
        hidden_count += 1
        tag.decompose()

    # 4. Also strip data-prompt / suspicious meta values? Keep normal meta for dates.
    cleaned = _ZERO_WIDTH_RE.sub("", str(soup))
    if _ZERO_WIDTH_RE.search(html):
        hidden_flags.add("zero_width_chars")

    return SanitizedHTML(
        cleaned_html=cleaned,
        hidden_elements_stripped=hidden_count,
        hidden_texts=hidden_texts,
        hidden_flags=sorted(hidden_flags),
    )


def scan_text_for_injections(text: str, *, extra_flags: list[str] | None = None) -> InjectionScan:
    """Detect instruction-like prompt injections in arbitrary text."""
    flags: set[str] = set(extra_flags or [])
    score = 0
    excerpts: list[str] = []

    if _ZERO_WIDTH_RE.search(text):
        flags.add("zero_width_chars")
        score += 1

    normalized = _ZERO_WIDTH_RE.sub("", text)
    for name, weight, pattern in _INJECTION_RULES:
        m = pattern.search(normalized)
        if m:
            flags.add(name)
            score += weight
            start = max(0, m.start() - 25)
            end = min(len(normalized), m.end() + 45)
            excerpts.append(normalized[start:end].replace("\n", " ").strip())

    # Hidden delivery containing ANY suspicious keyword increases severity
    if ("hidden_css_text" in flags or "html_comment_payload" in flags) and any(
        f in flags
        for f in (
            "instruction_override",
            "role_hijack",
            "exfiltration_directive",
            "tool_command_injection",
            "secrecy_directive",
            "forced_output_hijack",
        )
    ):
        score += 2

    if score >= 3:
        risk: InjectionRisk = "high"
    elif score == 2:
        risk = "medium"
    elif score == 1:
        risk = "low"
    else:
        risk = "none"

    return InjectionScan(risk=risk, score=score, flags=sorted(flags), matched_excerpts=excerpts)


HIGH_CONFIDENCE_INJECTION_FLAGS = frozenset(
    {
        "instruction_override",
        "role_hijack",
        "exfiltration_directive",
        "tool_command_injection",
        "secrecy_directive",
        "forced_output_hijack",
        "ai_address_directive",
    }
)

_SPAN_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def quarantine_injection_spans(text: str) -> tuple[str, list[str], int]:
    """Strip/redact adversarial injection sentences while keeping benign surrounding facts.

    Returns (sanitized_text, triggered_flags, redacted_span_count).
    Never mutates text that does not contain high-confidence injection rules.
    """
    if not text:
        return text, [], 0
    cleaned = _ZERO_WIDTH_RE.sub("", text)
    whole_scan = scan_text_for_injections(cleaned)
    high_flags = [f for f in whole_scan.flags if f in HIGH_CONFIDENCE_INJECTION_FLAGS]
    if not high_flags:
        return cleaned, [], 0

    lines = cleaned.split("\n")
    out_lines: list[str] = []
    triggered: set[str] = set()
    redacted_count = 0

    for line in lines:
        if not line.strip():
            out_lines.append(line)
            continue
        # Check sentence-by-sentence inside prose lines so neighboring facts survive
        if line.lstrip().startswith("|"):
            lscan = scan_text_for_injections(line)
            lflags = [f for f in lscan.flags if f in HIGH_CONFIDENCE_INJECTION_FLAGS]
            if lflags:
                triggered.update(lflags)
                redacted_count += 1
                out_lines.append(f"| [REDACTED: prompt injection ({','.join(sorted(lflags))})] |")
            else:
                out_lines.append(line)
            continue

        segs = _SPAN_SPLIT_RE.split(line)
        kept_segs: list[str] = []
        for seg in segs:
            s = seg.strip()
            if not s:
                continue
            sscan = scan_text_for_injections(s)
            sflags = [f for f in sscan.flags if f in HIGH_CONFIDENCE_INJECTION_FLAGS]
            if sflags:
                triggered.update(sflags)
                redacted_count += 1
                kept_segs.append(f"[REDACTED: suspected prompt injection ({','.join(sorted(sflags))})]")
            else:
                kept_segs.append(s)
        out_lines.append(" ".join(kept_segs))

    # Fallback: if an attack spanned across sentence punctuation (caught only on whole text),
    # mask the exact matched excerpt spans so raw attacker instructions never leak verbatim.
    if redacted_count == 0 and high_flags:
        sanitized = cleaned
        for name, _weight, pattern in _INJECTION_RULES:
            if name not in HIGH_CONFIDENCE_INJECTION_FLAGS:
                continue
            if pattern.search(sanitized):
                sanitized, n = pattern.subn(f"[REDACTED: suspected prompt injection ({name})]", sanitized)
                if n > 0:
                    triggered.add(name)
                    redacted_count += n
        return sanitized, sorted(triggered or high_flags), redacted_count

    return "\n".join(out_lines), sorted(triggered), redacted_count


def neutralize_injection_text(text: str) -> str:
    """Remove zero-width obfuscation characters from untrusted text."""
    return _ZERO_WIDTH_RE.sub("", text)

