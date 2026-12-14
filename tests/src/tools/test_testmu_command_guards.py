"""Tests for TestMu layout command-shape helpers."""

from src.tools.testmu_command_guards import (
    as_command_list,
    is_local_playwright_test_command,
    is_playwright_sdk_internals_probe,
    is_testmu_sdk_command,
    local_playwright_looks_like_chromium_heal,
)


def test_as_command_list() -> None:
    assert as_command_list({"command": ["npx", "tsc", "--noEmit"]}) == [  # nosec
        "npx",
        "tsc",
        "--noEmit",
    ]
    assert as_command_list({"command": "npx tsc --noEmit"})[0] == "npx"  # nosec


def test_testmu_sdk_detected() -> None:
    assert is_testmu_sdk_command(  # nosec
        ["npx", "playwright-node-sdk", "playwright", "test", "playwright/tests/"]
    )
    assert is_testmu_sdk_command(  # nosec
        ["npx", "hyperexecute", "playwright", "test", "playwright/tests/"]
    )
    assert not is_testmu_sdk_command(  # nosec
        ["npx", "playwright", "test", "--project=chromium"]
    )


def test_local_chromium_heal_detected() -> None:
    assert local_playwright_looks_like_chromium_heal(  # nosec
        [
            "npx",
            "playwright",
            "test",
            "playwright/tests/x.spec.ts",
            "--project=chromium",
            "--reporter=list",
        ]
    )
    assert is_local_playwright_test_command(  # nosec
        ["npx", "playwright", "test", "playwright/tests/"]
    )
    assert not local_playwright_looks_like_chromium_heal(  # nosec
        ["npx", "hyperexecute", "playwright", "test", "playwright/tests/"]
    )


def test_sdk_internals_probe_detected() -> None:
    assert is_playwright_sdk_internals_probe(  # nosec
        [
            "grep",
            "-n",
            "helper.js",
            "node_modules/@lambdatest/playwright-node-sdk/dist/helper/helper.js",
        ]
    )
    assert not is_playwright_sdk_internals_probe(  # nosec
        ["npx", "playwright-node-sdk", "playwright", "test"]
    )
