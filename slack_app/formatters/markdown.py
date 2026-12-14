"""Markdown formatting utilities for Slack messages."""

import re
import uuid

from markdown_to_mrkdwn import SlackMarkdownConverter

from src.logging import get_logger

logger = get_logger(__name__)

# Initialize the Markdown to Slack mrkdwn converter
slack_markdown_converter = SlackMarkdownConverter()

# GFM autolink trailing set plus unicode arrows agents glue to bare URLs.
_URL_TRAILING_CHARS = frozenset(".,:;!?") | frozenset("*_~→⟶")

# Regions that must not be re-wrapped as bare URLs.
_URL_PROTECT_RE = re.compile(
    r"("
    r"```[\s\S]+?```|"
    r"`[^`\n]+?`|"
    r"\[[^\]]*\]\([^)]+\)|"
    r"<https?://[^>]+>"
    r")"
)
_BARE_URL_RE = re.compile(r"https?://[^\s<>]+")


def _trim_url_extent(raw: str) -> tuple[str, str]:
    """Split a greedy URL match into (url, trailing_junk) GFM-style.

    Doubled emphasis / code / angle markers are hard boundaries (so
    ``…/1_**PR`` becomes url ``…/1`` + trail ``_**PR``). Trailing GFM
    punctuation and arrows are then peeled from the remaining url.
    """
    cut = len(raw)
    for marker in ("**", "~~", "`", "<", ">", "|"):
        idx = raw.find(marker)
        if idx != -1:
            cut = min(cut, idx)
    url = raw[:cut]
    while url:
        ch = url[-1]
        if ch in _URL_TRAILING_CHARS:
            url = url[:-1]
            continue
        if ch == ")" and url.count(")") > url.count("("):
            url = url[:-1]
            continue
        break
    return url, raw[len(url) :]


def bound_bare_urls(text: str) -> str:
    """Wrap bare http(s) URLs as ``[url](url)`` so Slack cannot autolink junk.

    Peels trailing Markdown emphasis / arrows / punctuation (``*_→`` etc.) off
    the URL before wrapping. Existing Markdown links, Slack ``<url>`` /
    ``<url|label>`` links, and code spans are left unchanged.
    """
    if not text or "://" not in text:
        return text

    protect_map: dict[str, str] = {}

    def _protect(match: re.Match[str]) -> str:
        token = f"URLPROTECTPLACEHOLDER{uuid.uuid4().hex}"
        protect_map[token] = match.group(0)
        return token

    protected = _URL_PROTECT_RE.sub(_protect, text)

    def _wrap(match: re.Match[str]) -> str:
        raw = match.group(0)
        url, trail = _trim_url_extent(raw)
        if not url or url.endswith("://"):
            return raw
        return f"[{url}]({url}){trail}"

    wrapped = _BARE_URL_RE.sub(_wrap, protected)
    for token, original in protect_map.items():
        wrapped = wrapped.replace(token, original)
    return wrapped


def format_text_for_slack(text: str) -> str:
    """Format text for Slack using UUID-based placeholders for robust conversion.

    NOTE: Table protection is removed here because tables are now extracted
    as separate blocks before this function is called.

    Strategy:
    1. Hide ALL code blocks using safe UUID tokens (prevents corruption).
    2. Bound bare URLs so Slack's autolinker cannot swallow adjacent markers.
    3. Run Library & Sanitation.
    4. Restore code blocks.

    Args:
        text: Raw markdown text to convert

    Returns:
        Text formatted for Slack's mrkdwn format

    """
    logger.debug("markdown_conversion_start")
    logger.debug("original_text_n", text=text)

    # --- STEP 1: The "Safe Token" Hiding Strategy ---
    code_map = {}

    def extract_code_to_token(match: re.Match) -> str:  # noqa: ANN401
        # Generate a safe key like "CODEBLOCKPLACEHOLDER7f8a9d..."
        token = f"CODEBLOCKPLACEHOLDER{uuid.uuid4().hex}"
        code_map[token] = match.group(0)
        return token

    # Regex for ```code blocks``` and `inline code`
    text = re.sub(r"(```[\s\S]+?```|`[^`\n]+?`)", extract_code_to_token, text)

    # Bound bare URLs after code extraction so URLs inside code stay literal.
    text = bound_bare_urls(text)

    # Also protect snake_case identifiers (word_with_underscores) so the markdown
    # library does not treat the surrounding underscores as italic markers and strip
    # them.  Only sequences where every segment is a non-empty alphanumeric run are
    # protected; this avoids interfering with intentional markdown italic syntax.
    snake_map: dict[str, str] = {}

    def extract_snake_to_token(match: re.Match) -> str:  # noqa: ANN401
        token = f"SNAKECASEPLACEHOLDER{uuid.uuid4().hex}"
        snake_map[token] = match.group(0)
        return token

    text = re.sub(
        r"\b[a-zA-Z0-9]+(?:_[a-zA-Z0-9]+)+\b",
        extract_snake_to_token,
        text,
    )

    # Truncate code values for logging display
    max_code_display_length = 50
    logger.debug(
        "After STEP 1 (Code Extraction) - %d code blocks hidden:\n%s",
        len(code_map),
        text,
    )
    logger.debug(
        "Code map: %s",
        {
            k: v[:max_code_display_length] + "..."
            if len(v) > max_code_display_length
            else v
            for k, v in code_map.items()
        },
    )

    # --- STEP 2: The Library Layer ---
    try:
        text = slack_markdown_converter.convert(text)
        logger.debug("after_step_2_library_layer_success_n", text=text)
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "library_conversion_failed_proceeding_with_manual_regex", error=e
        )
        logger.debug("after_step_2_library_layer_failed_n", text=text)

    # --- STEP 3: Manual Sanitation & Cleanup ---
    try:
        # A. Standard Markdown Fixes

        # 1. Convert Headers -> Slack Bold (*Title*)
        #    We do this FIRST to ensure headers are bolded.
        text = re.sub(r"^\s*#{1,6}\s+(.+)$", r"*\1*", text, flags=re.MULTILINE)

        # 2. Convert Markdown Bold (**text**) -> Slack Bold (*text*)
        text = re.sub(r"\*\*([^*]+)\*\*", r"*\1*", text)
        text = re.sub(r"__(.+?)__", r"*\1*", text)

        # 3. Convert Markdown Italic (_text_) -> Slack Italic (_text_)
        #    CRITICAL CHANGE: We REMOVED the asterisk conversion regex.
        #    In Slack, *text* is Bold. We should NOT convert it to italics.
        #    We only handle underscores here to ensure they format correctly.
        text = re.sub(r"(?<!\w)_(?!_)(.+?)(?<!_)_(?!\w)", r"_\1_", text)

        # B. ARTIFACT CLEANUP

        # 1. Fix "Key _:" -> "*Key*:"
        #    Only matches when the underscore is preceded by a space or follows a
        #    word boundary immediately before ":", so that genuine snake_case
        #    identifiers (already protected by STEP 1) are not affected.
        text = re.sub(r"([a-zA-Z0-9]+(?:\s+[a-zA-Z0-9]+)*)_(\s*:)", r"*\1*\2", text)

        # 2. Fix "Emoji _Text_:" -> "Emoji *Text*:"
        #    Fixes: "• _Checkout_:" -> "• *Checkout*:"
        text = re.sub(
            r"(^\s*[\•\-]?\s*[^\w\s]?\s*)_([^_]+)_?(\s*:)",
            r"\1*\2*\3",
            text,
            flags=re.MULTILINE,
        )

        # 3. Fix orphan lines ending in **
        text = re.sub(r"^_\s*(.+?)\*\*$", r"*\1*", text, flags=re.MULTILINE)

        # 4. Clean leftover double-stars
        text = text.replace("**", "*")

        # C. Lists & Links
        text = re.sub(r"^\s*\d+\.\s+", r"• ", text, flags=re.MULTILINE)
        text = re.sub(r"^\s*[-*]\s+", "• ", text, flags=re.MULTILINE)
        text = re.sub(r"^\s{2,}([-*]|\d+[.)])\s+", "  • ", text, flags=re.MULTILINE)
        text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"<\2|\1>", text)

        logger.debug("after_step_3_manual_sanitation_cleanup_success_n", text=text)

    except Exception as e:  # noqa: BLE001
        logger.error("sanitation_regex_error", error=e)
        logger.debug("after_step_3_manual_sanitation_cleanup_failed_n", text=text)

    # --- STEP 4: Restoration ---
    # Restore snake_case identifiers first so that code-block restoration does not
    # accidentally re-introduce tokens inside code content.
    for token, original_snake in snake_map.items():
        text = text.replace(token, original_snake)

    for token, original_code in code_map.items():
        replaced_code = original_code

        # Mermaid fences are already replaced by the event handler; this fallback
        # only fires for non-event-handler paths (cron, direct API).
        if "```mermaid" in original_code:
            content = re.search(r"```mermaid\s*([\s\S]*?)\s*```", original_code)
            if content:
                replaced_code = "_[Mermaid diagram — view in a Markdown renderer]_"

        text = text.replace(token, replaced_code)

    logger.debug(
        "after_step_4_restoration_code_blocks_restored_n", len=len(code_map), text=text
    )
    logger.debug("markdown_conversion_complete")

    return text
