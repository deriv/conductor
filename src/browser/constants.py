"""Constants for browser tool."""

# Browser action kinds for act command
BROWSER_ACT_KINDS = [
    "click",
    "type",
    "press",
    "hover",
    "drag",
    "select",
    "fill",
    "wait",
    "evaluate",
    "axe_scan",
    "close",
    "back",
]

# Main browser tool actions
BROWSER_TOOL_ACTIONS = [
    "status",
    "start",
    "stop",
    "profiles",
    "tabs",
    "open",
    "focus",
    "close",
    "snapshot",
    "screenshot",
    "navigate",
    "console",
    "network",
    "pdf",
    "upload",
    "dialog",
    "act",
    "axe_scan",
]

# Browser target locations
BROWSER_TARGETS = ["sandbox", "host", "node"]

# Snapshot output modes
# parsed    — compact indented accessibility tree (default, lowest token cost)
# html_body — raw <body> innerHTML, no parsing
# html_full — full document.documentElement.outerHTML
# All modes enable Flutter web a11y when flt-glass-pane / flutter-view is present.
BROWSER_SNAPSHOT_OUTPUT_MODES = ["parsed", "html_body", "html_full"]

# Image types for screenshots
BROWSER_IMAGE_TYPES = ["png", "jpeg"]

# Default values
DEFAULT_AI_SNAPSHOT_MAX_CHARS = 100_000
DEFAULT_BROWSER_PROXY_TIMEOUT_MS = 20_000
