"""Persist exact text tool results in the same workspace as file-read tools."""

from __future__ import annotations

import hashlib
import os
import uuid

from src.tools.executor_client import call_executor_file_op
from src.utils.ephemeral_tooling_paths import resolve_executor_hosted_path


def _write_private(path: str, text: str) -> None:
    with open(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
        "w",
        encoding="utf-8",
    ) as handle:
        handle.write(text)


def save_result_artifact(text: str) -> dict[str, str | int]:
    """Return a read_text_file handle only after the complete write succeeds."""
    digest = hashlib.sha256(text.encode()).hexdigest()
    # /tmp is the logical executor-workspace namespace; UUID + O_EXCL protects
    # local writes from predictable-name collisions.
    path = f"/tmp/tool-evidence-{uuid.uuid4().hex}.txt"  # nosec B108
    session, executor_path = resolve_executor_hosted_path(path)
    if session is None:
        _write_private(path, text)
    else:
        result = call_executor_file_op(
            "write", {"session_name": session, "path": executor_path, "content": text}
        )
        if result.get("error") or result.get("success") is not True:
            raise RuntimeError(
                "Could not persist tool evidence in the session workspace"
            )
    return {"path": path, "sha256": digest, "chars": len(text)}
