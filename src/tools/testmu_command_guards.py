"""Command-shape helpers for TestMu HyperExecute layout discovery guards."""

from __future__ import annotations

import os
from typing import Any


def as_command_list(args: dict[str, Any]) -> list[str]:
    """Normalize ``run_command`` args into a flat argv list."""
    command = args.get("command")
    if isinstance(command, list):
        return [str(part) for part in command]
    if isinstance(command, str) and command.strip():
        return command.split()
    return []


def is_testmu_sdk_command(command: list[str]) -> bool:
    """Return True for Playwright Node SDK / HyperExecute runs."""
    names = {os.path.basename(part) for part in command}
    return bool(names & {"playwright-node-sdk", "hyperexecute"})


def is_local_playwright_test_command(command: list[str]) -> bool:
    """Return True for bare local ``playwright test`` (not HyperExecute).

    These local chromium runs are not the cloud verdict and must not
    substitute for Windows Chrome authoring/heal when the layout skill is loaded.
    """
    if not command or is_testmu_sdk_command(command):
        return False
    basenames = [os.path.basename(part) for part in command]
    try:
        idx = basenames.index("playwright")
    except ValueError:
        return False
    return idx + 1 < len(command) and command[idx + 1] == "test"


def is_playwright_sdk_internals_probe(command: list[str]) -> bool:
    """True when the agent is grepping LambdaTest SDK internals instead of pinning Playwright."""
    if not command:
        return False
    joined = " ".join(command).lower()
    if "playwright-node-sdk" not in joined and "@lambdatest/" not in joined:
        return False
    probe = os.path.basename(command[0]) in {
        "grep",
        "rg",
        "ag",
        "cat",
        "head",
        "tail",
        "less",
        "more",
    }
    if not probe:
        return False
    return any(
        token in joined
        for token in ("helper.js", "configloader", "projectutils", "modifyplaywright")
    )


def local_playwright_looks_like_chromium_heal(command: list[str]) -> bool:
    """True when the local playwright test targets chromium / a local project."""
    if not is_local_playwright_test_command(command):
        return False
    joined = " ".join(command).lower()
    if "--project=chromium" in joined or "--project chromium" in joined:
        return True
    if "--project=testmu" in joined or "--project=lambdatest" in joined:
        return False
    return True
