from __future__ import annotations

import base64
import hashlib
import io
import json
from unittest.mock import MagicMock

import pytest
from PIL import Image

from scripts.issue_to_pr.spec_context import (
    PullRequestContext,
    SpecContext,
    SpecKitArtifact,
)
from src.config.settings import settings
from src.tools.visual_acceptance_pr_tools import validate_visual_implementation_pr


def _png_bytes() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (1280, 800), "white").save(output, format="PNG")
    return output.getvalue()


PNG_BYTES = _png_bytes()
PNG_SHA256 = hashlib.sha256(PNG_BYTES).hexdigest()


CONTRACT = f"""
version: 1
figma_required: true
thresholds: {{screenshot: 0.95, dom: 0.95, styles: 0.95}}
targets:
  - id: home-desktop
    route: /home
    state: populated
    fixture: home.populated
    baseline: openspec/changes/align-home/reference-screenshots/home-desktop.png
    baseline_sha256: {PNG_SHA256}
    viewport: {{width: 1280, height: 800}}
    figma: {{file_key: abc123, node_id: '1:2', node_type: FRAME}}
""".strip()


def _response(payload: object) -> MagicMock:
    response = MagicMock()
    response.raise_for_status.return_value = None
    response.json.return_value = payload
    return response


def _spec() -> SpecContext:
    return SpecContext(
        repository="owner/repo",
        feature_path="openspec/changes/align-home",
        spec_path="openspec/changes/align-home/proposal.md",
        spec_content="Figma alignment",
        artifacts=(
            SpecKitArtifact(
                "openspec/changes/align-home/proposal.md", "Figma alignment", True
            ),
            SpecKitArtifact(
                "openspec/changes/align-home/visual-acceptance.yaml", CONTRACT
            ),
        ),
        spec_diff="",
        file_status="added",
        source_pr=PullRequestContext(
            repository="owner/repo",
            number=7,
            title="spec",
            body="",
            state="closed",
            merged=True,
            html_url="https://github.com/owner/repo/pull/7",
            merge_commit_sha="source",
            base_ref="main",
            head_ref="spec",
            author="octocat",
            head_repository="owner/repo",
            head_sha="source",
        ),
    )


def _evidence(score: float = 0.97) -> dict:
    return {
        "version": 1,
        "targets": [
            {
                "id": "home-desktop",
                "scores": {"screenshot": 1.0, "dom": score, "styles": score},
                "artifacts": {
                    "baseline": "openspec/changes/align-home/reference-screenshots/home-desktop.png",
                    "candidate": "visual/candidate.png",
                    "diff": "visual/diff.png",
                    "dom_input": "visual/aria.txt",
                    "dom": "visual/dom.json",
                    "styles_input": "visual/styles-input.json",
                    "styles": "visual/styles.json",
                },
            }
        ],
    }


def _client(files: list[dict], evidence: dict) -> MagicMock:
    client = MagicMock()

    def get(url, **kwargs):
        if url.endswith("/pulls/12"):
            return _response({"head": {"sha": "head123"}})
        if url.endswith("/pulls/12/files"):
            return _response(files)
        if url.endswith("/visual-evidence.json"):
            encoded = base64.b64encode(json.dumps(evidence).encode()).decode()
            return _response({"encoding": "base64", "content": encoded})
        if url.endswith("/dom.json"):
            report = {
                "file_key": "abc123",
                "node_id": "1:2",
                "score": evidence["targets"][0]["scores"]["dom"],
                "figma_text_count": 10,
                "live_text_count": 10,
            }
            encoded = base64.b64encode(json.dumps(report).encode()).decode()
            return _response({"encoding": "base64", "content": encoded})
        if url.endswith("/aria.txt"):
            encoded = base64.b64encode(b'heading "Home"').decode()
            return _response({"encoding": "base64", "content": encoded})
        if url.endswith("/styles-input.json"):
            encoded = base64.b64encode(b"[]").decode()
            return _response({"encoding": "base64", "content": encoded})
        if url.endswith("/styles.json"):
            report = {
                "file_key": "abc123",
                "node_id": "1:2",
                "match_score": evidence["targets"][0]["scores"]["styles"],
                "figma_element_count": 10,
                "matched_count": 10,
            }
            encoded = base64.b64encode(json.dumps(report).encode()).decode()
            return _response({"encoding": "base64", "content": encoded})
        if "/contents/" in url:
            encoded = base64.b64encode(PNG_BYTES).decode()
            return _response({"encoding": "base64", "content": encoded})
        raise AssertionError(url)

    client.get.side_effect = get
    return client


def test_visual_pr_gate_accepts_isolated_passing_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "FIGMA_ACCESS_TOKEN", "figd_test_token")
    files = [
        {
            "filename": "openspec/changes/archive/2026-08-12-align-home/visual-evidence.json"
        },
        {"filename": "src/features/Home.tsx"},
        {"filename": "visual/candidate.png"},
        {"filename": "visual/diff.png"},
        {"filename": "visual/aria.txt"},
        {"filename": "visual/dom.json"},
        {"filename": "visual/styles-input.json"},
        {"filename": "visual/styles.json"},
    ]

    result = validate_visual_implementation_pr(
        "token",
        _spec(),
        "https://github.com/owner/repo/pull/12",
        client=_client(files, _evidence()),
        figma_baseline_validator=lambda _target, _baseline: [],
        dom_diff_fn=lambda *_args: {"score": 0.97},
        styles_diff_fn=lambda *_args: {"match_score": 0.97},
    )

    assert result["ok"] is True


def test_visual_pr_gate_skips_when_figma_token_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "FIGMA_ACCESS_TOKEN", "")

    result = validate_visual_implementation_pr(
        "token",
        _spec(),
        "https://github.com/owner/repo/pull/12",
    )

    assert result["ok"] is True
    assert result["required"] is False
    assert result["skipped_reason"] == "FIGMA_ACCESS_TOKEN is not configured"


def test_visual_pr_gate_rejects_other_changes_and_low_scores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "FIGMA_ACCESS_TOKEN", "figd_test_token")
    files = [
        {
            "filename": "openspec/changes/archive/2026-08-12-align-home/visual-evidence.json"
        },
        {"filename": "openspec/changes/archive/2026-08-12-align-options/tasks.md"},
        {"filename": "visual/candidate.png"},
        {"filename": "visual/diff.png"},
        {"filename": "visual/aria.txt"},
        {"filename": "visual/dom.json"},
        {"filename": "visual/styles-input.json"},
        {"filename": "visual/styles.json"},
    ]

    result = validate_visual_implementation_pr(
        "token",
        _spec(),
        "https://github.com/owner/repo/pull/12",
        client=_client(files, _evidence(0.8)),
        figma_baseline_validator=lambda _target, _baseline: [],
        dom_diff_fn=lambda *_args: {"score": 0.97},
        styles_diff_fn=lambda *_args: {"match_score": 0.97},
    )

    assert result["ok"] is False
    assert any("other OpenSpec changes" in error for error in result["errors"])
    assert any("below 0.9500" in error for error in result["errors"])


def test_visual_pr_gate_rejects_uncommitted_generated_artifacts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "FIGMA_ACCESS_TOKEN", "figd_test_token")
    files = [
        {
            "filename": "openspec/changes/archive/2026-08-12-align-home/visual-evidence.json"
        },
    ]

    result = validate_visual_implementation_pr(
        "token",
        _spec(),
        "https://github.com/owner/repo/pull/12",
        client=_client(files, _evidence()),
        figma_baseline_validator=lambda _target, _baseline: [],
        dom_diff_fn=lambda *_args: {"score": 0.97},
        styles_diff_fn=lambda *_args: {"match_score": 0.97},
    )

    assert result["ok"] is False
    assert any(
        "not included in the implementation PR" in error for error in result["errors"]
    )
