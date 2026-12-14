from unittest.mock import MagicMock

import pytest

from src.tools import result_artifacts as artifacts


def test_artifact_is_written_to_executor_workspace_before_return(monkeypatch):
    monkeypatch.setattr(
        artifacts,
        "resolve_executor_hosted_path",
        lambda path: ("session-1", "/workspace/evidence.txt"),
    )
    write = MagicMock(return_value={"success": True})
    monkeypatch.setattr(artifacts, "call_executor_file_op", write)
    raw = "assertion\nexpected: 403\nreceived: 200\n"
    result = artifacts.save_result_artifact(raw)
    assert write.call_args.args == (
        "write",
        {
            "session_name": "session-1",
            "path": "/workspace/evidence.txt",
            "content": raw,
        },
    )
    assert result["path"].startswith("/tmp/tool-evidence-")
    assert len(result["sha256"]) == 64


@pytest.mark.parametrize("failure", [{"error": "disk full"}, {"success": False}, {}])
def test_failed_executor_write_returns_no_handle(monkeypatch, failure):
    monkeypatch.setattr(
        artifacts, "resolve_executor_hosted_path", lambda path: ("session-1", path)
    )
    monkeypatch.setattr(
        artifacts,
        "call_executor_file_op",
        MagicMock(return_value=failure),
    )
    with pytest.raises(RuntimeError, match="persist"):
        artifacts.save_result_artifact("evidence")
