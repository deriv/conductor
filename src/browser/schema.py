"""Browser tool schema definitions."""

from typing import Any

from .constants import (
    BROWSER_ACT_KINDS,
    BROWSER_IMAGE_TYPES,
    BROWSER_SNAPSHOT_OUTPUT_MODES,
    BROWSER_TARGETS,
    BROWSER_TOOL_ACTIONS,
)


def _get_browser_act_schema() -> dict[str, Any]:
    """Get browser act schema.

    NOTE: Using a flattened object schema instead of union types
    because Claude API on Vertex AI rejects nested anyOf schemas as invalid JSON Schema.
    The discriminator (kind) determines which properties are relevant; runtime validates.
    """
    return {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": BROWSER_ACT_KINDS},
            # Common fields
            "targetId": {"type": "string"},
            "frame": {
                "type": "string",
                "description": "Same-origin iframe: name, selector, or ref to run this action inside the frame.",
            },
            "ref": {"type": "string"},
            "element": {"type": "string"},
            "selector": {"type": "string"},
            # click
            "doubleClick": {"type": "boolean"},
            "button": {"type": "string"},
            "modifiers": {"type": "array", "items": {"type": "string"}},
            "x": {
                "type": "number",
                "description": "Viewport CSS-pixel X coordinate for a real pointer click. Use only after visually confirming the target; provide y too.",
            },
            "y": {
                "type": "number",
                "description": "Viewport CSS-pixel Y coordinate for a real pointer click. Use only after visually confirming the target; provide x too.",
            },
            # type
            "text": {"type": "string"},
            "credentialKey": {
                "type": "string",
                "description": (
                    "Stored test-account password key for kind=type. Use instead of "
                    "text; the value is resolved inside the browser tool."
                ),
            },
            "submit": {"type": "boolean"},
            "slowly": {"type": "boolean"},
            "waitAfterMs": {
                "type": "number",
                "description": "Optional. After filling, wait this many ms (capped at 5000) so debounced validation can complete.",
            },
            # press
            "key": {"type": "string"},
            # drag
            "startRef": {"type": "string"},
            "endRef": {"type": "string"},
            # select
            "values": {"type": "array", "items": {"type": "string"}},
            # fill
            "fields": {
                "type": "array",
                "items": {"type": "object", "additionalProperties": True},
            },
            # wait
            "timeMs": {"type": "number"},
            "textGone": {"type": "string"},
            # evaluate
            "fn": {"type": "string"},
        },
    }


# IMPORTANT: OpenAI function tool schemas must have a top-level `type: "object"`.
# A root-level union compiles to `{ anyOf: [...] }` (no `type`),
# which OpenAI rejects ("Invalid schema ... type: None"). Keep this schema an object.
BrowserToolSchema = {
    "type": "object",
    "properties": {
        # Core
        "action": {"type": "string", "enum": BROWSER_TOOL_ACTIONS},
        "target": {"type": "string", "enum": BROWSER_TARGETS},
        "node": {"type": "string"},
        "profile": {"type": "string"},
        # Navigation
        "targetUrl": {"type": "string"},
        "targetId": {"type": "string"},
        # Viewport CSS size — set on open/start so media queries @media (max-width: …) match.
        # Do NOT use window.resizeTo or act resize; pass width+height when opening the page.
        "width": {
            "type": "number",
            "description": "CSS viewport width in px for open/start (e.g. 430). Drives responsive media queries; screenshots match this width.",
        },
        "height": {
            "type": "number",
            "description": "CSS viewport height in px for open/start (e.g. 932). Required with width.",
        },
        # Frame (same-origin iframe: name, selector, or ref of iframe element)
        "frame": {
            "type": "string",
            "description": "Optional. For pages with iframes: iframe name, CSS selector, or ref (e.g. e5) to snapshot or act inside that frame. Same-origin only.",
        },
        # Snapshot
        "snapshotMode": {
            "type": "string",
            "enum": BROWSER_SNAPSHOT_OUTPUT_MODES,
            "default": "parsed",
            "description": "parsed (default): indented accessibility tree; html_body: raw body HTML; html_full: full outer HTML. Flutter web: all modes enable a11y; use parsed (labels are aria-label, not textContent). All modes include iframe metadata/content when resolvable (same-origin).",
        },
        "maxChars": {"type": "number"},
        # Screenshot
        "fullPage": {"type": "boolean"},
        "ref": {"type": "string"},
        "element": {"type": "string"},
        "selector": {"type": "string"},
        "type": {"type": "string", "enum": BROWSER_IMAGE_TYPES},
        "description": {
            "type": "string",
            "description": "Required for screenshot. A concise caption of what the screenshot shows, e.g. 'Login page loaded' or 'Error on form submission'.",
        },
        "reportToSlack": {
            "type": "boolean",
            "description": "Set true to upload this screenshot to Slack. Default false. Use only for milestone or error screenshots the user needs to see.",
        },
        "pageUrl": {
            "type": "string",
            "description": "Optional. The URL of the page being captured. Include this when reportToSlack is true so the URL appears in the Slack thread. Always provide this — especially on error pages where Chrome may not expose the original URL.",
        },
        "savePath": {
            "type": "string",
            "description": "Optional. Absolute path under /tmp to save this action's output to. Must start with /tmp/. screenshot: the image file is written in addition to the default media store, e.g. /tmp/checkout.png. snapshot: the full page tree/HTML is written there untruncated and unstripped (hidden elements kept) and only a summary returns — use this to capture a page for rebuilding instead of reading it inline. act kind=evaluate: the evaluate payload is written there and only a summary returns — use this for large dumps such as per-element computed styles, which are otherwise truncated. axe_scan: full axe JSON (inline result is a summary).",
        },
        # Console
        "level": {"type": "string"},
        # Upload
        "paths": {"type": "array", "items": {"type": "string"}},
        "inputRef": {"type": "string"},
        # Dialog
        "accept": {"type": "boolean"},
        "promptText": {"type": "string"},
        # Timeout
        "timeoutMs": {"type": "number"},
        # Act command
        "request": _get_browser_act_schema(),
    },
    "required": ["action"],
}
