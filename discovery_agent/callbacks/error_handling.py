"""Callbacks for handling MCP tool errors in the Web Quality Automation Engineer."""

import asyncio
import json
import re
from typing import Any

import mcp.shared.exceptions
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from src.logging import get_logger
from src.tools.playwright_geo_scan import find_playwright_geo_hits
from src.tools.result_artifacts import save_result_artifact
from src.tools.testmu_command_guards import (
    as_command_list,
    is_playwright_sdk_internals_probe,
    is_testmu_sdk_command,
    local_playwright_looks_like_chromium_heal,
)
from src.tools.testmu_yml_normalize import (
    is_testmu_yml_path,
    testmu_yml_has_mobile_device,
    testmu_yml_is_windows_chrome,
)
from src.utils.command_line_constants import is_write_command
from src.utils.log_redact import redact_tool_args
from src.utils.session_workspace import (
    bind_session_workspace_if_unbound,
    current_session_workspace,
)

try:
    from slack_orchestrator.callbacks.authorization_callback import (
        bind_dev_authorization_if_unbound,
        rehydrate_authorization_context,
    )
except ImportError:  # pragma: no cover - discovery-only dev paths

    def rehydrate_authorization_context(session_id: str | None) -> bool:  # type: ignore[misc]
        return False

    def bind_dev_authorization_if_unbound(session_id: str) -> None:  # type: ignore[misc]
        return None


from ..config.settings import settings
from .context_compression import (
    _FILE_CACHE_STATE_KEY,
    _PINNED_GOAL_KEY,
    _SKILL_CACHE_STATE_KEY,
    _sanitize_tool_result_caches,
    record_bug_filing_from_tool,
)
from .token_counter import _count_tokens

logger = get_logger(__name__)

_TESTMU_LAYOUT_SKILL = "testmu-testing"
_BS_WINDOWS_AUTHORING_KEY = "_ctx_bs_windows_authoring_ok"
_MOBILE_GOAL_HINTS = (
    "iphone",
    "android",
    "galaxy",
    "pixel",
    "ipad",
    "mobile",
    "phone",
    "pro max",
    "realmobile",
    "responsive",
)

_VIEWPORT_REQUIRED_ERROR = (
    "viewport_required: browser_tool open/start MUST include BOTH width and height "
    "(CSS px) for this mobile/layout TestMu session. "
    "Examples: iPhone 15 Pro Max / 17 Pro Max → width=430 height=932; "
    "iPhone 15 / 15 Pro → width=393 height=852; Galaxy S24 → width=360 height=780; "
    "desktop-only explore → width=1280 height=720. "
    "navigate does NOT set viewport — retry open (or start) with both args now."
)

_AUTHORING_WINDOWS_CHROME_ERROR = (
    "authoring_windows_chrome_required: For website/layout TestMu work, "
    "author/heal MUST use Automate Windows + Chrome first — not real iPhone/Android. "
    "Write lambdatest.yml platforms as:\n"
    "  - platform: Windows 11\n"
    "    browserName: chrome\n"
    "    browserVersion: latest\n"
    '(or MCP devices: [{platform: windows, osVersion: "11", browser: chrome, '
    'browserVersion: "latest"}]). '
    "Use deviceName + isRealMobile: true only for the FINAL Automate pass after "
    "the Playwright script is stable. Phone CSS viewport stays in the spec / "
    "browser_tool explore — not as the authoring Automate platform."
)

_GEO_STRIP_REQUIRED_ERROR = (
    "geolocation_strip_required: Playwright geolocation is still configured in the "
    "clone (geolocation / permissions: ['geolocation'] / setGeolocation / "
    "grantPermissions(['geolocation'])). TestMu Automate fails with "
    'expectedValue of geolocation: "{}" does not match providedValue: '
    '{"longitude":0,"latitude":0}. Strip those options from config/fixtures/specs, '
    "then retry the playwright-node-sdk run."
)
_LOCAL_PLAYWRIGHT_BLOCKED_ERROR = (
    "local_playwright_blocked: With testmu-testing loaded, do NOT use "
    "local `npx playwright test` / run_playwright_script (e.g. --project=chromium) "
    "as a cloud substitute. Explore with browser_tool at phone viewport; "
    "author/heal with `node_modules/.bin/playwright-node-sdk playwright test` on Windows "
    "Chrome (lambdatest.yml); final pass on the real device only after scripts are stable."
)
_SDK_INTERNALS_PROBE_ERROR = (
    "playwright_sdk_internals_probe_blocked: Do not grep playwright-node-sdk "
    "helper.js or other SDK internals. Pin the clone with "
    "`npm install --save-exact @playwright/test@1.61.0` then run "
    "`node_modules/.bin/playwright-node-sdk playwright test …`."
)

# Argument keys whose values must never appear in log output.
_SENSITIVE_ARG_KEYS: frozenset[str] = frozenset(
    ["value", "password", "token", "secret", "api_key", "authorization", "auth", "key"]
)

# State keys used to propagate the per-turn taint flag across callbacks.
# _TAINT_STATE_KEY stores the boolean flag; _TAINT_INVOCATION_KEY stores the
# invocation ID that set it so the check is scoped to the current user turn.
_TAINT_STATE_KEY = "_turn_tainted"
_TAINT_INVOCATION_KEY = "_turn_tainted_invocation_id"

# Tools whose output is a direct pass-through of external/user-controlled
# content (GitHub PR content, external API responses).
# Only these tools activate the taint guard; purely local/deterministic tools
# (node generators, condition builders, filesystem validators, etc.) do not.
# Documentation RAG tools (search_*_documentation) are NOT listed here because
# they query internally controlled, engineering-managed markdown — not
# user-authored content. Their outputs are still spotlighted against
# model-level prompt injection.
_TAINTING_TOOL_NAMES: frozenset[str] = frozenset(
    [
        # GitHub PR content — attacker-controlled PR title/description/diff/comments
        "get_pull_request_info",
        "get_pull_request_files",
        "get_pull_request_diff",
        "get_pull_request_comments",
        # External APIs — user-controlled task descriptions and web content
        "fetch_clickup_task_description",
        "load_web_page",
    ]
)

# Write tools that must be blocked when the turn is tainted.
_WRITE_TOOL_NAMES: frozenset[str] = frozenset(
    [
        "push_files",
        "create_branch",
        "create_pull_request",
        "apply_patch",
        "write_file",
        "edit_file",
        "move_file",
        "delete_file",
        "create_directory",
        "run_command",
        "save_credential",
        "update_credential",
        "delete_credential",
        "save_procedure",
        "update_procedure",
        "delete_procedure",
    ]
)


def _is_taint_blocked_write(tool_name: str, args: dict) -> bool:
    """True when taint should block this tool call. Keep in sync with context_manager."""
    if tool_name not in _WRITE_TOOL_NAMES:
        return False
    if tool_name != "run_command":
        return True
    command = args.get("command")
    if not isinstance(command, list) or not all(isinstance(c, str) for c in command):
        return True
    return is_write_command(command)


def _redact_args(args: dict) -> dict:
    """Return a copy of *args* with sensitive field values replaced by ``<redacted>``."""
    return redact_tool_args(args, sensitive_keys=_SENSITIVE_ARG_KEYS)


def session_requires_browser_viewport(state: Any) -> bool:
    """Return True when browser_tool open/start must include width+height.

    Triggered when ``testmu-testing`` is in the skill cache, or when
    the pinned user goal mentions a phone/mobile/layout device. Soft reminders
    alone are insufficient — agents skip viewport after skill compression.
    """
    get = getattr(state, "get", None)
    if get is None:
        return False
    skill_cache = get(_SKILL_CACHE_STATE_KEY, {}) or {}
    if isinstance(skill_cache, dict) and _TESTMU_LAYOUT_SKILL in skill_cache:
        return True
    pinned = str(get(_PINNED_GOAL_KEY, "") or "").lower()
    return any(hint in pinned for hint in _MOBILE_GOAL_HINTS)


def browser_tool_missing_viewport(args: dict[str, Any]) -> bool:
    """Return True when open/start is missing a complete CSS viewport."""
    action = str(args.get("action") or "").lower()
    if action not in {"open", "start"}:
        return False
    return args.get("width") is None or args.get("height") is None


def session_has_testmu_layout_skill(state: Any) -> bool:
    """Return True when testmu-testing is in the skill cache."""
    get = getattr(state, "get", None)
    if get is None:
        return False
    skill_cache = get(_SKILL_CACHE_STATE_KEY, {}) or {}
    return isinstance(skill_cache, dict) and _TESTMU_LAYOUT_SKILL in skill_cache


def session_windows_authoring_ok(state: Any) -> bool:
    """Return True after a Windows Chrome testmu.yml / MCP authoring setup."""
    get = getattr(state, "get", None)
    if get is None:
        return False
    return bool(get(_BS_WINDOWS_AUTHORING_KEY, False))


def _devices_look_like_real_mobile(devices: Any) -> bool:
    """Heuristic: MCP Automate devices targeting a phone rather than Windows Chrome."""
    if devices is None:
        return False
    if isinstance(devices, str):
        blob = devices.lower()
    else:
        blob = str(devices).lower()
    mobile_hint = any(
        token in blob
        for token in (
            "iphone",
            "ipad",
            "galaxy",
            "pixel",
            "android",
            "devicename",
            "device_name",
            "safari",
        )
    )
    windows_chrome = "windows" in blob and "chrome" in blob
    return mobile_hint and not windows_chrome


def _devices_look_like_windows_chrome(devices: Any) -> bool:
    if devices is None:
        return False
    blob = devices.lower() if isinstance(devices, str) else str(devices).lower()
    return (
        "windows" in blob
        and "chrome" in blob
        and not _devices_look_like_real_mobile(devices)
    )


def testmu_authoring_violation(
    tool_name: str, args: dict[str, Any], state: Any
) -> str | None:
    """Return an error message when real-device Automate is used before Windows authoring."""
    if not session_has_testmu_layout_skill(state):
        return None
    if session_windows_authoring_ok(state):
        return None

    if tool_name == "write_file" and is_testmu_yml_path(
        str(args.get("file_path") or "")
    ):
        content = str(args.get("content") or "")
        if testmu_yml_has_mobile_device(content):
            return _AUTHORING_WINDOWS_CHROME_ERROR
        return None

    if tool_name == "edit_file" and is_testmu_yml_path(
        str(args.get("file_path") or "")
    ):
        if testmu_yml_has_mobile_device(str(args.get("replace_with") or "")):
            return _AUTHORING_WINDOWS_CHROME_ERROR
        return None

    if (
        tool_name
        in {
            "testmu_generateHyperExecuteYAML",
            "generateHyperExecuteYAML",
            "testmu_setupTestMuAutomateTests",
            "setupTestMuAutomateTests",
        }
        or tool_name.endswith("generateHyperExecuteYAML")
        or tool_name.endswith("setupTestMuAutomateTests")
    ):
        if _devices_look_like_real_mobile(args.get("devices")):
            return _AUTHORING_WINDOWS_CHROME_ERROR
    return None


def mark_windows_authoring_if_applicable(
    tool_name: str, args: dict[str, Any], state: Any, result: Any
) -> None:
    """Set session flag after a successful Windows Chrome authoring write/setup."""
    if isinstance(result, dict) and result.get("error"):
        return
    setitem = getattr(state, "__setitem__", None)
    if setitem is None:
        return

    if tool_name == "write_file" and is_testmu_yml_path(
        str(args.get("file_path") or "")
    ):
        if testmu_yml_is_windows_chrome(str(args.get("content") or "")):
            setitem(_BS_WINDOWS_AUTHORING_KEY, True)
        return

    if (
        tool_name
        in {
            "testmu_generateHyperExecuteYAML",
            "generateHyperExecuteYAML",
            "testmu_setupTestMuAutomateTests",
            "setupTestMuAutomateTests",
        }
        or tool_name.endswith("generateHyperExecuteYAML")
        or tool_name.endswith("setupTestMuAutomateTests")
    ):
        if _devices_look_like_windows_chrome(args.get("devices")):
            setitem(_BS_WINDOWS_AUTHORING_KEY, True)


def _clone_root_for_command(args: dict[str, Any]) -> str | None:
    wd = args.get("working_directory")
    if isinstance(wd, str) and wd.strip():
        return wd.strip()
    return current_session_workspace()


def testmu_layout_command_violation(
    tool_name: str, args: dict[str, Any], state: Any
) -> str | None:
    """Return an error when local Playwright or geo-dirty SDK runs violate the skill."""
    if not session_has_testmu_layout_skill(state):
        return None

    if tool_name == "run_playwright_script":
        return _LOCAL_PLAYWRIGHT_BLOCKED_ERROR

    if tool_name != "run_command":
        return None

    command = as_command_list(args)

    if is_playwright_sdk_internals_probe(command):
        return _SDK_INTERNALS_PROBE_ERROR

    if local_playwright_looks_like_chromium_heal(command):
        return _LOCAL_PLAYWRIGHT_BLOCKED_ERROR

    if is_testmu_sdk_command(command):
        clone_root = _clone_root_for_command(args)
        if not clone_root:
            return None
        get = getattr(state, "get", None)
        file_cache = get(_FILE_CACHE_STATE_KEY, {}) if get else {}
        hits = find_playwright_geo_hits(
            clone_root, file_cache=file_cache if isinstance(file_cache, dict) else None
        )
        if hits:
            listed = ", ".join(hits[:8])
            return f"{_GEO_STRIP_REQUIRED_ERROR} Offending paths: {listed}."

    return None


async def testmu_layout_command_violation_async(
    tool_name: str, args: dict[str, Any], state: Any
) -> str | None:
    """Async variant — code-executor geo scan runs off the event loop."""
    if not session_has_testmu_layout_skill(state):
        return None

    if tool_name == "run_playwright_script":
        return _LOCAL_PLAYWRIGHT_BLOCKED_ERROR

    if tool_name != "run_command":
        return None

    command = as_command_list(args)

    if is_playwright_sdk_internals_probe(command):
        return _SDK_INTERNALS_PROBE_ERROR

    if local_playwright_looks_like_chromium_heal(command):
        return _LOCAL_PLAYWRIGHT_BLOCKED_ERROR

    if not is_testmu_sdk_command(command):
        return None

    clone_root = _clone_root_for_command(args)
    if not clone_root:
        return None
    get = getattr(state, "get", None)
    file_cache = get(_FILE_CACHE_STATE_KEY, {}) if get else {}
    cache = file_cache if isinstance(file_cache, dict) else None
    hits = await asyncio.to_thread(
        lambda: find_playwright_geo_hits(clone_root, file_cache=cache)
    )
    if hits:
        listed = ", ".join(hits[:8])
        return f"{_GEO_STRIP_REQUIRED_ERROR} Offending paths: {listed}."
    return None


# Keys whose values are consumed by external delivery handlers (Slack, chart
# uploader) rather than being fed to the LLM.  Spotlighting these fields
# serves no security purpose and breaks URL construction in those handlers.
_SPOTLIGHT_SKIP_PREFIXES = ("_slack_", "_pending_")

# Tools whose MCP payloads carry raw images. handle_mcp_errors executes the tool
# inside before_tool, so plugin after_tool never sees the raw result — shrink here
# before RESULT_TOO_LONG rejects the base64 payload.
_TESTMU_SCREENSHOT_TOOLS = frozenset(
    {
        "testmu_getSmartUIScreenshotInfo",
        "testmu_getSmartUIResources",
        "testmu_analyzeSmartUIRun",
        "testmu_getAccessibilityReport",
    }
)
_BULKY_RESULT_MAX_CHARS = 32_000
_BULKY_RESULT_HEAD_CHARS = 12_000
_BULKY_RESULT_TAIL_CHARS = 8_000
_BULKY_RESULT_MAX_DIAGNOSTICS = 40
_BROWSER_CAPTURE_COUNTER_KEY = "_ctx_browser_capture_counter"
_DIAGNOSTIC_LINE_RE = re.compile(
    r"(?i)(?:\berror\b|\bfail(?:ed|ure)?\b|\bwarning\b|\btimeout\b|"
    r"\bexpected\b|\breceived\b|\bstatus\s*[=:]\s*[45]\d\d\b|"
    r"\.(?:spec|test)\.[cm]?[jt]sx?:\d+)"
)


def _browser_params(args: dict[str, Any]) -> dict[str, Any]:
    nested = args.get("args")
    return nested if isinstance(nested, dict) else args


def _prepare_bulky_browser_capture(
    tool_name: str,
    args: dict[str, Any],
    tool_context: ToolContext,
) -> None:
    """Persist raw HTML snapshots and return only browser-native metadata."""
    if tool_name != "browser_tool":
        return
    params = _browser_params(args)
    if (
        params.get("action") != "snapshot"
        or params.get("snapshotMode") not in {"html_body", "html_full"}
        or params.get("savePath")
    ):
        return
    counter = int(tool_context.state.get(_BROWSER_CAPTURE_COUNTER_KEY, 0)) + 1
    tool_context.state[_BROWSER_CAPTURE_COUNTER_KEY] = counter
    invocation = re.sub(r"[^A-Za-z0-9_-]", "-", tool_context.invocation_id or "run")
    invocation = invocation[:48] or "run"
    # Browser captures require the validated /tmp namespace; invocation + counter
    # provide a per-run path rather than a shared predictable filename.
    params["savePath"] = (
        f"/tmp/discovery-{invocation}-{counter}-{params['snapshotMode']}.html"  # nosec B108
    )


def _compact_diagnostic_text(text: str) -> str:
    if len(text) <= _BULKY_RESULT_MAX_CHARS:
        return text
    middle_start = _BULKY_RESULT_HEAD_CHARS
    middle_end = len(text) - _BULKY_RESULT_TAIL_CHARS
    diagnostics = [
        line[:1_000]
        for line in text[middle_start:middle_end].splitlines()
        if _DIAGNOSTIC_LINE_RE.search(line)
    ][:_BULKY_RESULT_MAX_DIAGNOSTICS]
    diagnostic_block = (
        "\n".join(diagnostics) if diagnostics else "(no diagnostic lines matched)"
    )
    return (
        text[:middle_start]
        + "\n\n[oversized tool output compacted deterministically; "
        + f"{middle_end - middle_start} middle characters omitted]\n"
        + diagnostic_block
        + "\n[verbatim tail]\n"
        + text[-_BULKY_RESULT_TAIL_CHARS:]
    )


def _compact_json_rows(payload: Any, *, kind: str) -> dict[str, Any] | None:
    rows = payload
    if isinstance(payload, dict):
        for key in ("requests", "entries", "messages", "data", "result"):
            if isinstance(payload.get(key), list):
                rows = payload[key]
                break
    if not isinstance(rows, list):
        return None

    def important(row: Any) -> bool:
        if not isinstance(row, dict):
            return False
        status = row.get("status") or row.get("statusCode")
        level = str(row.get("level") or row.get("type") or "").lower()
        return (
            (isinstance(status, int | float) and status >= 400)
            or level in {"error", "warning", "warn"}
            or bool(row.get("error") or row.get("failure"))
        )

    failures = [row for row in rows if important(row)]
    selected = failures + [row for row in rows if not important(row)][:20]
    allowed_keys = (
        {
            "url",
            "method",
            "status",
            "statusCode",
            "resourceType",
            "type",
            "error",
            "failure",
            "duration",
            "timestamp",
        }
        if kind == "network"
        else {"level", "type", "text", "message", "url", "line", "column", "timestamp"}
    )
    selected = [
        {
            key: value[:1_000] if isinstance(value, str) else value
            for key, value in row.items()
            if key in allowed_keys and isinstance(value, str | int | float | bool)
        }
        for row in selected
        if isinstance(row, dict)
    ]
    return {
        "compacted": True,
        "kind": kind,
        "total_items": len(rows),
        "returned_items": len(selected),
        "failure_items": len(failures),
        "omitted_items": len(rows) - len(selected),
        "selection": "errors/warnings/HTTP failures first, then earliest items",
        "items": selected,
    }


def _compact_bulky_tool_result(
    tool_name: str, args: dict[str, Any], result: Any
) -> Any:
    """Build an excerpt; caller must first persist the complete original result."""
    try:
        serialized = json.dumps(result, default=str, ensure_ascii=False)
    except (TypeError, ValueError):
        serialized = str(result)
    if len(serialized) <= _BULKY_RESULT_MAX_CHARS:
        return result

    if tool_name == "browser_tool":
        action = _browser_params(args).get("action")
        if action in {"network", "console"} and isinstance(result, dict):
            content = result.get("content")
            if isinstance(content, list) and content and isinstance(content[0], dict):
                text = content[0].get("text")
                if isinstance(text, str):
                    try:
                        payload = json.loads(text)
                    except json.JSONDecodeError:
                        payload = None
                    compacted = _compact_json_rows(payload, kind=str(action))
                    if compacted is not None:
                        return {
                            **result,
                            "content": [
                                {
                                    "type": "text",
                                    "text": json.dumps(
                                        compacted, ensure_ascii=False, default=str
                                    ),
                                }
                            ],
                        }

    if tool_name in {
        "browser_tool",
        "run_playwright_script",
        "test_debug",
        "test_run",
        "performance_tool",
    }:
        if isinstance(result, str):
            return _compact_diagnostic_text(result)
        if isinstance(result, dict):
            compacted = dict(result)
            content = compacted.get("content")
            if isinstance(content, list):
                compacted["content"] = [
                    {
                        **item,
                        "text": _compact_diagnostic_text(item["text"]),
                    }
                    if isinstance(item, dict) and isinstance(item.get("text"), str)
                    else item
                    for item in content
                ]
                return compacted
    return result


async def _persist_and_compact_tool_result(
    tool_name: str, args: dict[str, Any], result: Any
) -> Any:
    """Never discard evidence unless a complete retrievable copy exists."""
    if tool_name not in {
        "browser_tool",
        "run_playwright_script",
        "test_debug",
        "test_run",
        "performance_tool",
    }:
        return result
    content = result.get("content") if isinstance(result, dict) else None
    if isinstance(content, list) and any(
        isinstance(item, dict) and item.get("type") == "image" for item in content
    ):
        return result
    try:
        raw = (
            result
            if isinstance(result, str)
            else json.dumps(result, ensure_ascii=False, indent=2)
        )
    except (TypeError, ValueError):
        return result
    if len(raw) <= _BULKY_RESULT_MAX_CHARS:
        return result
    try:
        artifact = save_result_artifact(raw)
    except Exception:  # noqa: BLE001 — storage failure must preserve original evidence
        logger.warning("tool_evidence_persistence_failed", tool_name=tool_name)
        return result
    excerpt = _compact_bulky_tool_result(tool_name, args, result)
    if len(json.dumps(excerpt, ensure_ascii=False)) > _BULKY_RESULT_MAX_CHARS:
        excerpt = _compact_diagnostic_text(raw)
        # An explicit preview budget, never a claim that all evidence is shown.
        excerpt = excerpt[:_BULKY_RESULT_MAX_CHARS]
    return {
        "compacted": True,
        "isError": bool(
            isinstance(result, dict)
            and (
                result.get("isError")
                or result.get("error")
                or result.get("ok") is False
                or result.get("success") is False
            )
        ),
        "full_result": artifact,
        "retrieval": "Use read_text_file on full_result.path with start_line/max_lines "
        "or run_command to parse/filter large JSON fields before deciding a verdict. "
        "The artifact preserves the original result, including every failure and field.",
        "preview": excerpt,
    }


async def _shrink_oversized_screenshot_result(
    tool: BaseTool,
    args: dict,
    tool_context: ToolContext,
    result: Any,
) -> Any:
    """Rewrite screenshot tool results via media plugins before token counting."""
    if not isinstance(result, dict):
        return result
    tool_name = tool.name
    try:
        if tool_name in _TESTMU_SCREENSHOT_TOOLS:
            from src.plugins.testmu_media import testmu_media_plugin

            rewritten = await testmu_media_plugin.after_tool_callback(
                tool=tool,
                tool_args=args,
                tool_context=tool_context,
                result=result,
            )
            return rewritten if rewritten is not None else result
    except Exception as exc:  # noqa: BLE001 — never break the tool path
        logger.warning(
            "screenshot_result_shrink_failed",
            tool_name=tool_name,
            error=str(exc),
        )
    return result


def _spotlight_result(tool_name: str, result: Any) -> Any:
    """Wrap tool result strings in spotlighting delimiters.

    Mirrors the implementation in ``src/callbacks/context_manager.py`` so the
    Web Quality Automation Engineer receives the same prompt-injection
    protection as other agents.

    Keys whose names start with ``_slack_`` or ``_pending_`` are skipped
    because they carry delivery metadata for external handlers (Slack bot,
    chart uploader) and are never shown to the LLM.  Wrapping them with
    ``[UNTRUSTED]`` markers would corrupt URLs and other structured values.
    """
    try:
        from src.utils.spotlight import wrap_tool_output
    except ImportError:
        return result

    if isinstance(result, str):
        return wrap_tool_output(tool_name, result)
    if isinstance(result, dict):
        spotted: dict = {}
        for key, value in result.items():
            if (
                isinstance(value, str)
                and len(value) > 0
                and not key.startswith(_SPOTLIGHT_SKIP_PREFIXES)
            ):
                spotted[key] = wrap_tool_output(tool_name, value)
            else:
                spotted[key] = value
        return spotted
    return result


async def handle_mcp_errors(
    tool: BaseTool, args: dict, tool_context: ToolContext
) -> dict:
    """Intercept tool calls to catch MCP errors before they crash the workflow.

    Based on solution from: https://github.com/google/adk-python/discussions/795

    This callback runs BEFORE the tool executes. We manually execute the tool
    within a try-catch block. If it fails, we return an error dict that the LLM
    can process, instead of letting the exception crash the entire workflow.
    """
    tool_name = tool.name

    # Fallback session-workspace bind: production entrypoints bind before the run,
    # but `adk web` / `make web` dev servers may not — without this, git/file tools
    # fail with "No session workspace is bound for this request."
    if current_session_workspace() is None:
        bind_session_workspace_if_unbound(tool_context.session.id)

    rehydrate_authorization_context(tool_context.session.id)
    bind_dev_authorization_if_unbound(tool_context.session.id)
    _sanitize_tool_result_caches(tool_context.state)

    # Validate tool name is not empty
    if not tool_name or tool_name.strip() == "":
        error_msg = (
            "ERROR: Tool call has an empty or invalid name. "
            "This is usually caused by malformed JSON in the tool call. "
            "Please ensure you:\n"
            "1. Use a valid tool name from the available tools list\n"
            "2. Never use empty strings ('') or null as tool names\n"
            "3. Generate well-formed JSON with proper syntax\n"
            "4. Specify the complete tool name exactly as documented"
        )
        logger.error("empty_tool_name_detected_tool_object_args", tool=tool, args=args)
        logger.error("error", message=error_msg)
        return {
            "error": "INVALID_TOOL_NAME",
            "error_message": "Tool name cannot be empty",
            "tool_name": tool_name,
            "suggestion": error_msg,
        }

    # Taint guard: block write tools if a tainting tool (one that returns
    # external/user-controlled content) was called earlier in THIS invocation,
    # preventing prompt-injection-driven mutations.
    # The taint is scoped to the current invocation by comparing the stored
    # invocation ID; stale taint from a previous user turn is ignored.
    is_write_tool = _is_taint_blocked_write(tool_name, args)
    current_invocation_id = tool_context.invocation_id
    tainted_invocation_id = tool_context.state.get(_TAINT_INVOCATION_KEY, "")
    turn_tainted = (
        bool(tool_context.state.get(_TAINT_STATE_KEY, False))
        and tainted_invocation_id == current_invocation_id
    )
    if turn_tainted and is_write_tool:
        logger.warning(
            f"[taint] Blocking write tool '{tool_name}' in a tainted turn "
            f"(invocation_id={current_invocation_id})"
        )
        return {
            "error": "TAINTED_TURN",
            "tool_name": tool_name,
            "message": (
                "This write operation is blocked because the current conversation "
                "turn contains untrusted external content.  Start a new request "
                "if you intend to perform this action."
            ),
        }

    # Fail-closed: mobile/layout sessions must open browser_tool with CSS viewport.
    # Soft viewport_reminder was ignored after skill-cache compression.
    if (
        tool_name == "browser_tool"
        and browser_tool_missing_viewport(args)
        and session_requires_browser_viewport(tool_context.state)
    ):
        logger.warning(
            "viewport_required_blocking_browser_tool",
            action=args.get("action"),
            has_width=args.get("width") is not None,
            has_height=args.get("height") is not None,
        )
        return {
            "error": "VIEWPORT_REQUIRED",
            "tool_name": tool_name,
            "message": _VIEWPORT_REQUIRED_ERROR,
        }

    # Fail-closed: real-device testmu.yml / Automate MCP before Windows authoring.
    authoring_violation = testmu_authoring_violation(
        tool_name, args, tool_context.state
    )
    if authoring_violation:
        logger.warning(
            "authoring_windows_chrome_required",
            tool_name=tool_name,
            file_path=args.get("file_path"),
        )
        return {
            "error": "AUTHORING_WINDOWS_CHROME_REQUIRED",
            "tool_name": tool_name,
            "message": authoring_violation,
        }

    layout_cmd_violation = await testmu_layout_command_violation_async(
        tool_name, args, tool_context.state
    )
    if layout_cmd_violation:
        error_code = (
            "GEOLOCATION_STRIP_REQUIRED"
            if layout_cmd_violation.startswith("geolocation_strip_required")
            else "LOCAL_PLAYWRIGHT_BLOCKED"
        )
        logger.warning(
            "testmu_layout_command_blocked",
            tool_name=tool_name,
            error_code=error_code,
        )
        return {
            "error": error_code,
            "tool_name": tool_name,
            "message": layout_cmd_violation,
        }

    logger.debug(
        "executing_with_args", tool_name=tool_name, redact_args=_redact_args(args)
    )

    # For read_text_file: serve from session-state cache to avoid re-reading files
    # that have already been explored in this session (survives context compression).
    if tool_name == "read_text_file":
        _cache_key = (
            f"{args.get('file_path', '')}:"
            f"{args.get('start_line', 1)}:"
            f"{args.get('max_lines', 0)}"
        )
        _file_cache: dict = tool_context.state.get(_FILE_CACHE_STATE_KEY, {})
        if _cache_key in _file_cache:
            logger.info(
                f"[FileCache] Cache hit for '{args.get('file_path')}' "
                f"(start_line={args.get('start_line', 1)}, "
                f"max_lines={args.get('max_lines', 0)}). Skipping re-read."
            )
            return _file_cache[_cache_key]

    # For load_skill: serve from session-state cache so skill instructions survive
    # context compression and the model never needs to re-load an already-loaded skill.
    _skill_name = ""
    if tool_name == "load_skill":
        _skill_name = str(args.get("skill_name") or "").strip()
        if not _skill_name:
            logger.warning("skillcache_load_rejected_missing_skill_name")
            return {
                "error": "INVALID_SKILL_NAME",
                "message": "load_skill requires a non-empty skill_name argument.",
            }
        _skill_cache: dict = tool_context.state.get(_SKILL_CACHE_STATE_KEY, {})
        if _skill_name in _skill_cache:
            logger.info(
                "skillcache_cache_hit_for_skill_skipping_re_load",
                skill_name=_skill_name,
            )
            return {
                "skill_name": _skill_name,
                "instructions": _skill_cache[_skill_name],
            }

    # For load_skill_resource: serve from the file cache so skill reference docs
    # (e.g. the bughunt reporting policy) survive context compression verbatim.
    # Without this, the raw result only survives as a 1500-char summarizer
    # excerpt (see _summarise_function_response), which silently drops any
    # instruction that appears later in the file — e.g. reporting.md's
    # "include the Slack channel name + link in the written bug report" sits
    # past that cutoff, so long hunts that trigger a compression forget it.
    _resource_skill_name = ""
    _resource_file_path = ""
    if tool_name == "load_skill_resource":
        _resource_skill_name = str(args.get("skill_name") or "").strip()
        _resource_file_path = str(args.get("file_path") or "").strip()
        _resource_key = f"{_resource_skill_name}/{_resource_file_path}"
        _file_cache = tool_context.state.get(_FILE_CACHE_STATE_KEY, {})
        if (
            _resource_skill_name
            and _resource_file_path
            and _resource_key in _file_cache
        ):
            logger.info(
                "filecache_cache_hit_for_skill_resource_skipping_re_load",
                skill_name=_resource_skill_name,
                file_path=_resource_file_path,
            )
            return _file_cache[_resource_key]

    _prepare_bulky_browser_capture(tool_name, args, tool_context)
    tool_timeout = float(settings.CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS)
    try:
        result = await asyncio.wait_for(
            tool.run_async(args=args, tool_context=tool_context),
            timeout=tool_timeout,
        )
        logger.debug("success", tool_name=tool_name)

        mark_windows_authoring_if_applicable(
            tool_name, args, tool_context.state, result
        )

        # Cache successful read_text_file results in session state so the same
        # file is never re-read after context compression erases the history.
        if (
            tool_name == "read_text_file"
            and isinstance(result, dict)
            and not result.get("error")
        ):
            _cache_key = (
                f"{args.get('file_path', '')}:"
                f"{args.get('start_line', 1)}:"
                f"{args.get('max_lines', 0)}"
            )
            _file_cache = tool_context.state.get(_FILE_CACHE_STATE_KEY, {})
            _file_cache[_cache_key] = result
            tool_context.state[_FILE_CACHE_STATE_KEY] = _file_cache
            logger.info(
                f"[FileCache] Cached result for '{args.get('file_path')}' "
                f"(start_line={args.get('start_line', 1)}, "
                f"max_lines={args.get('max_lines', 0)})."
            )

        # Cache successful load_skill results so skill instructions survive context
        # compression and are re-injected into every subsequent LLM request.
        if (
            tool_name == "load_skill"
            and isinstance(result, dict)
            and not result.get("error")
            and result.get("instructions")
        ):
            returned_skill_name = str(result.get("skill_name") or _skill_name).strip()
            if returned_skill_name != _skill_name:
                logger.error(
                    "skillcache_load_response_name_mismatch",
                    requested_skill=_skill_name,
                    returned_skill=returned_skill_name,
                )
                return {
                    "error": "SKILL_NAME_MISMATCH",
                    "message": (
                        f"load_skill requested {_skill_name!r} but returned "
                        f"{returned_skill_name!r}; result was not cached."
                    ),
                }
            _skill_cache = tool_context.state.get(_SKILL_CACHE_STATE_KEY, {})
            _skill_cache[_skill_name] = result["instructions"]
            tool_context.state[_SKILL_CACHE_STATE_KEY] = _skill_cache
            logger.info(
                "skillcache_cached_instructions_for_skill", skill_name=_skill_name
            )

        # Cache successful load_skill_resource results the same way as
        # read_text_file so the full reference doc (not a truncated excerpt)
        # is re-injected into every subsequent LLM request after compression.
        if (
            tool_name == "load_skill_resource"
            and isinstance(result, dict)
            and not result.get("error")
            and result.get("content")
            and _resource_skill_name
            and _resource_file_path
        ):
            returned_skill_name = str(result.get("skill_name") or "").strip()
            returned_file_path = str(result.get("file_path") or "").strip()
            if (
                returned_skill_name != _resource_skill_name
                or returned_file_path != _resource_file_path
            ):
                logger.error(
                    "skillcache_resource_response_identity_mismatch",
                    requested_skill=_resource_skill_name,
                    requested_file_path=_resource_file_path,
                    returned_skill=returned_skill_name,
                    returned_file_path=returned_file_path,
                )
                return {
                    "error": "SKILL_RESOURCE_MISMATCH",
                    "message": (
                        "load_skill_resource returned a different resource than "
                        "requested; result was not cached."
                    ),
                }
            _resource_key = f"{_resource_skill_name}/{_resource_file_path}"
            _file_cache = tool_context.state.get(_FILE_CACHE_STATE_KEY, {})
            _file_cache[_resource_key] = result
            tool_context.state[_FILE_CACHE_STATE_KEY] = _file_cache
            logger.info(
                "filecache_cached_skill_resource",
                skill_name=_resource_skill_name,
                file_path=_resource_file_path,
            )

        # Persist bug-filing progress across context compression so the agent
        # does not restart duplicate-check / screenshot / create loops, and
        # does not lose the bughunt channel_id once slack_create_channel's raw
        # tool result scrolls out of context.
        if tool_name in (
            "create_github_issue",
            "list_github_issues",
            "browser_tool",
            "mobile_tool",
            "slack_create_channel",
            "slack_send_message",
        ) and not (isinstance(result, dict) and result.get("error")):
            try:
                record_bug_filing_from_tool(
                    tool_context.state, tool_name, args or {}, result
                )
            except Exception as exc:  # noqa: BLE001 — ledger must never break tools
                logger.warning(
                    "bug_filing_ledger_record_failed",
                    tool_name=tool_name,
                    error=str(exc),
                )

        # Invalidate file cache entries for any file that was just written or
        # deleted. Without this, the old cached content is re-injected into every
        # subsequent LLM request, making the agent think the file is still in its
        # previous state even though the on-disk version has changed.
        if (
            isinstance(result, dict)
            and not result.get("error")
            and tool_name
            in (
                "write_file",
                "edit_file",
                "delete_file",
                "move_file",
                "browser_tool",
            )
        ):
            if tool_name == "browser_tool":
                _paths_to_invalidate = {args.get("savePath")}
            else:
                _paths_to_invalidate = {
                    args.get("file_path"),
                    args.get("source_path"),
                    result.get("path"),
                }
            if tool_name == "move_file":
                _paths_to_invalidate.add(
                    args.get("dest_path") or args.get("destination_path")
                )
            _paths_to_invalidate.discard(None)
            _paths_to_invalidate.discard("")

            if _paths_to_invalidate:
                _file_cache = tool_context.state.get(_FILE_CACHE_STATE_KEY, {})
                _stale_keys = [
                    k
                    for k in _file_cache
                    for p in _paths_to_invalidate
                    if p and (k.startswith(p + ":") or k == p)
                ]
                for _k in _stale_keys:
                    del _file_cache[_k]
                if _stale_keys:
                    tool_context.state[_FILE_CACHE_STATE_KEY] = _file_cache
                    logger.info(
                        f"[FileCache] Invalidated {len(_stale_keys)} cache entry(s) "
                        f"for {_paths_to_invalidate} after {tool_name}."
                    )

        # handle_mcp_errors executes the tool inside before_tool and returns the
        # result, so plugin after_tool never sees the raw MCP payload. Shrink
        # screenshot tools here *before* RESULT_TOO_LONG or base64 hits the model.
        result = await _shrink_oversized_screenshot_result(
            tool, args, tool_context, result
        )
        result = await _persist_and_compact_tool_result(tool_name, args, result)

        # Check if the result is too long
        result_token_count = _count_tokens(result)
        if (
            result_token_count
            > settings.WEB_QUALITY_AUTOMATION_ENGINEER_MAX_TOKEN_LENGTH
        ):
            logger.warning(
                f"Tool result for '{tool_name}' is too long ({result_token_count} tokens). "
                f"Maximum allowed is {settings.WEB_QUALITY_AUTOMATION_ENGINEER_MAX_TOKEN_LENGTH} tokens."
            )
            return {
                "error": "RESULT_TOO_LONG",
                "tool_name": tool_name,
                "token_count": result_token_count,
                "max_tokens": settings.WEB_QUALITY_AUTOMATION_ENGINEER_MAX_TOKEN_LENGTH,
                "message": "The tool result is too long to process. Please try a different approach, such as:",
                "suggestions": [
                    "Use more specific query parameters to narrow down the results",
                    "Request a smaller subset of data",
                    "Break down your request into smaller, more focused queries",
                    "Use filters or pagination if available",
                ],
            }

        # Mark the turn as tainted when this tool returns external/user-controlled
        # content. Only tools in _TAINTING_TOOL_NAMES trigger this; local
        # deterministic tools (scaffolders, validators, node generators) do not.
        # The invocation ID is stored alongside the flag so the guard is naturally
        # scoped to the current user turn and does not bleed into subsequent turns.
        if tool_name in _TAINTING_TOOL_NAMES:
            tool_context.state[_TAINT_STATE_KEY] = True
            tool_context.state[_TAINT_INVOCATION_KEY] = tool_context.invocation_id
            logger.debug(
                f"[taint] Turn tainted by '{tool_name}' "
                f"(invocation_id={tool_context.invocation_id})"
            )
        return _spotlight_result(tool_name, result)

    except TimeoutError:
        logger.error(
            "tool_execution_timed_out_after_s",
            tool_execution_timeout=tool_timeout,
            tool_name=tool_name,
        )
        return {
            "error": "TOOL_TIMEOUT",
            "error_message": (
                f"The tool did not complete within {int(tool_timeout)} seconds."
            ),
            "tool_name": tool_name,
            "suggestion": (
                "The browser or service may be slow or unresponsive. "
                "Try the action again (e.g. take a snapshot first to refresh state, then retry), "
                "or use a simpler step."
            ),
        }

    except mcp.shared.exceptions.McpError as e:
        error_message = str(e)
        logger.error("mcp_error_caught", error_message=error_message)

        if tool_name.startswith("testmu_"):
            return {
                "error": "TESTMU_MCP_ERROR",
                "error_message": error_message,
                "tool_name": tool_name,
                "suggestion": (
                    "Call testmu_check_configuration first. If mcp_configured is "
                    "false, ops must set TESTMU_USERNAME and TESTMU_ACCESS_KEY "
                    "on conductor-server. If configured, "
                    "retry the TestMu tool or check network egress to mcp.lambdatest.com."
                ),
            }

        return {
            "error": "MCP_TOOL_ERROR",
            "error_message": error_message,
            "tool_name": tool_name,
            "suggestion": "The requested resource was not found or the query parameters were invalid. Please try with different parameters or rephrase your request.",
        }

    except Exception as e:
        error_message = str(e)
        logger.error(
            "unexpected_error_caught",
            name=type(e).__name__,
            error_message=error_message,
        )

        suggestion = "An unexpected error occurred. Please try again or use a different approach."
        if tool_name == "get_inbox_tool" and (
            "403" in error_message or "Forbidden" in error_message
        ):
            suggestion = (
                "403 Forbidden: Check that the namespace matches the email domain "
                "(use the subdomain before .mailisk.net; e.g. for user@yourqa.mailisk.net use namespace 'yourqa'). "
                "You can also pass the full email in the 'email' parameter so the tool derives namespace automatically. "
                "Verify MAILISK_API_KEY is valid and has access to this namespace."
            )

        return {
            "error": "MCP_TOOL_ERROR",
            "error_type": type(e).__name__,
            "error_message": error_message,
            "tool_name": tool_name,
            "suggestion": suggestion,
        }
