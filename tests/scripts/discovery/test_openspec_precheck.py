from __future__ import annotations

import pytest

from scripts.discovery import openspec_precheck as check

REPO = "your-org/demo"
PR = f"https://github.com/{REPO}/pull/12"
FEATURE = "openspec/changes/fix-login"
ARCHIVE = "openspec/changes/archive/2026-09-04-fix-login"


@pytest.mark.parametrize(
    "spec",
    [
        "## REMOVED Requirements\n### Requirement: Old login\n**Reason:** Retired.\n**Migration:** Use SSO.\n",
        "## RENAMED Requirements\n- FROM: `### Requirement: Login`\n- TO: `### Requirement: SSO`\n",
    ],
)
def test_non_additive_deltas_are_not_rejected_for_missing_scenarios(monkeypatch, spec):
    tree, contents = _github_data(
        {
            f"{FEATURE}/proposal.md": "## Why\nRetire login",
            f"{FEATURE}/tasks.md": "- [x] Implement\n",
            f"{FEATURE}/specs/login/spec.md": spec,
        }
    )
    monkeypatch.setattr(
        check,
        "_get_json",
        lambda _client, path, _token: {"head": {"sha": "a" * 40}}
        if "/pulls/" in path
        else tree,
    )
    monkeypatch.setattr(
        check, "_read_blob", lambda _client, _repo, sha, _token: contents[sha]
    )
    result = check.run_precheck(
        repository=REPO, implementation_pr=PR, feature_path=FEATURE, token="token"
    )
    assert result.status == "skipped"


def _github_data(files: dict[str, str]) -> tuple[dict, dict[str, str]]:
    blobs = {path: str(index) for index, path in enumerate(files, 1)}
    tree = {
        "tree": [
            {"path": path, "sha": sha, "type": "blob"} for path, sha in blobs.items()
        ]
    }
    return tree, {sha: files[path] for path, sha in blobs.items()}


def test_precheck_accepts_archived_complete_change(monkeypatch) -> None:
    tree, contents = _github_data(
        {
            f"{ARCHIVE}/proposal.md": "## Why\n",
            f"{ARCHIVE}/tasks.md": "- [x] 1.1 Implement\n",
            f"{ARCHIVE}/specs/login/spec.md": (
                "### Requirement: Login works\n\n"
                "#### Scenario: Valid login\n\n- **WHEN** valid\n- **THEN** open\n"
            ),
        }
    )

    def fake_get(_client, path: str, _token: str):
        return {"head": {"sha": "a" * 40}} if "/pulls/" in path else tree

    monkeypatch.setattr(check, "_get_json", fake_get)
    monkeypatch.setattr(
        check,
        "_read_blob",
        lambda _client, _repo, sha, _token: contents[sha],
    )

    result = check.run_precheck(
        repository=REPO,
        implementation_pr=PR,
        feature_path=FEATURE,
        token="token",
    )

    assert result.status == "passed"
    assert "1 requirement(s), 1 scenario(s)" in result.evidence


def test_precheck_fails_before_agent_for_unchecked_task(monkeypatch) -> None:
    tree, contents = _github_data(
        {
            f"{FEATURE}/proposal.md": "## Why\n",
            f"{FEATURE}/tasks.md": "- [ ] 1.1 Implement login\n",
            f"{FEATURE}/specs/login/spec.md": (
                "### Requirement: Login works\n\n#### Scenario: Valid login\n"
            ),
        }
    )
    monkeypatch.setattr(
        check,
        "_get_json",
        lambda _client, path, _token: (
            {"head": {"sha": "a" * 40}} if "/pulls/" in path else tree
        ),
    )
    monkeypatch.setattr(
        check,
        "_read_blob",
        lambda _client, _repo, sha, _token: contents[sha],
    )

    result = check.run_precheck(
        repository=REPO,
        implementation_pr=PR,
        feature_path=FEATURE,
        token="token",
    )

    assert result.failed
    assert "Unchecked task: 1.1 Implement login" in result.evidence


def test_precheck_skips_when_change_path_is_unresolved() -> None:
    result = check.run_precheck(
        repository=REPO,
        implementation_pr=PR,
        feature_path="",
        token="token",
    )
    assert result.status == "skipped"


def test_precheck_decodes_wrapped_github_blobs_and_detects_incomplete_task(monkeypatch):
    import base64

    files = {
        f"{FEATURE}/proposal.md": "## Why\n",
        f"{FEATURE}/tasks.md": "- [ ] Implement responsive checkout\n",
        f"{FEATURE}/specs/login/spec.md": "### Requirement: Login\n#### Scenario: Valid login\n",
    }
    tree, contents = _github_data(files)

    def github(_client, path, _token):
        if "/pulls/" in path:
            return {"head": {"sha": "a" * 40}}
        if "/git/trees/" in path:
            return tree
        return {
            "encoding": "base64",
            "content": base64.encodebytes(
                contents[path.rsplit("/", 1)[1]].encode()
            ).decode(),
        }

    monkeypatch.setattr(check, "_get_json", github)
    result = check.run_precheck(
        repository=REPO, implementation_pr=PR, feature_path=FEATURE, token="token"
    )
    assert result.failed
    assert "responsive checkout" in result.evidence
    assert result.head_sha == "a" * 40
