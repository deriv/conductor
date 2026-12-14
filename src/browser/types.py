"""Type definitions for browser tool."""

from typing import Any, Literal, TypedDict


class BrowserProxyFile(TypedDict):
    """File transferred from browser proxy."""

    path: str
    base64: str
    mimeType: str | None


class BrowserProxyResult(TypedDict):
    """Result from browser proxy request."""

    result: Any
    files: list[BrowserProxyFile] | None


class BrowserNodeTarget(TypedDict):
    """Browser node target information."""

    nodeId: str
    label: str | None


class BrowserToolOptions(TypedDict, total=False):
    """Options for creating browser tool."""

    sandboxBridgeUrl: str | None
    allowHostControl: bool | None


class BrowserFormField(TypedDict, total=False):
    """Form field for fill action."""

    ref: str
    type: str
    value: str | int | float | bool | None


# Browser Act Request Types - Union of all possible action types
class BrowserActClickRequest(TypedDict, total=False):
    """Click action request.

    ``x`` + ``y`` route a real pointer event at viewport CSS-pixel
    coordinates. They are intended for visually confirmed canvas controls
    that have no usable DOM target.
    """

    kind: Literal["click"]
    ref: str
    element: str
    selector: str
    targetId: str | None
    doubleClick: bool | None
    button: str | None
    modifiers: list[str] | None
    x: float | int | None
    y: float | int | None
    timeoutMs: int | None


class BrowserActTypeRequest(TypedDict, total=False):
    """Type action request."""

    kind: Literal["type"]
    ref: str
    text: str
    credentialKey: str
    targetId: str | None
    submit: bool | None
    slowly: bool | None
    timeoutMs: int | None
    waitAfterMs: int | None


class BrowserActPressRequest(TypedDict, total=False):
    """Press key action request."""

    kind: Literal["press"]
    key: str
    targetId: str | None
    delayMs: int | None


class BrowserActHoverRequest(TypedDict, total=False):
    """Hover action request."""

    kind: Literal["hover"]
    ref: str
    element: str
    targetId: str | None
    timeoutMs: int | None


class BrowserActScrollIntoViewRequest(TypedDict, total=False):
    """Scroll into view action request."""

    kind: Literal["scrollIntoView"]
    ref: str
    element: str
    targetId: str | None
    timeoutMs: int | None


class BrowserActDragRequest(TypedDict, total=False):
    """Drag action request."""

    kind: Literal["drag"]
    startRef: str
    endRef: str
    targetId: str | None
    timeoutMs: int | None


class BrowserActSelectRequest(TypedDict, total=False):
    """Select action request."""

    kind: Literal["select"]
    ref: str
    values: list[str]
    targetId: str | None
    timeoutMs: int | None


class BrowserActFillRequest(TypedDict, total=False):
    """Fill form action request."""

    kind: Literal["fill"]
    fields: list[BrowserFormField]
    targetId: str | None
    timeoutMs: int | None


class BrowserActWaitRequest(TypedDict, total=False):
    """Wait action request."""

    kind: Literal["wait"]
    timeMs: int | None
    text: str | None
    textGone: str | None
    selector: str | None
    url: str | None
    loadState: Literal["load", "domcontentloaded", "networkidle"] | None
    fn: str | None
    targetId: str | None
    timeoutMs: int | None


class BrowserActEvaluateRequest(TypedDict, total=False):
    """Evaluate JavaScript action request."""

    kind: Literal["evaluate"]
    fn: str
    ref: str | None
    targetId: str | None


class BrowserActCloseRequest(TypedDict, total=False):
    """Close action request."""

    kind: Literal["close"]
    targetId: str | None


# Union of all browser act requests
BrowserActRequest = (
    BrowserActClickRequest
    | BrowserActTypeRequest
    | BrowserActPressRequest
    | BrowserActHoverRequest
    | BrowserActScrollIntoViewRequest
    | BrowserActDragRequest
    | BrowserActSelectRequest
    | BrowserActFillRequest
    | BrowserActWaitRequest
    | BrowserActEvaluateRequest
    | BrowserActCloseRequest
)


class BrowserActResponse(TypedDict, total=False):
    """Browser action response."""

    ok: bool
    targetId: str
    url: str | None
    result: Any | None


class BrowserDownloadPayload(TypedDict):
    """Download payload."""

    url: str
    suggestedFilename: str
    path: str


class BrowserActionParams(TypedDict, total=False):
    """Parameters for browser actions."""

    action: str
    target: Literal["sandbox", "host", "node"] | None
    node: str | None
    profile: str | None
    targetUrl: str | None
    targetId: str | None
    limit: int | None
    maxChars: int | None
    mode: Literal["efficient"] | None
    snapshotFormat: Literal["ai", "aria"] | None
    refs: Literal["role", "aria"] | None
    interactive: bool | None
    compact: bool | None
    depth: int | None
    selector: str | None
    frame: str | None
    labels: bool | None
    fullPage: bool | None
    ref: str | None
    element: str | None
    type: Literal["png", "jpeg"] | None
    level: str | None
    paths: list[str] | None
    inputRef: str | None
    x: float | int | None
    y: float | int | None
    timeoutMs: int | None
    accept: bool | None
    promptText: str | None
    request: dict[str, Any] | None  # BrowserActRequest
    pageUrl: str | None


class BrowserToolResult(TypedDict, total=False):
    """Result from browser tool execution."""

    capture_href_html: str
    content: list[dict[str, Any]]
    details: dict[str, Any] | None
    _slack_screenshot_url: str  # URL path served by the ADK /browser-media endpoint
    _slack_screenshot_page_url: (
        str  # Browser page URL at the time the screenshot was taken
    )
    _slack_screenshot_description: str  # Caption passed by the agent for the screenshot
    # Full text of a savePath capture, carried only from the snapshot helpers to
    # _index_snapshot (so hrefs/FAISS still see the real page) and popped by the
    # snapshot dispatcher before the result reaches the model.
    capture_text: str


class BrowserActionOk(TypedDict):
    """Simple ok response."""

    ok: Literal[True]


class BrowserActionTabResult(TypedDict, total=False):
    """Tab action result."""

    ok: Literal[True]
    targetId: str
    url: str | None


class BrowserActionPathResult(TypedDict, total=False):
    """Path action result."""

    ok: Literal[True]
    path: str
    targetId: str
    url: str | None


class BrowserActionTargetOk(TypedDict):
    """Target ok response."""

    ok: Literal[True]
    targetId: str
