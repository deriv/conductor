"""Normalize TestMu / HyperExecute / leftover Automate yml platforms.

Strips surrounding quotes on mobile capability scalars, rewrites leftover
``realMobile`` to ``isRealMobile``, and injects ``isRealMobile: true`` on
mobile-shaped platform entries (those with ``deviceName``). Desktop
platforms (``os:`` / ``platform:`` Windows) are left alone.

Also expands flattened single-line YAML that agents sometimes write as one
space-separated string — the previous line-anchored regexes no-op'd on that.

Injects top-level ``idleTimeout`` from ``settings.TESTMU_IDLE_TIMEOUT`` when
that setting is set and the key is absent — so cloud sessions do not die on
the hub default idle during slow navigations.

Injects ``user: ${LT_USERNAME}`` / ``accessKey: ${LT_ACCESS_KEY}`` when those
keys are absent. playwright-node-sdk reads credentials from YAML only; env
vars are used after interpolation, not instead of the keys.
"""

from __future__ import annotations

import os
import re

from src.config.settings import settings

# Mid-line or start-of-line quoted mobile caps (flattened or pretty YAML).
_QUOTED_CAP = re.compile(
    r'((?:-\s+)?(?:deviceName|osVersion|platformVersion|browserName)\s*:\s*)(["\'])(.*?)\2'
)
_LEGACY_REAL_MOBILE = re.compile(r"\brealMobile\s*:", re.IGNORECASE)

_LIST_ITEM = re.compile(r"^(\s*)-\s+\S")
_DEVICE_NAME = re.compile(r"^\s*(?:-\s+)?deviceName\s*:", re.IGNORECASE)
_REAL_MOBILE = re.compile(
    r"^\s*(?:-\s+)?(?:realMobile|isRealMobile)\s*:", re.IGNORECASE
)
_HAS_DEVICE_NAME = re.compile(r"(?:^|[\s-])deviceName\s*:", re.IGNORECASE)
_HAS_REAL_MOBILE = re.compile(
    r"(?:^|[\s-])(?:realMobile|isRealMobile)\s*:", re.IGNORECASE
)
_HAS_IDLE_TIMEOUT = re.compile(r"(?:^|[\s-])idleTimeout\s*:", re.IGNORECASE)
# ``user:`` must not match leftover ``userName:`` (BrowserStack).
_HAS_SDK_USER = re.compile(r"(?:^|[\s-])user\s*:", re.IGNORECASE)
_HAS_SDK_ACCESS_KEY = re.compile(r"(?:^|[\s-])accessKey\s*:", re.IGNORECASE)
_WINDOWS_OS = re.compile(r"(?:^|[\s-])(?:os|platform)\s*:\s*Windows\b", re.IGNORECASE)
_CHROME_BROWSER = re.compile(r"(?:^|[\s-])browserName\s*:\s*chrome\b", re.IGNORECASE)
SDK_USER_REF = "user: ${LT_USERNAME}"
SDK_ACCESS_KEY_REF = "accessKey: ${LT_ACCESS_KEY}"

# Top-level keys commonly mashed onto one line by write_file.
_TOP_LEVEL_KEYS = (
    "userName",
    "user",
    "accessKey",
    "framework",
    "projectName",
    "buildName",
    "build",
    "name",
    "platforms",
    "parallelsPerPlatform",
    "tunnel",
    "debug",
    "networkLogs",
    "network",
    "consoleLogs",
    "console",
    "visual",
    "autoHeal",
    "video",
    "testObservability",
    "idleTimeout",
    "app",
    "geoLocation",
    "playwrightConfigOptions",
)

_PLATFORM_FIELD = (
    "deviceName|osVersion|browserName|browserVersion|realMobile|isRealMobile|"
    "os|platform|platformVersion|platformName"
)


_CLOUD_YML_NAMES = frozenset(
    {
        "testmu.yml",
        "hyperexecute.yaml",
        "hyperexecute.yml",
        "lambdatest.yml",
    }
)


def is_testmu_yml_path(file_path: str) -> bool:
    """Return True when *file_path* is a TestMu/HyperExecute/legacy Automate yml."""
    return os.path.basename(os.path.normpath(file_path or "")) in _CLOUD_YML_NAMES


def testmu_yml_has_mobile_device(content: str) -> bool:
    """Return True when content declares a real-device ``deviceName`` platform."""
    return bool(content and _HAS_DEVICE_NAME.search(content))


def testmu_yml_is_windows_chrome(content: str) -> bool:
    """Return True when platforms are Automate Windows + Chrome (authoring shape)."""
    if not content or testmu_yml_has_mobile_device(content):
        return False
    return bool(_WINDOWS_OS.search(content) and _CHROME_BROWSER.search(content))


def normalize_testmu_yml(content: str) -> str:
    """Return *content* with mobile caps fixed and idleTimeout injected when configured."""
    if not content:
        return content
    expanded = expand_flattened_testmu_yml(content)
    unquoted = _QUOTED_CAP.sub(r"\1\3", expanded)
    renamed = _LEGACY_REAL_MOBILE.sub("isRealMobile:", unquoted)
    with_mobile = _inject_real_mobile(renamed)
    return _inject_idle_timeout(_inject_sdk_credential_refs(with_mobile))


def expand_flattened_testmu_yml(content: str) -> str:
    """Turn space-mashed cloud Automate yml into multiline YAML when needed.

    Agents sometimes write the whole file as one line
    ``platforms: - deviceName: "…" osVersion: "…"``. Line-anchored fixups cannot
    see those caps — expand first.
    """
    stripped = content.strip()
    if not stripped:
        return content
    # Already pretty enough
    if stripped.count("\n") >= 3:
        return content

    text = " " + stripped
    for key in _TOP_LEVEL_KEYS:
        text = re.sub(rf"\s+({re.escape(key)}\s*:)", r"\n\1", text)
    text = text.lstrip("\n ")

    text = re.sub(r"(platforms\s*:)\s*-\s+", r"\1\n  - ", text)

    # Peel trailing platform fields onto indented lines under the list item.
    field = _PLATFORM_FIELD
    for _ in range(12):
        nxt = re.sub(
            rf"(^  - .+?)[ \t]+((?:{field})\s*:)",
            r"\1\n    \2",
            text,
            count=1,
            flags=re.MULTILINE,
        )
        if nxt == text:
            break
        text = nxt

    if content.endswith(("\n", "\r\n")) and not text.endswith(("\n", "\r\n")):
        text += "\n"
    elif not content.endswith(("\n", "\r\n")) and text.endswith("\n"):
        text = text.rstrip("\n")
    return text


def _inject_sdk_credential_refs(content: str) -> str:
    """Insert YAML env interpolations the Playwright Node SDK requires.

    The SDK errors with ``LambdaTest credentials are required in configuration``
    when ``user`` / ``accessKey`` are missing, even if ``LT_*`` is already in
    the process environment. Interpolation only — never literal secrets.
    """
    if not content:
        return content
    need_user = _HAS_SDK_USER.search(content) is None
    need_key = _HAS_SDK_ACCESS_KEY.search(content) is None
    if not need_user and not need_key:
        return content
    added = []
    if need_user:
        added.append(SDK_USER_REF)
    if need_key:
        added.append(SDK_ACCESS_KEY_REF)
    block = "\n".join(added) + "\n"
    if content.count("\n") < 2:
        return block + content.lstrip("\n")

    lines = content.splitlines(keepends=True)
    insert_at = 0
    for i, line in enumerate(lines):
        if line.lstrip().startswith("#"):
            insert_at = i + 1
            continue
        break
    out = lines[:insert_at] + [block] + lines[insert_at:]
    result = "".join(out)
    if content.endswith(("\n", "\r\n")) and not result.endswith(("\n", "\r\n")):
        result += "\n"
    return result


def _inject_idle_timeout(content: str) -> str:
    """Insert top-level ``idleTimeout`` from settings when the key is absent."""
    timeout = settings.TESTMU_IDLE_TIMEOUT
    if not content or timeout is None or _HAS_IDLE_TIMEOUT.search(content):
        return content
    # Flattened leftovers that still could not be block-parsed
    if content.count("\n") < 2:
        return content.rstrip() + f"\nidleTimeout: {timeout}\n"

    lines = content.splitlines(keepends=True)
    insert_at = len(lines)
    for i, line in enumerate(lines):
        if re.match(r"parallelsPerPlatform\s*:", line.lstrip(), re.IGNORECASE):
            insert_at = i + 1
            break

    idle_line = f"idleTimeout: {timeout}\n"
    out = lines[:insert_at] + [idle_line] + lines[insert_at:]
    result = "".join(out)
    if content.endswith(("\n", "\r\n")) and not result.endswith(("\n", "\r\n")):
        result += "\n"
    return result


def _inject_real_mobile(content: str) -> str:
    """Insert ``isRealMobile: true`` on mobile platform blocks that lack it."""
    # Flattened leftovers that still could not be block-parsed
    if (
        _HAS_DEVICE_NAME.search(content)
        and not _HAS_REAL_MOBILE.search(content)
        and content.count("\n") < 2
    ):
        return content.rstrip() + "\nisRealMobile: true\n"

    lines = content.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        match = _LIST_ITEM.match(lines[i])
        if not match:
            out.append(lines[i])
            i += 1
            continue

        item_indent = match.group(1)
        body_prefix = item_indent + "  "
        block_start = i
        i += 1
        while i < n:
            line = lines[i]
            stripped = line.lstrip("\r\n")
            if not stripped.strip():
                j = i + 1
                while j < n and not lines[j].strip():
                    j += 1
                if j < n and lines[j].startswith(body_prefix):
                    i += 1
                    continue
                break
            if _LIST_ITEM.match(line) and line.startswith(item_indent + "-"):
                break
            if line.startswith(body_prefix):
                i += 1
                continue
            break

        block = lines[block_start:i]
        if any(_DEVICE_NAME.match(ln) for ln in block) and not any(
            _REAL_MOBILE.match(ln) for ln in block
        ):
            block = [*block, f"{body_prefix}isRealMobile: true\n"]
        out.extend(block)

    result = "".join(out)
    if content.endswith(("\n", "\r\n")) and not result.endswith(("\n", "\r\n")):
        result += "\n"
    return result
