"""FunctionTools that restore the old TestMu MCP surface on TestMu.

TestMu's remote MCP covers HyperExecute YAML, automation logs, SmartUI, and
accessibility reports. It does not expose the setup/run/screenshot/RCA tools
the discovery playbook still calls. This module wraps TestMu REST +
``lambdatest.yml`` generation so those agent-facing tools keep working.
"""

from __future__ import annotations

import base64
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from src.config.settings import settings
from src.logging import get_logger
from src.tools.file_system_allowed_paths import write_file
from src.tools.testmu_yml_normalize import SDK_ACCESS_KEY_REF, SDK_USER_REF
from src.utils.command_line_allowed_paths import validate_path
from src.utils.routed_command import run_routed_command_blocking as run_routed_command

logger = get_logger(__name__)

_AUTOMATION_API = "https://api.lambdatest.com/automation/api/v1"
_MANUAL_API = "https://manual-api.lambdatest.com"
_ACCESSIBILITY_API = "https://api.lambdatest.com/accessibility/api/v1"
_HUB_SCREENSHOT = "https://mobile-hub.lambdatest.com/wd/hub/session/{sid}/screenshot"
_HTTP_TIMEOUT = 30.0
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_SAFE_SCALAR = re.compile(r"^[A-Za-z0-9 ._+-]+$")
_BUILD_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_MAX_URL_LEN = 2048
_MAX_LOG_CHARS = 12_000
_SPEC_GLOB = "*.spec.ts"
_PLAYWRIGHT_NODE_SDK = "@lambdatest/playwright-node-sdk"


def _install_playwright_sdk(project_path: str) -> dict[str, str] | None:
    """Install the clone-local Playwright Node SDK; leave @playwright/test alone."""
    result = run_routed_command(
        [
            "npm",
            "install",
            "--save-dev",
            "--save-exact",
            _PLAYWRIGHT_NODE_SDK,
        ],
        working_directory=project_path,
    )
    if result.returncode == 0:
        return None
    logger.warning(
        "testmu_playwright_sdk_install_failed",
        returncode=result.returncode,
        project_path=project_path,
    )
    return {
        "error": "testmu_sdk_install_failed",
        "message": (
            "Could not install the TestMu Playwright SDK in the project. "
            "Check the project package configuration and npm connectivity."
        ),
    }


def _creds_error() -> dict[str, str]:
    return {
        "error": "testmu_not_configured",
        "message": (
            "TestMu credentials are not configured. Ops must set "
            "TESTMU_USERNAME and TESTMU_ACCESS_KEY."
        ),
    }


def _auth() -> tuple[str, str] | None:
    if not settings.testmu_mcp_enabled:
        return None
    return (settings.testmu_username, settings.testmu_access_key)


def _request(
    method: str,
    url: str,
    *,
    json_body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> tuple[httpx.Response | None, dict[str, Any] | None]:
    """HTTP call with Basic auth. Errors are generic — never log secrets."""
    auth = _auth()
    if auth is None:
        return None, _creds_error()
    try:
        with httpx.Client(timeout=_HTTP_TIMEOUT, auth=auth) as client:
            response = client.request(method, url, json=json_body, params=params)
    except httpx.TimeoutException:
        return None, {
            "error": "timeout",
            "message": f"TestMu API timed out after {_HTTP_TIMEOUT:.0f}s.",
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("testmu_compat_request_failed", error=str(exc))
        return None, {
            "error": "request_failed",
            "message": "TestMu API request failed.",
        }
    if response.status_code >= 400:
        logger.warning(
            "testmu_compat_http_error",
            status=response.status_code,
        )
        return None, {
            "error": "http_error",
            "message": f"TestMu API failed (HTTP {response.status_code}).",
        }
    return response, None


def _as_devices(devices: Any) -> list[dict[str, Any]]:
    if devices is None or devices == "":
        return []
    if isinstance(devices, str):
        try:
            parsed = json.loads(devices)
        except json.JSONDecodeError:
            return []
        devices = parsed
    if isinstance(devices, dict):
        return [devices]
    if isinstance(devices, list):
        return [item for item in devices if isinstance(item, dict)]
    return []


def _safe_scalar(value: Any, fallback: str = "") -> str:
    text = str(value or "").strip().strip("\"'")
    if not text:
        return fallback
    if not _SAFE_SCALAR.fullmatch(text):
        return fallback
    return text


def _platform_block(device: dict[str, Any]) -> list[str]:
    """Render one lambdatest.yml platforms entry (unquoted mobile scalars)."""
    platform = _safe_scalar(
        device.get("platform") or device.get("os") or "", ""
    ).lower()
    device_name = _safe_scalar(
        device.get("deviceName") or device.get("device") or "", ""
    )
    os_version = _safe_scalar(
        device.get("osVersion")
        or device.get("platformVersion")
        or device.get("os_version")
        or "",
        "",
    )
    browser = _safe_scalar(device.get("browser") or device.get("browserName") or "", "")
    browser_version = _safe_scalar(device.get("browserVersion") or "latest", "latest")

    is_ios = (
        platform in {"ios", "iphone", "ipad"}
        or "iphone" in device_name.lower()
        or "ipad" in device_name.lower()
    )
    is_android = platform == "android" or (
        bool(device_name)
        and not is_ios
        and platform not in {"windows", "macos", "os x"}
    )
    if device_name and (is_ios or is_android or platform in {"ios", "android"}):
        plat = "ios" if is_ios else "android"
        browser_name = browser or ("pw-webkit" if plat == "ios" else "chrome")
        lines = [
            f"  - platform: {plat}",
            f"    browserName: {browser_name}",
        ]
        if device_name:
            lines.append(f"    deviceName: {device_name}")
        if os_version:
            lines.append(f"    platformVersion: {os_version}")
        lines.append("    isRealMobile: true")
        return lines

    if "mac" in platform or "os x" in platform or "sequoia" in platform:
        os_label = "macOS Sequoia"
    else:
        win_ver = os_version or "11"
        os_label = f"Windows {win_ver}"
    browser_name = browser or "chrome"
    return [
        f"  - platform: {os_label}",
        f"    browserName: {browser_name}",
        f"    browserVersion: {browser_version}",
    ]


def _render_lambdatest_yml(
    project_name: str,
    devices: list[dict[str, Any]],
    *,
    build_name: str,
) -> str:
    idle = settings.TESTMU_IDLE_TIMEOUT or 300
    blocks: list[str] = []
    for device in devices or [
        {
            "platform": "windows",
            "osVersion": "11",
            "browser": "chrome",
            "browserVersion": "latest",
        }
    ]:
        blocks.extend(_platform_block(device))
    name = _safe_scalar(project_name, "your-org-layout")
    build = _safe_scalar(build_name, name)
    return (
        "# Credentials via ${LT_USERNAME} / ${LT_ACCESS_KEY} — executor sets LT_* from TESTMU_*.\n"
        f"{SDK_USER_REF}\n"
        f"{SDK_ACCESS_KEY_REF}\n"
        f"projectName: {name}\n"
        f"build: {build}\n"
        "framework: playwright\n"
        "parallelsPerPlatform: 1\n"
        f"idleTimeout: {idle}\n"
        "network: false\n"
        "console: false\n"
        "video: true\n"
        "visual: true\n"
        "commandLog: true\n"
        "autoHeal: true\n"
        "playwrightConfigOptions:\n"
        "  testDir: playwright/tests\n"
        "platforms:\n" + "\n".join(blocks) + "\n"
    )


def _write_yml(project_path: str, content: str) -> dict[str, Any]:
    root = (project_path or "").strip()
    if not root:
        return {
            "error": "missing_project_path",
            "message": "project_path is required (absolute clone path).",
        }
    yml_path = str(Path(root) / "lambdatest.yml")
    return write_file(yml_path, content)


def _parse_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except Exception:  # noqa: BLE001
        return None


def testmu_setupTestMuAutomateTests(
    projectName: str,
    project_path: str,
    detectedLanguage: str = "nodejs",
    detectedBrowserAutomationFramework: str = "playwright",
    detectedTestingFramework: str = "playwright",
    devices: str | dict[str, Any] | list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Write lambdatest.yml for Playwright Web Automate (TestMu setup equivalent).

    Author on Windows Chrome first. Final real-device platforms go in a later
    write after authoring. TestMu credentials and their LambdaTest SDK aliases
    are injected by code-executor; pass only BASE_URL via env_vars.
    """
    if detectedLanguage.strip().lower() not in {
        "",
        "nodejs",
        "javascript",
        "typescript",
    }:
        return {
            "error": "unsupported_language",
            "message": "Playwright Automate on TestMu is nodejs only.",
        }
    if "playwright" not in detectedBrowserAutomationFramework.strip().lower():
        return {
            "error": "unsupported_framework",
            "message": "Use playwright for Web Automate. Native apps: testmu_setupTestMuAppAutomateTests.",
        }
    _ = detectedTestingFramework
    root = (project_path or "").strip()
    if not root:
        return {
            "error": "missing_project_path",
            "message": "project_path is required (absolute clone path).",
        }
    install_error = _install_playwright_sdk(root)
    if install_error:
        return install_error
    parsed = _as_devices(devices)
    yml = _render_lambdatest_yml(projectName, parsed, build_name=projectName)
    written = _write_yml(root, yml)
    if written.get("error"):
        return written
    return {
        "status": "ok",
        "yml_path": str(Path(root) / "lambdatest.yml"),
        "projectName": _safe_scalar(projectName, "your-org-layout"),
        "installed": [_PLAYWRIGHT_NODE_SDK],
        "next_run": (
            "node_modules/.bin/playwright-node-sdk playwright test "
            "playwright/tests/<module>/ --workers=1 --retries=0"
        ),
        "env_vars": ["BASE_URL"],
        "message": (
            "Installed the TestMu Playwright SDK locally and wrote lambdatest.yml "
            "with user/accessKey env interpolations. "
            "Code-executor sets LT_USERNAME/LT_ACCESS_KEY from TESTMU_*; "
            "do not inspect, pass, or write literal secrets. "
            "Author/heal on Windows Chrome, then rewrite platforms for each "
            "real device (isRealMobile: true) and re-run the SDK."
        ),
    }


def testmu_setupTestMuAppAutomateTests(
    project: str,
    appPath: str,
    detectedFramework: str = "appium",
    detectedLanguage: str = "nodejs",
    detectedTestingFramework: str = "mocha",
    devices: str | dict[str, Any] | list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Prepare native App Automate (equivalent of setupTestMuAppAutomateTests)."""
    _ = (detectedLanguage, detectedTestingFramework)
    app = (appPath or "").strip()
    if not app:
        return {
            "error": "missing_appPath",
            "message": "appPath is the TestMu custom id or lt:// hash of the app under test.",
        }
    parsed = _as_devices(devices)
    framework = (detectedFramework or "appium").strip().lower()
    if framework in {"espresso", "xcui", "xcuitest"}:
        return {
            "status": "ok",
            "project": project,
            "appPath": app,
            "devices": parsed,
            "next": (
                "Call testmu_runAppTestsOnTestMu with app, testSuite, "
                "framework, and devices."
            ),
        }
    return {
        "status": "ok",
        "project": project,
        "appPath": app,
        "devices": parsed,
        "next": (
            "Start an interactive session with mobile_tool "
            f"(project={project!s}, appPath={app}). "
            "Screenshot: testmu_takeAppScreenshot with the Appium session id. "
            "Upload a new binary first with testmu_upload_app if needed."
        ),
    }


def testmu_runAppTestsOnTestMu(
    app: str,
    testSuite: str,
    devices: str | dict[str, Any] | list[dict[str, Any]] | None,
    framework: str = "espresso",
    build: str = "app-suite",
    idleTimeout: int | None = None,
) -> dict[str, Any]:
    """Run an Espresso or XCUITest suite on TestMu real devices."""
    app_id = (app or "").strip()
    suite_id = (testSuite or "").strip()
    if not app_id or not suite_id:
        return {
            "error": "missing_ids",
            "message": "app and testSuite are required (lt:// or custom id).",
        }
    parsed = _as_devices(devices)
    device_names: list[str] = []
    for item in parsed:
        name = _safe_scalar(item.get("deviceName") or item.get("device") or "", "")
        ver = _safe_scalar(
            item.get("osVersion") or item.get("platformVersion") or "", ""
        )
        if name and ver:
            device_names.append(f"{name}-{ver}")
        elif name:
            device_names.append(name)
    if not device_names:
        raw = devices
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError:
                raw = []
        raw_list = raw if isinstance(raw, list) else []
        device_names = [
            _safe_scalar(item, "")
            for item in raw_list
            if isinstance(item, str) and _safe_scalar(item, "")
        ]
    if not device_names:
        return {
            "error": "missing_devices",
            "message": "devices must list {deviceName, osVersion} or 'Name-OS' strings.",
        }
    kind = (framework or "espresso").strip().lower()
    path = "xcui" if kind in {"xcui", "xcuitest", "xcuit"} else "espresso"
    idle = (
        idleTimeout
        if idleTimeout is not None
        else (settings.TESTMU_IDLE_TIMEOUT or 150)
    )
    body = {
        "app": app_id,
        "testSuite": suite_id,
        "device": device_names,
        "queueTimeout": 10800,
        "idleTimeout": idle,
        "deviceLog": True,
        "network": False,
        "build": _safe_scalar(build, "app-suite"),
    }
    response, error = _request(
        "POST",
        f"{_MANUAL_API}/framework/v1/{path}/build",
        json_body=body,
    )
    if error:
        return error
    assert response is not None  # nosec
    payload = _parse_json(response)
    return {"status": "ok", "framework": path, "result": payload}


def testmu_takeAppScreenshot(session_id: str) -> dict[str, Any]:
    """Capture the current App Automate hub screenshot (takeAppScreenshot)."""
    sid = (session_id or "").strip()
    if not _SESSION_ID_RE.fullmatch(sid):
        return {
            "error": "invalid_session_id",
            "message": "session_id must be 8–128 letters, digits, underscores, or hyphens.",
        }
    response, error = _request("GET", _HUB_SCREENSHOT.format(sid=sid))
    if error:
        return error
    assert response is not None  # nosec
    raw = response.content or b""
    b64: str | None = None
    if raw.startswith(b"\x89PNG") or raw.startswith(b"\xff\xd8"):
        b64 = base64.b64encode(raw).decode("ascii")
        mime = "image/jpeg" if raw.startswith(b"\xff\xd8") else "image/png"
    else:
        payload = _parse_json(response)
        value = payload.get("value") if isinstance(payload, dict) else payload
        if isinstance(value, str):
            b64 = value
        elif isinstance(value, dict) and isinstance(value.get("screenshot"), str):
            b64 = value["screenshot"]
        mime = "image/png"
    if not b64:
        return {
            "error": "empty_screenshot",
            "message": "Hub screenshot returned no image data.",
        }
    if b64.startswith("data:") and "," in b64:
        b64 = b64.split(",", 1)[1]
    return {
        "content": [
            {"type": "image", "data": b64, "mimeType": mime},
        ]
    }


def _screenshots_from_zip(blob: bytes, cap: int | None) -> list[dict[str, str]]:
    blocks: list[dict[str, str]] = []
    try:
        archive = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile:
        return blocks
    for name in archive.namelist():
        if cap is not None and len(blocks) >= cap:
            break
        data = archive.read(name)
        if data.startswith(b"\xff\xd8"):
            mime = "image/jpeg"
        elif data.startswith(b"\x89PNG"):
            mime = "image/png"
        else:
            continue
        blocks.append(
            {
                "type": "image",
                "data": base64.b64encode(data).decode("ascii"),
                "mimeType": mime,
            }
        )
    return blocks


def testmu_fetchAutomationScreenshots(session_id: str) -> dict[str, Any]:
    """Fetch step screenshots for a Web Automate session."""
    sid = (session_id or "").strip()
    if not _SESSION_ID_RE.fullmatch(sid):
        return {
            "error": "invalid_session_id",
            "message": "session_id must be 8–128 letters, digits, underscores, or hyphens.",
        }
    response, error = _request("GET", f"{_AUTOMATION_API}/sessions/{sid}/screenshots")
    if error:
        return error
    assert response is not None  # nosec
    cap = settings.TESTMU_SLACK_MAX_SCREENSHOTS
    content_type = (response.headers.get("content-type") or "").lower()
    raw = response.content or b""
    blocks: list[dict[str, str]] = []
    if "zip" in content_type or raw[:2] == b"PK":
        blocks = _screenshots_from_zip(raw, cap)
    else:
        payload = _parse_json(response)
        urls: list[str] = []
        if isinstance(payload, dict):
            screenshots = payload.get("screenshots") or payload.get("data") or []
            if isinstance(screenshots, list):
                for item in screenshots:
                    if isinstance(item, str):
                        urls.append(item)
                    elif isinstance(item, dict):
                        url = item.get("url") or item.get("screenshot")
                        if isinstance(url, str):
                            urls.append(url)
        if cap is not None:
            urls = urls[: max(0, cap)]
        blocks = [{"type": "text", "text": url} for url in urls]
    if not blocks:
        return {
            "content": [
                {
                    "type": "text",
                    "text": "No screenshots found for this session.",
                }
            ]
        }
    return {"content": blocks}


def testmu_listBuildId(limit: int = 10) -> dict[str, Any]:
    """List recent Automate builds."""
    size = min(max(int(limit), 1), 50)
    response, error = _request(
        "GET", f"{_AUTOMATION_API}/builds", params={"limit": size}
    )
    if error:
        return error
    assert response is not None  # nosec
    return {"builds": _parse_json(response)}


def testmu_getBuildId() -> dict[str, Any]:
    """Return the most recent Automate build id."""
    listed = testmu_listBuildId(limit=1)
    if listed.get("error"):
        return listed
    builds = listed.get("builds")
    data = builds.get("data") if isinstance(builds, dict) else builds
    if isinstance(data, list) and data:
        first = data[0]
        if isinstance(first, dict):
            build_id = first.get("build_id") or first.get("id") or first.get("buildId")
            return {"build_id": build_id, "build": first}
    return {"builds": builds}


def testmu_listTestIds(build_id: str) -> dict[str, Any]:
    """List session/test ids for a build."""
    bid = (build_id or "").strip()
    if not _BUILD_ID_RE.fullmatch(bid):
        return {
            "error": "invalid_build_id",
            "message": "build_id must be 1–128 letters, digits, dots, underscores, or hyphens.",
        }
    response, error = _request(
        "GET",
        f"{_AUTOMATION_API}/sessions",
        params={"build_id": bid, "limit": 50},
    )
    if error:
        return error
    assert response is not None  # nosec
    return {"sessions": _parse_json(response)}


def _session_payload(session_id: str) -> dict[str, Any]:
    sid = (session_id or "").strip()
    if not _SESSION_ID_RE.fullmatch(sid):
        return {
            "error": "invalid_session_id",
            "message": "session_id must be 8–128 letters, digits, underscores, or hyphens.",
        }
    response, error = _request("GET", f"{_AUTOMATION_API}/sessions/{sid}")
    if error:
        return error
    assert response is not None  # nosec
    return {"session": _parse_json(response), "session_id": sid}


def testmu_fetchBuildInsights(session_id: str) -> dict[str, Any]:
    """Session status, duration, and dashboard metadata."""
    return _session_payload(session_id)


def _session_log(session_id: str, log_type: str) -> dict[str, Any]:
    sid = (session_id or "").strip()
    if not _SESSION_ID_RE.fullmatch(sid):
        return {
            "error": "invalid_session_id",
            "message": "session_id must be 8–128 letters, digits, underscores, or hyphens.",
        }
    response, error = _request(
        "GET",
        f"{_AUTOMATION_API}/sessions/{sid}/log",
        params={"log_type": log_type},
    )
    if error:
        return error
    assert response is not None  # nosec
    text = response.text or ""
    if len(text) > _MAX_LOG_CHARS:
        text = (
            text[:_MAX_LOG_CHARS] + f"\n… truncated ({len(response.text)} chars total)"
        )
    return {"session_id": sid, "log_type": log_type, "log": text}


def testmu_getFailureLogs(session_id: str) -> dict[str, Any]:
    """Command + selenium logs for a failed Automate session."""
    command = _session_log(session_id, "command")
    selenium = _session_log(session_id, "selenium")
    if command.get("error") and selenium.get("error"):
        return command
    return {
        "session_id": (session_id or "").strip(),
        "command": command.get("log"),
        "selenium": selenium.get("log"),
        "command_error": command.get("error"),
        "selenium_error": selenium.get("error"),
    }


def testmu_fetchRCA(session_id: str) -> dict[str, Any]:
    """Exception plus failure logs (root-cause bundle)."""
    sid = (session_id or "").strip()
    if not _SESSION_ID_RE.fullmatch(sid):
        return {
            "error": "invalid_session_id",
            "message": "session_id must be 8–128 letters, digits, underscores, or hyphens.",
        }
    exc_resp, exc_err = _request("GET", f"{_AUTOMATION_API}/sessions/{sid}/exception")
    exception: Any = None
    if exc_resp is not None:
        exception = _parse_json(exc_resp) or exc_resp.text
    logs = testmu_getFailureLogs(sid)
    insights = _session_payload(sid)
    return {
        "session_id": sid,
        "exception": exception,
        "exception_error": None
        if exc_resp is not None
        else (exc_err or {}).get("message"),
        "logs": logs,
        "session": insights.get("session"),
    }


def testmu_fetchSelfHealedSelectors(session_id: str) -> dict[str, Any]:
    """Return auto-heal metadata from a session, if TestMu recorded any."""
    insights = _session_payload(session_id)
    if insights.get("error"):
        return insights
    session = insights.get("session")
    healed: Any = None
    if isinstance(session, dict):
        for key in ("autoHeal", "auto_heal", "healedSelectors", "selfHealedSelectors"):
            if key in session:
                healed = session[key]
                break
        data = session.get("data")
        if healed is None and isinstance(data, dict):
            healed = (
                data.get("autoHeal")
                or data.get("healedSelectors")
                or data.get("selfHealedSelectors")
            )
    return {
        "session_id": insights.get("session_id"),
        "healed": healed,
        "message": (
            "No healed-selector payload on this session. Enable autoHeal: true "
            "in lambdatest.yml (setup already writes it) and re-run. "
            "Then use testmu_prepareSelfHealingPlan with failure logs."
        )
        if healed in (None, {}, [])
        else "Healed selectors from TestMu autoHeal.",
    }


def testmu_prepareSelfHealingPlan(session_id: str) -> dict[str, Any]:
    """Combine RCA + healed selectors into a locator-fix plan."""
    rca = testmu_fetchRCA(session_id)
    if rca.get("error"):
        return rca
    healed = testmu_fetchSelfHealedSelectors(session_id)
    return {
        "session_id": (session_id or "").strip(),
        "plan": (
            "1. Prefer healed selectors from TestMu autoHeal when present.\n"
            "2. Otherwise heal locators on Windows Chrome Automate "
            "(phone CSS viewport), not on the real device.\n"
            "3. Re-run node_modules/.bin/playwright-node-sdk on Windows Chrome, then the "
            "named real device.\n"
            "4. Keep autoHeal: true in lambdatest.yml."
        ),
        "healed": healed.get("healed"),
        "exception": rca.get("exception"),
        "logs": rca.get("logs"),
    }


def _valid_scan_url(url: str) -> str | None:
    raw = (url or "").strip()
    if not raw or len(raw) > _MAX_URL_LEN:
        return None
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    if parsed.username or parsed.password:
        return None
    return raw


def testmu_startAccessibilityScan(
    url: str,
    wcagVersion: str = "wcag21aa",
) -> dict[str, Any]:
    """Start a WCAG scan for a public URL (TestMu startAccessibilityScan)."""
    target = _valid_scan_url(url)
    if target is None:
        return {
            "error": "invalid_url",
            "message": "url must be an http(s) URL without embedded credentials.",
        }
    wcag = _safe_scalar(wcagVersion, "wcag21aa") or "wcag21aa"
    response, error = _request(
        "POST",
        f"{_ACCESSIBILITY_API}/url-scan",
        json_body={"url": target, "wcagVersion": wcag},
    )
    if error:
        error["fallback"] = (
            "If this endpoint is unavailable, call testmu_getAccessibilityReport "
            "with the same URL (TestMu MCP accessibility tool)."
        )
        error["url"] = target
        return error
    assert response is not None  # nosec
    return {"status": "ok", "url": target, "result": _parse_json(response)}


def testmu_fetchAccessibilityIssues(scan_id: str) -> dict[str, Any]:
    """Fetch issues for a completed accessibility scan."""
    sid = _safe_scalar(scan_id, "")
    if not sid:
        return {
            "error": "invalid_scan_id",
            "message": "scan_id is required. Prefer testmu_getAccessibilityScanIssues MCP if set.",
        }
    response, error = _request("GET", f"{_ACCESSIBILITY_API}/scan/{sid}")
    if error:
        error["fallback"] = (
            "Call testmu_getAccessibilityScanIssues or testmu_getAccessibilityReport."
        )
        return error
    assert response is not None  # nosec
    return {"scan_id": sid, "result": _parse_json(response)}


def testmu_listTestFiles(project_path: str) -> dict[str, Any]:
    """List Playwright specs under the clone (Percy listTestFiles equivalent)."""
    root = (project_path or "").strip()
    tests_dir = str(Path(root) / "playwright" / "tests")
    if not root or not validate_path(tests_dir):
        return {
            "error": "invalid_path",
            "message": "project_path must be an allowed clone directory.",
        }
    base = Path(tests_dir)
    files = sorted(str(path) for path in base.rglob(_SPEC_GLOB) if path.is_file())
    return {"files": files[:200], "testDir": tests_dir}


def testmu_addPercySnapshotCommands(snapshot_name: str = "snapshot") -> dict[str, Any]:
    """Return SmartUI snapshot snippet (Percy addPercySnapshotCommands equivalent)."""
    name = _safe_scalar(snapshot_name, "snapshot") or "snapshot"
    return {
        "install": "npm install --save-dev @lambdatest/playwright-driver",
        "snippet": (
            'import { smartuiSnapshot } from "@lambdatest/playwright-driver";\n'
            f'await smartuiSnapshot(page, "{name}");\n'
        ),
        "message": (
            "Insert the snippet after the page is in the state to compare. "
            "Analyze diffs with testmu_analyzeSmartUIRun / "
            "testmu_getSmartUIScreenshotInfo (SmartUI is the Percy replacement)."
        ),
    }


def testmu_runPercyScan(project_path: str = "") -> dict[str, Any]:
    """Point the agent at a SmartUI-enabled SDK run (Percy runPercyScan)."""
    _ = project_path
    return {
        "status": "ok",
        "run": (
            "node_modules/.bin/playwright-node-sdk playwright test "
            "playwright/tests/<module>/ --workers=1 --retries=0"
        ),
        "env_vars": ["BASE_URL"],
        "message": (
            "Code-executor injects TestMu credentials. "
            "lambdatest.yml already sets visual: true (step screenshots). "
            "Add smartuiSnapshot calls, run the SDK, then "
            "testmu_analyzeSmartUIRun with the comparison id. "
            "Session shots: testmu_fetchAutomationScreenshots."
        ),
    }


def testmu_fetchPercyChanges(comparisonId: str = "") -> dict[str, Any]:
    """Route visual diffs to SmartUI MCP (Percy fetchPercyChanges)."""
    cid = _safe_scalar(comparisonId, "")
    return {
        "comparisonId": cid or None,
        "next": "testmu_analyzeSmartUIRun"
        + (f" comparisonId={cid}" if cid else " with the SmartUI comparison id"),
        "also": [
            "testmu_summarizeSmartUIPixelDiff",
            "testmu_getSmartUIScreenshotInfo",
        ],
    }


def testmu_managePercyBuildApproval(
    comparisonId: str = "", action: str = "status"
) -> dict[str, Any]:
    """SmartUI approvals live on the dashboard (Percy managePercyBuildApproval)."""
    _ = action
    cid = _safe_scalar(comparisonId, "")
    return {
        "comparisonId": cid or None,
        "message": (
            "Approve or reject SmartUI diffs at https://smartui.lambdatest.com/ "
            "(or the comparison in the TestMu dashboard). "
            "MCP analyzeSmartUIRun summarizes the run; it does not approve."
        ),
    }


# Sync callables for tool_manager offload. Names are the ADK tool names.
TESTMU_COMPAT_TOOLS: tuple[Any, ...] = (
    testmu_setupTestMuAutomateTests,
    testmu_setupTestMuAppAutomateTests,
    testmu_runAppTestsOnTestMu,
    testmu_takeAppScreenshot,
    testmu_fetchAutomationScreenshots,
    testmu_getBuildId,
    testmu_listBuildId,
    testmu_listTestIds,
    testmu_fetchBuildInsights,
    testmu_fetchRCA,
    testmu_getFailureLogs,
    testmu_fetchSelfHealedSelectors,
    testmu_prepareSelfHealingPlan,
    testmu_startAccessibilityScan,
    testmu_fetchAccessibilityIssues,
    testmu_listTestFiles,
    testmu_addPercySnapshotCommands,
    testmu_runPercyScan,
    testmu_fetchPercyChanges,
    testmu_managePercyBuildApproval,
)
