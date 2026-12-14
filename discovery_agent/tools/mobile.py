"""TestMu real-device Appium control for discovery_agent.

One ``mobile_tool`` with an ``action`` parameter.
Talks to the Appium hub from the ADK server (not the code-executor) so screenshots
land under ``BROWSER_MEDIA_PATH``. Typed actions only; no generic HTTP / curl.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Literal, get_args
from urllib.parse import quote, urlencode, urlparse

import httpx

from src.config.settings import settings
from src.logging import get_logger

from .hub_screenshot import hub_screenshot

logger = get_logger(__name__)

MobileAction = Literal[
    "start",
    "alive",
    "look",
    "source",
    "find",
    "tap",
    "type",
    "replace",
    "keycode",
    "swipe",
    "screenshot",
    "activate",
    "end",
]
MOBILE_TOOL_ACTIONS: tuple[str, ...] = get_args(MobileAction)

# Android KeyEvent codes used for OTP / nav fallback (UiAutomator2 press_keycode).
_KEYCODE_BY_NAME: dict[str, int] = {
    "0": 7,
    "1": 8,
    "2": 9,
    "3": 10,
    "4": 11,
    "5": 12,
    "6": 13,
    "7": 14,
    "8": 15,
    "9": 16,
    "DEL": 67,
    "ENTER": 66,
    "BACK": 4,
    "HOME": 3,
    "TAB": 61,
    "SPACE": 62,
}
_KEYCODE_MAX = 288  # Android KeyEvent upper bound we accept
_KEYCODE_TEXT_MAX = 32

_HUB = "https://mobile-hub.lambdatest.com/wd/hub"
_HUB_HOST = "mobile-hub.lambdatest.com"
_API_HOST = "manual-api.lambdatest.com"
_MEDIA_API_HOST = "api.lambdatest.com"
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_CUSTOM_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_ELEMENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_MEDIA_ID_RE = re.compile(r"^lt://MEDIA[A-Za-z0-9]{8,64}$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9._ -]{1,80}$")
_GEO_CODE_RE = re.compile(r"^[A-Za-z]{2}(?:/[A-Za-z0-9]{1,4})?$")
_HTTP_TIMEOUT_SECONDS = 60.0
_START_TIMEOUT_SECONDS = 180.0
_SOURCE_MAX_CHARS = 80_000
_TEXT_MAX_CHARS = 500
_SESSION_KEY = "_mobile_session_id"
_PLATFORM_KEY = "_mobile_platform"
_PACKAGE_KEY = "_mobile_package"
_W3C_ELEMENT = "element-6066-11e4-a52e-4f735466cecf"
_FIND_USING = frozenset(
    {
        "accessibility id",
        "id",
        "xpath",
        "class name",
        "name",
        "-android uiautomator",
        "-ios predicate string",
        "-ios class chain",
    }
)
_APP_ALIASES = {
    "your-app": "com.your-org.app",
    "com.your-org.app": "com.your-org.app",
    "secondary": "com.your-org.secondary",
    "com.your-org.secondary": "com.your-org.secondary",
}
_DEFAULT_DEVICE = {
    "android": ("Vivo Y22", "12"),
    "ios": ("iPhone 17", "26"),
}


def _app_row(app_id: str, platform: str) -> dict[str, str]:
    if app_id == "com.your-org.app":
        custom = (
            settings.MOBILE_TOOL_ANDROID_APP
            if platform == "android"
            else settings.MOBILE_TOOL_IOS_APP
        )
        return {
            "package": "com.your-org.app",
            "custom_id": custom,
            "project": "your-org-mobile-app",
        }
    custom = (
        settings.MOBILE_TOOL_SECONDARY_ANDROID_APP
        if platform == "android"
        else settings.MOBILE_TOOL_SECONDARY_IOS_APP
    )
    return {
        "package": "com.your-org.secondary",
        "custom_id": custom,
        "project": "your-org-secondary-app",
    }


def _state(tool_context: Any) -> Any:
    state = getattr(tool_context, "state", None)
    if state is None:
        tool_context.state = {}
        return tool_context.state
    return state


def _state_get(tool_context: Any, key: str) -> str:
    state = _state(tool_context)
    getter = getattr(state, "get", None)
    if callable(getter):
        return str(getter(key) or "").strip()
    try:
        return str(state[key] or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _state_set(tool_context: Any, key: str, value: str) -> None:
    state = _state(tool_context)
    try:
        state[key] = value
    except Exception:  # noqa: BLE001
        logger.warning("mobile_tool_state_set_failed", key=key)


def _state_pop(tool_context: Any, key: str) -> None:
    state = _state(tool_context)
    pop = getattr(state, "pop", None)
    if callable(pop):
        pop(key, None)
        return
    try:
        del state[key]
    except Exception:  # noqa: BLE001
        return


def _err(code: str, message: str) -> dict[str, str]:
    return {"error": code, "message": message}


def _ok(text: str) -> dict[str, str]:
    return {"result": text if text.endswith("\n") else text + "\n"}


def _auth() -> tuple[str, str] | None:
    user = settings.TESTMU_USERNAME.strip()
    key = settings.TESTMU_ACCESS_KEY.strip()
    if not user or not key:
        return None
    return user, key


def _assert_url(url: str, host: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != host:
        raise ValueError("refusing non-allowlisted URL")
    return url


def _hub_url(path: str) -> str:
    if not path.startswith("/"):
        raise ValueError("hub path must be absolute")
    return _assert_url(f"{_HUB}{path}", _HUB_HOST)


def _api_app_by_custom_id_url(custom_id: str) -> str:
    if not _CUSTOM_ID_RE.fullmatch(custom_id):
        raise ValueError("invalid custom_id")
    path_id = quote(custom_id, safe="")
    query = urlencode({"metadataPresent": "false"})
    return _assert_url(
        f"https://{_API_HOST}/app/custom_id/{path_id}?{query}",
        _API_HOST,
    )


def _api_list_media_url(custom_id: str) -> str:
    if not _CUSTOM_ID_RE.fullmatch(custom_id):
        raise ValueError("invalid custom_id")
    query = urlencode({"custom_id": custom_id})
    return _assert_url(
        f"https://{_MEDIA_API_HOST}/mfs/v1.0/media/list?{query}",
        _MEDIA_API_HOST,
    )


def _session_id(tool_context: Any, params: dict[str, Any]) -> str | dict[str, str]:
    sid = str(params.get("session_id") or "").strip() or _state_get(
        tool_context, _SESSION_KEY
    )
    if not _SESSION_ID_RE.fullmatch(sid):
        return _err(
            "no_session",
            "No live session. Call action=start first (or pass a valid session_id).",
        )
    return sid


def _element_id(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    raw = value.get("ELEMENT") or value.get(_W3C_ELEMENT)
    if isinstance(raw, str) and _ELEMENT_ID_RE.fullmatch(raw):
        return raw
    return None


def _pick_app_url(
    payload: Any, custom_id: str | None = None, platform: str | None = None
) -> str | None:
    """Extract a TestMu ``lt://`` app URL from GET /app/custom_id/{id}.

    Filters by custom_id (and platform ``type`` when present), then returns
    ``lt://{app_id}``.
    """
    rows: list[Any]
    if isinstance(payload, dict):
        # TestMu: {"data": [...]}
        inner = payload.get("data") or payload.get("value")
        rows = inner if isinstance(inner, list) else [payload]
    elif isinstance(payload, list):
        rows = payload
    else:
        return None
    for row in rows:
        if not isinstance(row, dict):
            continue
        if custom_id and str(row.get("custom_id") or "").strip() != custom_id:
            continue
        row_type = str(row.get("type") or "").strip().lower()
        if platform and row_type in ("android", "ios") and row_type != platform:
            continue
        app_id = row.get("app_id")
        if isinstance(app_id, str) and app_id.startswith("APP") and len(app_id) < 200:
            return f"lt://{app_id}"
    return None


def _as_media_url(raw: str) -> str | None:
    value = raw.strip()
    if _MEDIA_ID_RE.fullmatch(value):
        return value
    if value.startswith("MEDIA") and _MEDIA_ID_RE.fullmatch(f"lt://{value}"):
        return f"lt://{value}"
    return None


def _pick_media_url(payload: Any, custom_id: str | None = None) -> str | None:
    """Resolve ``lt://MEDIA…`` from the media list API. Do not use the CDN path."""
    rows: list[Any]
    if isinstance(payload, dict):
        inner = payload.get("data") or payload.get("value")
        rows = inner if isinstance(inner, list) else [payload]
    elif isinstance(payload, list):
        rows = payload
    else:
        return None
    for row in rows:
        if not isinstance(row, dict):
            continue
        if custom_id and str(row.get("custom_id") or "").strip() != custom_id:
            continue
        media_id = str(row.get("media_id") or "").strip()
        found = _as_media_url(media_id)
        if found:
            return found
    return None


def _caller_media_ids(params: dict[str, Any]) -> list[str] | dict[str, str]:
    media_ids = params.get("media_ids") or []
    if isinstance(media_ids, str):
        media_ids = [m.strip() for m in media_ids.split(",") if m.strip()]
    if not isinstance(media_ids, list):
        return _err("invalid_media", "media_ids must be a list of lt://MEDIA… IDs.")
    cleaned: list[str] = []
    for item in media_ids[:5]:
        mid = _as_media_url(str(item))
        if not mid:
            return _err("invalid_media", "media_ids must look like lt://MEDIA<id>.")
        if mid not in cleaned:
            cleaned.append(mid)
    return cleaned


def _secondary_media_ids(existing: list[str]) -> list[str]:
    """Resolve secondary-app upload fixtures custom_ids from TestMu media list. Skip missing; max 5."""
    cleaned = list(existing)
    needed: list[str] = []
    for custom in (
        settings.MOBILE_TOOL_SECONDARY_UPLOAD_VALID,
        settings.MOBILE_TOOL_SECONDARY_UPLOAD_INVALID,
    ):
        token = str(custom or "").strip()
        if not token or len(cleaned) + len(needed) >= 5:
            continue
        direct = _as_media_url(token)
        if direct:
            if direct not in cleaned:
                cleaned.append(direct)
            continue
        if _CUSTOM_ID_RE.fullmatch(token) and token not in needed:
            needed.append(token)
    if not needed:
        return cleaned[:5]
    for token in needed:
        if len(cleaned) >= 5:
            break
        status, payload = _request("GET", _api_list_media_url(token))
        if status != 200:
            continue
        found = _pick_media_url(payload, custom_id=token)
        if found and found not in cleaned:
            cleaned.append(found)
    return cleaned[:5]


def _geo_from_params(params: dict[str, Any]) -> str | dict[str, str] | None:
    """TestMu IP geo is an ISO2 / region code (geoLocation cap)."""
    geo = str(params.get("geo_location") or "").strip()
    if not geo:
        return None
    if not _GEO_CODE_RE.fullmatch(geo):
        return _err(
            "invalid_geo_location",
            "geo_location must be an ISO2 code (e.g. JM) or TestMu region (e.g. US/NYC).",
        )
    return geo.upper()


def _request(
    method: str,
    url: str,
    *,
    json_body: dict[str, Any] | None = None,
    timeout: float = _HTTP_TIMEOUT_SECONDS,
) -> tuple[int, Any]:
    auth = _auth()
    if auth is None:
        return 0, _err(
            "testmu_not_configured",
            "TestMu credentials (TESTMU_USERNAME / TESTMU_ACCESS_KEY) are not configured.",
        )
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request(method, url, json=json_body, auth=auth)
    except httpx.TimeoutException:
        return 0, _err("timeout", f"Hub request timed out after {timeout:.0f}s.")
    except Exception as exc:  # noqa: BLE001
        logger.warning("mobile_tool_request_failed", error=str(exc))
        return 0, _err("request_failed", "Hub request failed.")
    try:
        payload = response.json()
    except Exception:  # noqa: BLE001
        payload = None
    return response.status_code, payload


_NO_SUCH_ELEMENT = frozenset({"no such element", "no such shadow root"})
_INVALID_SESSION = frozenset({"invalid session id"})


def _hub_error(
    status: int, payload: Any, *, session_scoped: bool = True
) -> dict[str, str] | None:
    if status == 0 and isinstance(payload, dict) and payload.get("error"):
        return payload
    value = payload.get("value") if isinstance(payload, dict) else None
    err_name = ""
    err_message = ""
    if isinstance(value, dict):
        err_name = str(value.get("error") or "").strip().lower()
        err_message = str(value.get("message") or value.get("error") or "hub error")[
            :300
        ]
    if err_name in _NO_SUCH_ELEMENT:
        return _err("not_found", "No element matched that locator.")
    if err_name in _INVALID_SESSION:
        return _err("session_dead", "session dead (404) — start a new one")
    if status == 404:
        if err_name:
            return _err(
                "hub_error", err_message or f"Hub request failed (HTTP {status})."
            )
        if session_scoped:
            return _err("session_dead", "session dead (404) — start a new one")
        return _err("http_error", f"Hub request failed (HTTP {status}).")
    if status >= 400:
        logger.warning("mobile_tool_http_error", status=status)
        return _err("http_error", f"Hub request failed (HTTP {status}).")
    if err_name:
        return _err("hub_error", err_message or "hub error")
    return None


def _act_start(tool_context: Any, params: dict[str, Any]) -> dict[str, Any]:
    platform = str(params.get("platform") or "").strip().lower()
    if platform not in ("android", "ios"):
        return _err("invalid_platform", "platform must be android or ios.")
    raw_app = str(params.get("app") or "").strip().lower()
    app_id = _APP_ALIASES.get(raw_app)
    if app_id is None:
        return _err(
            "invalid_app",
            "app must be com.your-org.app or com.your-org.secondary (aliases: your-app, secondary).",
        )
    geo = _geo_from_params(params)
    if isinstance(geo, dict):
        return geo
    row = _app_row(app_id, platform)
    custom_id = str(row["custom_id"]).strip()
    if not _CUSTOM_ID_RE.fullmatch(custom_id):
        return _err("invalid_custom_id", "Configured app custom_id is invalid.")

    status, payload = _request("GET", _api_app_by_custom_id_url(custom_id))
    if status == 404:
        return _err(
            "app_not_found",
            "No uploaded app for that custom_id. Upload to TestMu first.",
        )
    err = _hub_error(status, payload, session_scoped=False)
    if err:
        return err
    app_url = _pick_app_url(payload, custom_id=custom_id, platform=platform)
    if not app_url:
        return _err(
            "app_not_found",
            "No uploaded app for that custom_id. Upload to TestMu first.",
        )

    default_device, default_os = _DEFAULT_DEVICE[platform]
    device = str(params.get("device_name") or default_device).strip()
    os_version = str(params.get("os_version") or default_os).strip()
    if not _LABEL_RE.fullmatch(device) or not re.fullmatch(
        r"^[0-9.]{1,16}$", os_version
    ):
        return _err("invalid_device", "device_name / os_version failed validation.")

    project = str(params.get("project_name") or row["project"]).strip()
    session_name = str(params.get("session_name") or "mobile-discovery").strip()
    build = str(params.get("build_name") or f"{project}-{platform}-{device}").strip()
    if not all(_LABEL_RE.fullmatch(v) for v in (project, session_name, build)):
        return _err(
            "invalid_label", "project_name / build_name / session_name invalid."
        )

    desired_caps: dict[str, Any] = {
        "app": app_url,
        "platformName": platform,
        "deviceName": device,
        "platformVersion": os_version,
        "isRealMobile": True,
        "build": build,
        "name": session_name,
        "project": project,
        "idleTimeout": 300,
        "newCommandTimeout": 300,
        "autoGrantPermissions": True,
    }
    if platform == "android":
        desired_caps["unicodeKeyboard"] = True
        desired_caps["resetKeyboard"] = True

    if isinstance(geo, str):
        desired_caps["geoLocation"] = geo

    caller_media = _caller_media_ids(params)
    if isinstance(caller_media, dict):
        return caller_media
    cleaned_media = list(caller_media)
    if app_id == "com.your-org.secondary":
        cleaned_media = _secondary_media_ids(cleaned_media)
    if cleaned_media:
        desired_caps["uploadMedia"] = cleaned_media

    status, payload = _request(
        "POST",
        _hub_url("/session"),
        json_body={"desiredCapabilities": desired_caps},
        timeout=_START_TIMEOUT_SECONDS,
    )
    err = _hub_error(status, payload)
    if err:
        return err
    sid = ""
    if isinstance(payload, dict):
        value = payload.get("value")
        if isinstance(value, dict):
            sid = str(value.get("sessionId") or "").strip()
        if not sid:
            sid = str(payload.get("sessionId") or "").strip()
    if not _SESSION_ID_RE.fullmatch(sid):
        return _err("start_failed", "Hub start did not return a session id.")
    _state_set(tool_context, _SESSION_KEY, sid)
    _state_set(tool_context, _PLATFORM_KEY, platform)
    _state_set(tool_context, _PACKAGE_KEY, str(row["package"]))
    media_line = f"media: {', '.join(cleaned_media)}\n" if cleaned_media else ""
    geo_line = (
        f"geoLocation: {desired_caps['geoLocation']}\n"
        if "geoLocation" in desired_caps
        else ""
    )
    return _ok(
        f"Session started.\n"
        f"session_id: {sid}\n"
        f"app: {row['package']}\n"
        f"platform: {platform}\n"
        f"device: {device} {os_version}\n"
        f"project: {project}\n"
        f"app_url: {app_url}\n"
        f"{media_line}"
        f"{geo_line}"
    )


def _act_alive(tool_context: Any, params: dict[str, Any]) -> dict[str, Any]:
    sid = _session_id(tool_context, params)
    if isinstance(sid, dict):
        return sid
    status, payload = _request("GET", _hub_url(f"/session/{sid}"))
    err = _hub_error(status, payload)
    if err:
        return err
    return _ok(f"Session alive.\nsession_id: {sid}")


def _act_source(tool_context: Any, params: dict[str, Any]) -> dict[str, Any]:
    sid = _session_id(tool_context, params)
    if isinstance(sid, dict):
        return sid
    status, payload = _request("GET", _hub_url(f"/session/{sid}/source"))
    err = _hub_error(status, payload)
    if err:
        return err
    xml = ""
    if isinstance(payload, dict):
        value = payload.get("value")
        xml = value if isinstance(value, str) else str(value or "")
    if len(xml) > _SOURCE_MAX_CHARS:
        xml = xml[:_SOURCE_MAX_CHARS] + "\n… [source truncated]\n"
    return _ok(xml or "(empty source)")


def _act_look(tool_context: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Page XML plus a screenshot so the model can see the screen.

    ``source`` stays XML-only. Screenshot bytes never go in the tool JSON —
    ``hub_screenshot`` writes the Artifact ID / Filename marker that
    ``load_screenshot_artifacts`` injects on the next model turn.
    """
    source = _act_source(tool_context, params)
    if source.get("error"):
        return source
    xml = str(source.get("result") or "")
    shot = _act_screenshot(tool_context, params)
    if shot.get("error"):
        return _ok(
            f"{xml.rstrip()}\n"
            f"(screenshot skipped: {shot.get('message') or shot.get('error')})"
        )
    combined: dict[str, Any] = _ok(f"{shot.get('result', '')}{xml}")
    for key in ("_slack_screenshot_url", "_slack_screenshot_description"):
        if key in shot:
            combined[key] = shot[key]
    return combined


def _locator_pair(params: dict[str, Any]) -> tuple[str, str]:
    """Return (using, value). Missing ``using`` means accessibility id.

    XPath ``value`` must not contain ``"`` — those break tool-call JSON. If a
    call still arrives with double quotes (escaped in JSON), rewrite to single
    quotes so ``//*[@content-desc="Log in"]`` reaches the hub as valid xpath.
    """
    using = str(params.get("using") or "accessibility id").strip() or "accessibility id"
    value = str(params.get("value") or "").strip()
    if using == "xpath" and '"' in value:
        value = value.replace('"', "'")
    return using, value


def _find_element(
    sid: str, params: dict[str, Any]
) -> tuple[str | None, dict[str, str] | None]:
    using, value = _locator_pair(params)
    if using not in _FIND_USING or not value or len(value) > 500:
        return None, _err(
            "invalid_locator",
            "tap/find/type need value (accessibility id by default). "
            'Do not put " inside value — use accessibility id, or xpath with '
            "single quotes: //*[@content-desc='Log in'].",
        )
    status, payload = _request(
        "POST",
        _hub_url(f"/session/{sid}/element"),
        json_body={"using": using, "value": value},
    )
    err = _hub_error(status, payload, session_scoped=False)
    if err:
        return None, err
    found = payload.get("value") if isinstance(payload, dict) else None
    eid = _element_id(found)
    if not eid:
        return None, _err("not_found", "No element matched that locator.")
    return eid, None


def _act_find(tool_context: Any, params: dict[str, Any]) -> dict[str, Any]:
    sid = _session_id(tool_context, params)
    if isinstance(sid, dict):
        return sid
    eid, err = _find_element(sid, params)
    if err:
        return err
    return _ok(f"Found element_id: {eid}")


def _pointer_tap(sid: str, x: int, y: int) -> dict[str, Any]:
    status, payload = _request(
        "POST",
        _hub_url(f"/session/{sid}/actions"),
        json_body={
            "actions": [
                {
                    "type": "pointer",
                    "id": "finger1",
                    "parameters": {"pointerType": "touch"},
                    "actions": [
                        {"type": "pointerMove", "duration": 0, "x": x, "y": y},
                        {"type": "pointerDown", "button": 0},
                        {"type": "pause", "duration": 80},
                        {"type": "pointerUp", "button": 0},
                    ],
                }
            ]
        },
    )
    err = _hub_error(status, payload)
    return err or _ok(f"Tapped ({x}, {y}).")


def _act_tap(tool_context: Any, params: dict[str, Any]) -> dict[str, Any]:
    sid = _session_id(tool_context, params)
    if isinstance(sid, dict):
        return sid
    if params.get("using") or params.get("value"):
        eid, err = _find_element(sid, params)
        if err:
            return err
        status, payload = _request(
            "POST", _hub_url(f"/session/{sid}/element/{eid}/click")
        )
        err = _hub_error(status, payload)
        return err or _ok(f"Clicked element_id: {eid}")
    try:
        x = int(params["x"])
        y = int(params["y"])
    except (KeyError, TypeError, ValueError):
        return _err(
            "invalid_tap",
            "tap needs using+value (preferred) or integer x,y coordinates.",
        )
    if x < 0 or y < 0 or x > 10_000 or y > 10_000:
        return _err("invalid_tap", "x/y out of range.")
    return _pointer_tap(sid, x, y)


def _act_type(tool_context: Any, params: dict[str, Any]) -> dict[str, Any]:
    sid = _session_id(tool_context, params)
    if isinstance(sid, dict):
        return sid
    text = str(params.get("text") or "")
    if not text or len(text) > _TEXT_MAX_CHARS:
        return _err(
            "invalid_text", f"text is required and max {_TEXT_MAX_CHARS} chars."
        )
    eid, err = _find_element(sid, params)
    if err:
        return err
    platform = (
        _state_get(tool_context, _PLATFORM_KEY)
        or str(params.get("platform") or "android").strip().lower()
    )
    # Android OTP PIN boxes: setValue/clear update a11y but do not paint the UI.
    # ``mobile: type`` key-injects and works on PIN + normal fields (UiAutomator2).
    # It appends to the focused field; callers that need replacement must use
    # action=replace instead.
    if platform != "ios":
        status, payload = _request(
            "POST", _hub_url(f"/session/{sid}/element/{eid}/click")
        )
        err = _hub_error(status, payload)
        if err:
            return err
        body = {
            "script": "mobile: type",
            "args": [{"text": text}],
        }
        status, payload = _request(
            "POST", _hub_url(f"/session/{sid}/execute/sync"), json_body=body
        )
        if status == 404:
            status, payload = _request(
                "POST", _hub_url(f"/session/{sid}/execute"), json_body=body
            )
        err = _hub_error(status, payload)
        return err or _ok(
            f"Typed {len(text)} chars into element_id: {eid} (append mode)."
        )
    _request("POST", _hub_url(f"/session/{sid}/element/{eid}/clear"))
    status, payload = _request(
        "POST",
        _hub_url(f"/session/{sid}/element/{eid}/value"),
        json_body={"text": text, "value": list(text)},
    )
    err = _hub_error(status, payload)
    return err or _ok(f"Typed {len(text)} chars into element_id: {eid}")


def _act_replace(
    tool_context: Any,
    params: dict[str, Any],
    *,
    replacement_text: str | None = None,
    uses_stored_credential: bool = False,
) -> dict[str, Any]:
    """Replace an input's content without exposing the supplied value."""
    sid = _session_id(tool_context, params)
    if isinstance(sid, dict):
        return sid
    text = (
        replacement_text
        if replacement_text is not None
        else str(params.get("text") or "")
    )
    if not text or len(text) > _TEXT_MAX_CHARS:
        return _err(
            "invalid_text", f"text is required and max {_TEXT_MAX_CHARS} chars."
        )
    eid, err = _find_element(sid, params)
    if err:
        return err
    platform = (
        _state_get(tool_context, _PLATFORM_KEY)
        or str(params.get("platform") or "android").strip().lower()
    )
    if platform != "ios":
        body = {
            "script": "mobile: replaceElementValue",
            "args": [{"elementId": eid, "text": text}],
        }
        status, payload = _request(
            "POST", _hub_url(f"/session/{sid}/execute/sync"), json_body=body
        )
        if status == 404:
            status, payload = _request(
                "POST", _hub_url(f"/session/{sid}/execute"), json_body=body
            )
        err = _hub_error(status, payload)
        if err:
            return err
    else:
        status, payload = _request(
            "POST", _hub_url(f"/session/{sid}/element/{eid}/clear")
        )
        err = _hub_error(status, payload)
        if err:
            return err
        status, payload = _request(
            "POST",
            _hub_url(f"/session/{sid}/element/{eid}/value"),
            json_body={"text": text, "value": list(text)},
        )
        err = _hub_error(status, payload)
        if err:
            return err
    replacement = (
        "a stored credential" if uses_stored_credential else f"{len(text)} chars"
    )
    return _ok(
        f"Replaced element_id: {eid} with {replacement}. "
        "Use action=look to verify the visible field state before submitting."
    )


def _resolve_keycode(raw: Any) -> int | None:
    """Parse an Android keycode int or short name (``DEL``, ``KEYCODE_ENTER``, ``9``)."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if 0 <= raw <= _KEYCODE_MAX else None
    s = str(raw or "").strip().upper()
    if not s:
        return None
    if s.startswith("KEYCODE_"):
        s = s[len("KEYCODE_") :]
    if s in _KEYCODE_BY_NAME:
        return _KEYCODE_BY_NAME[s]
    if s.isdigit():
        code = int(s)
        return code if 0 <= code <= _KEYCODE_MAX else None
    return None


def _press_keycode(sid: str, code: int) -> tuple[int, Any]:
    return _request(
        "POST",
        _hub_url(f"/session/{sid}/appium/device/press_keycode"),
        json_body={"keycode": code},
    )


def _act_keycode(tool_context: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Android hardware keyevents — OTP fallback when ``type`` does not paint PIN boxes."""
    sid = _session_id(tool_context, params)
    if isinstance(sid, dict):
        return sid
    platform = (
        _state_get(tool_context, _PLATFORM_KEY)
        or str(params.get("platform") or "android").strip().lower()
    )
    if platform == "ios":
        return _err(
            "unsupported_platform",
            "keycode is Android-only. Use action=type on iOS.",
        )
    text = str(params.get("text") or "")
    if text:
        if len(text) > _KEYCODE_TEXT_MAX or not text.isdigit():
            return _err(
                "invalid_text",
                f"keycode text must be digits only, max {_KEYCODE_TEXT_MAX} chars.",
            )
        for ch in text:
            status, payload = _press_keycode(sid, 7 + int(ch))
            err = _hub_error(status, payload)
            if err:
                return err
        return _ok(f"Pressed {len(text)} digit keycode(s).")
    code = _resolve_keycode(params.get("keycode"))
    if code is None:
        return _err(
            "invalid_keycode",
            "keycode needs keycode (int or DEL/ENTER/BACK/0-9) or digit text.",
        )
    status, payload = _press_keycode(sid, code)
    err = _hub_error(status, payload)
    return err or _ok(f"Pressed keycode {code}.")


def _act_swipe(tool_context: Any, params: dict[str, Any]) -> dict[str, Any]:
    sid = _session_id(tool_context, params)
    if isinstance(sid, dict):
        return sid
    try:
        x1, y1 = int(params["x1"]), int(params["y1"])
        x2, y2 = int(params["x2"]), int(params["y2"])
    except (KeyError, TypeError, ValueError):
        return _err("invalid_swipe", "swipe needs integer x1,y1,x2,y2.")
    duration = int(params.get("duration_ms") or 400)
    if duration < 50 or duration > 5000:
        duration = 400
    for n in (x1, y1, x2, y2):
        if n < 0 or n > 10_000:
            return _err("invalid_swipe", "swipe coordinates out of range.")
    status, payload = _request(
        "POST",
        _hub_url(f"/session/{sid}/actions"),
        json_body={
            "actions": [
                {
                    "type": "pointer",
                    "id": "finger1",
                    "parameters": {"pointerType": "touch"},
                    "actions": [
                        {"type": "pointerMove", "duration": 0, "x": x1, "y": y1},
                        {"type": "pointerDown", "button": 0},
                        {
                            "type": "pointerMove",
                            "duration": duration,
                            "x": x2,
                            "y": y2,
                        },
                        {"type": "pointerUp", "button": 0},
                    ],
                }
            ]
        },
    )
    err = _hub_error(status, payload)
    return err or _ok(f"Swiped ({x1},{y1}) → ({x2},{y2}) in {duration}ms.")


def _want_slack(raw: Any) -> bool:
    if raw is None:
        return False
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() not in {"false", "0", "no", ""}
    return bool(raw)


def _act_screenshot(tool_context: Any, params: dict[str, Any]) -> dict[str, Any]:
    sid = _session_id(tool_context, params)
    if isinstance(sid, dict):
        return sid
    return hub_screenshot(
        session_id=sid,
        tool_context=tool_context,
        post_to_slack=_want_slack(params.get("post_to_slack")),
    )


def _act_activate(tool_context: Any, params: dict[str, Any]) -> dict[str, Any]:
    sid = _session_id(tool_context, params)
    if isinstance(sid, dict):
        return sid
    platform = (
        _state_get(tool_context, _PLATFORM_KEY)
        or str(params.get("platform") or "android").strip().lower()
    )
    package = str(params.get("app_id") or params.get("bundle_id") or "").strip()
    if not package:
        package = _state_get(tool_context, _PACKAGE_KEY)
    if not re.fullmatch(r"^[A-Za-z0-9._-]{1,128}$", package):
        return _err("invalid_package", "activate needs app_id / bundle_id.")
    arg_key = "bundleId" if platform == "ios" else "appId"
    # TestMu: /appium/device/activate_app returns 404; use execute_script directly.
    body = {"script": "mobile: activateApp", "args": [{arg_key: package}]}
    status, payload = _request(
        "POST", _hub_url(f"/session/{sid}/execute/sync"), json_body=body
    )
    if status == 404:
        status, payload = _request(
            "POST", _hub_url(f"/session/{sid}/execute"), json_body=body
        )
    err = _hub_error(status, payload, session_scoped=False)
    return err or _ok(f"Activated {package}.")


def _act_end(tool_context: Any, params: dict[str, Any]) -> dict[str, Any]:
    sid = _session_id(tool_context, params)
    if isinstance(sid, dict):
        return sid
    status, payload = _request("DELETE", _hub_url(f"/session/{sid}"))
    _state_pop(tool_context, _SESSION_KEY)
    _state_pop(tool_context, _PLATFORM_KEY)
    _state_pop(tool_context, _PACKAGE_KEY)
    err = _hub_error(status, payload)
    if err and err.get("error") not in ("session_dead",):
        return err
    return _ok(f"Session ended.\nsession_id: {sid}")


_ACTION_DISPATCH: dict[str, Callable[..., Any]] = {
    "start": _act_start,
    "alive": _act_alive,
    "look": _act_look,
    "source": _act_source,
    "find": _act_find,
    "tap": _act_tap,
    "type": _act_type,
    "replace": _act_replace,
    "keycode": _act_keycode,
    "swipe": _act_swipe,
    "screenshot": _act_screenshot,
    "activate": _act_activate,
    "end": _act_end,
}


def _run_mobile_tool(
    tool_context: Any,
    params: dict[str, Any],
    *,
    replacement_text: str | None = None,
    uses_stored_credential: bool = False,
) -> dict[str, Any] | str:
    action = str(params.get("action") or "").strip()
    if action not in _ACTION_DISPATCH:
        return _err(
            "unknown_action",
            f"unknown action '{action}'. Valid: {', '.join(MOBILE_TOOL_ACTIONS)}",
        )
    logger.info("mobile_tool_called", action=action)
    try:
        if action == "replace":
            result = _act_replace(
                tool_context,
                params,
                replacement_text=replacement_text,
                uses_stored_credential=uses_stored_credential,
            )
        else:
            result = _ACTION_DISPATCH[action](tool_context, params)
    except ValueError as exc:
        return _err("invalid_request", str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.error("mobile_tool_action_failed", action=action, error=str(exc))
        return _err("internal_error", "mobile_tool failed.")
    if (
        action != "start"
        and isinstance(result, dict)
        and result.get("error") == "session_dead"
    ):
        _state_pop(tool_context, _SESSION_KEY)
    return result


def create_mobile_tool(
    credential_resolver: Callable[[str], str | None] | None = None,
) -> Callable:
    """Create the unified ``mobile_tool`` (TestMu hub, action dispatch)."""

    # Flat kwargs (not ``args: dict``). ADK FunctionTool ignores ``.parameters``
    # and treats a dict argument as an opaque object, so the model emits nested
    # JSON that LiteLLM then ``json.loads`` — one unescaped xpath quote aborts
    # the whole run.
    def mobile_tool(
        tool_context: Any,
        action: MobileAction,
        platform: Literal["android", "ios"] | None = None,
        app: str | None = None,
        device_name: str | None = None,
        os_version: str | None = None,
        project_name: str | None = None,
        build_name: str | None = None,
        session_name: str | None = None,
        session_id: str | None = None,
        using: str | None = None,
        value: str | None = None,
        x: int | None = None,
        y: int | None = None,
        x1: int | None = None,
        y1: int | None = None,
        x2: int | None = None,
        y2: int | None = None,
        duration_ms: int | None = None,
        text: str | None = None,
        credential_key: str | None = None,
        keycode: int | str | None = None,
        geo_location: str | None = None,
        app_id: str | None = None,
        bundle_id: str | None = None,
        media_ids: list[str] | None = None,
        post_to_slack: bool = False,
    ) -> dict[str, Any] | str:
        """Drive a TestMu (LambdaTest) real-device Appium session (look / tap / type / screenshot)."""
        replacement_text = None
        uses_stored_credential = credential_key is not None
        if credential_key is not None:
            if action != "replace":
                return _err(
                    "credential_key_not_supported",
                    "credential_key is supported only for replace.",
                )
            if text is not None:
                return _err(
                    "ambiguous_text_source",
                    "Pass either text or credential_key, not both.",
                )
            if credential_resolver is None:
                return _err(
                    "credential_resolver_unavailable",
                    "This mobile tool has no credential resolver configured.",
                )
            replacement_text = credential_resolver(credential_key)
            if not replacement_text:
                return _err(
                    "credential_not_found",
                    "No stored test-account password exists for that credential key.",
                )
        params = {
            name: val
            for name, val in {
                "action": action,
                "platform": platform,
                "app": app,
                "device_name": device_name,
                "os_version": os_version,
                "project_name": project_name,
                "build_name": build_name,
                "session_name": session_name,
                "session_id": session_id,
                "using": using,
                "value": value,
                "x": x,
                "y": y,
                "x1": x1,
                "y1": y1,
                "x2": x2,
                "y2": y2,
                "duration_ms": duration_ms,
                "text": text,
                "keycode": keycode,
                "geo_location": geo_location,
                "app_id": app_id,
                "bundle_id": bundle_id,
                "media_ids": media_ids,
                "post_to_slack": post_to_slack,
            }.items()
            if val is not None
        }
        return _run_mobile_tool(
            tool_context,
            params,
            replacement_text=replacement_text,
            uses_stored_credential=uses_stored_credential,
        )

    mobile_tool.name = "mobile_tool"  # type: ignore[attr-defined]
    mobile_tool.description = " ".join(
        [
            "Control a TestMu (LambdaTest) real-device Appium session.",
            "Required: action. Session id is stored after start — do not use run_command,",
            "curl, or python helpers for hub HTTP.",
            "start — platform (android|ios) + app (com.your-org.app|com.your-org.secondary).",
            "Resolves the uploaded custom_id via TestMu /app/custom_id/{id}; never pass a lt:// URL.",
            "Secondary-app start attaches upload fixtures files via uploadMedia (lt://MEDIA… from custom_id).",
            "Geolocation: geo_location ISO2 on start (TestMu geoLocation cap, e.g. JM, ZA, MY).",
            "look — page XML plus a screenshot you can see (injected next turn).",
            "source — page XML only (content-desc, text, resource-id, bounds).",
            "find / tap — locator using+value (preferred). tap x,y is last resort.",
            "replace — locator using+value plus text; replaces existing email/password/form",
            "content. Always follow with look before submitting.",
            "For stored passwords, pass credential_key instead of text; the value is",
            "resolved only inside the tool and is never exposed to the model or tool event.",
            "type — locator using+value plus text in append mode on Android:",
            "mobile: type key-inject so OTP PIN boxes paint; iOS uses clear + setValue.",
            "keycode — Android-only fallback: digit text (OTP) or one keycode",
            "(int / DEL / ENTER / BACK / 0-9). Tap/focus the field first.",
            "swipe — x1,y1,x2,y2.",
            "screenshot — persist for GitHub/Slack. look already injects vision;",
            "use screenshot when you also need post_to_slack or a Saved-to path.",
            "Optional post_to_slack (boolean, default false). true also uploads to Slack.",
            "Not GET /screenshot via run_command.",
            "activate — bring the app to foreground.",
            "alive — one-shot liveness. end — DELETE the session (always, success or fail).",
            "Typical loop: start → look → tap/type/swipe → look → end.",
            "Call with a flat object (action, using, value, …). Do not wrap fields in args.",
            'Prefer using=accessibility id (omit using to default). Never put " inside value —',
            "that drops the tool call. xpath must use single quotes: //*[@content-desc='Log in'].",
        ]
    )
    mobile_tool.label = "TestMu Appium"  # type: ignore[attr-defined]
    return mobile_tool
