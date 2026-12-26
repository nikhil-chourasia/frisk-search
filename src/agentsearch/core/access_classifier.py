"""Explicit 7-state page access classifier (#4).

Never attempts to bypass paywalls, logins, or anti-bot challenges; it only
reports honest, actionable status metadata so the agent knows what happened.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
import warnings

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

from agentsearch.adapters.base import FetchedPage
from agentsearch.schemas import PageStatus


@dataclass
class AccessClassification:
    status: PageStatus
    reason: str
    signals: list[str] = field(default_factory=list)


_BOT_BLOCK_PHRASES = (
    "verify you are human",
    "checking your browser before accessing",
    "just a moment...",
    "attention required! | cloudflare",
    "cf-browser-verification",
    "cf-challenge",
    "please complete the security check",
    "enable cookies and reload",
    "ddos protection by cloudflare",
    "access denied",
    "request blocked",
    "bot detection",
    "pardon our interruption",
    "unusual traffic from your computer",
    "recaptcha",
    "hcaptcha",
    "captcha-delivery",
    "perimeterx",
    "datadome",
    "turnstile",
)

_PAYWALL_PHRASES = (
    "subscribe to continue reading",
    "subscribe to read the full",
    "subscribers only",
    "for subscribers only",
    "unlock this article",
    "become a member to read",
    "you have reached your article limit",
    "free articles remaining",
    "start your free trial to continue",
    "this content is for paid subscribers",
    "already a subscriber? sign in",
    "membership required",
    "purchase a subscription",
)

_LOGIN_PHRASES = (
    "sign in to continue",
    "log in to continue",
    "login to continue",
    "log in to view",
    "sign in to view",
    "please log in",
    "please sign in",
    "authentication required",
    "you must be logged in",
    "you must sign in",
    "enter your password",
    "single sign-on",
    "sso login",
)

_JS_REQUIRED_PHRASES = (
    "you need to enable javascript",
    "please enable javascript",
    "javascript is required",
    "requires javascript to run",
    "enable javascript to view",
    "this app works best with javascript",
    "browser does not support javascript",
)

_LOGIN_PATH_RE = re.compile(r"/(login|signin|sign-in|auth|sso|oauth|account/sign-in)\b", re.I)
_PAYWALL_ATTR_RE = re.compile(r"(paywall|piano-offer|tp-modal|meter-wall|subscriber-gate|regwall)", re.I)
_SPA_ROOT_RE = re.compile(r'id=["\'](root|app|__next|__nuxt|main-app)["\']\s*>\s*</', re.I)


def _decode_body(page: FetchedPage) -> str:
    if not page.body:
        return ""
    ct = page.content_type.lower()
    m = re.search(r"charset=([\w-]+)", ct)
    encodings = [m.group(1)] if m else []
    encodings.extend(["utf-8", "latin-1"])
    for enc in encodings:
        try:
            return page.body.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return page.body.decode("utf-8", errors="replace")


def _check_jsonld_paywall(soup: BeautifulSoup) -> bool:
    for script in soup.find_all("script", attrs={"type": re.compile("ld\\+json", re.I)}):
        raw = script.string or script.get_text() or ""
        if not raw.strip():
            continue
        try:
            data = json.loads(raw)
        except Exception:
            if '"isaccessibleforfree":false' in raw.lower().replace(" ", ""):
                return True
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict):
                val = item.get("isAccessibleForFree")
                if val is False or (isinstance(val, str) and val.lower() == "false"):
                    return True
    return False


def classify_access(page: FetchedPage, *, visible_word_count: int | None = None) -> AccessClassification:
    """Classify a fetched page into ok|paywalled|login_required|js_required|blocked|empty|error."""
    signals: list[str] = []

    if page.error:
        return AccessClassification(
            status="error",
            reason=f"Fetch error: {page.error}",
            signals=["fetch_error"],
        )

    code = page.http_status
    ct = (page.content_type or "").lower()
    raw_text = _decode_body(page) if ("pdf" not in ct and "image/" not in ct) else ""
    raw_low = raw_text.lower()

    # Non-HTML binary formats (PDF, JSON, text, markdown, CSV, XML)
    is_html = "html" in ct or ("<html" in raw_low[:500]) or ("<!doctype html" in raw_low[:500])

    # 1. Explicit HTTP status signals
    if code is not None:
        if code == 402:
            return AccessClassification("paywalled", "HTTP 402 Payment Required", ["http_402"])
        if code == 401:
            return AccessClassification("login_required", "HTTP 401 Unauthorized", ["http_401"])
        if code in (429, 451):
            return AccessClassification("blocked", f"HTTP {code} access/rate restricted", [f"http_{code}"])
        if code >= 500:
            # Check Cloudflare 503 challenge vs server error
            if code == 503 and any(p in raw_low for p in _BOT_BLOCK_PHRASES[:8]):
                return AccessClassification("blocked", "HTTP 503 anti-bot challenge", ["http_503", "bot_challenge"])
            return AccessClassification("error", f"HTTP {code} server error", [f"http_{code}"])
        if code in (404, 410):
            return AccessClassification("error", f"HTTP {code} not found", [f"http_{code}"])
        if code == 204:
            return AccessClassification("empty", "HTTP 204 No Content", ["http_204"])

    # Empty body check
    if not page.body or (not is_html and "pdf" not in ct and not raw_text.strip()):
        return AccessClassification("empty", "Response body is empty", ["empty_body"])

    # Binary office/archive payloads we cannot parse as raw text
    if any(tok in ct for tok in ("spreadsheetml", "wordprocessingml", "presentationml", "application/zip", "application/octet-stream", "ms-excel")):
        return AccessClassification(
            "error",
            f"Unsupported binary document type: {ct.split(';')[0]}",
            ["unsupported_binary"],
        )

    # Handle PDF quickly
    if "pdf" in ct or page.body[:4] == b"%PDF":
        if len(page.body) < 128:
            return AccessClassification("empty", "PDF payload is too small to contain content", ["tiny_pdf"])
        if code == 403:
            return AccessClassification("blocked", "HTTP 403 Forbidden", ["http_403"])
        return AccessClassification("ok", f"HTTP {code or 200}; PDF document ({len(page.body)} bytes)", ["pdf"])

    # Handle non-HTML text formats (JSON, CSV, MD, TXT, XML)
    if not is_html:
        if code == 403:
            return AccessClassification("blocked", "HTTP 403 Forbidden", ["http_403"])
        words = visible_word_count if visible_word_count is not None else len(raw_text.split())
        if words < 1:
            return AccessClassification("empty", "Non-HTML text body is empty", ["empty_text"])
        return AccessClassification("ok", f"HTTP {code or 200}; {ct.split(';')[0]} ({words} words)", ["non_html_ok"])

    # Parse HTML markers
    soup = BeautifulSoup(raw_text, "lxml")
    title_text = (soup.title.get_text(" ", strip=True) if soup.title else "").lower()

    # Copy soup to estimate visible text without script/style
    noscript_text = " ".join(ns.get_text(" ", strip=True) for ns in soup.find_all("noscript")).lower()
    script_count = len(soup.find_all("script"))
    has_password_input = soup.find("input", attrs={"type": re.compile("^password$", re.I)}) is not None

    # Compute visible word count if not supplied
    if visible_word_count is None:
        clean_soup = BeautifulSoup(raw_text, "lxml")
        for tag in clean_soup(["script", "style", "noscript", "template", "svg"]):
            tag.decompose()
        visible_text = clean_soup.get_text(" ", strip=True)
        visible_low = visible_text.lower()
        words = len(visible_text.split())
    else:
        visible_low = raw_low
        words = visible_word_count

    # 2. Bot / WAF / CAPTCHA block detection
    header_server = page.headers.get("server", "").lower()
    cf_mitigated = page.headers.get("cf-mitigated", "").lower()
    bot_hits = [p for p in _BOT_BLOCK_PHRASES if p in title_text or p in raw_low]
    if code == 403 or cf_mitigated == "challenge":
        if bot_hits or cf_mitigated == "challenge" or "cloudflare" in header_server or words < 250:
            signals.extend(["http_403"] if code == 403 else [])
            signals.extend(["bot_challenge"] if bot_hits else [])
            return AccessClassification(
                "blocked",
                f"Blocked/challenge page detected ({', '.join(bot_hits[:2]) or f'HTTP {code}'})",
                signals or ["blocked"],
            )
    if bot_hits and words < 180:
        return AccessClassification(
            "blocked",
            f"Anti-bot / CAPTCHA wall detected ({bot_hits[0]})",
            ["bot_challenge", bot_hits[0]],
        )

    # 3. Paywall detection (explicit structured signals + textual markers)
    meta_tier = soup.find("meta", attrs={"name": re.compile("article:content_tier|access", re.I)})
    tier_val = (meta_tier.get("content", "") if meta_tier else "").lower() if meta_tier else ""
    has_jsonld_paywall = _check_jsonld_paywall(soup)
    has_paywall_dom = bool(
        soup.find(attrs={"class": _PAYWALL_ATTR_RE}) or soup.find(attrs={"id": _PAYWALL_ATTR_RE})
    )
    paywall_hits = [p for p in _PAYWALL_PHRASES if p in visible_low or p in raw_low]

    if has_jsonld_paywall or tier_val in {"locked", "metered", "subscriber"}:
        signals.append("structured_paywall_meta")
        if paywall_hits:
            signals.append(paywall_hits[0])
        # Even if snippet exists, explicitly report paywalled when marked non-free
        return AccessClassification(
            "paywalled",
            f"Structured paywall metadata detected ({tier_val or 'isAccessibleForFree=false'})",
            signals,
        )
    if (has_paywall_dom and (paywall_hits or words < 300)) or (paywall_hits and words < 450):
        if has_paywall_dom:
            signals.append("paywall_dom")
        if paywall_hits:
            signals.append(paywall_hits[0])
        return AccessClassification(
            "paywalled",
            f"Paywall detected ({paywall_hits[0] if paywall_hits else 'paywall DOM gate'})",
            signals,
        )

    # 4. Login wall detection
    final_path = urlparse(page.final_url).path
    login_redirect = bool(page.redirected and _LOGIN_PATH_RE.search(final_path))
    login_hits = [p for p in _LOGIN_PHRASES if p in visible_low or p in title_text]
    if login_redirect and (has_password_input or login_hits or words < 250):
        return AccessClassification(
            "login_required",
            f"Redirected to login endpoint ({final_path})",
            ["login_redirect"],
        )
    if has_password_input and words < 200:
        return AccessClassification(
            "login_required",
            "Password login form dominates page with minimal public content",
            ["password_form"],
        )
    if login_hits and words < 180 and (has_password_input or _LOGIN_PATH_RE.search(final_path)):
        return AccessClassification(
            "login_required",
            f"Login wall detected ({login_hits[0]})",
            [login_hits[0]],
        )
    if login_hits and words < 120:
        return AccessClassification(
            "login_required",
            f"Login wall detected ({login_hits[0]})",
            [login_hits[0]],
        )
    if _LOGIN_PATH_RE.search(final_path) and has_password_input and words < 300:
        return AccessClassification(
            "login_required",
            f"Authentication page ({final_path})",
            ["login_path", "password_form"],
        )

    # 5. JS-required SPA shell detection
    js_hits = [p for p in _JS_REQUIRED_PHRASES if p in noscript_text or p in visible_low]
    has_spa_shell = bool(_SPA_ROOT_RE.search(raw_text))
    if js_hits and words < 60:
        return AccessClassification(
            "js_required",
            f"JavaScript required to render content ({js_hits[0]})",
            ["js_noscript", js_hits[0]],
        )
    if has_spa_shell and script_count >= 1 and words < 40:
        return AccessClassification(
            "js_required",
            "Empty SPA root container with script bundles; headless rendering needed",
            ["spa_shell", f"scripts:{script_count}"],
        )

    # 6. Empty content (do not mark chart/SVG/infographic pages with alt/aria-label as empty!)
    if words < 5:
        has_labeled_visual = bool(
            soup.find("svg", attrs={"aria-label": True})
            or soup.find("canvas", attrs={"aria-label": True})
            or soup.find("img", attrs={"alt": lambda v: bool(v and len(str(v).strip()) >= 5)})
            or (soup.find("svg") and soup.find("svg").find(["title", "desc"]))
        )
        if not has_labeled_visual:
            return AccessClassification(
                "empty",
                f"Minimal visible text extracted ({words} words)",
                ["minimal_text"],
            )

    # 7. Remaining HTTP 403 without challenge markers
    if code == 403:
        return AccessClassification("blocked", "HTTP 403 Forbidden", ["http_403"])

    return AccessClassification(
        "ok",
        f"HTTP {code or 200}; readable content ({words} words)",
        ["readable"],
    )

