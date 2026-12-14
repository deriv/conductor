from unittest.mock import Mock

import pytest

from spec_agent.tools import artifact_bundle as bundle
from tests.conftest import restore_attrs, wrap_async_attrs


@pytest.fixture(autouse=True)
def _drive_write_artifacts():
    originals = wrap_async_attrs(bundle, "openspec_write_artifacts")
    yield
    restore_attrs(bundle, originals)


@pytest.fixture
def tools(monkeypatch):
    monkeypatch.setattr(bundle, "_require_write", lambda _: None)
    write = Mock(return_value={"success": True})
    validate = Mock(return_value={"ok": True})
    monkeypatch.setattr(bundle, "write_file", write)
    monkeypatch.setattr(bundle, "openspec_validate_item", validate)
    return write, validate


def test_bundle_validates_complete_writes_and_returns_real_result(tools, tmp_path):
    write, validate = tools
    result = bundle.openspec_write_artifacts(
        str(tmp_path), "checkout", {"proposal.md": "Why", "tasks.md": "- [ ] implement"}
    )
    assert result["written"] == ["proposal.md", "tasks.md"]
    assert write.call_count == 2
    validate.assert_called_once_with(
        project_path=str(tmp_path),
        item_name="checkout",
        item_type="change",
        strict=True,
    )


def test_partial_write_failure_is_not_reported_as_delivery(tools, tmp_path):
    write, validate = tools
    write.side_effect = [{"success": True}, {"error": "disk full"}]
    result = bundle.openspec_write_artifacts(
        str(tmp_path), "checkout", {"proposal.md": "Why", "tasks.md": "Steps"}
    )
    assert result["ok"] is False
    assert result["written"] == ["proposal.md"]
    validate.assert_not_called()


def test_failed_validation_preserves_drafts_but_never_claims_success(tools, tmp_path):
    _, validate = tools
    validate.return_value = {"ok": False, "stdout": "Missing scenario"}
    result = bundle.openspec_write_artifacts(
        str(tmp_path), "checkout", {"proposal.md": "Why"}
    )
    assert result["ok"] is False
    assert result["written"] == ["proposal.md"]
    assert result["validation"]["stdout"] == "Missing scenario"


@pytest.mark.parametrize(
    "path",
    [
        "../tasks.md",
        "specs/../tasks.md",
        "/tmp/tasks.md",
        ".env",
        "specs/login/../../design.md",
    ],
)
def test_bundle_validates_all_paths_before_writing(tools, tmp_path, path):
    write, validate = tools
    result = bundle.openspec_write_artifacts(
        str(tmp_path), "checkout", {"proposal.md": "Why", path: "escape"}
    )
    assert result["ok"] is False
    write.assert_not_called()
    validate.assert_not_called()


def test_bundle_respects_write_authorization(monkeypatch, tmp_path):
    monkeypatch.setattr(
        bundle, "_require_write", lambda _: {"ok": False, "error": "forbidden"}
    )
    assert (
        bundle.openspec_write_artifacts(
            str(tmp_path), "checkout", {"proposal.md": "Why"}
        )["error"]
        == "forbidden"
    )
