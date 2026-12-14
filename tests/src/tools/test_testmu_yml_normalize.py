"""Tests for TestMu / leftover Automate yml platform normalization."""

import pytest

from src.tools import testmu_yml_normalize as yml_mod
from src.tools.testmu_yml_normalize import (
    is_testmu_yml_path,
    normalize_testmu_yml,
)
from src.tools.testmu_yml_normalize import (
    # Aliased: pytest would collect the ``testmu_*`` names as test functions.
    testmu_yml_has_mobile_device as has_mobile_device,
)
from src.tools.testmu_yml_normalize import (
    testmu_yml_is_windows_chrome as is_windows_chrome,
)


@pytest.fixture
def idle_timeout_300(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(yml_mod.settings, "TESTMU_IDLE_TIMEOUT", 300)


def test_is_testmu_yml_path() -> None:
    assert is_testmu_yml_path("/tmp/clone/hyperexecute.yaml")
    assert is_testmu_yml_path("lambdatest.yml")
    assert is_testmu_yml_path("testmu.yml")
    assert not is_testmu_yml_path("/tmp/clone/playwright.config.ts")
    assert not is_testmu_yml_path("/tmp/clone/testmu.yaml")


def test_unquote_and_inject_real_mobile(idle_timeout_300: None) -> None:
    raw = """\
userName: example
accessKey: secret
framework: playwright

platforms:
  - deviceName: "iPhone 15 Pro Max"
    osVersion: "17.0"
    browserName: safari

parallelsPerPlatform: 1
"""
    fixed = normalize_testmu_yml(raw)
    assert 'deviceName: "iPhone 15 Pro Max"' not in fixed
    assert "deviceName: iPhone 15 Pro Max" in fixed
    assert 'osVersion: "17.0"' not in fixed
    assert "osVersion: 17.0" in fixed
    assert "browserName: safari" in fixed
    assert "isRealMobile: true" in fixed
    assert "idleTimeout: 300" in fixed
    assert "user: ${LT_USERNAME}" in fixed  # userName is not the SDK `user` key
    assert "accessKey: secret" in fixed


def test_injects_sdk_env_interpolations_when_creds_omitted(
    idle_timeout_300: None,
) -> None:
    """playwright-node-sdk ignores LT_* env unless YAML has user/accessKey."""
    raw = """\
projectName: your-app-layout
framework: playwright
platforms:
  - platform: Windows 11
    browserName: chrome
    browserVersion: latest
"""
    fixed = normalize_testmu_yml(raw)
    assert "user: ${LT_USERNAME}" in fixed
    assert "accessKey: ${LT_ACCESS_KEY}" in fixed
    assert fixed.index("user:") < fixed.index("projectName:")


def test_does_not_duplicate_existing_sdk_user_keys(idle_timeout_300: None) -> None:
    raw = """\
user: ${LT_USERNAME}
accessKey: ${LT_ACCESS_KEY}
platforms:
  - platform: Windows 11
    browserName: chrome
    browserVersion: latest
"""
    fixed = normalize_testmu_yml(raw)
    assert fixed.count("user: ${LT_USERNAME}") == 1
    assert fixed.count("accessKey: ${LT_ACCESS_KEY}") == 1


def test_flattened_single_line_yml_unquotes_and_injects(idle_timeout_300: None) -> None:
    """Agents often mash the whole yml onto one line — must still fix caps."""
    raw = (
        "userName: example accessKey: secret projectName: your-app-layout "
        'buildName: Build platforms: - deviceName: "iPhone 15 Pro Max" '
        'osVersion: "17" browserName: safari parallelsPerPlatform: 1 '
        "tunnel: false debug: false"
    )
    fixed = normalize_testmu_yml(raw)
    assert 'deviceName: "iPhone 15 Pro Max"' not in fixed
    assert "deviceName: iPhone 15 Pro Max" in fixed
    assert 'osVersion: "17"' not in fixed
    assert "osVersion: 17" in fixed
    assert "isRealMobile: true" in fixed
    assert "idleTimeout: 300" in fixed
    assert "\n" in fixed


def test_windows_chrome_and_mobile_helpers() -> None:
    windows = """\
platforms:
  - os: Windows
    osVersion: 11
    browserName: chrome
    browserVersion: latest
"""
    lt_windows = """\
platforms:
  - platform: Windows 11
    browserName: chrome
    browserVersion: latest
"""
    mobile = 'platforms:\n  - deviceName: "iPhone 15 Pro Max"\n'
    assert is_windows_chrome(windows)
    assert is_windows_chrome(lt_windows)
    assert not has_mobile_device(windows)
    assert has_mobile_device(mobile)
    assert not is_windows_chrome(mobile)


def test_already_correct_mobile_injects_idle_timeout_only(
    idle_timeout_300: None,
) -> None:
    good = """\
platforms:
  - deviceName: iPhone 15 Pro
    osVersion: 17
    browserName: safari
    isRealMobile: true
"""
    fixed = normalize_testmu_yml(good)
    assert "deviceName: iPhone 15 Pro" in fixed
    assert "isRealMobile: true" in fixed
    assert "idleTimeout: 300" in fixed
    assert fixed.count("isRealMobile: true") == 1


def test_legacy_realMobile_is_rewritten_to_isRealMobile(
    idle_timeout_300: None,
) -> None:
    good = """\
platforms:
  - deviceName: iPhone 15 Pro
    osVersion: 17
    browserName: safari
    realMobile: true
"""
    fixed = normalize_testmu_yml(good)
    assert "isRealMobile: true" in fixed
    assert "realMobile:" not in fixed
    assert fixed.count("isRealMobile: true") == 1


def test_windows_authoring_gets_idle_timeout_not_real_mobile(
    idle_timeout_300: None,
) -> None:
    windows = """\
platforms:
  - platform: Windows 11
    browserName: chrome
    browserVersion: latest
"""
    fixed = normalize_testmu_yml(windows)
    assert "realMobile" not in fixed
    assert "isRealMobile" not in fixed
    assert "idleTimeout: 300" in fixed


def test_skips_idle_timeout_when_setting_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(yml_mod.settings, "TESTMU_IDLE_TIMEOUT", None)
    windows = """\
platforms:
  - os: Windows
    osVersion: 11
    browserName: chrome
    browserVersion: latest
"""
    fixed = normalize_testmu_yml(windows)
    assert "idleTimeout" not in fixed
    assert "realMobile" not in fixed


def test_preserves_existing_idle_timeout(idle_timeout_300: None) -> None:
    raw = """\
platforms:
  - os: Windows
    osVersion: 11
    browserName: chrome
    browserVersion: latest
parallelsPerPlatform: 1
idleTimeout: 120
"""
    fixed = normalize_testmu_yml(raw)
    assert "idleTimeout: 120" in fixed
    assert "idleTimeout: 300" not in fixed


def test_multi_device_injects_each_entry(idle_timeout_300: None) -> None:
    raw = """\
platforms:
  - browserName: safari
    osVersion: 17
    deviceName: iPhone 15 Pro Max
  - browserName: safari
    osVersion: "18"
    deviceName: "iPhone 14"
"""
    fixed = normalize_testmu_yml(raw)
    assert fixed.count("isRealMobile: true") == 2
    assert 'osVersion: "18"' not in fixed
    assert "osVersion: 18" in fixed
    assert 'deviceName: "iPhone 14"' not in fixed
    assert "deviceName: iPhone 14" in fixed
    assert "idleTimeout: 300" in fixed
