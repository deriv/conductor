from __future__ import annotations

import base64
import hashlib
import io
import json

from PIL import Image

from src.tools import visual_acceptance_tools as vat
from src.tools.visual_acceptance_tools import (
    export_figma_baseline,
    validate_contract_data,
    validate_evidence_data,
    validate_figma_baseline_source,
    validate_visual_acceptance_contract,
    validate_visual_acceptance_evidence,
)
from src.utils import session_workspace as sw


def _png_bytes(width: int = 1280, height: int = 800) -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(output, format="PNG")
    return output.getvalue()


BASELINE_BYTES = _png_bytes()
BASELINE_SHA256 = hashlib.sha256(BASELINE_BYTES).hexdigest()


def _contract() -> dict:
    return {
        "version": 1,
        "figma_required": True,
        "thresholds": {"screenshot": 0.95, "dom": 0.95, "styles": 0.95},
        "targets": [
            {
                "id": "home-desktop-populated",
                "route": "/home",
                "state": "populated",
                "fixture": "home.populated",
                "baseline": "openspec/changes/align-home/reference-screenshots/home-desktop.png",
                "baseline_sha256": BASELINE_SHA256,
                "viewport": {"width": 1280, "height": 800},
                "figma": {"file_key": "abc123", "node_id": "1:2", "node_type": "FRAME"},
            }
        ],
    }


def _evidence(score: float = 0.97) -> dict:
    return {
        "version": 1,
        "targets": [
            {
                "id": "home-desktop-populated",
                "scores": {"screenshot": score, "dom": score, "styles": score},
                "artifacts": {
                    "baseline": "openspec/changes/align-home/reference-screenshots/home-desktop.png",
                    "candidate": "visual/home-candidate.png",
                    "diff": "visual/home-diff.png",
                    "dom_input": "visual/home-aria.txt",
                    "dom": "visual/home-dom.json",
                    "styles_input": "visual/home-styles-input.json",
                    "styles": "visual/home-styles.json",
                },
            }
        ],
    }


def _fake_executor_file_op(files: dict[str, bytes]):
    def call(endpoint: str, payload: dict) -> dict:
        path = payload["path"]
        if endpoint == "stat":
            is_file = path in files
            is_dir = any(
                candidate.startswith(path.rstrip("/") + "/") for candidate in files
            )
            return {
                "exists": is_file or is_dir,
                "is_file": is_file,
                "is_dir": is_dir,
                "size": len(files[path]) if is_file else 0,
            }
        if endpoint == "read_binary":
            if path not in files:
                return {"error": f"File not found: {path}"}
            return {
                "content_base64": base64.b64encode(files[path]).decode("ascii"),
                "size": len(files[path]),
            }
        if endpoint == "write_binary":
            content = base64.b64decode(payload["content_base64"])
            files[path] = content
            return {"success": True, "path": path, "size": len(content)}
        raise AssertionError(f"unexpected executor endpoint: {endpoint}")

    return call


def test_contract_requires_deterministic_fixture() -> None:
    contract = _contract()
    del contract["targets"][0]["fixture"]

    result = validate_contract_data(contract)

    assert result["ok"] is False
    assert any("fixture is required" in error for error in result["errors"])


def test_contract_cannot_lower_configured_threshold() -> None:
    contract = _contract()
    contract["thresholds"]["screenshot"] = 0.8

    result = validate_contract_data(contract)

    assert result["ok"] is False
    assert any("cannot lower" in error for error in result["errors"])


def test_contract_rejects_non_leaf_figma_target() -> None:
    contract = _contract()
    contract["targets"][0]["figma"]["node_type"] = "SECTION"

    result = validate_contract_data(contract)

    assert result["ok"] is False
    assert any(
        "section nodes are not acceptance targets" in error
        for error in result["errors"]
    )


def test_file_contract_rejects_missing_source_baseline(tmp_path) -> None:
    change_dir = tmp_path / "openspec" / "changes" / "align-home"
    change_dir.mkdir(parents=True)
    (change_dir / "visual-acceptance.yaml").write_text(
        f"""
version: 1
figma_required: true
thresholds: {{screenshot: 0.95, dom: 0.95, styles: 0.95}}
targets:
  - id: home-desktop-populated
    route: /home
    state: populated
    fixture: home.populated
    baseline: openspec/changes/align-home/reference-screenshots/home-desktop.png
    baseline_sha256: {BASELINE_SHA256}
    viewport: {{width: 1280, height: 800}}
    figma: {{file_key: abc123, node_id: '1:2', node_type: FRAME}}
""".strip()
    )

    result = validate_visual_acceptance_contract(str(tmp_path), "align-home")

    assert result["ok"] is False
    assert any("baseline does not exist" in error for error in result["errors"])


def test_figma_baseline_source_rejects_wrong_node_type_and_pixels(monkeypatch) -> None:
    black_png = io.BytesIO()
    Image.new("RGB", (1280, 800), "black").save(black_png, format="PNG")
    monkeypatch.setattr(
        "src.tools.figma_tools.figma_get_metadata",
        lambda *_args, **_kwargs: {"outline": {"type": "SECTION"}},
    )
    monkeypatch.setattr(
        "src.tools.figma_tools.figma_get_screenshot",
        lambda *_args, **_kwargs: {
            "base64_png": base64.b64encode(black_png.getvalue()).decode("ascii")
        },
    )

    errors = validate_figma_baseline_source(_contract()["targets"][0], BASELINE_BYTES)

    assert any("node type is SECTION" in error for error in errors)
    assert any("baseline pixels do not match" in error for error in errors)


def test_evidence_fails_below_threshold() -> None:
    result = validate_evidence_data(_contract(), _evidence(0.9))

    assert result["ok"] is False
    assert any("below 0.9500" in error for error in result["errors"])


def test_file_tools_validate_passing_contract_and_evidence(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(
        "src.tools.visual_acceptance_tools.validate_figma_baseline_source",
        lambda _target, _baseline: [],
    )
    change_dir = tmp_path / "openspec" / "changes" / "align-home"
    change_dir.mkdir(parents=True)
    (change_dir / "visual-acceptance.yaml").write_text(
        f"""
version: 1
figma_required: true
thresholds: {{screenshot: 0.95, dom: 0.95, styles: 0.95}}
targets:
  - id: home-desktop-populated
    route: /home
    state: populated
    fixture: home.populated
    baseline: openspec/changes/align-home/reference-screenshots/home-desktop.png
    baseline_sha256: {BASELINE_SHA256}
    viewport: {{width: 1280, height: 800}}
    figma: {{file_key: abc123, node_id: '1:2', node_type: FRAME}}
""".strip()
    )
    (change_dir / "visual-evidence.json").write_text(json.dumps(_evidence()))
    artifact_paths = [
        "openspec/changes/align-home/reference-screenshots/home-desktop.png",
        "visual/home-candidate.png",
        "visual/home-diff.png",
        "visual/home-aria.txt",
        "visual/home-dom.json",
        "visual/home-styles-input.json",
        "visual/home-styles.json",
    ]
    for artifact_path in artifact_paths:
        path = tmp_path / artifact_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            BASELINE_BYTES
            if artifact_path.endswith("home-desktop.png")
            else b"evidence"
        )

    assert (
        validate_visual_acceptance_contract(str(tmp_path), "align-home")["ok"] is True
    )
    assert (
        validate_visual_acceptance_evidence(str(tmp_path), "align-home")["ok"] is True
    )


def test_visual_validators_read_executor_hosted_repository(monkeypatch) -> None:
    project_path = "/workspace/exec/sessA/github_tools_46b14a47/example-web-app"
    change_root = f"{project_path}/openspec/changes/align-home"
    contract_yaml = f"""
version: 1
figma_required: true
thresholds: {{screenshot: 0.95, dom: 0.95, styles: 0.95}}
targets:
  - id: home-desktop-populated
    route: /home
    state: populated
    fixture: home.populated
    baseline: openspec/changes/align-home/reference-screenshots/home-desktop.png
    baseline_sha256: {BASELINE_SHA256}
    viewport: {{width: 1280, height: 800}}
    figma: {{file_key: abc123, node_id: '1:2', node_type: FRAME}}
""".strip()
    files = {
        f"{change_root}/visual-acceptance.yaml": contract_yaml.encode(),
        f"{change_root}/visual-evidence.json": json.dumps(_evidence()).encode(),
        f"{change_root}/reference-screenshots/home-desktop.png": BASELINE_BYTES,
    }
    for artifact_path in _evidence()["targets"][0]["artifacts"].values():
        files.setdefault(f"{project_path}/{artifact_path}", b"evidence")

    token = sw._session_ctx.set(("sessA", "/workspace/exec/sessA"))
    monkeypatch.setattr(vat.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001")
    monkeypatch.setattr(vat, "call_executor_file_op", _fake_executor_file_op(files))
    monkeypatch.setattr(vat, "validate_figma_baseline_source", lambda *_args: [])
    try:
        contract_result = validate_visual_acceptance_contract(
            project_path, "align-home"
        )
        evidence_result = validate_visual_acceptance_evidence(
            project_path, "align-home"
        )
    finally:
        sw._session_ctx.reset(token)

    assert contract_result["ok"] is True  # nosec
    assert evidence_result["ok"] is True  # nosec


def test_visual_validator_rejects_local_path_during_remote_session(monkeypatch) -> None:
    token = sw._session_ctx.set(("sessA", "/workspace/exec/sessA"))
    monkeypatch.setattr(vat.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001")
    try:
        result = validate_visual_acceptance_contract("/app/repo", "align-home")
    finally:
        sw._session_ctx.reset(token)

    assert result["ok"] is False  # nosec
    assert "bound session workspace" in result["errors"][0]  # nosec


def test_export_figma_baseline_writes_binary_to_executor(monkeypatch) -> None:
    project_path = "/workspace/exec/sessA/repo"
    baseline_path = "openspec/changes/align-home/reference-screenshots/home.png"
    files = {f"{project_path}/README.md": b"repo"}
    token = sw._session_ctx.set(("sessA", "/workspace/exec/sessA"))
    monkeypatch.setattr(vat.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001")
    monkeypatch.setattr(vat, "call_executor_file_op", _fake_executor_file_op(files))
    monkeypatch.setattr(
        "src.tools.figma_tools.figma_get_metadata",
        lambda *_args, **_kwargs: {"outline": {"type": "FRAME"}},
    )
    monkeypatch.setattr(
        "src.tools.figma_tools.figma_get_screenshot",
        lambda *_args, **_kwargs: {
            "file_key": "abc123",
            "node_id": "1:2",
            "base64_png": base64.b64encode(BASELINE_BYTES).decode("ascii"),
        },
    )
    try:
        result = export_figma_baseline(
            project_path,
            baseline_path,
            "abc123",
            "1:2",
        )
    finally:
        sw._session_ctx.reset(token)

    assert result["ok"] is True  # nosec
    assert result["baseline_sha256"] == BASELINE_SHA256  # nosec
    assert result["viewport"] == {"width": 1280, "height": 800}  # nosec
    assert files[f"{project_path}/{baseline_path}"] == BASELINE_BYTES  # nosec
