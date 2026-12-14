"""Independent post-agent visual gate for Spec-to-PR implementation PRs."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
from collections.abc import Sequence
from typing import Protocol
from urllib.parse import urlparse

import httpx
import yaml
from PIL import Image

from src.config.settings import settings
from src.github_app.auth import GITHUB_API_VERSION
from src.tools.figma_tools import figma_diff_dom, figma_diff_styles
from src.tools.visual_acceptance_tools import (
    CONTRACT_FILENAME,
    EVIDENCE_FILENAME,
    validate_contract_data,
    validate_evidence_data,
    validate_figma_baseline_source,
)
from src.tools.visual_diff_common import pixel_diff

API_BASE = "https://api.github.com"


class _VisualArtifact(Protocol):
    path: str
    content: str


class _SourcePullRequest(Protocol):
    head_sha: str


class VisualImplementationSpec(Protocol):
    """Structural input accepted from any Spec-to-PR orchestrator."""

    repository: str
    feature_path: str
    artifacts: Sequence[_VisualArtifact]
    source_pr: _SourcePullRequest


def _github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
    }


def _contract_artifact(spec: VisualImplementationSpec) -> _VisualArtifact | None:
    return next(
        (
            artifact
            for artifact in spec.artifacts
            if artifact.path.endswith(f"/{CONTRACT_FILENAME}")
        ),
        None,
    )


def _change_name(feature_path: str) -> str:
    parts = feature_path.split("/")
    return parts[3] if len(parts) > 3 and parts[2] == "archive" else parts[2]


def _parse_pr_url(pr_url: str, expected_repository: str) -> int:
    parsed = urlparse(pr_url)
    match = re.fullmatch(r"/([^/]+/[^/]+)/pull/(\d+)/?", parsed.path)
    if parsed.netloc.lower() != "github.com" or not match:
        raise ValueError(f"invalid GitHub pull request URL: {pr_url}")
    if match.group(1) != expected_repository:
        raise ValueError(
            f"implementation PR repository {match.group(1)} does not match {expected_repository}"
        )
    return int(match.group(2))


def _decode_content_bytes(payload: dict) -> bytes:
    if payload.get("encoding") != "base64" or not isinstance(
        payload.get("content"), str
    ):
        raise ValueError("GitHub contents response did not contain base64 file content")
    return base64.b64decode(payload["content"])


def _decode_content(payload: dict) -> str:
    return _decode_content_bytes(payload).decode("utf-8")


def validate_visual_implementation_pr(
    token: str,
    spec: VisualImplementationSpec,
    pr_url: str,
    *,
    client: httpx.Client | None = None,
    figma_baseline_validator=validate_figma_baseline_source,
    dom_diff_fn=figma_diff_dom,
    styles_diff_fn=figma_diff_styles,
) -> dict:
    """Validate one visual change, its evidence file, and PR change isolation."""
    contract_artifact = _contract_artifact(spec)
    if contract_artifact is None:
        return {"ok": True, "required": False, "errors": []}
    if not (settings.FIGMA_ACCESS_TOKEN or "").strip():
        return {
            "ok": True,
            "required": False,
            "errors": [],
            "skipped_reason": "FIGMA_ACCESS_TOKEN is not configured",
        }

    try:
        contract = yaml.safe_load(contract_artifact.content)
    except yaml.YAMLError as exc:
        return {
            "ok": False,
            "required": True,
            "errors": [f"invalid contract YAML: {exc}"],
        }
    if not isinstance(contract, dict):
        return {
            "ok": False,
            "required": True,
            "errors": ["visual contract is not a mapping"],
        }

    def _validate(http_client: httpx.Client) -> dict:
        errors: list[str] = []
        pr_number = _parse_pr_url(pr_url, spec.repository)
        headers = _github_headers(token)
        pr_response = http_client.get(
            f"{API_BASE}/repos/{spec.repository}/pulls/{pr_number}", headers=headers
        )
        pr_response.raise_for_status()
        pr_data = pr_response.json()
        head_sha = ((pr_data.get("head") or {}).get("sha") or "").strip()
        if not head_sha:
            return {
                "ok": False,
                "required": True,
                "errors": ["implementation PR has no head SHA"],
            }

        files: list[dict] = []
        page = 1
        while True:
            response = http_client.get(
                f"{API_BASE}/repos/{spec.repository}/pulls/{pr_number}/files",
                headers=headers,
                params={"per_page": 100, "page": page},
            )
            response.raise_for_status()
            batch = response.json()
            files.extend(batch)
            if len(batch) < 100:
                break
            page += 1

        filenames = [item.get("filename") or "" for item in files]
        expected_change = _change_name(spec.feature_path)
        touched_changes: set[str] = set()
        for filename in filenames:
            match = re.match(r"^openspec/changes/(?:archive/)?([^/]+)/", filename)
            if match:
                name = match.group(1)
                if re.match(r"^\d{4}-\d{2}-\d{2}-", name):
                    name = name[11:]
                touched_changes.add(name)
        unrelated = touched_changes - {expected_change}
        if unrelated:
            errors.append(
                "implementation PR touches other OpenSpec changes: "
                + ", ".join(sorted(unrelated))
            )

        active_evidence_path = f"openspec/changes/{expected_change}/{EVIDENCE_FILENAME}"
        archived_evidence_pattern = re.compile(
            rf"^openspec/changes/archive/\d{{4}}-\d{{2}}-\d{{2}}-{re.escape(expected_change)}/"
            rf"{re.escape(EVIDENCE_FILENAME)}$"
        )
        candidates = [
            filename
            for filename in filenames
            if filename == active_evidence_path
            or archived_evidence_pattern.fullmatch(filename)
        ]
        if len(candidates) != 1:
            errors.append(
                f"expected exactly one {EVIDENCE_FILENAME} for {expected_change}, found {len(candidates)}"
            )
            return {"ok": False, "required": True, "errors": errors}

        evidence_path = candidates[0]
        response = http_client.get(
            f"{API_BASE}/repos/{spec.repository}/contents/{evidence_path}",
            headers=headers,
            params={"ref": head_sha},
        )
        response.raise_for_status()
        try:
            evidence = json.loads(_decode_content(response.json()))
        except (ValueError, json.JSONDecodeError) as exc:
            errors.append(f"invalid {EVIDENCE_FILENAME}: {exc}")
            return {"ok": False, "required": True, "errors": errors}
        if not isinstance(evidence, dict):
            errors.append(f"{EVIDENCE_FILENAME} must contain a JSON object")
            return {"ok": False, "required": True, "errors": errors}

        evidence_result = validate_evidence_data(contract, evidence)
        errors.extend(evidence_result["errors"])
        contract_targets = {
            target.get("id"): target
            for target in contract.get("targets", [])
            if isinstance(target, dict) and isinstance(target.get("id"), str)
        }
        independent_scores: dict[str, dict[str, float]] = {}
        for target in evidence.get("targets", []):
            if not isinstance(target, dict) or not isinstance(
                target.get("artifacts"), dict
            ):
                continue
            target_id = target.get("id")
            contract_target = contract_targets.get(target_id) or {}
            expected_baseline = contract_target.get("baseline")
            artifacts = target["artifacts"]
            if artifacts.get("baseline") != expected_baseline:
                errors.append(
                    f"target {target_id} baseline must equal the source-spec contract path "
                    f"{expected_baseline}"
                )
            independent_scores[target_id] = {}
            reported_scores: dict[str, float] = {}
            for artifact_kind, artifact_path in target["artifacts"].items():
                if not isinstance(artifact_path, str):
                    continue
                parts = artifact_path.split("/")
                if (
                    artifact_path.startswith("/")
                    or "\\" in artifact_path
                    or any(part in {"", ".", ".."} for part in parts)
                ):
                    errors.append(
                        f"target {target.get('id')} artifact {artifact_kind} must be a safe repository-relative path"
                    )
                    continue
                artifact_response = http_client.get(
                    f"{API_BASE}/repos/{spec.repository}/contents/{artifact_path}",
                    headers=headers,
                    params={
                        "ref": (
                            spec.source_pr.head_sha
                            if artifact_kind == "baseline"
                            else head_sha
                        )
                    },
                )
                try:
                    artifact_response.raise_for_status()
                except httpx.HTTPStatusError:
                    errors.append(
                        f"target {target.get('id')} artifact {artifact_kind} does not exist at PR head: {artifact_path}"
                    )
                    continue
                if artifact_kind != "baseline" and artifact_path not in filenames:
                    errors.append(
                        f"target {target.get('id')} artifact {artifact_kind} is not included in the implementation PR: {artifact_path}"
                    )
            baseline_path = artifacts.get("baseline")
            candidate_path = artifacts.get("candidate")
            if isinstance(baseline_path, str) and isinstance(candidate_path, str):
                try:
                    baseline_response = http_client.get(
                        f"{API_BASE}/repos/{spec.repository}/contents/{baseline_path}",
                        headers=headers,
                        params={"ref": spec.source_pr.head_sha},
                    )
                    baseline_response.raise_for_status()
                    candidate_response = http_client.get(
                        f"{API_BASE}/repos/{spec.repository}/contents/{candidate_path}",
                        headers=headers,
                        params={"ref": head_sha},
                    )
                    candidate_response.raise_for_status()
                    baseline_bytes = _decode_content_bytes(baseline_response.json())
                    baseline_digest = hashlib.sha256(baseline_bytes).hexdigest()
                    expected_digest = str(
                        contract_target.get("baseline_sha256") or ""
                    ).lower()
                    if baseline_digest != expected_digest:
                        errors.append(
                            f"target {target_id} source baseline SHA-256 {baseline_digest} "
                            "does not match the binding contract"
                        )
                    errors.extend(
                        figma_baseline_validator(contract_target, baseline_bytes)
                    )
                    baseline_image = Image.open(io.BytesIO(baseline_bytes)).convert(
                        "RGB"
                    )
                    candidate_image = Image.open(
                        io.BytesIO(_decode_content_bytes(candidate_response.json()))
                    ).convert("RGB")
                    viewport = contract_target.get("viewport") or {}
                    expected_size = (viewport.get("width"), viewport.get("height"))
                    if baseline_image.size != expected_size:
                        errors.append(
                            f"target {target_id} source baseline dimensions "
                            f"{baseline_image.size[0]}x{baseline_image.size[1]} do not match "
                            f"viewport {expected_size[0]}x{expected_size[1]}"
                        )
                    if candidate_image.size != expected_size:
                        errors.append(
                            f"target {target_id} candidate dimensions "
                            f"{candidate_image.size[0]}x{candidate_image.size[1]} do not match "
                            f"viewport {expected_size[0]}x{expected_size[1]}"
                        )
                    screenshot_score = round(
                        pixel_diff(baseline_image, candidate_image)["match_score"], 4
                    )
                    independent_scores[target_id]["screenshot"] = screenshot_score
                except (OSError, ValueError, httpx.HTTPStatusError) as exc:
                    errors.append(
                        f"target {target_id} independent screenshot diff failed: {exc}"
                    )

            for score_kind, artifact_kind, score_key in (
                ("dom", "dom", "score"),
                ("styles", "styles", "match_score"),
            ):
                artifact_path = artifacts.get(artifact_kind)
                if not isinstance(artifact_path, str):
                    continue
                try:
                    report_response = http_client.get(
                        f"{API_BASE}/repos/{spec.repository}/contents/{artifact_path}",
                        headers=headers,
                        params={"ref": head_sha},
                    )
                    report_response.raise_for_status()
                    report = json.loads(_decode_content(report_response.json()))
                    report_score = float(report[score_key])
                    if report_score < 0 or report_score > 1:
                        raise ValueError(f"score {report_score} is outside 0..1")
                    reported_scores[score_kind] = report_score
                    report_file_key = report.get("file_key")
                    report_node_id = str(report.get("node_id") or "").replace(
                        "-", ":", 1
                    )
                    expected_figma = contract_target.get("figma") or {}
                    expected_node_id = str(expected_figma.get("node_id") or "").replace(
                        "-", ":", 1
                    )
                    if (
                        report_file_key != expected_figma.get("file_key")
                        or report_node_id != expected_node_id
                    ):
                        errors.append(
                            f"target {target_id} {artifact_kind} report was generated for "
                            "a different Figma file or node"
                        )
                    if score_kind == "dom" and (
                        int(report.get("figma_text_count") or 0) <= 0
                        or int(report.get("live_text_count") or 0) <= 0
                    ):
                        errors.append(
                            f"target {target_id} DOM report must contain non-empty Figma and live text"
                        )
                    if score_kind == "styles" and (
                        int(report.get("figma_element_count") or 0) <= 0
                        or int(report.get("matched_count") or 0) <= 0
                    ):
                        errors.append(
                            f"target {target_id} styles report must contain Figma elements and matches"
                        )
                except (
                    KeyError,
                    TypeError,
                    ValueError,
                    json.JSONDecodeError,
                    httpx.HTTPStatusError,
                ) as exc:
                    errors.append(
                        f"target {target_id} {artifact_kind} report has no valid {score_key}: {exc}"
                    )

            raw_inputs = {
                "dom": artifacts.get("dom_input"),
                "styles": artifacts.get("styles_input"),
            }
            for score_kind, artifact_path in raw_inputs.items():
                if not isinstance(artifact_path, str):
                    continue
                try:
                    input_response = http_client.get(
                        f"{API_BASE}/repos/{spec.repository}/contents/{artifact_path}",
                        headers=headers,
                        params={"ref": head_sha},
                    )
                    input_response.raise_for_status()
                    raw_content = _decode_content(input_response.json())
                    expected_figma = contract_target.get("figma") or {}
                    if score_kind == "dom":
                        recomputed = dom_diff_fn(
                            expected_figma.get("file_key"),
                            expected_figma.get("node_id"),
                            raw_content,
                        )
                        score = float(recomputed["score"])
                    else:
                        styles_input = json.loads(raw_content)
                        recomputed = styles_diff_fn(
                            expected_figma.get("file_key"),
                            expected_figma.get("node_id"),
                            styles_input,
                        )
                        score = float(recomputed["match_score"])
                    if score < 0 or score > 1:
                        raise ValueError(f"score {score} is outside 0..1")
                    score = round(score, 4)
                    independent_scores[target_id][score_kind] = score
                    reported = reported_scores.get(score_kind)
                    if reported is not None and abs(reported - score) > 0.0001:
                        errors.append(
                            f"target {target_id} reported {score_kind} score {reported:.4f} "
                            f"does not match raw-input recomputation {score:.4f}"
                        )
                except (
                    KeyError,
                    TypeError,
                    ValueError,
                    json.JSONDecodeError,
                    httpx.HTTPError,
                ) as exc:
                    errors.append(
                        f"target {target_id} independent {score_kind} recomputation failed: {exc}"
                    )

        normalized_targets = {
            target["id"]: target
            for target in validate_contract_data(contract).get("targets", [])
        }
        for target_id, scores in independent_scores.items():
            thresholds = normalized_targets.get(target_id, {}).get("thresholds", {})
            declared_scores = evidence_result.get("scores", {}).get(target_id, {})
            for score_kind, score in scores.items():
                minimum = thresholds.get(score_kind, 1.0)
                if score < minimum:
                    errors.append(
                        f"independent target {target_id} {score_kind} score {score:.4f} "
                        f"is below {minimum:.4f}"
                    )
                declared = declared_scores.get(score_kind)
                if declared is not None and abs(float(declared) - score) > 0.0001:
                    errors.append(
                        f"target {target_id} declared {score_kind} score {float(declared):.4f} "
                        f"does not match independently read score {score:.4f}"
                    )
        return {
            "ok": not errors,
            "required": True,
            "errors": errors,
            "scores": evidence_result.get("scores", {}),
            "independent_scores": independent_scores,
            "evidence_path": evidence_path,
        }

    if client is not None:
        return _validate(client)
    with httpx.Client(timeout=30.0) as http_client:
        return _validate(http_client)
