"""Shared rolling-deploy continue contract."""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import MagicMock

import adk_server
from src.resume import RESUME_CONTINUE_TEXT, continue_content, session_is_resumable

_REPO = Path(__file__).resolve().parents[2]


def _module_imports_resume(relpath: str) -> bool:
    tree = ast.parse((_REPO / relpath).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "src.resume":
            names = {alias.name for alias in node.names}
            if "RESUME_CONTINUE_TEXT" in names or "continue_content" in names:
                return True
            if "session_is_resumable" in names:
                return True
    return False


def test_continue_content_is_user_role_and_does_not_include_a_prompt() -> None:
    original = "please create the pull request now"
    content = continue_content()
    assert content.role == "user"
    texts = [p.text for p in (content.parts or []) if getattr(p, "text", None)]
    assert texts == [RESUME_CONTINUE_TEXT]
    assert original not in texts


def test_run_sse_cron_and_ci_import_the_shared_continue_text() -> None:
    assert _module_imports_resume("adk_server.py")
    assert _module_imports_resume("src/cron/runner.py")
    assert _module_imports_resume("src/ci_browser_jobs/poller.py")
    resume_body = adk_server._run_message_from_body({"resumeSession": True})
    assert resume_body.parts[0].text == RESUME_CONTINUE_TEXT


def test_session_is_resumable_requires_events() -> None:
    assert session_is_resumable(None) is False
    assert session_is_resumable(MagicMock(events=[])) is False
    assert session_is_resumable(MagicMock(events=[object()])) is True
