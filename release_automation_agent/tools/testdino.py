"""TestDino tools for Release Automation result reporting."""

from __future__ import annotations

import json
import re
from urllib.parse import quote, urlparse

import httpx

from src.config.settings import settings

from ..logging import setup_logger

logger = setup_logger()

_TESTDINO_API = "https://api.testdino.com/api/public/v1"
_TESTDINO_ALLOWED_HOST = "testdino.com"
_PROJECT_RE = re.compile(r"project_[a-zA-Z0-9_-]+")
_RUN_RE = re.compile(r"test_run_[a-zA-Z0-9_-]+")
_PROJECT_IN_TEXT_RE = re.compile(r"project_[a-zA-Z0-9_-]+")
_RUN_IN_TEXT_RE = re.compile(r"test_run_[a-zA-Z0-9_-]+")
_FAILED_STATUSES = {"failed", "timedout"}
_MAX_FAILED_TESTS = 20
_MAX_RESPONSE_BYTES = 5 * 1024 * 1024


def _is_valid_testdino_url(url: str) -> bool:
    """Return True when url is an HTTPS TestDino URL."""
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        return parsed.scheme == "https" and (
            host == _TESTDINO_ALLOWED_HOST
            or host.endswith(f".{_TESTDINO_ALLOWED_HOST}")
        )
    except ValueError:
        return False


def _extract_id(pattern: re.Pattern[str], *values: str) -> str:
    """Extract the first matching TestDino identifier from text values."""
    for value in values:
        match = pattern.search(value or "")
        if match:
            return match.group(0)
    return ""


def _normalise_status(status: object) -> str:
    """Normalise TestDino status values for comparison."""
    return re.sub(r"[^a-z]", "", str(status or "").lower())


def _escape_slack_text(text: object) -> str:
    """Escape Slack mrkdwn control characters in API-supplied text."""
    return (
        str(text or "Unknown test")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", " ")
        .strip()
        or "Unknown test"
    )


def get_testdino_failed_tests(
    testdino_run_url: str = "",
    testdino_run_id: str = "",
    testdino_project_id: str = "",
    max_tests: int = _MAX_FAILED_TESTS,
) -> str:
    """Fetch non-flaky failed TestDino test cases and return Slack-ready links.

    Use this after a Playwright/TestDino workflow completes and the workflow
    output contains a TestDino run URL or run ID. The tool reports only test
    cases whose final TestDino status is failed/timed-out; flaky, retried,
    passed, and skipped cases are omitted.

    Args:
        testdino_run_url: Full TestDino run URL, if present in workflow output.
        testdino_run_id: TestDino run ID such as ``test_run_xxx``. Optional when
            the run URL contains the ID.
        testdino_project_id: TestDino project ID such as ``project_xxx``.
            Optional when configured in settings or present in the run URL.
        max_tests: Maximum failed tests to include. Defaults to 20.

    Returns:
        A Slack mrkdwn summary with per-test TestDino links, or an error/fallback
        message that can be shown to the user.

    """
    token = settings.RELEASE_AUTOMATION_TESTDINO_ACCESS_TOKEN
    if not token:
        return (
            "TestDino failed-test links unavailable: "
            "RELEASE_AUTOMATION_TESTDINO_ACCESS_TOKEN is not configured."
        )

    project_id = (
        testdino_project_id
        or settings.RELEASE_AUTOMATION_TESTDINO_PROJECT_ID
        or _extract_id(_PROJECT_IN_TEXT_RE, testdino_run_url)
    )
    run_id = testdino_run_id or _extract_id(_RUN_IN_TEXT_RE, testdino_run_url)

    if not _PROJECT_RE.fullmatch(project_id or ""):
        return (
            "TestDino failed-test links unavailable: missing or invalid "
            "TestDino project ID."
        )
    if not _RUN_RE.fullmatch(run_id or ""):
        return (
            "TestDino failed-test links unavailable: missing or invalid "
            "TestDino run ID."
        )
    if testdino_run_url and not _is_valid_testdino_url(testdino_run_url):
        return (
            "TestDino failed-test links unavailable: "
            "run URL must be a testdino.com HTTPS URL."
        )

    try:
        limit = max(1, min(int(max_tests or _MAX_FAILED_TESTS), 100))
    except (TypeError, ValueError):
        limit = _MAX_FAILED_TESTS
    api_url = f"{_TESTDINO_API}/{project_id}/test-runs/{run_id}?include=errors,specs"

    with httpx.Client() as client:
        try:
            with client.stream(
                "GET",
                api_url,
                headers={"Authorization": f"Bearer {token}"},
                timeout=30,
            ) as response:
                response.raise_for_status()
                content_length = response.headers.get("Content-Length")
                if (
                    content_length
                    and content_length.isdigit()
                    and int(content_length) > _MAX_RESPONSE_BYTES
                ):
                    return (
                        "TestDino failed-test links unavailable: "
                        "response exceeded 5 MB size limit."
                    )

                raw_body = bytearray()
                for chunk in response.iter_bytes():
                    raw_body.extend(chunk)
                    if len(raw_body) > _MAX_RESPONSE_BYTES:
                        return (
                            "TestDino failed-test links unavailable: "
                            "response exceeded 5 MB size limit."
                        )
        except httpx.HTTPStatusError as exc:
            logger.warning("TestDino API returned HTTP %s", exc.response.status_code)
            return f"TestDino failed-test links unavailable: HTTP {exc.response.status_code}."
        except httpx.RequestError as exc:
            logger.warning("TestDino API request failed: %s", exc)
            return (
                "TestDino failed-test links unavailable: "
                "network error reaching TestDino API."
            )

    try:
        body = json.loads(raw_body)
    except ValueError:
        return "TestDino failed-test links unavailable: invalid JSON response."

    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        return (
            "TestDino failed-test links unavailable: response did not include run data."
        )
    failed_cases: list[dict[str, str]] = []
    seen: set[str] = set()

    for spec in data.get("specs", []) or []:
        for test_case in spec.get("testCases", []) or []:
            if _normalise_status(test_case.get("status")) not in _FAILED_STATUSES:
                continue
            key = (
                test_case.get("id")
                or test_case.get("fullTitle")
                or test_case.get("title")
            )
            if not key or key in seen:
                continue
            seen.add(key)
            failed_cases.append(
                {
                    "id": str(test_case.get("id") or ""),
                    "title": _escape_slack_text(
                        test_case.get("title")
                        or test_case.get("fullTitle")
                        or "Unknown test"
                    ),
                }
            )

    if not failed_cases:
        return "No non-flaky failed or timed-out TestDino tests found."

    base_url = testdino_run_url.rstrip("/") if testdino_run_url else ""
    displayed = failed_cases[:limit]
    lines = [f":x: *Failed TestDino Tests ({len(failed_cases)})*"]
    for test_case in displayed:
        if base_url and test_case["id"]:
            link = (
                f"<{base_url}/{quote(test_case['id'], safe='')}|{test_case['title']}>"
            )
        else:
            link = test_case["title"]
        lines.append(f"• {link}")

    if len(failed_cases) > limit:
        if base_url:
            remaining = len(failed_cases) - limit
            lines.append(f"_...and {remaining} more. <{base_url}|See full report>_")
        else:
            remaining = len(failed_cases) - limit
            lines.append(f"_...and {remaining} more. See full TestDino report._")

    return "\n".join(lines)
