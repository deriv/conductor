"""Tests for TestMu FunctionTools that restore the old TestMu MCP surface."""

from __future__ import annotations

import inspect
import io
import typing
import zipfile
from typing import Any
from unittest.mock import MagicMock, patch

from src.tools import testmu_compat as compat


def test_no_tool_param_is_bare_any() -> None:
    """A bare ``Any`` param annotation maps to TYPE_UNSPECIFIED in ADK's schema
    builder, which Anthropic's API/proxy rejects with a 500 rather than a 400
    (see the devices: Any regression in testmu_runAppTestsOnTestMu). Every
    TestMu tool's parameters must use a concrete type (or a Union) instead.

    ``testmu_compat.py`` uses ``from __future__ import annotations``, so
    ``inspect.signature`` alone would only see stringified annotations
    (e.g. ``"Any"``) and never catch this — ``get_type_hints`` resolves them
    to the real ``typing.Any`` object.
    """
    for func in compat.TESTMU_COMPAT_TOOLS:
        hints = typing.get_type_hints(func)
        for name in inspect.signature(func).parameters:
            assert hints.get(name) is not Any, (  # nosec
                f"{func.__name__}.{name} must not be typed bare Any"
            )


def test_setup_automate_writes_windows_yml() -> None:
    with (
        patch.object(compat, "_install_playwright_sdk", return_value=None) as install,
        patch.object(compat, "write_file", return_value={"status": "ok"}) as write,
    ):
        result = compat.testmu_setupTestMuAutomateTests(
            projectName="your-app-layout",
            project_path="/tmp/clone",
            devices=[
                {
                    "platform": "windows",
                    "osVersion": "11",
                    "browser": "chrome",
                    "browserVersion": "latest",
                }
            ],
        )
    install.assert_called_once_with("/tmp/clone")
    assert result["status"] == "ok"  # nosec
    assert result["yml_path"].endswith("lambdatest.yml")  # nosec
    content = write.call_args.args[1]
    assert "platform: Windows 11" in content  # nosec
    assert "browserName: chrome" in content  # nosec
    assert "isRealMobile" not in content  # nosec
    assert "autoHeal: true" in content  # nosec
    assert "user: ${LT_USERNAME}" in content  # nosec
    assert "accessKey: ${LT_ACCESS_KEY}" in content  # nosec
    assert result["env_vars"] == ["BASE_URL"]  # nosec
    assert "@lambdatest/playwright-node-sdk" in result["installed"]  # nosec
    assert "env interpolations" in result["message"]  # nosec


def test_setup_automate_mobile_yml_is_real_device() -> None:
    with (
        patch.object(compat, "_install_playwright_sdk", return_value=None),
        patch.object(compat, "write_file", return_value={"status": "ok"}) as write,
    ):
        compat.testmu_setupTestMuAutomateTests(
            projectName="your-app-layout",
            project_path="/tmp/clone",
            devices=[
                {
                    "platform": "ios",
                    "deviceName": "iPhone 17 Pro Max",
                    "osVersion": "26.0",
                }
            ],
        )
    content = write.call_args.args[1]
    assert "deviceName: iPhone 17 Pro Max" in content  # nosec
    assert "isRealMobile: true" in content  # nosec
    assert "platform: ios" in content  # nosec


def test_install_playwright_sdk_uses_clone_local_sdk_only() -> None:
    completed = MagicMock(returncode=0)
    with patch.object(compat, "run_routed_command", return_value=completed) as run:
        assert compat._install_playwright_sdk("/tmp/clone") is None  # nosec
    run.assert_called_once_with(
        [
            "npm",
            "install",
            "--save-dev",
            "--save-exact",
            "@lambdatest/playwright-node-sdk",
        ],
        working_directory="/tmp/clone",
    )
    assert all("@playwright/test" not in arg for arg in run.call_args.args[0])  # nosec


def test_setup_automate_stops_when_local_sdk_install_fails() -> None:
    with (
        patch.object(
            compat,
            "_install_playwright_sdk",
            return_value={"error": "testmu_sdk_install_failed", "message": "failed"},
        ),
        patch.object(compat, "write_file") as write,
    ):
        result = compat.testmu_setupTestMuAutomateTests("x", "/tmp/clone")
    assert result["error"] == "testmu_sdk_install_failed"  # nosec
    write.assert_not_called()


def test_setup_rejects_python_language() -> None:
    result = compat.testmu_setupTestMuAutomateTests(
        projectName="x",
        project_path="/tmp/clone",
        detectedLanguage="python",
    )
    assert result["error"] == "unsupported_language"  # nosec


def _enable_testmu(monkeypatch) -> None:
    monkeypatch.setattr(compat.settings, "TESTMU_USERNAME", "user")
    monkeypatch.setattr(compat.settings, "TESTMU_ACCESS_KEY", "secret")
    monkeypatch.setattr(compat.settings, "TESTMU_IDLE_TIMEOUT", 150)
    monkeypatch.setattr(compat.settings, "TESTMU_SLACK_MAX_SCREENSHOTS", 5)


def test_run_app_tests_posts_espresso(monkeypatch) -> None:
    _enable_testmu(monkeypatch)

    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {"buildId": "b1"}
    with patch.object(compat.httpx, "Client") as client_cls:
        client_cls.return_value.__enter__.return_value.request.return_value = response
        result = compat.testmu_runAppTestsOnTestMu(
            app="lt://app",
            testSuite="lt://suite",
            devices=[{"deviceName": "Vivo Y22", "osVersion": "14"}],
            framework="espresso",
            build="your-app-suite",
        )
    assert result["status"] == "ok"  # nosec
    request = client_cls.return_value.__enter__.return_value.request
    args, kwargs = request.call_args
    assert args[0] == "POST"  # nosec
    assert args[1].endswith("/framework/v1/espresso/build")  # nosec
    assert kwargs["json"]["device"] == ["Vivo Y22-14"]  # nosec
    assert kwargs["json"]["app"] == "lt://app"  # nosec


def test_take_app_screenshot_returns_image_block(monkeypatch) -> None:
    _enable_testmu(monkeypatch)
    png = b"\x89PNG\r\n\x1a\nfake"
    response = MagicMock()
    response.status_code = 200
    response.content = png
    response.headers = {"content-type": "image/png"}
    response.json.side_effect = ValueError("not json")
    with patch.object(compat.httpx, "Client") as client_cls:
        client_cls.return_value.__enter__.return_value.request.return_value = response
        result = compat.testmu_takeAppScreenshot("session12")
    assert result["content"][0]["type"] == "image"  # nosec
    assert result["content"][0]["mimeType"] == "image/png"  # nosec


def test_fetch_automation_screenshots_unzips(monkeypatch) -> None:
    _enable_testmu(monkeypatch)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("step.png", b"\x89PNG\r\n\x1a\nimg")
    response = MagicMock()
    response.status_code = 200
    response.content = buf.getvalue()
    response.headers = {"content-type": "application/zip"}
    with patch.object(compat.httpx, "Client") as client_cls:
        client_cls.return_value.__enter__.return_value.request.return_value = response
        result = compat.testmu_fetchAutomationScreenshots("session12")
    assert result["content"][0]["type"] == "image"  # nosec


def test_start_accessibility_scan_rejects_bad_url() -> None:
    result = compat.testmu_startAccessibilityScan("javascript:alert(1)")
    assert result["error"] == "invalid_url"  # nosec


def test_start_accessibility_scan_rejects_embedded_creds() -> None:
    result = compat.testmu_startAccessibilityScan("https://user:pass@example.com/")
    assert result["error"] == "invalid_url"  # nosec


def test_add_percy_snapshot_commands_returns_smartui_snippet() -> None:
    result = compat.testmu_addPercySnapshotCommands("Home")
    assert "smartuiSnapshot" in result["snippet"]  # nosec
    assert "Home" in result["snippet"]  # nosec


def test_run_percy_scan_only_requests_base_url_env() -> None:
    result = compat.testmu_runPercyScan()
    assert result["env_vars"] == ["BASE_URL"]  # nosec
    assert "injects TestMu credentials" in result["message"]  # nosec


def test_creds_missing_fails_closed(monkeypatch) -> None:
    monkeypatch.setattr(compat.settings, "TESTMU_USERNAME", "")
    monkeypatch.setattr(compat.settings, "TESTMU_ACCESS_KEY", "")
    result = compat.testmu_getBuildId()
    assert result["error"] == "testmu_not_configured"  # nosec
