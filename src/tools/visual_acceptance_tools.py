"""Fail-closed validation for Figma visual contracts and implementation evidence."""

from __future__ import annotations

import base64
import hashlib
import io
import json
from pathlib import Path
from typing import Any

import httpx
import yaml
from PIL import Image

from src.config.settings import settings
from src.tools.authz import require_access
from src.tools.executor_client import call_executor_file_op
from src.tools.visual_diff_common import pixel_diff
from src.utils.ephemeral_tooling_paths import resolve_executor_hosted_path
from src.utils.session_workspace import current_session_name

CONTRACT_FILENAME = "visual-acceptance.yaml"
EVIDENCE_FILENAME = "visual-evidence.json"
_SCORE_KEYS = ("screenshot", "dom", "styles")
_LEAF_NODE_TYPES = {"FRAME", "COMPONENT", "INSTANCE"}


def _is_safe_relative_path(value: Any) -> bool:
    if (
        not isinstance(value, str)
        or not value
        or value.startswith("/")
        or "\\" in value
    ):
        return False
    return all(part not in {"", ".", ".."} for part in value.split("/"))


def _score_defaults() -> dict[str, float]:
    return {
        "screenshot": settings.FIGMA_VISUAL_MATCH_MIN_SCORE,
        "dom": settings.FIGMA_DOM_MATCH_MIN_SCORE,
        "styles": settings.FIGMA_STYLE_MATCH_MIN_SCORE,
    }


def _executor_location(path: Path) -> tuple[str | None, str]:
    """Resolve a path onto code-executor when it is configured."""
    value = str(path)
    if not settings.CODE_EXECUTOR_URL:
        return None, value
    return resolve_executor_hosted_path(value)


def _path_stat(path: Path) -> dict[str, Any]:
    session_name, executor_path = _executor_location(path)
    if session_name is not None:
        result = call_executor_file_op(
            "stat", {"session_name": session_name, "path": executor_path}
        )
        if result.get("error"):
            raise OSError(result["error"])
        return result
    try:
        stat_result = path.stat()
    except FileNotFoundError:
        return {"exists": False, "is_file": False, "is_dir": False, "size": 0}
    return {
        "exists": True,
        "is_file": path.is_file(),
        "is_dir": path.is_dir(),
        "size": stat_result.st_size,
    }


def _read_path_bytes(path: Path) -> bytes:
    session_name, executor_path = _executor_location(path)
    if session_name is not None:
        result = call_executor_file_op(
            "read_binary", {"session_name": session_name, "path": executor_path}
        )
        error = result.get("error")
        if error:
            if "file not found" in str(error).lower():
                raise FileNotFoundError(error)
            raise OSError(error)
        try:
            return base64.b64decode(result["content_base64"], validate=True)
        except (KeyError, TypeError, ValueError) as exc:
            raise OSError("Executor returned invalid binary file data.") from exc
    return path.read_bytes()


def _write_path_bytes(path: Path, content: bytes) -> None:
    session_name, executor_path = _executor_location(path)
    if session_name is not None:
        result = call_executor_file_op(
            "write_binary",
            {
                "session_name": session_name,
                "path": executor_path,
                "content_base64": base64.b64encode(content).decode("ascii"),
            },
        )
        if result.get("error"):
            raise OSError(result["error"])
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _safe_project_root(project_path: str) -> Path:
    root = Path(project_path).expanduser().resolve()
    session_name, _ = _executor_location(root)
    if (
        settings.CODE_EXECUTOR_URL
        and current_session_name() is not None
        and session_name is None
    ):
        raise ValueError("project_path must be inside the bound session workspace")
    try:
        is_dir = bool(_path_stat(root).get("is_dir"))
    except OSError as exc:
        raise ValueError(f"cannot access project_path {project_path}: {exc}") from exc
    if not is_dir:
        raise ValueError(f"project_path is not a directory: {project_path}")
    return root


def _safe_change_dir(project_path: str, change_name: str) -> Path:
    root = _safe_project_root(project_path)
    if (
        not change_name
        or change_name in {".", ".."}
        or "/" in change_name
        or "\\" in change_name
    ):
        raise ValueError("change_name must be one path-safe OpenSpec change name")
    change_dir = (root / "openspec" / "changes" / change_name).resolve()
    expected_parent = (root / "openspec" / "changes").resolve()
    if change_dir.parent != expected_parent:
        raise ValueError("change path escapes openspec/changes")
    return change_dir


def _load_contract(path: Path) -> dict[str, Any]:
    try:
        value = yaml.safe_load(_read_path_bytes(path).decode("utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"missing required visual contract: {path}") from exc
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ValueError(f"invalid visual contract YAML: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("visual contract must be a YAML mapping")
    return value


def _validate_score(value: Any, label: str, errors: list[str]) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        errors.append(f"{label} must be a number between 0 and 1")
        return None
    score = float(value)
    if score < 0 or score > 1:
        errors.append(f"{label} must be between 0 and 1")
        return None
    return score


def validate_contract_data(contract: dict[str, Any]) -> dict[str, Any]:
    """Validate parsed ``visual-acceptance.yaml`` content."""
    errors: list[str] = []
    if contract.get("version") != 1:
        errors.append("version must be 1")
    if contract.get("figma_required") is not True:
        errors.append("figma_required must be true for a Figma visual contract")

    thresholds = contract.get("thresholds") or {}
    if not isinstance(thresholds, dict):
        errors.append("thresholds must be a mapping")
        thresholds = {}
    resolved_thresholds = _score_defaults()
    for key in _SCORE_KEYS:
        if key in thresholds:
            score = _validate_score(thresholds[key], f"thresholds.{key}", errors)
            if score is not None:
                if score < resolved_thresholds[key]:
                    errors.append(
                        f"thresholds.{key} cannot lower the configured minimum "
                        f"{resolved_thresholds[key]:.4f}"
                    )
                else:
                    resolved_thresholds[key] = score

    targets = contract.get("targets")
    if not isinstance(targets, list) or not targets:
        errors.append("targets must contain at least one visual target")
        targets = []

    normalized_targets: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_baselines: set[str] = set()
    for index, target in enumerate(targets):
        prefix = f"targets[{index}]"
        if not isinstance(target, dict):
            errors.append(f"{prefix} must be a mapping")
            continue
        target_id = target.get("id")
        if not isinstance(target_id, str) or not target_id.strip():
            errors.append(f"{prefix}.id is required")
            continue
        if target_id in seen_ids:
            errors.append(f"duplicate target id: {target_id}")
        seen_ids.add(target_id)
        for key in ("route", "state", "fixture"):
            if not isinstance(target.get(key), str) or not target[key].strip():
                errors.append(f"{prefix}.{key} is required")
        route = target.get("route")
        if isinstance(route, str) and route and not route.startswith("/"):
            errors.append(f"{prefix}.route must start with /")
        baseline = target.get("baseline")
        if not _is_safe_relative_path(baseline):
            errors.append(
                f"{prefix}.baseline must be a safe repository-relative screenshot path"
            )
        elif not baseline.lower().endswith(".png"):
            errors.append(f"{prefix}.baseline must be a PNG screenshot")
        elif baseline in seen_baselines:
            errors.append(f"duplicate baseline path: {baseline}")
        else:
            seen_baselines.add(baseline)
        baseline_sha256 = target.get("baseline_sha256")
        if (
            not isinstance(baseline_sha256, str)
            or len(baseline_sha256) != 64
            or any(
                character not in "0123456789abcdef"
                for character in baseline_sha256.lower()
            )
        ):
            errors.append(
                f"{prefix}.baseline_sha256 must be a 64-character SHA-256 digest"
            )
        viewport = target.get("viewport")
        if not isinstance(viewport, dict):
            errors.append(f"{prefix}.viewport must be a mapping")
        else:
            for dimension in ("width", "height"):
                value = viewport.get(dimension)
                if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                    errors.append(
                        f"{prefix}.viewport.{dimension} must be a positive integer"
                    )
        figma = target.get("figma")
        if not isinstance(figma, dict):
            errors.append(f"{prefix}.figma must be a mapping")
        else:
            for key in ("file_key", "node_id"):
                if not isinstance(figma.get(key), str) or not figma[key].strip():
                    errors.append(f"{prefix}.figma.{key} is required")
            node_type = figma.get("node_type")
            if node_type not in _LEAF_NODE_TYPES:
                errors.append(
                    f"{prefix}.figma.node_type must be one of {sorted(_LEAF_NODE_TYPES)}; "
                    "canvas, page, flowchart, and section nodes are not acceptance targets"
                )

        target_thresholds = dict(resolved_thresholds)
        overrides = target.get("thresholds") or {}
        if not isinstance(overrides, dict):
            errors.append(f"{prefix}.thresholds must be a mapping")
        else:
            for key in _SCORE_KEYS:
                if key in overrides:
                    score = _validate_score(
                        overrides[key], f"{prefix}.thresholds.{key}", errors
                    )
                    if score is not None:
                        if score < target_thresholds[key]:
                            errors.append(
                                f"{prefix}.thresholds.{key} cannot lower the change minimum "
                                f"{target_thresholds[key]:.4f}"
                            )
                        else:
                            target_thresholds[key] = score
        normalized_targets.append(
            {
                "id": target_id,
                "thresholds": target_thresholds,
                "baseline": baseline,
                "baseline_sha256": baseline_sha256,
                "viewport": viewport,
                "figma": figma,
            }
        )

    return {
        "ok": not errors,
        "errors": errors,
        "thresholds": resolved_thresholds,
        "targets": normalized_targets,
    }


def validate_contract_baselines(
    contract_result: dict[str, Any], baseline_bytes_by_path: dict[str, bytes]
) -> list[str]:
    """Verify that every declared source baseline is the exact viewport PNG."""
    errors: list[str] = []
    for target in contract_result["targets"]:
        target_id = target["id"]
        baseline = target.get("baseline")
        if not _is_safe_relative_path(baseline):
            continue
        baseline_bytes = baseline_bytes_by_path.get(baseline)
        if baseline_bytes is None:
            errors.append(f"target {target_id} baseline does not exist: {baseline}")
            continue
        try:
            digest = hashlib.sha256(baseline_bytes).hexdigest()
            declared_digest = target.get("baseline_sha256")
            expected_digest = (
                declared_digest.lower() if isinstance(declared_digest, str) else ""
            )
            if digest != expected_digest:
                errors.append(
                    f"target {target_id} baseline SHA-256 {digest} does not match the contract"
                )
            with Image.open(io.BytesIO(baseline_bytes)) as image:
                image.verify()
            with Image.open(io.BytesIO(baseline_bytes)) as image:
                expected = target.get("viewport") or {}
                dimensions = (expected.get("width"), expected.get("height"))
                if image.format != "PNG":
                    errors.append(f"target {target_id} baseline is not a PNG image")
                if image.size != dimensions:
                    errors.append(
                        f"target {target_id} baseline dimensions {image.size[0]}x{image.size[1]} "
                        f"do not match viewport {dimensions[0]}x{dimensions[1]}"
                    )
        except (OSError, ValueError) as exc:
            errors.append(f"target {target_id} baseline is not a valid PNG: {exc}")
    return errors


def validate_figma_baseline_source(
    target: dict[str, Any], baseline_bytes: bytes
) -> list[str]:
    """Verify node provenance and pixels against a fresh Figma REST render."""
    from src.tools.figma_tools import figma_get_metadata, figma_get_screenshot

    target_id = target.get("id")
    figma = target.get("figma") or {}
    file_key = figma.get("file_key")
    node_id = figma.get("node_id")
    errors: list[str] = []
    try:
        metadata = figma_get_metadata(file_key, node_id=node_id)
        outline = metadata.get("outline") or {}
        actual_type = outline.get("type")
        if actual_type != figma.get("node_type"):
            errors.append(
                f"target {target_id} Figma node type is {actual_type}, not declared "
                f"{figma.get('node_type')}"
            )
        if actual_type not in _LEAF_NODE_TYPES:
            errors.append(
                f"target {target_id} Figma node is not a leaf frame/component acceptance target"
            )
        screenshot = figma_get_screenshot(
            file_key, node_id=node_id, scale=1.0, inline_base64=True
        )
        figma_bytes = base64.b64decode(screenshot["base64_png"])
        figma_image = Image.open(io.BytesIO(figma_bytes)).convert("RGB")
        baseline_image = Image.open(io.BytesIO(baseline_bytes)).convert("RGB")
        score = pixel_diff(figma_image, baseline_image)["match_score"]
        if score < 1.0:
            errors.append(
                f"target {target_id} baseline pixels do not match the declared Figma node "
                f"(score {score:.4f})"
            )
    except (KeyError, OSError, TypeError, ValueError, httpx.HTTPError) as exc:
        errors.append(f"target {target_id} Figma baseline verification failed: {exc}")
    return errors


@require_access(level="write")
def export_figma_baseline(
    project_path: str,
    baseline_path: str,
    file_key: str,
    node_id: str,
) -> dict[str, Any]:
    """Export one leaf Figma node into an executor- or locally-hosted repository.

    The returned digest and dimensions are the values to copy into the binding
    visual-acceptance contract. The export is fixed at scale 1 so its pixels are
    identical to those fetched later by the contract validator.
    """
    from src.tools.figma_tools import figma_get_metadata, figma_get_screenshot

    try:
        root = _safe_project_root(project_path)
        if not _is_safe_relative_path(
            baseline_path
        ) or not baseline_path.lower().endswith(".png"):
            raise ValueError(
                "baseline_path must be a safe repository-relative PNG path"
            )
        destination = (root / baseline_path).resolve()
        if root not in destination.parents:
            raise ValueError("baseline_path escapes the repository")

        metadata = figma_get_metadata(file_key, node_id=node_id)
        actual_type = (metadata.get("outline") or {}).get("type")
        if actual_type not in _LEAF_NODE_TYPES:
            raise ValueError(
                "Figma node must be a leaf frame/component acceptance target; "
                f"got {actual_type or 'unknown'}"
            )

        screenshot = figma_get_screenshot(
            file_key, node_id=node_id, scale=1.0, inline_base64=True
        )
        png_bytes = base64.b64decode(screenshot["base64_png"], validate=True)
        with Image.open(io.BytesIO(png_bytes)) as image:
            image.verify()
        with Image.open(io.BytesIO(png_bytes)) as image:
            if image.format != "PNG":
                raise ValueError("Figma render is not a PNG image")
            width, height = image.size

        _write_path_bytes(destination, png_bytes)
        return {
            "ok": True,
            "baseline": baseline_path,
            "baseline_sha256": hashlib.sha256(png_bytes).hexdigest(),
            "viewport": {"width": width, "height": height},
            "figma": {
                "file_key": screenshot.get("file_key") or file_key,
                "node_id": screenshot.get("node_id") or node_id,
                "node_type": actual_type,
            },
            "bytes_written": len(png_bytes),
        }
    except (KeyError, OSError, TypeError, ValueError, httpx.HTTPError) as exc:
        return {"ok": False, "errors": [str(exc)]}


def _validate_baseline_files(
    project_root: Path, contract_result: dict[str, Any]
) -> list[str]:
    baseline_bytes_by_path: dict[str, bytes] = {}
    errors: list[str] = []
    for target in contract_result["targets"]:
        baseline = target.get("baseline")
        if not _is_safe_relative_path(baseline):
            continue
        path = (project_root / baseline).resolve()
        if project_root not in path.parents:
            continue
        try:
            baseline_bytes_by_path[baseline] = _read_path_bytes(path)
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append(f"target {target['id']} baseline cannot be read: {exc}")
    errors.extend(validate_contract_baselines(contract_result, baseline_bytes_by_path))
    for target in contract_result["targets"]:
        baseline_bytes = baseline_bytes_by_path.get(target.get("baseline"))
        if baseline_bytes is not None:
            errors.extend(validate_figma_baseline_source(target, baseline_bytes))
    return errors


def validate_evidence_data(
    contract: dict[str, Any], evidence: dict[str, Any]
) -> dict[str, Any]:
    """Validate visual evidence against its contract and score thresholds."""
    contract_result = validate_contract_data(contract)
    errors = list(contract_result["errors"])
    if evidence.get("version") != 1:
        errors.append("evidence version must be 1")
    results = evidence.get("targets")
    if not isinstance(results, list):
        errors.append("evidence.targets must be a list")
        results = []
    by_id = {
        item.get("id"): item
        for item in results
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    expected_ids = {item["id"] for item in contract_result["targets"]}
    extra_ids = set(by_id) - expected_ids
    if extra_ids:
        errors.append(f"unexpected evidence target ids: {sorted(extra_ids)}")

    score_summary: dict[str, dict[str, float]] = {}
    for target in contract_result["targets"]:
        target_id = target["id"]
        result = by_id.get(target_id)
        if result is None:
            errors.append(f"missing evidence for target: {target_id}")
            continue
        scores = result.get("scores")
        if not isinstance(scores, dict):
            errors.append(f"evidence target {target_id}.scores must be a mapping")
            continue
        score_summary[target_id] = {}
        for key in _SCORE_KEYS:
            score = _validate_score(
                scores.get(key), f"evidence target {target_id}.scores.{key}", errors
            )
            if score is None:
                continue
            score_summary[target_id][key] = score
            minimum = target["thresholds"][key]
            if score < minimum:
                errors.append(
                    f"target {target_id} {key} score {score:.4f} is below {minimum:.4f}"
                )
        artifacts = result.get("artifacts")
        required_artifacts = (
            "baseline",
            "candidate",
            "diff",
            "dom_input",
            "dom",
            "styles_input",
            "styles",
        )
        if not isinstance(artifacts, dict):
            errors.append(f"evidence target {target_id}.artifacts must be a mapping")
        else:
            if artifacts.get("baseline") != target.get("baseline"):
                errors.append(
                    f"evidence target {target_id}.artifacts.baseline must equal "
                    f"the contract baseline {target.get('baseline')}"
                )
            for key in required_artifacts:
                if (
                    not isinstance(artifacts.get(key), str)
                    or not artifacts[key].strip()
                ):
                    errors.append(
                        f"evidence target {target_id}.artifacts.{key} is required"
                    )
                elif not _is_safe_relative_path(artifacts[key]):
                    errors.append(
                        f"evidence target {target_id}.artifacts.{key} must be a safe repository-relative path"
                    )
            expected_suffixes = {
                "baseline": ".png",
                "candidate": ".png",
                "diff": ".png",
                "dom_input": ".txt",
                "dom": ".json",
                "styles_input": ".json",
                "styles": ".json",
            }
            for key, suffix in expected_suffixes.items():
                artifact_path = artifacts.get(key)
                if isinstance(
                    artifact_path, str
                ) and not artifact_path.lower().endswith(suffix):
                    errors.append(
                        f"evidence target {target_id}.artifacts.{key} must end with {suffix}"
                    )
            artifact_values = [artifacts.get(key) for key in required_artifacts]
            if len(
                {value for value in artifact_values if isinstance(value, str)}
            ) != len([value for value in artifact_values if isinstance(value, str)]):
                errors.append(
                    f"evidence target {target_id} must use distinct artifact paths"
                )

    return {"ok": not errors, "errors": errors, "scores": score_summary}


def validate_visual_acceptance_contract(
    project_path: str, change_name: str
) -> dict[str, Any]:
    """Validate a Figma change's binding ``visual-acceptance.yaml`` before implementation."""
    try:
        change_dir = _safe_change_dir(project_path, change_name)
        project_root = _safe_project_root(project_path)
        contract_path = change_dir / CONTRACT_FILENAME
        result = validate_contract_data(_load_contract(contract_path))
        result["errors"].extend(_validate_baseline_files(project_root, result))
        result["ok"] = not result["errors"]
        return {**result, "contract_path": str(contract_path)}
    except ValueError as exc:
        return {"ok": False, "errors": [str(exc)]}


def validate_visual_acceptance_evidence(
    project_path: str, change_name: str
) -> dict[str, Any]:
    """Fail unless every Figma target has artifacts and scores meeting its contract."""
    try:
        change_dir = _safe_change_dir(project_path, change_name)
        project_root = _safe_project_root(project_path)
        contract_path = change_dir / CONTRACT_FILENAME
        evidence_path = change_dir / EVIDENCE_FILENAME
        contract = _load_contract(contract_path)
        try:
            evidence = json.loads(_read_path_bytes(evidence_path).decode("utf-8"))
        except FileNotFoundError as exc:
            raise ValueError(
                f"missing required visual evidence: {evidence_path}"
            ) from exc
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid visual evidence JSON: {exc}") from exc
        if not isinstance(evidence, dict):
            raise ValueError("visual evidence must be a JSON object")
        result = validate_evidence_data(contract, evidence)
        for target in evidence.get("targets", []):
            if not isinstance(target, dict) or not isinstance(
                target.get("artifacts"), dict
            ):
                continue
            for artifact_kind, artifact_path in target["artifacts"].items():
                if not _is_safe_relative_path(artifact_path):
                    continue
                resolved = (project_root / artifact_path).resolve()
                try:
                    artifact_exists = bool(_path_stat(resolved).get("is_file"))
                except OSError:
                    artifact_exists = False
                if project_root not in resolved.parents or not artifact_exists:
                    result["errors"].append(
                        f"evidence target {target.get('id')}.artifacts.{artifact_kind} "
                        f"does not exist in the repository: {artifact_path}"
                    )
        result["ok"] = not result["errors"]
        return {
            **result,
            "contract_path": str(contract_path),
            "evidence_path": str(evidence_path),
        }
    except ValueError as exc:
        return {"ok": False, "errors": [str(exc)]}
