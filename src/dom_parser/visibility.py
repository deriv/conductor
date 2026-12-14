"""HTML sanitization and hidden-element removal.

Strips non-visible content from raw HTML so that only user-facing text
remains, reducing token usage when the result is fed to an LLM.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from src.logging import get_logger

if TYPE_CHECKING:
    from bs4.element import Tag

logger = get_logger(__name__)

_ALWAYS_REMOVE_TAGS = frozenset(
    {
        "meta",
        "template",
        "svg",
        "canvas",
        "iframe",
        "object",
        "embed",
        "script",
        "style",
        "noscript",
    }
)

_HIDDEN_CLASSES = frozenset(
    {
        "sr-only",
        "visually-hidden",
        "d-none",
        "hidden",
        "invisible",
        "screen-reader-only",
        "offscreen",
    }
)

_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")

_HIDDEN_STYLE_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"display\s*:\s*none", re.IGNORECASE),
    re.compile(r"visibility\s*:\s*hidden", re.IGNORECASE),
    re.compile(r"opacity\s*:\s*0(?:[;\s]|$)", re.IGNORECASE),
    re.compile(r"font-size\s*:\s*0(?:px|em|rem|%)?(?:[;\s]|$)", re.IGNORECASE),
    re.compile(r"transform\s*:\s*scale\s*\(\s*0\s*\)", re.IGNORECASE),
    re.compile(r"clip-path\s*:\s*inset\s*\(\s*(?:100|[5-9]\d)%", re.IGNORECASE),
    re.compile(r"text-indent\s*:\s*-\d{4,}", re.IGNORECASE),
    re.compile(r"(?:left|top)\s*:\s*-\d{4,}", re.IGNORECASE),
    re.compile(r"translate[XY]\s*\(\s*-\d{4,}", re.IGNORECASE),
]

_ZERO_SIZE_OVERFLOW_RE = re.compile(
    r"(?=.*width\s*:\s*0(?:px)?)"
    r"(?=.*height\s*:\s*0(?:px)?)"
    r"(?=.*overflow\s*:\s*hidden)",
    re.IGNORECASE,
)

_INVISIBLE_UNICODE_RE = re.compile(
    "[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u206a-\u206f\ufeff\U000e0000-\U000e007f]"
)


def _is_hidden_by_style(style: str) -> bool:
    """Return True if an inline ``style`` attribute hides the element."""
    if not style:
        return False
    for pattern in _HIDDEN_STYLE_PATTERNS:
        if pattern.search(style):
            return True
    return bool(_ZERO_SIZE_OVERFLOW_RE.search(style))


def _should_remove_element(tag: Tag) -> bool:
    tag_name = (tag.name or "").lower()
    if not tag_name:
        return False

    # Elements ref-tagged by the browser server are interactive — always keep.
    if tag.get("data-adk-id"):
        return False

    # Browser server marked this element as hidden via getComputedStyle (covers
    # external stylesheet classes that inline-style checks cannot detect).
    if tag.get("data-adk-hidden") == "true":
        return True

    if tag_name in _ALWAYS_REMOVE_TAGS:
        return True

    if tag_name == "input" and tag.get("type", "").lower() == "hidden":
        return True

    if tag.get("aria-hidden") == "true":
        return True
    if tag.has_attr("hidden"):
        return True

    classes = tag.get("class", [])
    if isinstance(classes, list):
        for cls in classes:
            if cls.lower() in _HIDDEN_CLASSES:
                return True

    style = tag.get("style", "")
    if style and _is_hidden_by_style(style):
        return True

    return False


def sanitize_html(raw_html: str) -> str:
    """Remove hidden elements and non-visible content from *raw_html*.

    1. Strip HTML comments.
    2. Parse into a DOM tree (BeautifulSoup).
    3. Walk elements bottom-up and remove anything hidden.
    4. Serialize the cleaned tree back to HTML.

    If BeautifulSoup is unavailable or parsing fails, returns
    the comment-stripped HTML so downstream stages still work.
    """
    if not raw_html:
        return ""

    html_no_comments = _COMMENT_RE.sub("", raw_html)

    try:
        from bs4 import BeautifulSoup
    except ImportError:
        logger.warning("beautifulsoup4_not_installed_returning_comment_stripped_html")
        return html_no_comments

    try:
        soup = BeautifulSoup(html_no_comments, "html.parser")
    except Exception:
        logger.warning("html_parsing_failed_returning_comment_stripped_html")
        return html_no_comments

    # Preserve noscript text as visible content (e.g. "JavaScript is required")
    # so SPA shells and no-JS fallbacks still yield readable content.
    try:
        for noscript in soup.find_all("noscript"):
            text = noscript.get_text(strip=True)
            if text:
                p = soup.new_tag("p")
                p.string = text
                noscript.replace_with(p)
            else:
                noscript.decompose()
    except Exception as exc:
        logger.warning("noscript_replacement_failed", error=exc)

    try:
        for tag in reversed(list(soup.find_all(True))):
            if _should_remove_element(tag):
                tag.decompose()
    except Exception as exc:
        logger.warning("element_removal_pass_failed", error=exc)

    return str(soup)


def strip_hidden_elements(raw_html: str) -> str:
    """Remove elements marked ``data-adk-hidden='true'`` from *raw_html*.

    Lighter-weight than :func:`sanitize_html` — only removes elements that the
    browser server has explicitly flagged as invisible via ``getComputedStyle``
    (``display: none`` / ``visibility: hidden``).  Scripts, styles, and all
    other tags are left intact so "raw" snapshot modes keep their full fidelity.

    If BeautifulSoup is unavailable the original HTML is returned unchanged.
    """
    if not raw_html:
        return ""

    try:
        from bs4 import BeautifulSoup
    except ImportError:
        logger.warning("beautifulsoup4_not_installed_hidden_elements_not_stripped")
        return raw_html

    try:
        soup = BeautifulSoup(raw_html, "html.parser")
    except Exception:
        return raw_html

    try:
        for tag in reversed(list(soup.find_all(True))):
            if tag.get("data-adk-hidden") == "true":
                tag.decompose()
    except Exception as exc:
        logger.warning("strip_hidden_elements_failed", error=exc)

    return str(soup)


def strip_invisible_unicode(text: str) -> str:
    """Remove invisible Unicode codepoints that could smuggle prompt injection.

    Strips zero-width spaces / joiners, directional formatting,
    invisible operators, BOM, and tag characters.
    """
    if not text:
        return ""
    return _INVISIBLE_UNICODE_RE.sub("", text)
