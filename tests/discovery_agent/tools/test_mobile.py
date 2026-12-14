"""Tests for discovery_agent mobile_tool (TestMu/LambdaTest Appium hub)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from discovery_agent.tools import mobile


class _Ctx:
    def __init__(self) -> None:
        self.state: dict[str, Any] = {}
        self.save_artifact = MagicMock(return_value=7)


def _tool():
    return mobile.create_mobile_tool()


def _invoke(ctx: _Ctx, params: dict[str, Any]):
    return _tool()(ctx, **params)


def _invoke_with_resolver(
    ctx: _Ctx,
    params: dict[str, Any],
    resolver: MagicMock,
):
    return mobile.create_mobile_tool(credential_resolver=resolver)(ctx, **params)


@pytest.fixture
def _hub_creds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mobile.settings, "TESTMU_USERNAME", "lt-user")
    monkeypatch.setattr(mobile.settings, "TESTMU_ACCESS_KEY", "lt-secret")
    monkeypatch.setattr(
        mobile.settings, "MOBILE_TOOL_SECONDARY_ANDROID_APP", "secondary-android"
    )
    monkeypatch.setattr(
        mobile.settings, "MOBILE_TOOL_SECONDARY_IOS_APP", "secondary-ios"
    )
    monkeypatch.setattr(
        mobile.settings, "MOBILE_TOOL_ANDROID_APP", "your-app-prod-android"
    )
    monkeypatch.setattr(mobile.settings, "MOBILE_TOOL_IOS_APP", "your-app-prod-ios")
    monkeypatch.setattr(
        mobile.settings, "MOBILE_TOOL_SECONDARY_UPLOAD_VALID", "secondary_upload_valid"
    )
    monkeypatch.setattr(
        mobile.settings,
        "MOBILE_TOOL_SECONDARY_UPLOAD_INVALID",
        "secondary_upload_invalid",
    )


def test_unknown_action(_hub_creds) -> None:
    result = _invoke(_Ctx(), {"action": "curl"})
    assert result["error"] == "unknown_action"  # nosec


def test_start_secondary_uses_secondary_custom_id_not_main_app(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, str, Any]] = []

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        calls.append((method, url, kwargs.get("json_body")))
        if "/app/custom_id/" in url:
            return 200, {
                "data": [
                    {"app_id": "APPsecondarybuild", "custom_id": "secondary-android"}
                ]
            }
        if "/mfs/v1.0/media/list" in url:
            return 200, {"data": [], "status": "success"}
        return 200, {"value": {"sessionId": "abc12345session"}}

    monkeypatch.setattr(mobile, "_request", _req)
    ctx = _Ctx()
    result = _invoke(
        ctx, {"action": "start", "platform": "android", "app": "com.your-org.secondary"}
    )

    assert result.get("error") is None  # nosec
    assert "abc12345session" in result["result"]  # nosec
    assert ctx.state[mobile._SESSION_KEY] == "abc12345session"  # nosec
    assert "lt-secret" not in str(result)  # nosec
    assert any("/app/custom_id/secondary-android" in url for _, url, _ in calls)  # nosec
    start_body = next(
        body
        for method, url, body in calls
        if method == "POST" and url.endswith("/session")
    )
    desired = start_body["desiredCapabilities"]
    assert desired["app"] == "lt://APPsecondarybuild"  # nosec
    assert desired["project"] == "your-org-secondary-app"  # nosec
    assert "bstack:options" not in desired  # nosec
    hosts = {mobile.urlparse(url).hostname for _, url, _ in calls}
    assert hosts <= {mobile._HUB_HOST, mobile._API_HOST, mobile._MEDIA_API_HOST}  # nosec


def test_start_main_app_uses_main_custom_id(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, str, Any]] = []

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        calls.append((method, url, kwargs.get("json_body")))
        if "/app/custom_id/" in url:
            return 200, {
                "data": [
                    {"app_id": "APPyourbuild", "custom_id": "your-app-prod-android"}
                ]
            }
        return 200, {"value": {"sessionId": "abc12345session"}}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(
        _Ctx(), {"action": "start", "platform": "android", "app": "your-app"}
    )
    assert result.get("error") is None  # nosec
    start_body = next(
        body
        for method, url, body in calls
        if method == "POST" and url.endswith("/session")
    )
    desired = start_body["desiredCapabilities"]
    assert desired["app"] == "lt://APPyourbuild"  # nosec
    assert desired["project"] == "your-org-mobile-app"  # nosec


def test_start_ios_uses_ios_custom_id(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, str, Any]] = []

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        calls.append((method, url, kwargs.get("json_body")))
        if "/app/custom_id/" in url:
            assert "your-app-prod-ios" in url  # nosec
            assert "type=ios" not in url  # nosec
            return 200, {
                "data": [
                    {
                        "app_id": "APPiosbuild",
                        "custom_id": "your-app-prod-ios",
                        "type": "ios",
                    }
                ]
            }
        return 200, {"value": {"sessionId": "ios12345session"}}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(_Ctx(), {"action": "start", "platform": "ios", "app": "your-app"})
    assert result.get("error") is None  # nosec
    start_body = next(
        body
        for method, url, body in calls
        if method == "POST" and url.endswith("/session")
    )
    desired = start_body["desiredCapabilities"]
    assert desired["app"] == "lt://APPiosbuild"  # nosec
    assert desired["platformName"] == "ios"  # nosec
    assert "unicodeKeyboard" not in desired  # nosec
    assert desired["deviceName"] == "iPhone 17"  # nosec
    assert desired["platformVersion"] == "26"  # nosec


def test_start_secondary_ios_uses_secondary_ios_custom_id(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        calls.append(url)
        if "/app/custom_id/" in url:
            return 200, {
                "data": [
                    {
                        "app_id": "APPsecondaryios",
                        "custom_id": "secondary-ios",
                        "type": "ios",
                    }
                ]
            }
        if "/mfs/v1.0/media/list" in url:
            return 200, {"data": [], "status": "success"}
        return 200, {"value": {"sessionId": "secondaryios123session"}}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(_Ctx(), {"action": "start", "platform": "ios", "app": "secondary"})
    assert result.get("error") is None  # nosec
    assert any("/app/custom_id/secondary-ios" in url for url in calls)  # nosec
    assert not any("secondary-android" in url for url in calls)  # nosec


def test_start_secondary_attaches_resolved_upload_media(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    start_body: dict[str, Any] | None = None

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        nonlocal start_body
        if "/app/custom_id/" in url:
            return 200, {
                "data": [
                    {"app_id": "APPsecondarybuild", "custom_id": "secondary-android"}
                ]
            }
        if "/mfs/v1.0/media/list" in url:
            if "custom_id=secondary_upload_valid" in url:
                return 200, {
                    "data": [
                        {
                            "media_id": "MEDIAa281e8b864b946d79342660060f11f3f",
                            "custom_id": "secondary_upload_valid",
                            "media_url": "prod-mobile-artefacts.lambdatest.com/ignored",
                        }
                    ],
                    "status": "success",
                }
            if "custom_id=secondary_upload_invalid" in url:
                return 200, {
                    "data": [
                        {
                            "media_id": "MEDIA0e5af553c0dd448ab0a2ff633e66838d",
                            "custom_id": "secondary_upload_invalid",
                        }
                    ],
                    "status": "success",
                }
            return 200, {"data": [], "status": "success"}
        start_body = kwargs.get("json_body")
        return 200, {"value": {"sessionId": "abc12345session"}}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(
        _Ctx(), {"action": "start", "platform": "android", "app": "secondary"}
    )
    assert result.get("error") is None  # nosec
    assert "lt://MEDIAa281e8b864b946d79342660060f11f3f" in result["result"]  # nosec
    assert "lt://MEDIA0e5af553c0dd448ab0a2ff633e66838d" in result["result"]  # nosec
    desired = start_body["desiredCapabilities"]
    assert desired["uploadMedia"] == [  # nosec
        "lt://MEDIAa281e8b864b946d79342660060f11f3f",
        "lt://MEDIA0e5af553c0dd448ab0a2ff633e66838d",
    ]


def test_start_secondary_skips_missing_upload_media(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    start_body: dict[str, Any] | None = None

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        nonlocal start_body
        if "/app/custom_id/" in url:
            return 200, {
                "data": [
                    {"app_id": "APPsecondarybuild", "custom_id": "secondary-android"}
                ]
            }
        if "/mfs/v1.0/media/list" in url:
            return 200, {"data": [], "status": "success"}
        start_body = kwargs.get("json_body")
        return 200, {"value": {"sessionId": "abc12345session"}}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(
        _Ctx(), {"action": "start", "platform": "android", "app": "secondary"}
    )
    assert result.get("error") is None  # nosec
    desired = start_body["desiredCapabilities"]
    assert "uploadMedia" not in desired  # nosec
    assert "media:" not in result["result"]  # nosec


def test_start_main_app_does_not_fetch_secondary_upload(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        calls.append(url)
        if "/app/custom_id/" in url:
            return 200, {
                "data": [
                    {"app_id": "APPyourbuild", "custom_id": "your-app-prod-android"}
                ]
            }
        return 200, {"value": {"sessionId": "abc12345session"}}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(
        _Ctx(), {"action": "start", "platform": "android", "app": "your-app"}
    )
    assert result.get("error") is None  # nosec
    assert not any("/mfs/" in url for url in calls)  # nosec


def test_start_sets_geolocation_capability(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    start_body: dict[str, Any] | None = None

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        nonlocal start_body
        if "/app/custom_id/" in url:
            return 200, {
                "data": [
                    {"app_id": "APPyourbuild", "custom_id": "your-app-prod-android"}
                ]
            }
        start_body = kwargs.get("json_body")
        return 200, {"value": {"sessionId": "abc12345session"}}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(
        _Ctx(),
        {
            "action": "start",
            "platform": "android",
            "app": "your-app",
            "geo_location": "MY",
        },
    )
    assert result.get("error") is None  # nosec
    desired = start_body["desiredCapabilities"]
    assert "location" not in desired  # nosec
    assert desired["geoLocation"] == "MY"  # nosec
    assert "geoLocation: MY" in result["result"]  # nosec


def test_start_app_list_404_is_app_not_found(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        return 404, {}

    monkeypatch.setattr(mobile, "_request", _req)
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "oldsession"
    result = _invoke(
        ctx, {"action": "start", "platform": "android", "app": "secondary"}
    )
    assert result["error"] == "app_not_found"  # nosec
    assert ctx.state[mobile._SESSION_KEY] == "oldsession"  # nosec


def test_api_app_by_custom_id_url_is_targeted() -> None:
    url = mobile._api_app_by_custom_id_url("your-app-prod-android")
    assert "/app/custom_id/your-app-prod-android" in url  # nosec
    assert "level=org" not in url  # nosec
    assert "/app/data" not in url  # nosec


def test_pick_app_url_from_custom_id_list() -> None:
    payload = [
        {
            "app_id": "APPiosbuild",
            "custom_id": "your-app-prod-ios",
            "type": "ios",
        },
        {
            "app_id": "APPandroidbuild",
            "custom_id": "your-app-prod-android",
            "type": "android",
        },
    ]
    assert (
        mobile._pick_app_url(
            payload, custom_id="your-app-prod-android", platform="android"
        )
        == "lt://APPandroidbuild"
    )  # nosec


def test_start_rejects_unknown_app(_hub_creds) -> None:
    result = _invoke(
        _Ctx(), {"action": "start", "platform": "android", "app": "evil.app"}
    )
    assert result["error"] == "invalid_app"  # nosec


def test_tap_finds_then_clicks(_hub_creds, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"
    calls: list[str] = []

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        calls.append(url)
        if url.endswith("/element"):
            return 200, {"value": {"ELEMENT": "el1"}}
        return 200, {"value": None}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(
        ctx,
        {
            "action": "tap",
            "using": "accessibility id",
            "value": "Log in",
        },
    )
    assert result.get("error") is None  # nosec
    assert any(u.endswith("/element") for u in calls)  # nosec
    assert any(u.endswith("/element/el1/click") for u in calls)  # nosec


def test_tap_defaults_using_to_accessibility_id(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"
    bodies: list[Any] = []

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        if url.endswith("/element"):
            bodies.append(kwargs.get("json_body"))
            return 200, {"value": {"ELEMENT": "el1"}}
        return 200, {"value": None}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(ctx, {"action": "tap", "value": "Log in"})
    assert result.get("error") is None  # nosec
    assert bodies == [{"using": "accessibility id", "value": "Log in"}]  # nosec


def test_xpath_double_quotes_rewritten_to_single(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"
    bodies: list[Any] = []

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        if url.endswith("/element"):
            bodies.append(kwargs.get("json_body"))
            return 200, {"value": {"ELEMENT": "el1"}}
        return 200, {"value": None}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(
        ctx,
        {
            "action": "tap",
            "using": "xpath",
            "value": '//*[@content-desc="Log in"]',
        },
    )
    assert result.get("error") is None  # nosec
    assert bodies[0]["value"] == "//*[@content-desc='Log in']"  # nosec


def test_404_is_session_dead(_hub_creds, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        return 404, {}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(ctx, {"action": "source"})
    assert result["error"] == "session_dead"  # nosec
    assert mobile._SESSION_KEY not in ctx.state  # nosec


def test_find_404_no_such_element_keeps_session(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        return 404, {
            "value": {
                "error": "no such element",
                "message": "An element could not be located",
            }
        }

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(
        ctx, {"action": "find", "using": "accessibility id", "value": "Nope"}
    )
    assert result["error"] == "not_found"  # nosec
    assert ctx.state[mobile._SESSION_KEY] == "abc12345session"  # nosec


def test_android_activate_uses_execute_script(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"
    ctx.state[mobile._PLATFORM_KEY] = "android"
    ctx.state[mobile._PACKAGE_KEY] = "com.your-org.home"
    bodies: list[Any] = []

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        bodies.append(kwargs.get("json_body"))
        return 200, {"value": None}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(ctx, {"action": "activate"})
    assert result.get("error") is None  # nosec
    # TestMu: must use execute_script, not /appium/device/activate_app
    assert any(b and b.get("script") == "mobile: activateApp" for b in bodies)  # nosec
    assert ctx.state[mobile._SESSION_KEY] == "abc12345session"  # nosec


def test_ios_activate_uses_bundle_id(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"
    ctx.state[mobile._PLATFORM_KEY] = "ios"
    ctx.state[mobile._PACKAGE_KEY] = "com.your-org.home"
    bodies: list[Any] = []

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        bodies.append(kwargs.get("json_body"))
        return 200, {"value": None}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(ctx, {"action": "activate"})
    assert result.get("error") is None  # nosec
    assert any(
        b
        and b.get("script") == "mobile: activateApp"
        and b.get("args") == [{"bundleId": "com.your-org.home"}]
        for b in bodies
    )  # nosec


def test_screenshot_delegates_to_hub_screenshot(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"
    seen: dict[str, Any] = {}

    def _shot(**kwargs: Any) -> dict[str, str]:
        seen.update(kwargs)
        return {"result": "Screenshot captured\nSaved to: /tmp/hub/a.jpg\n"}

    monkeypatch.setattr(mobile, "hub_screenshot", _shot)
    result = _invoke(ctx, {"action": "screenshot"})
    assert "Saved to:" in result["result"]  # nosec
    assert seen["session_id"] == "abc12345session"  # nosec
    assert seen["post_to_slack"] is False  # nosec


def test_screenshot_post_to_slack_true_is_forwarded(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"
    seen: dict[str, Any] = {}

    def _shot(**kwargs: Any) -> dict[str, str]:
        seen.update(kwargs)
        return {"result": "Screenshot captured\nSaved to: /tmp/hub/a.jpg\n"}

    monkeypatch.setattr(mobile, "hub_screenshot", _shot)
    _invoke(ctx, {"action": "screenshot", "post_to_slack": True})
    assert seen["post_to_slack"] is True  # nosec


def test_want_slack_defaults_false_and_coerces_false_strings() -> None:
    assert mobile._want_slack(None) is False  # nosec
    assert mobile._want_slack(True) is True  # nosec
    assert mobile._want_slack(False) is False  # nosec
    assert mobile._want_slack("false") is False  # nosec


def test_no_session_without_start(_hub_creds) -> None:
    result = _invoke(_Ctx(), {"action": "source"})
    assert result["error"] == "no_session"  # nosec


def test_look_includes_screenshot_artifact_and_xml(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        return 200, {"value": "<hierarchy><node text='Log in'/></hierarchy>"}

    def _shot(**kwargs: Any) -> dict[str, str]:
        return {
            "result": (
                "Screenshot captured and saved as artifact.\n"
                "Artifact ID: 9\n"
                "Filename: hub_x.jpg\n"
                "Saved to: /tmp/hub/x.jpg\n"
            )
        }

    monkeypatch.setattr(mobile, "_request", _req)
    monkeypatch.setattr(mobile, "hub_screenshot", _shot)
    result = _invoke(ctx, {"action": "look"})
    text = result["result"]
    assert "Artifact ID: 9" in text  # nosec
    assert "Filename: hub_x.jpg" in text  # nosec
    assert "<hierarchy>" in text  # nosec
    assert "Log in" in text  # nosec


def test_look_keeps_xml_when_screenshot_fails(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        return 200, {"value": "<hierarchy/>"}

    def _shot(**kwargs: Any) -> dict[str, str]:
        return {"error": "timeout", "message": "Hub screenshot timed out."}

    monkeypatch.setattr(mobile, "_request", _req)
    monkeypatch.setattr(mobile, "hub_screenshot", _shot)
    result = _invoke(ctx, {"action": "look"})
    assert result.get("error") is None  # nosec
    assert "<hierarchy/>" in result["result"]  # nosec
    assert "screenshot skipped" in result["result"]  # nosec


def test_type_android_uses_mobile_type_key_injection(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OTP PIN needs key injection; Android type must not use setValue-only."""
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"
    ctx.state[mobile._PLATFORM_KEY] = "android"
    calls: list[tuple[str, str, Any]] = []

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        body = kwargs.get("json_body")
        calls.append((method, url, body))
        if url.endswith("/element"):
            return 200, {"value": {"ELEMENT": "el-otp-1"}}
        return 200, {"value": None}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(
        ctx,
        {
            "action": "type",
            "using": "class name",
            "value": "android.widget.EditText",
            "text": "88692",
        },
    )
    assert result.get("error") is None  # nosec
    assert "Typed 5 chars" in result["result"]  # nosec
    assert not any("/value" in url for _, url, _ in calls)  # nosec
    assert any(url.endswith("/element/el-otp-1/click") for _, url, _ in calls)  # nosec
    type_call = next(
        body
        for method, url, body in calls
        if method == "POST" and url.endswith("/execute/sync")
    )
    assert type_call["script"] == "mobile: type"  # nosec
    assert type_call["args"] == [{"text": "88692"}]  # nosec


def test_replace_android_uses_replace_element_value(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"
    ctx.state[mobile._PLATFORM_KEY] = "android"
    calls: list[tuple[str, str, Any]] = []

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        body = kwargs.get("json_body")
        calls.append((method, url, body))
        if url.endswith("/element"):
            return 200, {"value": {"ELEMENT": "el-email-1"}}
        return 200, {"value": None}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(
        ctx,
        {
            "action": "replace",
            "using": "accessibility id",
            "value": "Email",
            "text": "test@example.com",
        },
    )
    assert result.get("error") is None  # nosec
    assert "Replaced element_id: el-email-1 with 16 chars" in result["result"]  # nosec
    assert "test@example.com" not in str(result)  # nosec
    replace_call = next(
        body
        for method, url, body in calls
        if method == "POST" and url.endswith("/execute/sync")
    )
    assert replace_call == {  # nosec
        "script": "mobile: replaceElementValue",
        "args": [{"elementId": "el-email-1", "text": "test@example.com"}],
    }


def test_replace_resolves_stored_password_inside_tool(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"
    ctx.state[mobile._PLATFORM_KEY] = "android"
    calls: list[tuple[str, str, Any]] = []
    resolver = MagicMock(return_value="stored-password-value")

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        body = kwargs.get("json_body")
        calls.append((method, url, body))
        if url.endswith("/element"):
            return 200, {"value": {"ELEMENT": "el-password-1"}}
        return 200, {"value": None}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke_with_resolver(
        ctx,
        {
            "action": "replace",
            "using": "accessibility id",
            "value": "Password",
            "credential_key": "test_client_password",
        },
        resolver,
    )

    assert result.get("error") is None
    resolver.assert_called_once_with("test_client_password")
    replace_call = next(
        body
        for method, url, body in calls
        if method == "POST" and url.endswith("/execute/sync")
    )
    assert replace_call == {
        "script": "mobile: replaceElementValue",
        "args": [{"elementId": "el-password-1", "text": "stored-password-value"}],
    }
    assert "stored-password-value" not in str(result)
    assert "a stored credential" in result["result"]
    assert "21 chars" not in result["result"]


def test_stored_password_is_not_added_to_shared_action_params(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolver = MagicMock(return_value="stored-password-value")
    runner = MagicMock(return_value={"result": "ok"})
    monkeypatch.setattr(mobile, "_run_mobile_tool", runner)

    _invoke_with_resolver(
        _Ctx(),
        {
            "action": "replace",
            "value": "Password",
            "credential_key": "test_client_password",
        },
        resolver,
    )

    params = runner.call_args.args[1]
    assert "stored-password-value" not in str(params)
    assert "_uses_stored_credential" not in params
    assert runner.call_args.kwargs == {
        "replacement_text": "stored-password-value",
        "uses_stored_credential": True,
    }


def test_replace_returns_safe_error_when_stored_password_is_missing(
    _hub_creds,
) -> None:
    resolver = MagicMock(return_value=None)
    result = _invoke_with_resolver(
        _Ctx(),
        {
            "action": "replace",
            "value": "Password",
            "credential_key": "test_client_password",
        },
        resolver,
    )

    assert result == {
        "error": "credential_not_found",
        "message": "No stored test-account password exists for that credential key.",
    }
    assert "test_client_password" not in str(result)


def test_replace_rejects_text_and_credential_key_together(_hub_creds) -> None:
    resolver = MagicMock(return_value="stored-password-value")
    result = _invoke_with_resolver(
        _Ctx(),
        {
            "action": "replace",
            "value": "Password",
            "text": "plain-text-value",
            "credential_key": "test_client_password",
        },
        resolver,
    )

    assert result["error"] == "ambiguous_text_source"
    resolver.assert_not_called()


def test_type_rejects_stored_password_append_mode(_hub_creds) -> None:
    resolver = MagicMock(return_value="stored-password-value")
    result = _invoke_with_resolver(
        _Ctx(),
        {
            "action": "type",
            "value": "Password",
            "credential_key": "test_client_password",
        },
        resolver,
    )

    assert result["error"] == "credential_key_not_supported"
    resolver.assert_not_called()


def test_replace_android_fails_closed_on_hub_error(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"
    ctx.state[mobile._PLATFORM_KEY] = "android"

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        if url.endswith("/element"):
            return 200, {"value": {"ELEMENT": "el-password-1"}}
        return 500, {"value": {"error": "unknown error", "message": "failed"}}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(
        ctx,
        {
            "action": "replace",
            "using": "accessibility id",
            "value": "Password",
            "text": "not-a-real-secret",
        },
    )
    assert result["error"] == "http_error"  # nosec
    assert "not-a-real-secret" not in str(result)  # nosec


def test_replace_ios_uses_clear_and_set_value(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"
    ctx.state[mobile._PLATFORM_KEY] = "ios"
    calls: list[tuple[str, str, Any]] = []

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        body = kwargs.get("json_body")
        calls.append((method, url, body))
        if url.endswith("/element"):
            return 200, {"value": {"ELEMENT": "el-ios-1"}}
        return 200, {"value": None}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(
        ctx,
        {
            "action": "replace",
            "using": "accessibility id",
            "value": "Email",
            "text": "a@b.com",
        },
    )
    assert result.get("error") is None  # nosec
    assert any(url.endswith("/clear") for _, url, _ in calls)  # nosec
    assert any("/value" in url for _, url, _ in calls)  # nosec
    assert not any("/execute" in url for _, url, _ in calls)  # nosec


def test_type_ios_uses_clear_and_set_value(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"
    ctx.state[mobile._PLATFORM_KEY] = "ios"
    calls: list[str] = []

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        calls.append(url)
        if url.endswith("/element"):
            return 200, {"value": {"ELEMENT": "el-ios-1"}}
        return 200, {"value": None}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(
        ctx,
        {
            "action": "type",
            "using": "accessibility id",
            "value": "Email",
            "text": "a@b.com",
        },
    )
    assert result.get("error") is None  # nosec
    assert any(url.endswith("/clear") for url in calls)  # nosec
    assert any("/value" in url for url in calls)  # nosec
    assert not any("/execute" in url for url in calls)  # nosec


def test_keycode_digit_text_presses_each_digit(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"
    ctx.state[mobile._PLATFORM_KEY] = "android"
    codes: list[int] = []

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        body = kwargs.get("json_body") or {}
        assert url.endswith("/appium/device/press_keycode")  # nosec
        codes.append(int(body["keycode"]))
        return 200, {"value": None}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(ctx, {"action": "keycode", "text": "88692"})
    assert result.get("error") is None  # nosec
    assert codes == [15, 15, 13, 16, 9]  # nosec  KEYCODE_8,8,6,9,2


def test_keycode_named_single_press(
    _hub_creds, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"
    ctx.state[mobile._PLATFORM_KEY] = "android"
    bodies: list[Any] = []

    def _req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        bodies.append(kwargs.get("json_body"))
        return 200, {"value": None}

    monkeypatch.setattr(mobile, "_request", _req)
    result = _invoke(ctx, {"action": "keycode", "keycode": "DEL"})
    assert result.get("error") is None  # nosec
    assert bodies == [{"keycode": 67}]  # nosec


def test_keycode_rejects_ios(_hub_creds, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _Ctx()
    ctx.state[mobile._SESSION_KEY] = "abc12345session"
    ctx.state[mobile._PLATFORM_KEY] = "ios"
    result = _invoke(ctx, {"action": "keycode", "text": "123456"})
    assert result["error"] == "unsupported_platform"  # nosec


def test_adk_declaration_is_flat_action_not_opaque_args() -> None:
    """Nested ``args: dict`` made LiteLLM json.loads crash the Slack turn."""
    from google.adk.tools.function_tool import FunctionTool

    decl = FunctionTool(_tool())._get_declaration()
    assert decl is not None  # nosec
    # ADK 2.8 emits JSON Schema via parameters_json_schema (experimental
    # JSON_SCHEMA_FOR_FUNC_DECL); older ADK used Gemini proto parameters.
    if decl.parameters_json_schema:
        props = decl.parameters_json_schema.get("properties") or {}
        required = list(decl.parameters_json_schema.get("required") or [])
        action_enum = props["action"]["enum"]
        post_type = props["post_to_slack"]["type"]
    else:
        props = decl.parameters.properties if decl.parameters else {}
        required = list(decl.parameters.required or []) if decl.parameters else []
        action_enum = props["action"].enum
        post_type = props["post_to_slack"].type.name
    assert "action" in props  # nosec
    assert "args" not in props  # nosec
    assert required == ["action"]  # nosec
    assert action_enum == list(mobile.MOBILE_TOOL_ACTIONS)  # nosec
    assert "post_to_slack" in props  # nosec
    assert post_type in ("boolean", "BOOLEAN")  # nosec
    assert "geo_location" in props  # nosec
    assert "latitude" not in props  # nosec
