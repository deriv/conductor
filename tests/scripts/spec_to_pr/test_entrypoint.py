from __future__ import annotations

from unittest.mock import patch

import pytest

from scripts.spec_to_pr import run_spec_to_pr_agent as entrypoint


def test_requires_feature_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FEATURE_PATH", raising=False)

    with pytest.raises(RuntimeError, match="FEATURE_PATH is required"):
        entrypoint.main()


def test_delegates_feature_path_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FEATURE_PATH", "openspec/changes/align-home")

    with patch.object(entrypoint, "_run_shared_agent") as run_shared:
        entrypoint.main()

    run_shared.assert_called_once_with()


def test_finalize_flag_skips_shared_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FEATURE_PATH", raising=False)
    monkeypatch.setattr(
        entrypoint.sys, "argv", ["run_spec_to_pr_agent.py", "--finalize-if-archived"]
    )

    with (
        patch.object(entrypoint, "finalize_if_archived") as finalize,
        patch.object(entrypoint, "_run_shared_agent") as run_shared,
    ):
        entrypoint.main()

    finalize.assert_called_once_with()
    run_shared.assert_not_called()
