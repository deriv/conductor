"""Browser tool for AI agent automation - matches TypeScript structure."""

import base64
import json
import os
import re
import time
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

from google.adk.tools.tool_context import ToolContext

from src.config.settings import settings
from src.dom_parser import (
    extract_page_tree,
    strip_hidden_elements,
)
from src.logging import get_logger
from src.tools.executor_client import call_executor_file_op
from src.tools.file_system_common import read_file_bytes
from src.utils.ephemeral_tooling_paths import resolve_executor_hosted_path

from .adaptive_compression import adaptive_compress
from .auth_form_health import (
    detect_broken_auth_labels_from_html,
    format_auth_health_warning,
)
from .axe_scan import compact_axe_result
from .axe_scan import inject_js as axe_inject_js
from .axe_scan import parse_evaluate_payload as parse_axe_evaluate_payload
from .axe_scan import run_js as axe_run_js
from .client import BrowserClient
from .config import BrowserConfig
from .constants import (
    DEFAULT_BROWSER_PROXY_TIMEOUT_MS,
)
from .image_compression import ImageCompressionError
from .schema import BrowserToolSchema
from .types import (
    BrowserActionParams,
    BrowserNodeTarget,
    BrowserProxyFile,
    BrowserProxyResult,
    BrowserToolResult,
)
from .utils import (
    looks_like_css_selector,
    looks_like_snapshot_ref,
    normalize_browser_tool_params,
    read_number_param,
    read_string_param,
)

logger = get_logger(__name__)

_BLOCKED_URL_SCHEMES = frozenset({"javascript", "data", "file", "vbscript"})

# Only pure hex digits are kept when building the profile slug from a UUID
# (hyphens are intentionally excluded so we get 12 real hex chars).
_PROFILE_SLUG_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-_")


def _derive_session_profile(invocation_id: str) -> str:
    """Derive a deterministic, URL-safe browser profile name from an invocation_id.

    The ADK ``invocation_id`` is a plain UUID string (e.g.
    ``"550e8400-e29b-41d4-a716-446655440000"``).  We strip hyphens and take the
    first 12 lowercase hex characters so the profile name is short, URL-safe,
    and unambiguous.  The prefix is read from ``settings.BROWSER_PROFILE_PREFIX``
    (default ``"session"``), making it configurable without code changes.

    Examples::

        "550e8400-e29b-41d4-a716-446655440000"
        → "session_550e8400e29b"

        ""  (empty / unavailable)
        → "session_default"

    Args:
        invocation_id: The ADK invocation identifier (``tool_context.invocation_id``
            or ``callback_context.invocation_id``).

    Returns:
        A short, deterministic profile name scoped to the originating invocation.

    """
    slug = "".join(c for c in invocation_id.lower() if c in _PROFILE_SLUG_CHARS)[:12]
    prefix = settings.BROWSER_PROFILE_PREFIX or "session"
    return f"{prefix}_{slug}" if slug else f"{prefix}_default"


def _resolve_act_credential(
    request: dict[str, Any],
    credential_resolver: Callable[[str], str | None] | None,
) -> dict[str, Any]:
    """Return an act request with a stored password resolved inside the tool."""
    resolved = dict(request)
    credential_key = resolved.pop("credentialKey", None)
    if credential_key is None:
        return resolved
    if resolved.get("kind") != "type":
        raise ValueError("credentialKey is supported only for act kind=type.")
    if resolved.get("text") is not None:
        raise ValueError("Pass either text or credentialKey, not both.")
    if credential_resolver is None:
        raise ValueError("Browser credential resolver is not configured.")
    try:
        secret = credential_resolver(str(credential_key))
    except Exception as error:
        raise ValueError(
            "Stored test-account password could not be resolved."
        ) from error
    if not secret:
        raise ValueError(
            "No stored test-account password exists for that credential key."
        )
    resolved["text"] = secret
    return resolved


def _normalize_act_request_kind(request: dict[str, Any]) -> dict[str, Any]:
    """Normalize supported act-kind aliases without mutating caller input."""
    normalized = dict(request)
    selected_kind = normalized.get("kind") or None
    for key in ("actionType", "actType", "type"):
        value = normalized.pop(key, None)
        if not value:
            continue
        if selected_kind is not None and value != selected_kind:
            raise ValueError("Conflicting act kind aliases are not allowed.")
        selected_kind = value
    if selected_kind is not None:
        normalized["kind"] = selected_kind
    return normalized


def _validate_navigation_url(url: str) -> None:
    """Reject URLs with dangerous schemes before sending to the browser server.

    Raises:
        ValueError: If the URL uses a blocked scheme.

    """
    try:
        parsed = urlparse(url)
    except Exception as exc:
        raise ValueError(f"Malformed URL: {url}") from exc

    scheme = (parsed.scheme or "").lower().strip()
    if scheme in _BLOCKED_URL_SCHEMES:
        raise ValueError(
            f"URL scheme '{scheme}:' is not allowed. "
            f"Only http: and https: URLs are permitted."
        )


def _normalize_nav_url(url: str) -> str:
    """Normalize a URL for hyperlink-allowlist comparison (ignore trailing slash)."""
    return (url or "").strip().rstrip("/")


# Per-invocation set of navigation targets the agent is allowed to type into
# `navigate` — the starting page (from `open`) plus every href actually seen
# in a snapshot. Module-level and keyed by invocation_id, mirroring the
# per-session SnapshotStore pattern below.
_KNOWN_NAV_TARGETS: dict[str, set[str]] = {}

_HREF_ATTR_RE = re.compile(r'href=["\']([^"\']+)["\']', re.IGNORECASE)
_MARKDOWN_LINK_RE = re.compile(r"\]\(([^)\s]+)\)")
_SKIPPED_HREF_SCHEMES = ("javascript:", "data:", "mailto:", "tel:")

_NAVIGATE_HALLUCINATION_ERROR = (
    "navigate_target_not_discovered: '{url}' was never seen as a real hyperlink on this "
    "session's pages (or a configured base URL). Do not type/invent deep-link URLs from "
    "memory — take a `snapshot` of the current page and use `act kind=click` on the matching "
    "link ref instead. If you believe this href is genuinely on the page, snapshot it again "
    "so the link is recorded, then retry navigate. To jump to a brand-new URL the user just "
    "gave you, use `open` (new tab) instead of `navigate`."
)


def _remember_nav_target(invocation_id: str, url: str) -> None:
    """Record *url* as an allowed `navigate` target for this invocation."""
    normalized = _normalize_nav_url(url)
    if not invocation_id or not normalized:
        return
    _KNOWN_NAV_TARGETS.setdefault(invocation_id, set()).add(normalized)


def _remember_hrefs_from_snapshot_text(
    invocation_id: str, text: str, page_url: str
) -> None:
    """Extract every href/link target from a snapshot's text and remember it.

    Covers both raw HTML snapshots (``href="..."`` attributes) and the parsed
    accessibility-tree format, which renders links as ``[text](href)``.
    """
    if not invocation_id or not text:
        return
    hrefs = set(_HREF_ATTR_RE.findall(text)) | set(_MARKDOWN_LINK_RE.findall(text))
    if not hrefs:
        return
    bucket = _KNOWN_NAV_TARGETS.setdefault(invocation_id, set())
    for href in hrefs:
        href = href.strip()
        if not href or href.lower().startswith(_SKIPPED_HREF_SCHEMES):
            continue
        try:
            resolved = urljoin(page_url, href) if page_url else href
        except ValueError:
            continue
        normalized = _normalize_nav_url(resolved)
        if normalized:
            bucket.add(normalized)


def _configured_discovery_base_urls() -> set[str]:
    """Return the operator-configured start URLs, which are always safe to navigate to."""
    return {
        _normalize_nav_url(candidate)
        for candidate in (
            settings.DISCOVERY_PRODUCTION_BASE_URL,
            settings.DISCOVERY_STAGING_BASE_URL,
        )
        if candidate
    }


def clear_known_nav_targets(invocation_id: str) -> None:
    """Drop the discovered-hyperlink allowlist for a finished invocation.

    Called from the browser session cleanup callback alongside
    ``SnapshotStore.clear_session`` so ``_KNOWN_NAV_TARGETS`` does not grow
    unbounded across invocations in a long-running server process.
    """
    _KNOWN_NAV_TARGETS.pop(invocation_id, None)


def _require_known_nav_target(invocation_id: str, url: str) -> None:
    """Raise ``ValueError`` when *url* was never discovered as a real page hyperlink.

    Guards against the model typing a hallucinated/invented deep-link URL into
    `navigate` instead of clicking a real hyperlink discovered via `snapshot`.
    Does not apply to `open`, which is the documented, policy-permitted place
    to hardcode a starting page.
    """
    normalized = _normalize_nav_url(url)
    if not normalized:
        return
    if normalized in _configured_discovery_base_urls():
        return
    if normalized in _KNOWN_NAV_TARGETS.get(invocation_id, set()):
        return
    raise ValueError(_NAVIGATE_HALLUCINATION_ERROR.format(url=url))


DEFAULT_GATEWAY_URL = "ws://127.0.0.1:18789"


def call_gateway_tool(
    method: str,
    opts: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> Any:
    """Call gateway tool for node proxy routing.

    This implementation connects to an OpenClaw-compatible gateway WebSocket
    to invoke commands on remote nodes.

    Args:
        method: Gateway method to invoke (e.g., "node.invoke")
        opts: Method options (e.g., timeout)
        params: Method parameters (e.g., nodeId, command, params)

    Returns:
        Gateway response payload

    Raises:
        NotImplementedError: Gateway infrastructure not available
        ConnectionError: Failed to connect to gateway

    """
    # Gateway integration requires WebSocket infrastructure
    # This is a stub for future gateway support
    # To enable: implement WebSocket connection to DEFAULT_GATEWAY_URL
    # and JSON-RPC message handling
    raise NotImplementedError(
        "Gateway node proxy not configured. "
        "Browser operations will use direct HTTP connection to browser service. "
        "To enable node proxy, implement WebSocket gateway integration at "
        f"{DEFAULT_GATEWAY_URL}"
    )


def list_nodes(opts: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """List available browser-capable nodes via gateway.

    In a distributed setup, this would query the gateway for connected nodes
    with browser capabilities.

    Args:
        opts: Query options

    Returns:
        List of node objects with nodeId, displayName, caps, commands, etc.
        Returns empty list if gateway is not configured.

    Note:
        This is a stub for future gateway support.
        Current implementation returns empty list (no remote nodes available).

    """
    # No gateway configured - return empty node list
    # Browser operations will fall back to local/direct connection
    return []


def resolve_node_id_from_list(
    nodes: list[dict[str, Any]], requested: str, strict: bool = True
) -> str:
    """Resolve node ID from list by name or ID."""
    # Try exact ID match
    for node in nodes:
        if node.get("nodeId") == requested:
            return node["nodeId"]

    # Try display name match
    for node in nodes:
        if node.get("displayName") == requested:
            return node["nodeId"]

    if strict:
        raise ValueError(f"Node not found: {requested}")
    return requested


def save_media_buffer(
    buffer: bytes, mime_type: str | None, category: str, size: int
) -> dict[str, str]:
    """Save media buffer to persistent storage.

    Saves media files (screenshots, PDFs, etc.) to a dedicated media directory
    with organized structure and unique filenames.

    Args:
        buffer: Raw file bytes
        mime_type: MIME type (e.g., "image/png", "application/pdf")
        category: File category (e.g., "browser", "upload")
        size: File size in bytes

    Returns:
        Dictionary with 'path' key containing absolute file path

    Note:
        Files are saved to: {BROWSER_MEDIA_PATH}/{category}/{timestamp}_{uuid}.{ext}
        Controlled by the BROWSER_MEDIA_PATH setting (default: /tmp/browser-media).

    """
    # Determine file extension from MIME type
    extension_map = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/gif": ".gif",
        "image/webp": ".webp",
        "application/pdf": ".pdf",
        "text/html": ".html",
        "text/plain": ".txt",
    }

    suffix = extension_map.get(mime_type, ".bin")

    media_base = settings.BROWSER_MEDIA_PATH
    category_dir = os.path.join(media_base, category)

    os.makedirs(category_dir, exist_ok=True)

    # Generate unique filename with timestamp and UUID
    timestamp = int(time.time() * 1000)
    unique_id = str(uuid.uuid4())[:8]
    filename = f"{timestamp}_{unique_id}{suffix}"
    file_path = os.path.join(category_dir, filename)

    # Write file
    with open(file_path, "wb") as f:
        f.write(buffer)

    return {"path": file_path}


def is_browser_node(node: dict[str, Any]) -> bool:
    """Check if a node has browser capabilities."""
    caps = node.get("caps", [])
    caps = caps if isinstance(caps, list) else []
    commands = node.get("commands", [])
    commands = commands if isinstance(commands, list) else []
    return "browser" in caps or "browser.proxy" in commands


def resolve_browser_node_target(
    requested_node: str | None = None,
    target: str | None = None,
    sandbox_bridge_url: str | None = None,
    config: BrowserConfig | None = None,
) -> BrowserNodeTarget | None:
    """Resolve browser node target for proxy routing."""
    if config is None:
        config = BrowserConfig({})

    # Get config (would normally load from actual config file)
    cfg = config.config
    policy = cfg.get("gateway", {}).get("nodes", {}).get("browser", {})
    mode = policy.get("mode", "auto")

    if mode == "off":
        if target == "node" or requested_node:
            raise ValueError(
                "Node browser proxy is disabled (gateway.nodes.browser.mode=off)."
            )
        return None

    if (
        sandbox_bridge_url
        and sandbox_bridge_url.strip()
        and target != "node"
        and not requested_node
    ):
        return None

    if target and target != "node":
        return None

    if mode == "manual" and target != "node" and not requested_node:
        return None

    nodes = list_nodes({})
    browser_nodes = [
        node for node in nodes if node.get("connected") and is_browser_node(node)
    ]

    if not browser_nodes:
        if target == "node" or requested_node:
            raise ValueError("No connected browser-capable nodes.")
        return None

    requested = (requested_node or "").strip() or policy.get("node", "").strip()
    if requested:
        node_id = resolve_node_id_from_list(browser_nodes, requested, False)
        node = next((n for n in browser_nodes if n.get("nodeId") == node_id), None)
        return {
            "nodeId": node_id,
            "label": node.get("displayName") or node.get("remoteIp") or node_id
            if node
            else node_id,
        }

    if target == "node":
        if len(browser_nodes) == 1:
            node = browser_nodes[0]
            return {
                "nodeId": node["nodeId"],
                "label": node.get("displayName")
                or node.get("remoteIp")
                or node["nodeId"],
            }
        raise ValueError(
            f"Multiple browser-capable nodes connected ({len(browser_nodes)}). "
            "Set gateway.nodes.browser.node or pass node=<id>."
        )

    if mode == "manual":
        return None

    if len(browser_nodes) == 1:
        node = browser_nodes[0]
        return {
            "nodeId": node["nodeId"],
            "label": node.get("displayName") or node.get("remoteIp") or node["nodeId"],
        }

    return None


def call_browser_proxy(
    node_id: str,
    method: str,
    path: str,
    query: dict[str, Any] | None = None,
    body: Any | None = None,
    timeout_ms: int | None = None,
    profile: str | None = None,
) -> BrowserProxyResult:
    """Call browser proxy through gateway node."""
    gateway_timeout_ms = DEFAULT_BROWSER_PROXY_TIMEOUT_MS
    if isinstance(timeout_ms, int | float) and timeout_ms == timeout_ms:  # Not NaN
        gateway_timeout_ms = max(1, int(timeout_ms))

    payload = call_gateway_tool(
        "node.invoke",
        {"timeoutMs": gateway_timeout_ms},
        {
            "nodeId": node_id,
            "command": "browser.proxy",
            "params": {
                "method": method,
                "path": path,
                "query": query,
                "body": body,
                "timeoutMs": timeout_ms,
                "profile": profile,
            },
            "idempotencyKey": str(uuid.uuid4()),
        },
    )

    # Parse result
    parsed = payload.get("payload")
    if not parsed:
        payload_json = payload.get("payloadJSON")
        if isinstance(payload_json, str) and payload_json:
            parsed = json.loads(payload_json)

    if not parsed or not isinstance(parsed, dict) or "result" not in parsed:
        raise ValueError("browser proxy failed")

    return parsed


def persist_proxy_files(
    files: list[BrowserProxyFile] | None,
) -> dict[str, str]:
    """Persist files transferred from browser proxy."""
    if not files:
        return {}

    mapping = {}
    for file in files:
        buffer = base64.b64decode(file["base64"])
        saved = save_media_buffer(buffer, file.get("mimeType"), "browser", len(buffer))
        mapping[file["path"]] = saved["path"]

    return mapping


def apply_proxy_paths(result: Any, mapping: dict[str, str]) -> None:
    """Apply proxy file path mappings to result."""
    if not result or not isinstance(result, dict):
        return

    # Update path field
    if isinstance(result.get("path"), str) and result["path"] in mapping:
        result["path"] = mapping[result["path"]]

    # Update imagePath field
    if isinstance(result.get("imagePath"), str) and result["imagePath"] in mapping:
        result["imagePath"] = mapping[result["imagePath"]]

    # Update download.path field
    download = result.get("download")
    if isinstance(download, dict):
        if isinstance(download.get("path"), str) and download["path"] in mapping:
            download["path"] = mapping[download["path"]]


def _json_result(data: Any) -> BrowserToolResult:
    """Format result as compact JSON to reduce token usage."""
    return {
        "content": [{"type": "text", "text": json.dumps(data, separators=(",", ":"))}]
    }


_VIEWPORT_REMINDER = (
    "Opened/started without width+height (desktop default viewport). "
    "For phone/mobile/layout exploration you MUST reopen with both CSS viewport args "
    "(e.g. width=430 height=932 for iPhone 15 Pro Max). navigate does not resize — "
    "close this tab or stop the profile, then open/start again with width and height."
)


def _with_viewport_reminder(result: Any, *, width: Any, height: Any) -> Any:
    """Attach a reminder when open/start omitted a complete CSS viewport."""
    if width is not None and height is not None:
        return result
    if isinstance(result, dict):
        annotated = dict(result)
        annotated["viewport_reminder"] = _VIEWPORT_REMINDER
        return annotated
    return {
        "result": result,
        "viewport_reminder": _VIEWPORT_REMINDER,
    }


def _image_result(
    label: str,
    path: str,
    extra_text: str | None = None,
    details: dict[str, Any] | None = None,
) -> BrowserToolResult:
    """Format result with image path reference (context-safe).

    Instead of embedding the full base64 image in the context, we return
    a text reference to the saved file path. This prevents context overflow.
    """
    image_path = Path(path)
    if not image_path.exists():
        raise FileNotFoundError(f"Image file not found: {path}")

    # Get file size for reporting
    file_size_bytes = image_path.stat().st_size
    file_size_kb = file_size_bytes / 1024

    # Build a user-friendly message with file path
    summary_lines = []
    if extra_text:
        summary_lines.append(extra_text)

    summary_lines.append(f"📸 Screenshot saved to: {path}")
    summary_lines.append(f"📏 File size: {file_size_kb:.1f} KB")
    summary_lines.append("💡 Image stored on disk to avoid context overflow")

    summary = "\n".join(summary_lines)

    content = [{"type": "text", "text": summary}]

    result: BrowserToolResult = {"content": content}
    if details:
        result["details"] = details

    return result


def _image_result_from_base64(
    label: str,
    image_data: str,
    media_type: str = "image/png",
    extra_text: str | None = None,
    details: dict[str, Any] | None = None,
) -> BrowserToolResult:
    """Format result by saving base64 image to disk and returning path reference.

    This prevents context window overflow by:
    1. Decoding the base64 image
    2. Saving it to persistent storage
    3. Returning only a text reference to the file path

    The image is NOT embedded in the context.
    """
    # Decode base64 to bytes
    image_bytes = base64.b64decode(image_data)
    file_size_kb = len(image_bytes) / 1024

    # Save to persistent storage
    saved = save_media_buffer(
        buffer=image_bytes,
        mime_type=media_type,
        category="browser",
        size=len(image_bytes),
    )

    saved_path = saved["path"]

    # Build user-friendly message
    summary_lines = []
    if extra_text:
        summary_lines.append(extra_text)

    summary_lines.append(f"📸 Screenshot saved to: {saved_path}")
    summary_lines.append(f"📏 File size: {file_size_kb:.1f} KB ({media_type})")
    summary_lines.append("💡 Image stored on disk to avoid context overflow")

    summary = "\n".join(summary_lines)

    content = [{"type": "text", "text": summary}]

    result: BrowserToolResult = {"content": content}
    if details:
        result["details"] = details

    return result


_READABILITY_MAX_CHARS = 32_000
_TOOL_ERROR_MAX_CHARS = 2_000


def _short_browser_error(error: Exception) -> str:
    """Return a bounded browser error, including a server-provided diagnostic.

    ``httpx.HTTPStatusError.__str__`` reports only the status and URL. The
    browser sidecar puts the actionable Playwright failure in its response
    body, so discarding that body leaves the agent unable to choose a useful
    recovery (for example, snapshotting after a stale selector). Keep the
    existing small error budget because OpenClaw can return large HTML bodies.
    """
    short = str(error)
    response = getattr(error, "response", None)
    response_text = getattr(response, "text", "") if response is not None else ""
    if isinstance(response_text, str):
        response_text = response_text.strip()
        if response_text and response_text not in short:
            short = f"{short}: {response_text}"
    if len(short) > _TOOL_ERROR_MAX_CHARS:
        return short[:_TOOL_ERROR_MAX_CHARS] + "…[truncated]"
    return short


def _is_recoverable_browser_conflict(error: Exception) -> bool:
    """True for OpenClaw 409 responses flagged ``recoverable: true``."""
    import httpx  # local import: keeps module import cost off the hot path

    if not isinstance(error, httpx.HTTPStatusError):
        return False
    response = error.response
    if response is None or response.status_code != 409:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and bool(body.get("recoverable"))


def _truncate_browser_tool_payload(result: Any) -> Any:
    """Cap text blocks so a single snapshot cannot explode LLM context."""
    if not isinstance(result, dict):
        return result
    content = result.get("content")
    if not isinstance(content, list):
        return result
    out_blocks: list[Any] = []
    changed = False
    for block in content:
        if isinstance(block, dict) and isinstance(block.get("text"), str):
            text = block["text"]
            if len(text) > _READABILITY_MAX_CHARS:
                out_blocks.append(
                    {
                        **block,
                        "text": text[:_READABILITY_MAX_CHARS] + "\n…[truncated]",
                    }
                )
                changed = True
                continue
        out_blocks.append(block)
    if not changed:
        return result
    return {**result, "content": out_blocks}


def _validate_save_path(save_path: str) -> str:
    """Return *save_path* if it is a safe ``/tmp/`` target, else raise ValueError.

    In a bound session, ``/tmp`` is a logical path: captures are persisted to
    the corresponding code-executor workspace location so file tools and
    commands resolve the same file. Outside a bound session it is written to
    the local process temp directory.
    """
    if not save_path.startswith("/tmp/"):  # nosec B108
        raise ValueError(
            f"savePath must be an absolute path under /tmp/ (got: {save_path!r})"
        )
    if ".." in save_path:
        raise ValueError(f"savePath must not contain '..': {save_path!r}")
    return save_path


def _read_save_path(params: Mapping[str, Any]) -> str | None:
    """Read + validate an optional ``savePath`` param (None when absent).

    ``Mapping`` rather than ``dict`` so the ``BrowserActionParams`` TypedDict the
    act branch holds is accepted too.
    """
    raw = read_string_param(dict(params), "savePath") or ""
    return _validate_save_path(raw) if raw else None


def _write_capture(
    text: str,
    save_path: str,
    *,
    page_title: str = "",
    page_url: str = "",
    fmt: str = "",
    extra: dict[str, Any] | None = None,
    carry_text: bool = False,
) -> BrowserToolResult:
    """Write a full page/evaluate payload to disk and return a summary only.

    Callers pass the *untruncated, unstripped* text: the point of ``savePath``
    is to get a faithful capture onto disk, so neither the per-mode ``maxChars``
    cap nor :func:`_truncate_browser_tool_payload` should reach it. Only the
    small summary returned here enters the model's context.

    With ``carry_text`` the full text also rides along under ``capture_text`` so
    :func:`_index_snapshot` can still record the page's real hrefs (otherwise a
    later ``navigate`` to a link seen only in a capture would be rejected by
    :func:`_require_known_nav_target`). Only the snapshot dispatcher sets this,
    and it pops the key before the result reaches the model.
    """
    # ``read_text_file`` routes /tmp paths into the bound code-executor
    # workspace.  Persist there as well, rather than only in conductor-server's
    # private /tmp, so a successful savePath response is actually readable by
    # the caller on the next tool turn.
    session_name, executor_path = resolve_executor_hosted_path(save_path)
    if session_name is not None:
        write_result = call_executor_file_op(
            "write",
            {
                "session_name": session_name,
                "path": executor_path,
                "content": text,
            },
        )
        if write_result.get("error"):
            raise RuntimeError(
                "Failed to save browser capture in the session workspace: "
                f"{write_result['error']}"
            )
    else:
        os.makedirs(os.path.dirname(save_path) or "/tmp", exist_ok=True)  # nosec B108
        with open(save_path, "w", encoding="utf-8") as f:
            f.write(text)

    size_bytes = len(text.encode("utf-8"))
    logger.info(
        "browser_capture_saved",
        save_path=save_path,
        executor_path=executor_path if session_name is not None else None,
        format=fmt,
        size_bytes=size_bytes,
        chars=len(text),
    )
    summary: dict[str, Any] = {
        "saved": True,
        "path": save_path,
        "bytes": size_bytes,
        "chars": len(text),
        "truncated": False,
    }
    if fmt:
        summary["format"] = fmt
    if page_title:
        summary["title"] = page_title
    if page_url:
        summary["url"] = page_url
    if extra:
        summary.update(extra)
    result = _json_result(summary)
    if carry_text:
        result["capture_text"] = text
        result["details"] = {"title": page_title, "url": page_url, "format": fmt}
    return result


def _write_capture_bytes(data: bytes, save_path: str) -> str | None:
    """Persist screenshot bytes at ``save_path``; return the executor path used.

    Same routing as :func:`_write_capture`: in a bound session ``/tmp`` is a
    logical path that maps onto the code-executor workspace, so the bytes must
    land there. Writing only to conductor-server's private /tmp leaves the file
    invisible to every reader that resolves the session workspace — which is how
    ``upload_screenshot_to_github`` ends up embedding "(upload failed)" in an
    issue for a screenshot the agent was told had been saved.
    """
    session_name, executor_path = resolve_executor_hosted_path(save_path)
    if session_name is None:
        os.makedirs(os.path.dirname(save_path) or "/tmp", exist_ok=True)  # nosec B108
        with open(save_path, "wb") as f:
            f.write(data)
        return None

    write_result = call_executor_file_op(
        "write_binary",
        {
            "session_name": session_name,
            "path": executor_path,
            "content_base64": base64.b64encode(data).decode("ascii"),
        },
    )
    if write_result.get("error"):
        raise RuntimeError(
            "Failed to save browser screenshot in the session workspace: "
            f"{write_result['error']}"
        )
    return executor_path


# Arrow-function format matches how the rest of the codebase passes `fn` to
# the browser server's evaluate action. Syncs input/textarea current values
# into the DOM so serialized HTML matches what the user sees (React-controlled
# inputs often keep value only in the property, not the attribute).
_GET_HTML_JS = (
    "() => {"
    # Sync current form-field values into the DOM so they appear in the
    # serialised HTML (outerHTML only captures attribute values, not live state).
    " document.querySelectorAll('input:not([type=checkbox]):not([type=radio])').forEach(el => { el.setAttribute('value', el.value); });"
    " document.querySelectorAll('textarea').forEach(el => { el.textContent = el.value; });"
    # Mark every element that is invisible via computed styles (covers external
    # stylesheet classes like Google's minified helpers that don't appear in
    # inline style= attributes).  We mark, serialise, then clean up atomically
    # within this single evaluate so the live DOM is never left in a dirty state.
    " document.querySelectorAll('*').forEach(el => {"
    "   if (el.hasAttribute('data-adk-id')) return;"
    "   const s = window.getComputedStyle(el);"
    "   if (s.display === 'none' || s.visibility === 'hidden') {"
    "     el.setAttribute('data-adk-hidden', 'true');"
    "   }"
    " });"
    " const html = document.documentElement.outerHTML;"
    " document.querySelectorAll('[data-adk-hidden]').forEach(el => el.removeAttribute('data-adk-hidden'));"
    " return { html, url: location.href, title: document.title };"
    "}"
)

_GET_BODY_HTML_JS = (
    "() => {"
    " document.querySelectorAll('*').forEach(el => {"
    "   if (el.hasAttribute('data-adk-id')) return;"
    "   const s = window.getComputedStyle(el);"
    "   if (s.display === 'none' || s.visibility === 'hidden') {"
    "     el.setAttribute('data-adk-hidden', 'true');"
    "   }"
    " });"
    " const html = document.body ? document.body.innerHTML : '';"
    " document.querySelectorAll('[data-adk-hidden]').forEach(el => el.removeAttribute('data-adk-hidden'));"
    " return { html, url: location.href, title: document.title };"
    "}"
)


def _append_iframe_sections(
    page_html: str,
    frames: list[dict[str, Any]] | None,
) -> str:
    """Append deterministic iframe sections to raw HTML snapshots.

    Keeps html_body/html_full modes backward-compatible (host HTML first) while
    making same-origin iframe content available in every snapshot mode.
    """
    if not frames:
        return page_html

    sections: list[str] = [page_html, "", "<!-- IFRAME_SNAPSHOTS_START -->"]
    for frame_entry in frames:
        if not isinstance(frame_entry, dict):
            continue
        iframe_ref = str(frame_entry.get("iframeRef") or "")
        iframe_url = str(frame_entry.get("url") or "")
        iframe_html = str(frame_entry.get("html") or "")
        if not iframe_ref and not iframe_url and not iframe_html:
            continue
        sections.extend(
            [
                f"<!-- IFRAME ref={iframe_ref or 'unknown'} url={iframe_url or 'unknown'} -->",
                iframe_html,
                "<!-- /IFRAME -->",
            ]
        )
    sections.append("<!-- IFRAME_SNAPSHOTS_END -->")
    return "\n".join(sections)


_UNINVOKED_IIFE = re.compile(
    r"^\(\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>)", re.DOTALL
)
_INVOKED_IIFE = re.compile(r"\)\s*\(\s*\)\s*;?\s*$")


def _normalize_evaluate_fn(fn: str) -> str:
    """Make ``fn`` return a value under browser-server evaluate wrapping.

    Uninvoked ``(() => { ... })`` used to be wrapped as
    ``(() => { (() => { ... }) })()`` which yields ``undefined`` and a 4-byte
    ``null`` savePath file.
    """
    trimmed = fn.strip().rstrip(";").strip()
    if _UNINVOKED_IIFE.match(trimmed) and not _INVOKED_IIFE.search(trimmed):
        inner = trimmed[1:].strip()
        if inner.endswith(")"):
            inner = inner[:-1].strip()
        return inner
    return fn


def _evaluate_in_browser(
    js: str,
    *,
    target_id: str | None,
    client: Optional["BrowserClient"],
    proxy_request_fn: Any | None,
    profile: str | None,
    frame: str | None = None,
) -> Any:
    """Run JavaScript in the active browser tab and return the evaluate result."""
    body: dict[str, Any] = {"kind": "evaluate", "fn": _normalize_evaluate_fn(js)}
    if target_id:
        body["targetId"] = target_id
    if frame:
        body["frame"] = frame

    try:
        if proxy_request_fn:
            eval_result = proxy_request_fn(
                method="POST",
                path="/act",
                profile_param=profile,
                body=body,
            )
        elif client is not None:
            eval_result = client.act(body, profile)
        else:
            return None
    except Exception as exc:
        logger.warning("browser evaluate failed", error=str(exc))
        return None

    if isinstance(eval_result, dict):
        return eval_result.get("result")
    return None


_FLUTTER_A11Y_ENABLE_DELAY_S = 0.5

# Detect Flutter CanvasKit / flutter-view. Accessibility is opt-in; without it
# the semantics DOM (aria-label on <flt-semantics>) is not populated.
_IS_FLUTTER_WEB_JS = (
    "() => !!(document.querySelector('flt-glass-pane') "
    "|| document.querySelector('flutter-view'))"
)
_ENABLE_FLUTTER_A11Y_JS = (
    "() => { const btn = document.querySelector('flt-semantics-placeholder')"
    " || document.querySelector('[aria-label=\"Enable accessibility\"]');"
    " if (btn) { btn.click(); return true; } return false; }"
)


def _js_result_is_true(raw: Any) -> bool:
    """True only for an actual JS boolean true — not a non-empty dict/HTML blob."""
    if raw is True or raw == 1:
        return True
    if isinstance(raw, str) and raw.strip().lower() in {"true", "1"}:
        return True
    return False


def _axe_scan_current_page(
    *,
    params: Mapping[str, Any],
    client: Optional["BrowserClient"],
    proxy_request_fn: Any | None,
    profile: str | None,
) -> BrowserToolResult:
    """Inject vendored axe-core into the current tab and return a compact dump."""
    target_id = read_string_param(dict(params), "targetId")
    frame = read_string_param(dict(params), "frame")
    save_path = _read_save_path(params) or (
        f"/tmp/axe-scan-{uuid.uuid4().hex[:12]}.json"  # nosec B108
    )

    raw = _axe_scan_via_act(
        target_id=target_id,
        frame=frame,
        client=client,
        proxy_request_fn=proxy_request_fn,
        profile=profile,
    )
    if raw is None:
        already = _evaluate_in_browser(
            "() => typeof window.axe==='object' && typeof window.axe.run==='function'",
            target_id=target_id,
            client=client,
            proxy_request_fn=proxy_request_fn,
            profile=profile,
            frame=frame,
        )
        if not _js_result_is_true(already):
            injected = _evaluate_in_browser(
                axe_inject_js(),
                target_id=target_id,
                client=client,
                proxy_request_fn=proxy_request_fn,
                profile=profile,
                frame=frame,
            )
            if not _js_result_is_true(injected):
                return _json_result(
                    {
                        "ok": False,
                        "error": "axe_inject_failed",
                        "detail": injected,
                    }
                )
        raw = _evaluate_in_browser(
            axe_run_js(),
            target_id=target_id,
            client=client,
            proxy_request_fn=proxy_request_fn,
            profile=profile,
            frame=frame,
        )
    payload = parse_axe_evaluate_payload(raw)
    summary = compact_axe_result(payload)
    text = json.dumps(payload, separators=(",", ":"))
    return _write_capture(text, save_path, fmt="axe_scan", extra=summary)


def _axe_scan_via_act(
    *,
    target_id: str | None,
    frame: str | None,
    client: Optional["BrowserClient"],
    proxy_request_fn: Any | None,
    profile: str | None,
) -> Any:
    """Prefer in-process ``kind=axe_scan`` so axe.min.js never crosses HTTP."""
    body: dict[str, Any] = {"kind": "axe_scan"}
    if target_id:
        body["targetId"] = target_id
    if frame:
        body["frame"] = frame
    try:
        if proxy_request_fn:
            result = proxy_request_fn(
                method="POST",
                path="/act",
                profile_param=profile,
                body=body,
            )
        elif client is not None:
            result = client.act(body, profile)
        else:
            return None
    except Exception as exc:
        logger.warning("axe_scan act failed, will try evaluate inject", error=str(exc))
        return None
    if not isinstance(result, dict):
        return None
    error = str(result.get("error") or "")
    if error and "Unknown action" in error:
        return None
    if "result" in result:
        return result.get("result")
    return None


def _enable_flutter_a11y_if_present(
    *,
    target_id: str | None,
    frame: str | None,
    client: Optional["BrowserClient"],
    proxy_request_fn: Any | None,
    profile: str | None,
) -> None:
    """Enable Flutter web semantics so snapshots can read aria-label / roles."""
    try:
        detected = _evaluate_in_browser(
            _IS_FLUTTER_WEB_JS,
            target_id=target_id,
            client=client,
            proxy_request_fn=proxy_request_fn,
            profile=profile,
            frame=frame,
        )
        if not _js_result_is_true(detected):
            return
        logger.info("flutter_web_detected_enabling_accessibility")
        enabled = _evaluate_in_browser(
            _ENABLE_FLUTTER_A11Y_JS,
            target_id=target_id,
            client=client,
            proxy_request_fn=proxy_request_fn,
            profile=profile,
            frame=frame,
        )
        if _js_result_is_true(enabled):
            time.sleep(_FLUTTER_A11Y_ENABLE_DELAY_S)
    except Exception as exc:
        logger.warning("flutter_a11y_enable_failed", error=str(exc))


def _inject_refs_and_get_html(
    params: dict[str, Any],
    client: Optional["BrowserClient"],
    proxy_request_fn: Any | None,
    profile: str | None,
    *,
    js_expression: str = _GET_HTML_JS,
) -> tuple[str, str, str, list[dict[str, Any]]]:
    """Inject data-adk-id refs then capture the page HTML.

    Returns (page_html, page_url, page_title, frames). Ref injection is kept
    deliberately lightweight: the browser server returns as soon as refs are
    attached, then this function retrieves the HTML in one evaluate call.
    Full cross-frame serialisation during ref injection was both redundant and
    the source of repeated snapshot 500s on pages with volatile ad/analytics
    frames.
    """
    target_id = params.get("targetId")
    target_id = target_id.strip() if isinstance(target_id, str) else None
    frame = params.get("frame")
    frame = frame.strip() if isinstance(frame, str) else None

    _enable_flutter_a11y_if_present(
        target_id=target_id,
        frame=frame,
        client=client,
        proxy_request_fn=proxy_request_fn,
        profile=profile,
    )

    # Step 1 — use the dedicated lightweight refs response. It mutates only
    # the requested document; HTML is collected below through one evaluate
    # action. This is not a retry path.
    refs_query: dict[str, Any] = {"format": "refs"}
    if target_id:
        refs_query["targetId"] = target_id
    if frame:
        refs_query["frame"] = frame

    frames: list[dict[str, Any]] = []
    try:
        if proxy_request_fn:
            refs_result = proxy_request_fn(
                method="GET",
                path="/snapshot",
                profile_param=profile,
                query=refs_query,
            )
        elif client is not None:
            refs_result = client.snapshot(
                format="refs",
                target_id=target_id,
                profile=profile,
                **({"frame": frame} if frame else {}),
            )
        else:
            refs_result = {}

        if isinstance(refs_result, dict):
            frames = refs_result.get("frames") or []
    except Exception as exc:
        # Continue with one HTML read. A page navigating at exactly this point
        # can still yield a useful unlabelled snapshot; a second snapshot call
        # only amplified the production failure without fixing its cause.
        short = str(exc)
        if len(short) > _TOOL_ERROR_MAX_CHARS:
            short = short[:_TOOL_ERROR_MAX_CHARS] + "…[truncated]"
        logger.info("browser_ref_injection_unavailable", error=short)

    # Step 2 — grab the HTML (now annotated with data-adk-id).
    eval_body: dict[str, Any] = {"kind": "evaluate", "fn": js_expression}
    if target_id:
        eval_body["targetId"] = target_id
    if frame:
        eval_body["frame"] = frame

    if proxy_request_fn:
        eval_result = proxy_request_fn(
            method="POST",
            path="/act",
            profile_param=profile,
            body=eval_body,
        )
    else:
        if client is None:
            raise ValueError("Browser client is not available.")
        eval_result = client.act(eval_body, profile)

    raw: Any = (
        eval_result.get("result") if isinstance(eval_result, dict) else eval_result
    )
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            raw = {}
    if not isinstance(raw, dict):
        raw = {}

    return (
        raw.get("html") or "",
        raw.get("url") or "",
        raw.get("title") or "",
        frames,
    )


def _parsed_snapshot(
    params: dict[str, Any],
    client: Optional["BrowserClient"],
    proxy_request_fn: Any | None,
    profile: str | None,
) -> BrowserToolResult:
    """Default snapshot — indented accessibility-tree with descriptive component names.

    Two-step process:
    1. ``ai`` snapshot to inject ``data-adk-id`` ref attributes.
    2. ``evaluate`` to capture ``outerHTML``.
    3. DOM parser extracts an indented tree with element refs + ARIA states.

    Typical token reduction vs. raw HTML: 80-95 %.

    With ``savePath`` the full tree is written there untruncated and only a
    summary is returned (any auth-health warning is carried in the summary).
    """
    save_path = _read_save_path(params)
    max_chars_param = params.get("maxChars")
    max_chars = (
        int(max_chars_param)
        if isinstance(max_chars_param, int | float)
        and max_chars_param == max_chars_param
        and max_chars_param > 0
        else _READABILITY_MAX_CHARS
    )

    page_html, page_url, page_title, frames = _inject_refs_and_get_html(
        params, client, proxy_request_fn, profile
    )
    if not page_html:
        return {
            "content": [
                {"type": "text", "text": "Error: could not retrieve page HTML."}
            ],
        }

    content = extract_page_tree(page_html, frames=frames)

    if not content:
        return {
            "content": [
                {"type": "text", "text": "Error: no readable content extracted."}
            ],
        }

    warning = ""
    broken_labels = detect_broken_auth_labels_from_html(page_html)
    if broken_labels:
        warning = format_auth_health_warning(broken_labels, page_url=page_url) or ""

    if save_path:
        result = _write_capture(
            content,
            save_path,
            page_title=page_title,
            page_url=page_url,
            fmt="parsed",
            extra={"auth_warning": warning} if warning else None,
            carry_text=True,
        )
        result["capture_href_html"] = page_html
        return result

    if len(content) > max_chars:
        content = content[:max_chars] + "\n\n[...truncated]"

    if warning:
        content = f"{warning}\n\n{content}"

    return {
        "content": [{"type": "text", "text": content}],
        "details": {"title": page_title, "url": page_url, "format": "parsed"},
        # The compact tree can omit hrefs; keep the actual captured links for
        # navigation validation, then discard this carrier before returning.
        "capture_href_html": page_html,
    }


def _html_body_snapshot(
    params: dict[str, Any],
    client: Optional["BrowserClient"],
    proxy_request_fn: Any | None,
    profile: str | None,
) -> BrowserToolResult:
    """Unparsed HTML body snapshot — returns raw ``<body>`` innerHTML.

    Use this as a fallback when the parsed tree is insufficient (e.g. complex
    CSS-only layouts, inline styles the parser cannot interpret, or when the
    agent needs to inspect raw markup).  Flutter web apps enable accessibility
    automatically in every snapshot mode — prefer ``parsed`` so labels come
    from ``aria-label`` / ``aria-valuetext`` rather than raw HTML.

    When same-origin child iframes are available, extra sections are appended
    after the host body HTML with each iframe's ref, URL, and HTML snapshot.

    With ``savePath`` the HTML is written there untruncated *and* unstripped
    (hidden elements kept) and only a summary is returned — see
    :func:`_write_capture`.
    """
    save_path = _read_save_path(params)
    max_chars_param = params.get("maxChars")
    max_chars = (
        int(max_chars_param)
        if isinstance(max_chars_param, int | float)
        and max_chars_param == max_chars_param
        and max_chars_param > 0
        else _READABILITY_MAX_CHARS
    )

    page_html, page_url, page_title, frames = _inject_refs_and_get_html(
        params,
        client,
        proxy_request_fn,
        profile,
        js_expression=_GET_BODY_HTML_JS,
    )
    if not page_html:
        return {
            "content": [
                {"type": "text", "text": "Error: could not retrieve page HTML body."}
            ],
        }

    page_html = _append_iframe_sections(page_html, frames)

    if save_path:
        return _write_capture(
            page_html,
            save_path,
            page_title=page_title,
            page_url=page_url,
            fmt="html_body",
            carry_text=True,
        )

    page_html = strip_hidden_elements(page_html)

    if len(page_html) > max_chars:
        page_html = page_html[:max_chars] + "\n\n<!-- ...truncated -->"

    return {
        "content": [{"type": "text", "text": page_html}],
        "details": {"title": page_title, "url": page_url, "format": "html_body"},
    }


def _html_full_snapshot(
    params: dict[str, Any],
    client: Optional["BrowserClient"],
    proxy_request_fn: Any | None,
    profile: str | None,
) -> BrowserToolResult:
    """Full raw HTML snapshot — returns ``document.documentElement.outerHTML``.

    Flutter web apps enable accessibility automatically before capturing
    (same as parsed / html_body): ``flt-semantics-placeholder`` or the
    ``Enable accessibility`` button, then the full HTML.

    For all other pages, returns the full outerHTML with input/textarea values
    synchronised from DOM properties to attributes. No accessibility-tree
    parsing or ``data-adk-id`` ref injection is applied to the main document
    — the HTML is returned as-is.

    When same-origin child iframes are available, extra sections are appended
    after the host full HTML with each iframe's URL and HTML snapshot.

    With ``savePath`` the HTML is written there untruncated *and* unstripped and
    only a summary is returned. Keeping ``data-adk-hidden`` elements matters for
    a page capture: they are the collapsed mobile nav, modals, and dropdown
    panels a rebuild has to reproduce.
    """
    save_path = _read_save_path(params)
    max_chars_param = params.get("maxChars")
    max_chars = (
        int(max_chars_param)
        if isinstance(max_chars_param, int | float)
        and max_chars_param == max_chars_param
        and max_chars_param > 0
        else _READABILITY_MAX_CHARS
    )

    target_id = params.get("targetId")
    target_id = target_id.strip() if isinstance(target_id, str) else None
    frame = params.get("frame")
    frame = frame.strip() if isinstance(frame, str) else None

    _enable_flutter_a11y_if_present(
        target_id=target_id,
        frame=frame,
        client=client,
        proxy_request_fn=proxy_request_fn,
        profile=profile,
    )

    # Collect iframe snapshots via the snapshot endpoint with format=html so
    # the server collects child frame content WITHOUT injecting data-adk-id
    # refs into the main page DOM (format=ai would mutate the main page).
    # The iframeRef in each entry may be null since main-page iframes aren't
    # ref-tagged, but _append_iframe_sections handles that gracefully.
    frames: list[dict[str, Any]] = []
    try:
        frame_query: dict[str, Any] = {"format": "html"}
        if target_id:
            frame_query["targetId"] = target_id
        if frame:
            frame_query["frame"] = frame

        if proxy_request_fn:
            frame_result = proxy_request_fn(
                method="GET",
                path="/snapshot",
                profile_param=profile,
                query=frame_query,
            )
        elif client is not None:
            frame_result = client.snapshot(
                format="html",
                target_id=target_id,
                profile=profile,
                **({"frame": frame} if frame else {}),
            )
        else:
            frame_result = {}

        if isinstance(frame_result, dict):
            frames = frame_result.get("frames") or []
    except Exception as exc:
        logger.warning("html_full_frame_collection_failed", error=str(exc))

    # Capture full page outerHTML — raw HTML as-is (no ref injection on main).
    eval_body: dict[str, Any] = {"kind": "evaluate", "fn": _GET_HTML_JS}
    if target_id:
        eval_body["targetId"] = target_id
    if frame:
        eval_body["frame"] = frame

    try:
        if proxy_request_fn:
            eval_result = proxy_request_fn(
                method="POST",
                path="/act",
                profile_param=profile,
                body=eval_body,
            )
        else:
            if client is None:
                raise ValueError("Browser client is not available.")
            eval_result = client.act(eval_body, profile)
    except Exception as exc:
        return {
            "content": [
                {"type": "text", "text": f"Error: could not retrieve page HTML: {exc}"}
            ],
        }

    raw: Any = (
        eval_result.get("result") if isinstance(eval_result, dict) else eval_result
    )
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            raw = {}
    if not isinstance(raw, dict):
        raw = {}

    page_html = raw.get("html") or ""
    page_url = raw.get("url") or ""
    page_title = raw.get("title") or ""

    if not page_html:
        return {
            "content": [
                {"type": "text", "text": "Error: could not retrieve page HTML."}
            ],
        }

    page_html = _append_iframe_sections(page_html, frames)

    if save_path:
        return _write_capture(
            page_html,
            save_path,
            page_title=page_title,
            page_url=page_url,
            fmt="html_full",
            carry_text=True,
        )

    page_html = strip_hidden_elements(page_html)

    if len(page_html) > max_chars:
        page_html = page_html[:max_chars] + "\n\n<!-- ...truncated -->"

    return {
        "content": [{"type": "text", "text": page_html}],
        "details": {"title": page_title, "url": page_url, "format": "html_full"},
    }


def _index_snapshot(invocation_id: str, result: "BrowserToolResult") -> None:
    """Index a snapshot result into the per-session FAISS store.

    This is fire-and-forget — any failure is logged and swallowed so it
    never breaks the primary snapshot response returned to the caller.

    The ``invocation_id`` (from ``tool_context.invocation_id``) is used as the
    ``session_id`` key so all snapshots taken within a single ADK invocation
    are grouped together and retrievable via ``fetch_snapshot``.
    """
    try:
        content_items = result.get("content", [])
        details = result.get("details", {})
        # A savePath capture returns only a summary block, so prefer the full
        # captured text it carries — the hrefs/FAISS index must see the real
        # page, not the summary.
        text = result.get("capture_text") or next(
            (
                item.get("text", "")
                for item in content_items
                if item.get("type") == "text"
            ),
            "",
        )
        if not text:
            return

        url = details.get("url", "")
        title = details.get("title", "")
        fmt = details.get("format", "parsed")

        # Record every hyperlink actually seen on this page so a later
        # `navigate` call can be checked against real hrefs instead of
        # trusting a URL the model typed from memory.
        _remember_hrefs_from_snapshot_text(
            invocation_id, result.get("capture_href_html") or text, url
        )

        from .snapshot_store import get_snapshot_store  # local import to avoid cycles

        get_snapshot_store().add_snapshot(
            session_id=invocation_id,
            text=text,
            url=url,
            title=title,
            fmt=fmt,
        )
    except Exception as exc:
        logger.warning(
            "snapshot_index_failed", invocation_id=invocation_id, error=str(exc)
        )


def create_browser_tool(
    sandbox_bridge_url: str | None = None,
    allow_host_control: bool | None = None,
    credential_resolver: Callable[[str], str | None] | None = None,
) -> Callable:
    """Create a browser tool as a callable function with metadata attributes.

    Args:
        sandbox_bridge_url: URL for sandbox browser bridge
        allow_host_control: Whether to allow host browser control

    Returns:
        Callable function with name, description, parameters, label attributes

    """
    target_default = "sandbox" if sandbox_bridge_url else "host"
    host_hint = (
        "Host target blocked by policy."
        if allow_host_control is False
        else "Host target allowed."
    )

    # Use the shared schema definition
    parameters = BrowserToolSchema

    def execute(
        tool_context: ToolContext, args: BrowserActionParams
    ) -> BrowserToolResult:
        """Execute browser tool action."""
        # ADK injects tool_context by name; invocation_id is stable for the
        # entire ADK invocation and is used as both the browser profile key and
        # the SnapshotStore session key.
        invocation_id: str = getattr(tool_context, "invocation_id", "") or ""

        # Handle both dict and JSON string args
        if isinstance(args, str):
            try:
                params = json.loads(args)
            except json.JSONDecodeError as e:
                raise ValueError(f"Invalid JSON in args: {e}") from e
        elif isinstance(args, dict):
            params = args
        else:
            params = {}

        params = normalize_browser_tool_params(params)

        action = read_string_param(params, "action", required=True)
        profile = read_string_param(params, "profile")
        requested_node = read_string_param(params, "node")
        target = read_string_param(params, "target")

        # Auto-derive a per-session profile when the caller has not supplied one.
        # This gives every ADK invocation its own isolated BrowserContext on the
        # openclaw-browser server without any manual profile management.
        # The caller can still override by passing an explicit profile= value
        # (e.g. for multi-account scenarios within the same session).
        if not profile and action not in ("profiles", "status"):
            profile = _derive_session_profile(invocation_id)
            logger.debug(
                "browser_profile_auto_derived",
                invocation_id=invocation_id,
                profile=profile,
            )

        if requested_node and target and target != "node":
            raise ValueError('node is only supported with target="node".')

        if not target and not requested_node and profile == "chrome":
            # Chrome extension relay takeover is a host Chrome feature; prefer host
            # unless explicitly targeting a node.
            target = "host"

        # Resolve node target for proxy routing
        config = BrowserConfig({})
        node_target = resolve_browser_node_target(
            requested_node=requested_node,
            target=target,
            sandbox_bridge_url=sandbox_bridge_url,
            config=config,
        )

        resolved_target = target if target != "node" else None
        base_url = (
            None
            if node_target
            else config.resolve_browser_base_url(
                target=resolved_target,
                sandbox_bridge_url=sandbox_bridge_url,
                allow_host_control=allow_host_control,
            )
        )

        client = BrowserClient(base_url) if not node_target else None

        # Create proxy request function if using node proxy
        def proxy_request(
            method: str,
            path: str,
            query: dict[str, Any] | None = None,
            body: Any | None = None,
            timeout_ms: int | None = None,
            profile_param: str | None = None,
        ) -> Any:
            """Proxy request through node."""
            if not node_target:
                raise ValueError("Node target not available")

            proxy = call_browser_proxy(
                node_id=node_target["nodeId"],
                method=method,
                path=path,
                query=query,
                body=body,
                timeout_ms=timeout_ms,
                profile=profile_param,
            )
            mapping = persist_proxy_files(proxy.get("files"))
            apply_proxy_paths(proxy["result"], mapping)
            return proxy["result"]

        proxy_request_fn = proxy_request if node_target else None

        # Execute action
        if action == "status":
            if proxy_request_fn:
                return _json_result(
                    proxy_request_fn(method="GET", path="/", profile_param=profile)
                )
            return _json_result(client.status(profile))

        elif action == "start":
            width = read_number_param(params, "width", integer=True)
            height = read_number_param(params, "height", integer=True)
            body: dict[str, Any] = {}
            if width is not None:
                body["width"] = int(width)
            if height is not None:
                body["height"] = int(height)
            if proxy_request_fn:
                proxy_request_fn(
                    method="POST",
                    path="/start",
                    profile_param=profile,
                    body=body or None,
                )
                return _json_result(
                    _with_viewport_reminder(
                        proxy_request_fn(method="GET", path="/", profile_param=profile),
                        width=width,
                        height=height,
                    )
                )
            client.start(
                profile,
                width=int(width) if width is not None else None,
                height=int(height) if height is not None else None,
            )
            result = client.status(profile)
            return _json_result(
                _with_viewport_reminder(result, width=width, height=height)
            )

        elif action == "stop":
            if proxy_request_fn:
                proxy_request_fn(method="POST", path="/stop", profile_param=profile)
                return _json_result(
                    proxy_request_fn(method="GET", path="/", profile_param=profile)
                )
            client.stop(profile)
            result = client.status(profile)
            return _json_result(result)

        elif action == "profiles":
            if proxy_request_fn:
                result = proxy_request_fn(method="GET", path="/profiles")
                return _json_result(result)
            result = client.profiles()
            return _json_result(result)

        elif action == "tabs":
            if proxy_request_fn:
                result = proxy_request_fn(
                    method="GET", path="/tabs", profile_param=profile
                )
                tabs = result.get("tabs", []) if isinstance(result, dict) else []
                return _json_result({"tabs": tabs})
            tabs = client.tabs(profile)
            return _json_result({"tabs": tabs})

        elif action == "open":
            target_url = read_string_param(params, "targetUrl", required=True)
            _validate_navigation_url(target_url)
            width = read_number_param(params, "width", integer=True)
            height = read_number_param(params, "height", integer=True)
            open_body: dict[str, Any] = {"url": target_url}
            if width is not None:
                open_body["width"] = int(width)
            if height is not None:
                open_body["height"] = int(height)
            if proxy_request_fn:
                result = proxy_request_fn(
                    method="POST",
                    path="/tabs/open",
                    profile_param=profile,
                    body=open_body,
                )
            else:
                result = client.open_tab(
                    target_url,
                    profile,
                    width=int(width) if width is not None else None,
                    height=int(height) if height is not None else None,
                )
            if isinstance(result, dict) and not result.get("error"):
                _remember_nav_target(invocation_id, target_url)
            return _json_result(
                _with_viewport_reminder(result, width=width, height=height)
            )

        elif action == "focus":
            target_id = read_string_param(params, "targetId", required=True)
            if proxy_request_fn:
                result = proxy_request_fn(
                    method="POST",
                    path="/tabs/focus",
                    profile_param=profile,
                    body={"targetId": target_id},
                )
                return _json_result(result)
            result = client.focus_tab(target_id, profile)
            return _json_result(result)

        elif action == "close":
            target_id = read_string_param(params, "targetId")
            if proxy_request_fn:
                if target_id:
                    result = proxy_request_fn(
                        method="DELETE",
                        path=f"/tabs/{target_id}",
                        profile_param=profile,
                    )
                else:
                    result = proxy_request_fn(
                        method="POST",
                        path="/act",
                        profile_param=profile,
                        body={"kind": "close"},
                    )
                return _json_result(result)
            if target_id:
                client.close_tab(target_id, profile)
            else:
                client.act({"kind": "close"}, profile)
            return _json_result({"ok": True})

        elif action == "snapshot":
            snapshot_mode = (
                (read_string_param(params, "snapshotMode") or "parsed").strip().lower()
            )
            if snapshot_mode == "html_body":
                snapshot_result = _html_body_snapshot(
                    params, client, proxy_request_fn, profile
                )
            elif snapshot_mode == "html_full":
                snapshot_result = _html_full_snapshot(
                    params, client, proxy_request_fn, profile
                )
            else:
                snapshot_result = _parsed_snapshot(
                    params, client, proxy_request_fn, profile
                )
            _index_snapshot(invocation_id, snapshot_result)
            # Carrier for the untruncated capture text (see _write_capture) —
            # consumed by _index_snapshot above, never returned to the model.
            snapshot_result.pop("capture_text", None)
            snapshot_result.pop("capture_href_html", None)
            return snapshot_result

        elif action == "screenshot":
            target_id = read_string_param(params, "targetId")
            full_page = bool(params.get("fullPage"))
            ref = read_string_param(params, "ref")
            element = read_string_param(params, "element")
            image_type = "jpeg" if params.get("type") == "jpeg" else "png"
            description = read_string_param(params, "description", required=True)
            report_to_slack = bool(params.get("reportToSlack", False))
            explicit_page_url = read_string_param(params, "pageUrl") or ""
            save_path = read_string_param(params, "savePath") or ""

            if save_path:
                # Restrict to /tmp to stay within the container's allowed path policy
                # and guard against traversal.
                _validate_save_path(save_path)

            if proxy_request_fn:
                result = proxy_request_fn(
                    method="POST",
                    path="/screenshot",
                    profile_param=profile,
                    body={
                        "targetId": target_id,
                        "fullPage": full_page,
                        "ref": ref,
                        "element": element,
                        "type": image_type,
                    },
                )
            else:
                result = client.screenshot(
                    target_id=target_id,
                    full_page=full_page,
                    ref=ref,
                    element=element,
                    type=image_type,
                    profile=profile,
                )

            # Handle file path, raw bytes, or base64-encoded screenshots
            if "image_bytes" in result:
                image_bytes = result["image_bytes"]
                media_type = result.get("type", f"image/{image_type}")
            elif "path" in result:
                server_path = result["path"]
                media_type = result.get("type", f"image/{image_type}")
                with open(server_path, "rb") as f:
                    image_bytes = f.read()
            elif "image" in result:
                image_bytes = base64.b64decode(result["image"])
                media_type = result.get("type", f"image/{image_type}")
            else:
                raise ValueError(
                    "Screenshot result missing 'image_bytes', 'path', and 'image' fields"
                )

            # Apply adaptive compression (downscale + JPEG) before saving
            context_limit = settings.WEB_QUALITY_AUTOMATION_ENGINEER_MAX_CONTEXT_TOKENS
            try:
                compressed_bytes, content_type, tier_name = adaptive_compress(
                    image_bytes,
                    context_remaining=context_limit,
                    context_limit=context_limit,
                    screenshot_count=0,
                )
                buffer_to_save = compressed_bytes
                mime_to_save = content_type
            except ImageCompressionError:
                buffer_to_save = image_bytes
                mime_to_save = media_type

            saved = save_media_buffer(
                buffer=buffer_to_save,
                mime_type=mime_to_save,
                category="browser",
                size=len(buffer_to_save),
            )
            saved_path = saved["path"]

            # ``savePath`` is a downstream evidence contract, so preserve the
            # exact format requested from the browser server.  Adaptive
            # compression is only for the model/Slack copy; it may transcode a
            # requested PNG to JPEG and must not silently change the bytes
            # written to a caller-provided ``.png`` path.
            if save_path:
                executor_path = _write_capture_bytes(image_bytes, save_path)
                logger.info(
                    "screenshot_saved_to_custom_path",
                    save_path=save_path,
                    executor_path=executor_path,
                    size_bytes=len(image_bytes),
                    requested_type=image_type,
                    source_media_type=media_type,
                )

            # Build a signed URL path the Slackbot can use to download the
            # screenshot from the ADK server's /browser-media endpoint without
            # embedding raw bytes in the SSE stream.
            rel = Path(saved_path).relative_to(settings.BROWSER_MEDIA_PATH)
            _raw_path = f"/browser-media/{rel.as_posix()}"
            try:
                from src.utils.signed_url import sign_media_url

                screenshot_url_path = sign_media_url(_raw_path)
            except Exception:
                # Fall back to unsigned path if signing is not configured.
                screenshot_url_path = _raw_path

            # Capture the current page URL so it can be shown in Slack.
            # Prefer the URL returned directly by the /screenshot endpoint (no
            # extra round-trip).  Fall back to GET /tabs for older server
            # versions that do not include it.
            page_url = ""
            try:
                if isinstance(result, dict) and "url" in result:
                    page_url = result.get("url", "")
                else:
                    if proxy_request_fn:
                        tabs_result = proxy_request_fn(
                            method="GET",
                            path="/tabs",
                            profile_param=profile,
                        )
                        tabs = (
                            tabs_result.get("tabs", [])
                            if isinstance(tabs_result, dict)
                            else []
                        )
                    else:
                        tabs = client.tabs(profile)
                    # Find the tab matching target_id, or fall back to the first tab.
                    if tabs:
                        matched = next(
                            (
                                t
                                for t in tabs
                                if target_id and t.get("targetId") == target_id
                            ),
                            tabs[0],
                        )
                        page_url = matched.get("url", "")
            except Exception:
                logger.debug(
                    "[BrowserTool] Could not retrieve page URL for screenshot",
                    exc_info=True,
                )

            # Suppress internal Chrome error-page URLs — they are not useful
            # to display and confuse users who see "chrome-error://" in Slack.
            # Fall back to the explicitly-passed pageUrl (e.g. the URL the agent
            # just navigated to before the error page was rendered).
            if page_url.startswith("chrome-error://") or not page_url:
                if explicit_page_url and (
                    explicit_page_url.startswith("http://")
                    or explicit_page_url.startswith("https://")
                ):
                    page_url = explicit_page_url
                elif page_url.startswith("chrome-error://"):
                    page_url = ""

            result_dict: dict[str, Any] = {
                "content": [
                    {
                        "type": "text",
                        "text": (
                            f"Screenshot saved to: {screenshot_url_path}"
                            + (f"\nAlso saved to: {save_path}" if save_path else "")
                        ),
                    }
                ],
                "_slack_screenshot_description": description,
                "_slack_screenshot_page_url": page_url,
            }
            if report_to_slack:
                result_dict["_slack_screenshot_url"] = screenshot_url_path
            return result_dict

        elif action == "navigate":
            target_url = read_string_param(params, "targetUrl", required=True)
            _validate_navigation_url(target_url)
            _require_known_nav_target(invocation_id, target_url)
            target_id = read_string_param(params, "targetId")

            max_nav_retries = 2
            nav_retry_delay = 3

            if proxy_request_fn:
                for attempt in range(max_nav_retries + 1):
                    result = proxy_request_fn(
                        method="POST",
                        path="/navigate",
                        profile_param=profile,
                        body={"url": target_url, "targetId": target_id},
                    )
                    err = result.get("error", "") if isinstance(result, dict) else ""
                    if "chrome-error://" not in err or attempt >= max_nav_retries:
                        break
                    logger.warning(
                        "navigate hit chrome-error, retrying",
                        attempt=attempt + 1,
                        url=target_url,
                    )
                    time.sleep(nav_retry_delay)
            else:
                result = client.navigate(target_url, target_id, profile)

            if isinstance(result, dict) and not result.get("error"):
                _remember_nav_target(invocation_id, target_url)
            return _json_result(result)

        elif action == "console":
            level = params.get("level")
            level = level.strip() if isinstance(level, str) else None
            target_id = params.get("targetId")
            target_id = target_id.strip() if isinstance(target_id, str) else None

            if proxy_request_fn:
                result = proxy_request_fn(
                    method="GET",
                    path="/console",
                    profile_param=profile,
                    query={"level": level, "targetId": target_id},
                )
                return _json_result(result)

            result = client.console_messages(
                level=level, target_id=target_id, profile=profile
            )
            return _json_result(result)

        elif action == "network":
            target_id = params.get("targetId")
            target_id = target_id.strip() if isinstance(target_id, str) else None
            method = params.get("method")
            method = method.strip() if isinstance(method, str) else None
            resource_type = params.get("resourceType")
            resource_type = (
                resource_type.strip() if isinstance(resource_type, str) else None
            )
            status = params.get("status")
            status = status.strip() if isinstance(status, str) else None
            url_filter = params.get("urlFilter")
            url_filter = url_filter.strip() if isinstance(url_filter, str) else None
            clear = params.get("clear")
            clear = clear if isinstance(clear, bool) else False

            # Clear network requests if requested
            if clear:
                if proxy_request_fn:
                    result = proxy_request_fn(
                        method="DELETE",
                        path="/network",
                        profile_param=profile,
                        query={"targetId": target_id},
                    )
                    return _json_result(result)

                result = client.clear_network_requests(
                    target_id=target_id, profile=profile
                )
                return _json_result(result)

            # Get network requests
            if proxy_request_fn:
                result = proxy_request_fn(
                    method="GET",
                    path="/network",
                    profile_param=profile,
                    query={
                        "targetId": target_id,
                        "method": method,
                        "resourceType": resource_type,
                        "status": status,
                        "url": url_filter,
                    },
                )
                return _json_result(result)

            result = client.network_requests(
                target_id=target_id,
                method=method,
                resource_type=resource_type,
                status=status,
                url_filter=url_filter,
                profile=profile,
            )
            return _json_result(result)

        elif action == "pdf":
            target_id = params.get("targetId")
            target_id = target_id.strip() if isinstance(target_id, str) else None

            if proxy_request_fn:
                result = proxy_request_fn(
                    method="POST",
                    path="/pdf",
                    profile_param=profile,
                    body={"targetId": target_id},
                )
            else:
                result = client.pdf_save(target_id, profile)

            pdf_bytes = result.get("pdf_bytes")
            logical_path = "/tmp/page.pdf"  # nosec B108
            if pdf_bytes is None and result.get("path"):
                pdf_path = result["path"]
                _write_capture_bytes(
                    Path(pdf_path).read_bytes() if Path(pdf_path).exists() else b"",
                    logical_path,
                )
                return {
                    "content": [{"type": "text", "text": f"FILE:{logical_path}"}],
                    "details": result,
                }
            if not pdf_bytes:
                raise ValueError("PDF result missing bytes")
            _write_capture_bytes(pdf_bytes, logical_path)
            return {
                "content": [{"type": "text", "text": f"FILE:{logical_path}"}],
                "details": {"path": logical_path, "bytes": len(pdf_bytes)},
            }

        elif action == "upload":
            paths_raw = params.get("paths")
            paths = [str(p) for p in paths_raw] if isinstance(paths_raw, list) else []
            if not paths:
                raise ValueError("paths required")
            ref = read_string_param(params, "ref")
            input_ref = read_string_param(params, "inputRef")
            element = read_string_param(params, "element")
            target_id = params.get("targetId")
            target_id = target_id.strip() if isinstance(target_id, str) else None
            timeout_ms_param = params.get("timeoutMs")
            timeout_ms = (
                int(timeout_ms_param)
                if isinstance(timeout_ms_param, int | float)
                and timeout_ms_param == timeout_ms_param
                else None
            )

            files_payload: list[dict[str, str]] = []
            for upload_path in paths:
                try:
                    raw = read_file_bytes(upload_path)
                except OSError:
                    continue
                files_payload.append(
                    {
                        "name": Path(upload_path).name,
                        "contentBase64": base64.b64encode(raw).decode("ascii"),
                    }
                )

            if proxy_request_fn:
                result = proxy_request_fn(
                    method="POST",
                    path="/hooks/file-chooser",
                    profile_param=profile,
                    body={
                        "paths": paths,
                        "files": files_payload,
                        "ref": ref,
                        "inputRef": input_ref,
                        "element": element,
                        "targetId": target_id,
                        "timeoutMs": timeout_ms,
                    },
                )
                return _json_result(result)

            result = client.arm_file_chooser(
                paths=paths,
                files=files_payload or None,
                ref=ref,
                input_ref=input_ref,
                element=element,
                target_id=target_id,
                timeout_ms=timeout_ms,
                profile=profile,
            )
            return _json_result(result)

        elif action == "dialog":
            accept = bool(params.get("accept"))
            prompt_text = params.get("promptText")
            prompt_text = prompt_text if isinstance(prompt_text, str) else None
            target_id = params.get("targetId")
            target_id = target_id.strip() if isinstance(target_id, str) else None
            timeout_ms_param = params.get("timeoutMs")
            timeout_ms = (
                int(timeout_ms_param)
                if isinstance(timeout_ms_param, int | float)
                and timeout_ms_param == timeout_ms_param
                else None
            )

            if proxy_request_fn:
                result = proxy_request_fn(
                    method="POST",
                    path="/hooks/dialog",
                    profile_param=profile,
                    body={
                        "accept": accept,
                        "promptText": prompt_text,
                        "targetId": target_id,
                        "timeoutMs": timeout_ms,
                    },
                )
                return _json_result(result)

            result = client.arm_dialog(
                accept=accept,
                prompt_text=prompt_text,
                target_id=target_id,
                timeout_ms=timeout_ms,
                profile=profile,
            )
            return _json_result(result)

        elif action == "act":
            act_keys = {
                "kind",
                "actionType",
                "actType",
                "type",
                "targetId",
                "frame",
                "ref",
                "element",
                "selector",
                "doubleClick",
                "button",
                "modifiers",
                "x",
                "y",
                "text",
                "credentialKey",
                "submit",
                "slowly",
                "waitAfterMs",
                "key",
                "startRef",
                "endRef",
                "values",
                "fields",
                "timeMs",
                "textGone",
                "fn",
            }
            request = params.get("request")
            if not request or not isinstance(request, dict):
                # Allow flat act args (e.g. from MCP cursor-ide-browser: actionType, ref at top level)
                request = {
                    k: v for k, v in params.items() if k in act_keys and v is not None
                }
                if not request.get("kind"):
                    alias = (
                        params.get("actionType")
                        or params.get("actType")
                        or params.get("type")
                    )
                    if alias:
                        request["kind"] = alias
                if not request or not request.get("kind"):
                    nl = (
                        params.get("instruction")
                        or params.get("prompt")
                        or params.get("value")
                        or params.get("text")
                    )
                    if isinstance(nl, str) and nl.strip() and " " in nl.strip():
                        raise ValueError(
                            "act does not accept freeform instruction/prompt/value. "
                            "Use kind=click|type|… with ref=eN from snapshot "
                            "(or element= CSS), or shorthand action=click."
                        )
                    raise ValueError(
                        "act requires kind (e.g. kind=click|type|scroll|select). "
                        "Pass action=act with kind=…, or shorthand action=click."
                    )
                # MCP/cursor-ide-browser sends "script" or "code" for evaluate; server expects "fn"
                if request.get("kind") == "evaluate" and "fn" not in request:
                    fn_value = (
                        params.get("fn") or params.get("script") or params.get("code")
                    )
                    if fn_value:
                        request["fn"] = fn_value
            else:
                # Nested request: merge top-level act params (e.g. frame, targetId) so they are sent
                request = dict(request)
                for k in act_keys:
                    if k in params and params[k] is not None and k not in request:
                        request[k] = params[k]

            request = _normalize_act_request_kind(request)

            try:
                request = _resolve_act_credential(request, credential_resolver)
            except ValueError as error:
                return _json_result(
                    {
                        "ok": False,
                        "error": "credential_resolution_error",
                        "message": str(error),
                    }
                )

            ref_val = request.get("ref")
            if (
                isinstance(ref_val, str)
                and ref_val.strip()
                and not looks_like_snapshot_ref(ref_val)
            ):
                raise ValueError(
                    f"ref={ref_val!r} is not a snapshot ref (expected e.g. e12). "
                    "Take a snapshot and use the eN token, or pass element=<css selector>."
                )

            element_val = request.get("element")
            if (
                isinstance(element_val, str)
                and element_val.strip()
                and not looks_like_css_selector(element_val)
            ):
                raise ValueError(
                    f"element={element_val!r} is not a CSS selector. "
                    "Take a snapshot and use its eN ref instead."
                )

            if request.get("kind") == "evaluate" and isinstance(request.get("fn"), str):
                request["fn"] = _normalize_evaluate_fn(request["fn"])

            try:
                if proxy_request_fn:
                    result = proxy_request_fn(
                        method="POST",
                        path="/act",
                        profile_param=profile,
                        body=request,
                    )
                else:
                    result = client.act(request, profile)

                # kind=evaluate + savePath: write the payload to disk and return
                # only a summary. A full computed-style dump for a real page is
                # far past _READABILITY_MAX_CHARS, so returning it inline means
                # the agent gets a truncated fragment it cannot use.
                act_save_path = _read_save_path(params)
                if act_save_path and request.get("kind") == "evaluate":
                    payload = (
                        result.get("result") if isinstance(result, dict) else result
                    )
                    if payload is None:
                        return _json_result(
                            {
                                "ok": False,
                                "error": "evaluate_returned_empty",
                                "hint": (
                                    "fn must return a value. Use () => ({...}) or "
                                    "`return {...}`. An uninvoked (() => {...}) "
                                    "yields null."
                                ),
                            }
                        )
                    text = (
                        payload
                        if isinstance(payload, str)
                        else json.dumps(payload, separators=(",", ":"))
                    )
                    return _write_capture(text, act_save_path, fmt="evaluate")

                return _json_result(result)
            except Exception as err:
                msg = str(err)
                if "404:" in msg and "tab not found" in msg and profile == "chrome":
                    try:
                        if proxy_request_fn:
                            tabs_result = proxy_request_fn(
                                method="GET", path="/tabs", profile_param=profile
                            )
                            tabs = (
                                tabs_result.get("tabs", [])
                                if isinstance(tabs_result, dict)
                                else []
                            )
                        else:
                            tabs = client.tabs(profile)
                    except Exception:
                        tabs = []
                    if not tabs:
                        raise Exception(
                            "No Chrome tabs are attached via the OpenClaw Browser Relay "
                            "extension. Click the toolbar icon on the tab you want to "
                            "control (badge ON), then retry."
                        ) from err
                    raise Exception(
                        "Chrome tab not found (stale targetId?). Run action=tabs "
                        'profile="chrome" and use one of the returned targetIds.'
                    ) from err
                raise

        elif action == "axe_scan":
            return _axe_scan_current_page(
                params=params,
                client=client,
                proxy_request_fn=proxy_request_fn,
                profile=profile,
            )

        else:
            raise ValueError(
                f"Unknown action: {action}. "
                "Use action=act with kind=click|type|scroll|select|… "
                "(or pass action=click as a shorthand)."
            )

    # Create the tool description with parameters documented per action
    tool_description = " ".join(
        [
            "Control the browser via OpenClaw's browser control server.",
            "Common optional params (any action): action (required), target, node, profile, targetId, frame, timeoutMs.",
            "Parameters by action:",
            "status — profile (optional).",
            "start — profile (optional), width + height (CSS viewport px when creating the profile context). For phone/mobile/layout tasks BOTH are required on first start/open (e.g. width=430 height=932).",
            "stop — profile (optional).",
            "profiles — none.",
            "tabs — profile (optional).",
            "open — targetUrl (required), width + height (CSS viewport before load). For phone/mobile/layout/iPhone/Android-web tasks BOTH are REQUIRED on the first open — this is what CSS @media sees. Example: width=430 height=932 for iPhone 15 Pro Max. Do NOT explore mobile layouts at desktop default. navigate does NOT set viewport. Do NOT use window.resizeTo (noop in headless) or act resize (removed).",
            "focus — targetId (required).",
            "close — targetId (optional; omit to close current tab).",
            "snapshot — targetId, frame, snapshotMode (parsed | html_body | html_full), maxChars, cleanSnapshot, snapshotFormat (e.g. readability), extractMode (e.g. text), savePath (optional, must start with /tmp/). parsed = accessibility tree (default); html_body = raw <body> innerHTML; html_full = full document outerHTML. All modes enable Flutter web accessibility when <flt-glass-pane> or <flutter-view> is present (clicks flt-semantics-placeholder). Use parsed for Flutter web — labels live in aria-label / aria-valuetext, not textContent. html_full is a raw-HTML dump, not the Flutter read path. Use snapshotFormat=readability + extractMode=text for readable content and lower token usage. savePath writes the FULL tree/HTML to that file — untruncated and with hidden elements kept — and returns only a summary; use it to capture a page for rebuilding (maxChars caps inline output only and cannot exceed the tool's own payload cap).",
            "screenshot — targetId, fullPage, ref, element, type (png | jpeg), savePath (optional, must start with /tmp/, e.g. /tmp/checkout.png). Image CSS size matches the tab viewport from open.",
            "navigate — targetUrl (required), targetId (optional).",
            "console — targetId, level.",
            "network — targetId, method, resourceType, status, urlFilter, clear (bool).",
            "pdf — targetId (optional).",
            "upload — paths (required, array), ref, inputRef, element, targetId, timeoutMs.",
            "dialog — accept (bool), promptText, targetId, timeoutMs.",
            "act — pass nested request or flat params. Required: kind (or actionType or actType): click, type, press, hover, drag, select, fill, wait, evaluate, close, back. Common: targetId, frame, ref, element. kind=click: ref/element or x+y viewport CSS pixels, plus doubleClick, button, modifiers. Flutter CanvasKit semantic controls automatically use a real canvas-coordinate click; explicit x+y is for visually confirmed canvas targets without a usable semantic node. kind=type: text OR credentialKey (stored test-account password reference), submit, slowly, waitAfterMs (optional, for debounced validation). kind=press: key. kind=drag: startRef, endRef. kind=select: values (array). kind=fill: fields (array). kind=wait: timeMs, textGone. kind=evaluate: fn or script or code (JS expression, e.g. window.location.href), plus optional savePath (must start with /tmp/) to write the payload to that file and return only a summary — required for large dumps such as per-element computed styles, which are otherwise truncated. Viewport size is NOT an act kind — set width+height on open/start.",
            "axe_scan — WCAG 2.2 AA axe-core dump of the current tab (violations, not a score). Open/navigate first. Optional savePath under /tmp. Native: skip. Do not use AxeBuilder on TestMu iOS.",
            "Profiles — two kinds:"
            ' (1) Named session profiles: any custom name (e.g. profile="admin", profile="user", profile="member") creates a fully isolated BrowserContext with its own cookies and session storage.'
            " Use separate named profiles when two or more accounts must be active at the same time."
            " Pass the SAME profile name on EVERY action (open, snapshot, act, navigate, close) that belongs to that account — the name is how the server knows which session to use."
            ' Omitting profile (or profile="default") uses the shared default session.'
            ' (2) Special relay profiles: profile="chrome" for Chrome Extension Relay (existing user-attached tabs — badge must show ON); profile="openclaw" is equivalent to the default isolated browser.'
            ' If user mentions Chrome extension / Browser Relay / "attach tab", use profile="chrome".'
            " Multi-account pattern: open action=open profile=admin targetUrl=<url>, log in as admin keeping profile=admin on all subsequent acts; then open action=open profile=user targetUrl=<url>, log in as user keeping profile=user — both sessions stay active simultaneously.",
            'Pin node with node=<id|name> or target="node". target selects location: sandbox | host | node. Default: '
            + target_default
            + ".",
            "Chrome relay requires an attached tab (toolbar icon badge ON). Pass targetId from snapshot into subsequent act/click/type to keep the same tab.",
            "Refs (e.g. e1, e4) come from the latest snapshot; take a fresh snapshot after page changes (e.g. dropdown opened) before clicking.",
            "Iframes: pass frame (name, selector, or iframe ref) for same-origin iframe snapshot/act. Cross-origin iframe content is not accessible.",
            "Searchable dropdowns: open dropdown, type search term into the input, take a fresh snapshot, then click the visible option by ref.",
            "For forms where the submit/next button stays disabled until validation finishes, use a short wait after filling (e.g. act type with waitAfterMs: 800) or a separate act wait before clicking the button.",
            "Use snapshot then act for UI automation; avoid act:wait unless necessary.",
            "Webflow sites: use cleanSnapshot=true in snapshot to fix wrong data-wf-domain.",
            host_hint,
        ]
    )

    # Create a wrapper function with logging
    def browser_tool(tool_context: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        """Browser tool function with built-in logging.

        Args:
            tool_context: ADK tool context (injected by the framework); provides
                invocation_id used for session-scoped profile and snapshot isolation.
            args: Arguments for the browser action.  Key parameters by action:

                **screenshot** — ``description`` (required, concise caption),
                ``targetId``, ``fullPage`` (bool), ``ref``, ``element``,
                ``type`` ("png" | "jpeg"), ``reportToSlack`` (bool),
                ``pageUrl`` (include when reportToSlack=true),
                ``savePath`` (optional absolute path under ``/tmp/`` where the
                screenshot file is also written, e.g. ``/tmp/checkout.png``).

                **snapshot** / **act kind=evaluate** — also accept ``savePath``
                (same ``/tmp/`` rule). The full payload is written there —
                untruncated, and for snapshots with hidden elements kept — and
                only a summary is returned, so large page captures and
                computed-style dumps survive intact instead of being truncated.

                All other parameters follow the standard browser tool schema
                (see tool description for the full per-action parameter list).

        Returns:
            Browser tool result dictionary

        """
        # Log tool invocation; unwrap nested args if present
        params = args if isinstance(args, dict) else {}
        if (
            isinstance(params, dict)
            and "args" in params
            and isinstance(params.get("args"), dict)
        ):
            inner = params["args"]
            if "action" in inner:
                params = inner
        action = params.get("action", "unknown")
        invocation_id: str = getattr(tool_context, "invocation_id", "") or ""

        logger.info(
            "browser tool called",
            action=action,
            invocation_id=invocation_id,
        )

        try:
            result = execute(tool_context, params)

            logger.info(
                "browser tool completed",
                action=action,
                result_type=type(result).__name__,
            )

            return _truncate_browser_tool_payload(result)
        except Exception as e:
            import httpx

            if isinstance(e, httpx.ConnectError) or "ConnectError" in type(e).__name__:
                base_url = os.getenv(
                    "BROWSER_SERVER_URL", "http://openclaw-browser:18788"
                )

                error_msg = (
                    "Browser control server is not running!\n\n"
                    f"The browser tool requires a browser control server at {base_url}\n\n"
                    "To fix this:\n"
                    "1. Using make: make start-web\n"
                    "2. Using docker-compose: docker-compose up openclaw-browser -d\n"
                    "3. Using podman-compose: podman-compose up openclaw-browser -d\n"
                    "4. Local Node.js: node browser-server.js\n"
                )

                logger.error(
                    "browser service not running",
                    base_url=base_url,
                )

                raise ConnectionError(error_msg) from e

            short = _short_browser_error(e)
            if _is_recoverable_browser_conflict(e):
                # OpenClaw 409 with recoverable:true — the agent can act on the
                # recovery hint (fresh snapshot / dismiss overlay), so this is
                # not a service failure and should not page as an ERROR.
                logger.warning(
                    "browser tool recoverable conflict",
                    action=action,
                    error_type=type(e).__name__,
                    error=short[:200],
                )
            else:
                logger.error(
                    "browser tool failed",
                    action=action,
                    error_type=type(e).__name__,
                    error=short[:200],
                )
            # Return a short error dict instead of raising oversized HTTP bodies
            # (OpenClaw 500 responses previously blew the LLM context).
            return {
                "content": [
                    {
                        "type": "text",
                        "text": f"Browser tool error ({type(e).__name__}): {short}",
                    }
                ],
                "error": type(e).__name__,
            }

    # Attach metadata as function attributes
    browser_tool.name = "browser_tool"
    browser_tool.description = tool_description
    browser_tool.parameters = parameters
    browser_tool.label = "Browser"

    return browser_tool
