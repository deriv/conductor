"""Helpers for spec-driven issue-to-PR GitHub Actions runs."""

from __future__ import annotations

import base64
import re
import textwrap
from dataclasses import dataclass, replace
from urllib.parse import quote

import httpx
import yaml

from scripts.issue_to_pr.preflight import (
    fetch_repository_default_branch,
    pull_request_url,
)
from scripts.prompt_safety import (
    UNTRUSTED_GITHUB_CONTENT_WARNING,
    wrap_untrusted_text,
)
from src.config.settings import settings
from src.github_app.auth import GITHUB_API_VERSION
from src.tools.figma_tools import _FIGMA_URL_RE
from src.tools.visual_acceptance_tools import (
    CONTRACT_FILENAME,
    validate_contract_baselines,
    validate_contract_data,
    validate_figma_baseline_source,
)
from src.utils.spec_ci_unattended import SPEC_TO_PR_CI_SKIP_PROMPT

API_BASE = "https://api.github.com"
from scripts.issue_to_pr.changed_spec_paths import (
    OPENSPEC_CHANGE_ARTIFACT_NAMES,
    SPEC_FOLDER_FILE_STATUSES,
    find_changed_spec_features,
)

SPEC_KIT_ARTIFACT_FILES = (
    "spec.md",
    "plan.md",
    "tasks.md",
    "research.md",
    "data-model.md",
    "quickstart.md",
)
MAX_FEATURE_PATH_LENGTH = 10_000
_ARCHIVE_DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}-")


class SpecSourcePullRequestClosed(RuntimeError):
    """The feature PR this dispatch targets is no longer open.

    A single feature PR fans out one dispatch per push, so a merged (or
    abandoned) PR leaves stragglers with nothing to apply — a skip, not a
    failure.
    """


class SpecChangeAlreadyArchived(RuntimeError):
    """The requested OpenSpec change is already archived on the source PR.

    A completed Spec-to-PR run archives the change it applied, so any later
    dispatch for the same feature path is a no-op rather than a failure.
    """

    def __init__(
        self, message: str, *, source_pr: PullRequestContext | None = None
    ) -> None:
        super().__init__(message)
        self.source_pr = source_pr


@dataclass(frozen=True)
class PullRequestContext:
    repository: str
    number: int
    title: str
    body: str
    state: str
    merged: bool
    html_url: str
    merge_commit_sha: str
    base_ref: str
    head_ref: str
    author: str
    head_repository: str = ""
    head_sha: str = ""


@dataclass(frozen=True)
class SpecKitArtifact:
    path: str
    content: str
    required: bool = False


@dataclass(frozen=True)
class VisualBaselineArtifact:
    path: str
    content: bytes | None


@dataclass(frozen=True)
class SpecContext:
    repository: str
    feature_path: str
    spec_path: str
    spec_content: str
    artifacts: tuple[SpecKitArtifact, ...]
    spec_diff: str
    file_status: str
    source_pr: PullRequestContext
    default_branch: str = ""
    visual_baselines: tuple[VisualBaselineArtifact, ...] = ()


_UI_SPEC_RE = re.compile(
    r"\b(ui|ux|web|page|screen|component|frontend|figma|css|html|responsive|"
    r"browser|playwright|viewport|visual)\b",
    re.IGNORECASE,
)


def is_ui_spec_context(spec: SpecContext) -> bool:
    """Conservatively identify jobs that need browser and visual tooling."""
    if any(
        artifact.path.endswith(f"/{CONTRACT_FILENAME}") for artifact in spec.artifacts
    ):
        return True
    authored_text = "\n".join(artifact.content for artifact in spec.artifacts)
    return _UI_SPEC_RE.search(authored_text) is not None


@dataclass(frozen=True)
class SpecPreflightResult:
    skip: bool
    reason: str = ""
    existing_pr_url: str = ""


def _validate_relative_posix_path(path: str, *, env_name: str) -> list[str]:
    parts = path.split("/")
    if not path:
        raise ValueError(f"{env_name} is required.")
    if len(path) > MAX_FEATURE_PATH_LENGTH:
        raise ValueError(f"{env_name} is too long.")
    if path.startswith("/") or "\\" in path or "//" in path or "\x00" in path:
        raise ValueError(f"{env_name} must be a relative POSIX path.")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"{env_name} cannot contain empty, current, or parent parts.")
    return parts


def _openspec_change_root(feature_path: str) -> str | None:
    """Return the OpenSpec change directory for a validated feature path."""
    parts = feature_path.split("/")
    if len(parts) < 3 or parts[0] != "openspec" or parts[1] != "changes":
        return None
    if parts[2] == "archive":
        if len(parts) < 4:
            return None
        return "/".join(parts[:4])
    return "/".join(parts[:3])


def _is_openspec_feature_path(feature_path: str) -> bool:
    return _openspec_change_root(feature_path) is not None


def validate_feature_path(feature_path: str) -> str:
    """Return a normalized OpenSpec feature path after validation."""
    path = feature_path.strip().rstrip("/")
    parts = _validate_relative_posix_path(path, env_name="FEATURE_PATH")
    if len(parts) == 3 and parts[0] == "openspec" and parts[1] == "changes":
        return path
    if (
        len(parts) == 4
        and parts[0] == "openspec"
        and parts[1] == "changes"
        and parts[2] == "archive"
    ):
        return path
    if (
        len(parts) == 5
        and parts[0] == "openspec"
        and parts[1] == "changes"
        and parts[3] == "specs"
    ):
        return path
    if (
        len(parts) == 6
        and parts[0] == "openspec"
        and parts[1] == "changes"
        and parts[2] == "archive"
        and parts[4] == "specs"
    ):
        return path
    raise ValueError(
        "FEATURE_PATH must match openspec/changes[/archive]/<change> or "
        "openspec/changes[/archive]/<change>/specs/<capability>."
    )


def spec_path_for_feature(feature_path: str) -> str:
    """Return the primary spec artifact path for a validated feature folder."""
    validated = validate_feature_path(feature_path)
    parts = validated.split("/")
    if _is_openspec_feature_path(validated) and parts[-2] == "specs":
        return f"{validated}/spec.md"
    change_root = _openspec_change_root(validated)
    if change_root is None:
        raise ValueError(f"invalid OpenSpec feature path: {validated}")
    return f"{change_root}/proposal.md"


def validate_spec_path(spec_path: str) -> str:
    """Legacy Spec Kit SPEC_PATH is no longer supported for Spec-to-PR."""
    raise ValueError(
        "SPEC_PATH (specs/<feature>/spec.md) is no longer supported; "
        "use FEATURE_PATH with an OpenSpec path under openspec/changes/."
    )


def feature_path_from_spec_path(spec_path: str) -> str:
    """Legacy Spec Kit helper — Spec-to-PR is OpenSpec-only."""
    validate_spec_path(spec_path)
    raise AssertionError("unreachable")  # pragma: no cover


def _github_headers(
    token: str, *, accept: str = "application/vnd.github+json"
) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": accept,
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
    }


def _pull_request_from_api_payload(
    repository: str,
    pr_number: int,
    data: dict,
) -> PullRequestContext:
    user = data.get("user") or {}
    head = data.get("head") or {}
    head_repo = head.get("repo") or {}
    return PullRequestContext(
        repository=repository,
        number=pr_number,
        title=data.get("title", ""),
        body=data.get("body") or "",
        state=data.get("state", ""),
        merged=bool(data.get("merged")),
        html_url=data.get(
            "html_url", f"https://github.com/{repository}/pull/{pr_number}"
        ),
        merge_commit_sha=data.get("merge_commit_sha") or "",
        base_ref=data.get("base", {}).get("ref", ""),
        head_ref=head.get("ref", ""),
        author=user.get("login", ""),
        head_repository=head_repo.get("full_name", ""),
        head_sha=head.get("sha", ""),
    )


def _fetch_pull_request(
    token: str,
    repository: str,
    pr_number: int,
    client: httpx.Client,
) -> PullRequestContext:
    resp = client.get(
        f"{API_BASE}/repos/{repository}/pulls/{pr_number}",
        headers=_github_headers(token),
    )
    resp.raise_for_status()
    return _pull_request_from_api_payload(repository, pr_number, resp.json())


def _fetch_open_pull_request(
    token: str,
    repository: str,
    pr_number: int,
    client: httpx.Client,
    *,
    known_head_sha: str | None = None,
) -> PullRequestContext:
    """Fetch the open feature PR whose head branch the coder must update."""
    source_pr = _fetch_pull_request(token, repository, pr_number, client)
    if source_pr.merged or source_pr.state.lower() != "open":
        state = "merged" if source_pr.merged else source_pr.state.lower() or "closed"
        raise SpecSourcePullRequestClosed(
            f"Source PR #{pr_number} is {state}, so there is no open feature branch "
            "left to apply this OpenSpec change to."
        )
    head_sha = (known_head_sha or source_pr.head_sha).strip()
    if not source_pr.head_repository or not source_pr.head_ref or not head_sha:
        raise RuntimeError(f"Source PR #{pr_number} has no usable head branch.")
    if head_sha == source_pr.head_sha:
        return source_pr
    return replace(source_pr, head_sha=head_sha)


def _list_pull_request_files(
    token: str,
    repository: str,
    pr_number: int,
    client: httpx.Client,
) -> list[dict]:
    files: list[dict] = []
    page = 1
    while page <= 10:
        resp = client.get(
            f"{API_BASE}/repos/{repository}/pulls/{pr_number}/files",
            headers=_github_headers(token),
            params={"per_page": 100, "page": page},
        )
        resp.raise_for_status()
        page_files = resp.json()
        if not page_files:
            break
        files.extend(page_files)
        if len(page_files) < 100:
            break
        page += 1
    return files


def list_pull_request_files(
    token: str,
    repository: str,
    pr_number: int,
    *,
    client: httpx.Client | None = None,
) -> list[dict]:
    """Public wrapper for fetching a PR's changed files (used by the webhook)."""
    if client is not None:
        return _list_pull_request_files(token, repository, pr_number, client)
    with httpx.Client(timeout=30.0) as http_client:
        return _list_pull_request_files(token, repository, pr_number, http_client)


def _spec_feature_prefix(feature_path: str) -> str:
    return f"{validate_feature_path(feature_path)}/"


def _file_belongs_to_feature(file_info: dict, feature_prefix: str) -> bool:
    filename = file_info.get("filename") or ""
    previous_filename = file_info.get("previous_filename") or ""
    return filename.startswith(feature_prefix) or previous_filename.startswith(
        feature_prefix
    )


def _archived_change_names(files: list[dict]) -> set[str]:
    """Undated names of the OpenSpec changes this PR touches under `changes/archive/`."""
    names: set[str] = set()
    for path in find_changed_spec_features(files):
        parts = path.split("/")
        if len(parts) >= 4 and parts[2] == "archive":
            names.add(_ARCHIVE_DATE_PREFIX.sub("", parts[3]))
    return names


def _find_spec_folder_changes(files: list[dict], feature_path: str) -> list[dict]:
    feature_prefix = _spec_feature_prefix(feature_path)
    changes: list[dict] = []
    for file_info in files:
        if not _file_belongs_to_feature(file_info, feature_prefix):
            continue
        status = file_info.get("status")
        if status in SPEC_FOLDER_FILE_STATUSES:
            changes.append(file_info)
    if changes:
        return changes
    change_name = feature_path.split("/")[2]
    if change_name in _archived_change_names(files):
        raise SpecChangeAlreadyArchived(
            f"OpenSpec change `{change_name}` is already archived on the source PR, "
            "so the implementation already landed and there is nothing left to apply."
        )
    raise RuntimeError(
        f"No added, modified, or renamed files under {feature_prefix} "
        "were found in the source PR."
    )


def _format_spec_folder_diff(changes: list[dict]) -> str:
    sections: list[str] = []
    for file_info in changes:
        filename = file_info.get("filename") or "(unknown file)"
        status = file_info.get("status") or "changed"
        previous_filename = file_info.get("previous_filename")
        header = f"File: {filename} ({status})"
        if previous_filename:
            header = f"{header}\nPrevious file: {previous_filename}"
        patch = file_info.get("patch") or (
            "Patch is unavailable from GitHub, likely because the diff is too large."
        )
        sections.append(f"{header}\n{patch}")
    return "\n\n".join(sections)


def _fetch_content_data(
    token: str,
    repository: str,
    path: str,
    ref: str,
    client: httpx.Client,
) -> dict | None:
    encoded_path = quote(path, safe="/")
    resp = client.get(
        f"{API_BASE}/repos/{repository}/contents/{encoded_path}",
        headers=_github_headers(token),
        params={"ref": ref},
    )
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    data = resp.json()
    return data


def _decode_file_content(path: str, data: dict) -> str:
    if data.get("type") != "file":
        raise RuntimeError(f"{path} is not a file.")
    if data.get("encoding") != "base64":
        raise RuntimeError(f"{path} content is not base64 encoded.")
    raw_content = data.get("content") or ""
    return base64.b64decode(raw_content.encode("ascii")).decode("utf-8")


def _fetch_required_file_content(
    token: str,
    repository: str,
    path: str,
    ref: str,
    client: httpx.Client,
) -> str:
    data = _fetch_content_data(token, repository, path, ref, client)
    if data is None:
        raise RuntimeError(f"Required Spec Kit artifact is missing: {path}")
    if isinstance(data, list):
        raise RuntimeError(f"{path} is not a file.")
    return _decode_file_content(path, data)


def _fetch_optional_file_artifact(
    token: str,
    repository: str,
    path: str,
    ref: str,
    client: httpx.Client,
) -> SpecKitArtifact | None:
    data = _fetch_content_data(token, repository, path, ref, client)
    if data is None:
        return None
    if isinstance(data, list):
        return None
    return SpecKitArtifact(path=path, content=_decode_file_content(path, data))


def _fetch_visual_baselines(
    token: str,
    repository: str,
    artifacts: tuple[SpecKitArtifact, ...],
    ref: str,
    client: httpx.Client,
) -> tuple[VisualBaselineArtifact, ...]:
    contract_artifact = next(
        (
            artifact
            for artifact in artifacts
            if artifact.path.endswith(f"/{CONTRACT_FILENAME}")
        ),
        None,
    )
    if contract_artifact is None:
        return ()
    try:
        contract = yaml.safe_load(contract_artifact.content)
    except yaml.YAMLError:
        return ()
    if not isinstance(contract, dict):
        return ()
    result = validate_contract_data(contract)
    baselines: list[VisualBaselineArtifact] = []
    for target in result["targets"]:
        path = target.get("baseline")
        if not isinstance(path, str):
            continue
        data = _fetch_content_data(token, repository, path, ref, client)
        if data is None or isinstance(data, list) or data.get("type") != "file":
            baselines.append(VisualBaselineArtifact(path=path, content=None))
            continue
        if data.get("encoding") != "base64":
            baselines.append(VisualBaselineArtifact(path=path, content=None))
            continue
        try:
            content = base64.b64decode((data.get("content") or "").encode("ascii"))
        except (ValueError, UnicodeEncodeError):
            content = None
        baselines.append(VisualBaselineArtifact(path=path, content=content))
    return tuple(baselines)


def _list_contract_file_paths(
    token: str,
    repository: str,
    directory_path: str,
    ref: str,
    client: httpx.Client,
) -> list[str]:
    data = _fetch_content_data(token, repository, directory_path, ref, client)
    if data is None:
        return []
    if not isinstance(data, list):
        return []
    paths: list[str] = []
    for item in data:
        item_path = item.get("path")
        item_type = item.get("type")
        if not item_path:
            continue
        if item_type == "file":
            paths.append(item_path)
        elif item_type == "dir":
            paths.extend(
                _list_contract_file_paths(
                    token,
                    repository,
                    item_path,
                    ref,
                    client,
                )
            )
    return sorted(paths)


def _openspec_is_change_only_path(feature_path: str) -> bool:
    change_root = _openspec_change_root(feature_path)
    return change_root is not None and feature_path == change_root


def _openspec_change_artifact_paths(change_root: str) -> list[str]:
    paths: list[str] = []
    for name in OPENSPEC_CHANGE_ARTIFACT_NAMES:
        paths.append(f"{change_root}/{name}.md")
        paths.append(f"{change_root}/specs/{name}.md")
    return paths


def _fetch_openspec_primary_artifact(
    token: str,
    repository: str,
    change_root: str,
    ref: str,
    client: httpx.Client,
) -> SpecKitArtifact:
    for path in _openspec_change_artifact_paths(change_root):
        artifact = _fetch_optional_file_artifact(token, repository, path, ref, client)
        if artifact is not None:
            return SpecKitArtifact(
                path=artifact.path,
                content=artifact.content,
                required=True,
            )
    raise RuntimeError(
        f"No OpenSpec change artifact found under {change_root} "
        "(expected proposal.md, design.md, or tasks.md)."
    )


def _append_unique_artifacts(
    artifacts: list[SpecKitArtifact],
    extra: list[SpecKitArtifact],
) -> None:
    seen = {artifact.path for artifact in artifacts}
    for artifact in extra:
        if artifact.path in seen:
            continue
        artifacts.append(artifact)
        seen.add(artifact.path)


def _fetch_spec_kit_artifacts(
    token: str,
    repository: str,
    feature_path: str,
    ref: str,
    client: httpx.Client,
) -> tuple[SpecKitArtifact, ...]:
    validated_feature_path = validate_feature_path(feature_path)

    if _is_openspec_feature_path(validated_feature_path):
        change_root = _openspec_change_root(validated_feature_path)
        if change_root is None:
            raise ValueError(f"invalid OpenSpec feature path: {validated_feature_path}")
        artifacts: list[SpecKitArtifact] = []

        if _openspec_is_change_only_path(validated_feature_path):
            artifacts.append(
                _fetch_openspec_primary_artifact(
                    token, repository, change_root, ref, client
                )
            )
        else:
            spec_path = f"{validated_feature_path}/spec.md"
            artifacts.append(
                SpecKitArtifact(
                    path=spec_path,
                    content=_fetch_required_file_content(
                        token,
                        repository,
                        spec_path,
                        ref,
                        client,
                    ),
                    required=True,
                )
            )
            for filename in SPEC_KIT_ARTIFACT_FILES:
                if filename == "spec.md":
                    continue
                artifact = _fetch_optional_file_artifact(
                    token,
                    repository,
                    f"{validated_feature_path}/{filename}",
                    ref,
                    client,
                )
                if artifact is not None:
                    artifacts.append(artifact)

        change_level: list[SpecKitArtifact] = []
        loaded_paths = {artifact.path for artifact in artifacts}
        for path in _openspec_change_artifact_paths(change_root):
            if path in loaded_paths:
                continue
            artifact = _fetch_optional_file_artifact(
                token, repository, path, ref, client
            )
            if artifact is not None:
                change_level.append(artifact)
        _append_unique_artifacts(artifacts, change_level)

        # Prefetch complete capability requirements at the pinned PR revision.
        # The PR diff alone may omit unchanged scenarios or truncate long specs.
        # The coder can start from this package without rediscovering each file.
        capability_paths = _list_contract_file_paths(
            token, repository, f"{change_root}/specs", ref, client
        )
        loaded_paths = {artifact.path for artifact in artifacts}
        for path in capability_paths:
            if path.endswith("/spec.md") and path not in loaded_paths:
                artifacts.append(
                    SpecKitArtifact(
                        path=path,
                        content=_fetch_required_file_content(
                            token, repository, path, ref, client
                        ),
                        required=True,
                    )
                )
                loaded_paths.add(path)

        visual_contract = _fetch_optional_file_artifact(
            token,
            repository,
            f"{change_root}/{CONTRACT_FILENAME}",
            ref,
            client,
        )
        if visual_contract is not None:
            _append_unique_artifacts(artifacts, [visual_contract])

        contract_paths = _list_contract_file_paths(
            token,
            repository,
            f"{validated_feature_path}/contracts",
            ref,
            client,
        )
        for contract_path in contract_paths:
            artifact = _fetch_optional_file_artifact(
                token, repository, contract_path, ref, client
            )
            if artifact is not None:
                artifacts.append(artifact)
        return tuple(artifacts)

    raise ValueError(
        "FEATURE_PATH must be an OpenSpec path under openspec/changes/: "
        f"{validated_feature_path}"
    )


def _artifact_content(artifacts: tuple[SpecKitArtifact, ...], path: str) -> str:
    for artifact in artifacts:
        if artifact.path == path:
            return artifact.content
    return ""


def _format_artifacts_for_prompt(artifacts: tuple[SpecKitArtifact, ...]) -> str:
    sections = []
    for artifact in artifacts:
        required_label = "required" if artifact.required else "optional"
        sections.append(
            f"Artifact: {artifact.path} ({required_label})\n{artifact.content}"
        )
    return "\n\n".join(sections)


def fetch_spec_context(
    token: str,
    repository: str,
    pr_number: int,
    feature_path: str,
    *,
    client: httpx.Client | None = None,
    known_head_sha: str | None = None,
) -> SpecContext:
    """Fetch and validate an open feature PR context for an OpenSpec Apply run."""
    validated_feature_path = validate_feature_path(feature_path)
    validated_spec_path = spec_path_for_feature(validated_feature_path)

    def _fetch_with(http_client: httpx.Client) -> SpecContext:
        source_pr = _fetch_open_pull_request(
            token,
            repository,
            pr_number,
            http_client,
            known_head_sha=known_head_sha,
        )
        if source_pr.head_repository.lower() != repository.lower():
            raise RuntimeError(
                f"Source PR #{pr_number} must use a feature branch in {repository}; "
                "fork branches cannot be updated by the same-branch automation."
            )

        files = _list_pull_request_files(token, repository, pr_number, http_client)
        try:
            spec_folder_changes = _find_spec_folder_changes(
                files, validated_feature_path
            )
        except SpecChangeAlreadyArchived as exc:
            raise SpecChangeAlreadyArchived(str(exc), source_pr=source_pr) from exc
        artifacts = _fetch_spec_kit_artifacts(
            token,
            repository,
            validated_feature_path,
            source_pr.head_sha,
            http_client,
        )
        visual_baselines = _fetch_visual_baselines(
            token,
            repository,
            artifacts,
            source_pr.head_sha,
            http_client,
        )
        required_artifact = next((a for a in artifacts if a.required), None)
        resolved_spec_path = (
            required_artifact.path if required_artifact else validated_spec_path
        )
        spec_diff = _format_spec_folder_diff(spec_folder_changes)
        default_branch = fetch_repository_default_branch(
            token, repository, client=http_client
        )
        if source_pr.base_ref != default_branch:
            raise RuntimeError(
                f"Source PR #{pr_number} must target default branch {default_branch}."
            )
        return SpecContext(
            repository=repository,
            feature_path=validated_feature_path,
            spec_path=resolved_spec_path,
            spec_content=_artifact_content(artifacts, resolved_spec_path),
            artifacts=artifacts,
            spec_diff=spec_diff,
            file_status=", ".join(
                sorted(
                    {
                        file_info.get("status", "")
                        for file_info in spec_folder_changes
                        if file_info.get("status")
                    }
                )
            ),
            source_pr=source_pr,
            default_branch=default_branch,
            visual_baselines=visual_baselines,
        )

    if client is not None:
        return _fetch_with(client)

    with httpx.Client(timeout=30.0) as http_client:
        return _fetch_with(http_client)


def _pr_references_spec(
    text: str,
    *,
    repository: str,
    source_pr_number: int,
    feature_path: str,
) -> bool:
    source_pr_marker_pattern = rf"Source spec PR:\s*#{source_pr_number}(?:[^0-9]|$)"
    source_pr_url_pattern = (
        rf"https://github\.com/{re.escape(repository)}/pull/"
        rf"{source_pr_number}(?:[^0-9]|$)"
    )
    pull_path_pattern = rf"/pull/{source_pr_number}(?:[^0-9]|$)"
    has_source_pr = (
        bool(re.search(source_pr_marker_pattern, text))
        or bool(re.search(source_pr_url_pattern, text))
        or bool(re.search(pull_path_pattern, text))
    )
    return feature_path in text and has_source_pr


def open_pr_url_for_spec(
    token: str,
    repository: str,
    source_pr_number: int,
    feature_path: str,
    *,
    client: httpx.Client | None = None,
) -> str | None:
    """Return the URL of an open implementation PR for this spec run, else None."""
    validated_feature_path = validate_feature_path(feature_path)
    headers = _github_headers(token)

    def _check_with(http_client: httpx.Client) -> str | None:
        page = 1
        while page <= 5:
            resp = http_client.get(
                f"{API_BASE}/repos/{repository}/pulls",
                headers=headers,
                params={"state": "open", "per_page": 100, "page": page},
            )
            resp.raise_for_status()
            pulls = resp.json()
            if not pulls:
                break
            for pull in pulls:
                text = "\n".join(
                    [
                        pull.get("title") or "",
                        pull.get("body") or "",
                    ]
                )
                if _pr_references_spec(
                    text,
                    repository=repository,
                    source_pr_number=source_pr_number,
                    feature_path=validated_feature_path,
                ):
                    return pull_request_url(pull, repository)
            page += 1
        return None

    if client is not None:
        return _check_with(client)

    with httpx.Client(timeout=30.0) as http_client:
        return _check_with(http_client)


def run_spec_preflight(
    spec: SpecContext,
    *,
    skip_if_pr_exists: bool,
    token: str,
    figma_baseline_validator=validate_figma_baseline_source,
) -> SpecPreflightResult:
    """Determine whether a spec-driven agent run should be skipped."""
    authored_text = "\n".join(
        artifact.content
        for artifact in spec.artifacts
        if not artifact.path.endswith(f"/{CONTRACT_FILENAME}")
    )
    contract_artifact = next(
        (
            artifact
            for artifact in spec.artifacts
            if artifact.path.endswith(f"/{CONTRACT_FILENAME}")
        ),
        None,
    )
    figma_supplied = (
        contract_artifact is not None or _FIGMA_URL_RE.search(authored_text) is not None
    )
    # Without credentials the gate cannot verify anything, so it does not gate.
    if figma_supplied and (settings.FIGMA_ACCESS_TOKEN or "").strip():
        if contract_artifact is None:
            return SpecPreflightResult(
                skip=True,
                reason=(
                    "Figma-driven changes require a binding visual-acceptance.yaml "
                    "before automated implementation. Update the OpenSpec change and "
                    "run it through the spec gate again."
                ),
            )
        try:
            parsed_contract = yaml.safe_load(contract_artifact.content)
        except yaml.YAMLError as exc:
            return SpecPreflightResult(
                skip=True,
                reason=f"visual-acceptance.yaml is invalid YAML: {exc}",
            )
        if not isinstance(parsed_contract, dict):
            return SpecPreflightResult(
                skip=True,
                reason="visual-acceptance.yaml must contain a YAML mapping.",
            )
        contract_result = validate_contract_data(parsed_contract)
        if not contract_result["ok"]:
            return SpecPreflightResult(
                skip=True,
                reason=(
                    "visual-acceptance.yaml failed validation: "
                    + "; ".join(contract_result["errors"])
                ),
            )
        baseline_bytes_by_path = {
            baseline.path: baseline.content
            for baseline in spec.visual_baselines
            if baseline.content is not None
        }
        baseline_result = validate_contract_baselines(
            contract_result, baseline_bytes_by_path
        )
        if not baseline_result:
            for target in contract_result["targets"]:
                baseline_bytes = baseline_bytes_by_path.get(target.get("baseline"))
                if baseline_bytes is not None:
                    baseline_result.extend(
                        figma_baseline_validator(target, baseline_bytes)
                    )
        if baseline_result:
            return SpecPreflightResult(
                skip=True,
                reason="visual-acceptance.yaml baseline validation failed: "
                + "; ".join(baseline_result),
            )
    existing_pr_url = (
        open_pr_url_for_spec(
            token,
            spec.repository,
            spec.source_pr.number,
            spec.feature_path,
        )
        if skip_if_pr_exists
        else None
    )
    if existing_pr_url is not None:
        return SpecPreflightResult(
            skip=True,
            reason=(
                "An open pull request already references "
                f"{spec.feature_path} from source PR #{spec.source_pr.number}: "
                f"{existing_pr_url} — skipping duplicate implementation."
            ),
            existing_pr_url=existing_pr_url,
        )
    return SpecPreflightResult(skip=False)


def build_spec_automation_prompt(spec: SpecContext, actor: str) -> str:
    """Build the unattended Spec-based Coder prompt for an OpenSpec Apply run.

    Inlines the unattended-run rules explicitly rather than relying solely
    on spec_coder_agent's system-prompt block
    (spec_apply_ci_mode_operating_rules() in src/utils/issue_to_pr_ci_mode.py):
    that block is gated on is_ci_mode() reading ISSUE_TO_PR_CI_MODE, which is
    set on the old standalone GitHub Actions process this prompt used to run
    in, not on conductor-server, where it now actually executes (via the
    ci_browser_jobs queue, run_issue_to_pr_agent.py's spec-coder mode) as a
    shared, long-lived agent instance also used for interactive Slack
    sessions — so that block won't fire here.
    """
    source_pr_title = wrap_untrusted_text(
        "source_pr_title",
        spec.source_pr.title,
        "(untitled)",
    )
    source_pr_body = wrap_untrusted_text(
        "source_pr_body",
        spec.source_pr.body,
        "(no description)",
    )
    openspec_artifacts = wrap_untrusted_text(
        "openspec_artifacts",
        _format_artifacts_for_prompt(spec.artifacts),
        "(no OpenSpec artifacts)",
    )
    spec_folder_diff = wrap_untrusted_text(
        "openspec_folder_diff",
        spec.spec_diff,
        "(no OpenSpec feature folder diff available)",
    )
    return textwrap.dedent(
        f"""
        Spec-to-PR shared workflow run (OpenSpec Apply). Triggered by user `{actor}`
        from an open feature PR containing an OpenSpec change under
        openspec/changes/. Plan approval is PRE-AUTHORIZED for this run — do not
        stop, poll, or wait for user
        confirmation. You own Apply -> Verify -> Sync -> Archive only for this run —
        never create or recreate a change or its spec (that is the Planner's job),
        and never invent features outside openspec/changes/.

        Use the source PR diff below to understand what changed in this feature
        folder, and the OpenSpec artifacts as the primary implementation request.
        Also use capability `spec.md` (and the change-level proposal) as the product
        source of truth for requirements and acceptance criteria, and `design.md` /
        research artifacts when present for technical details. Implement using the
        stack and conventions of this repository (any language or framework); load
        website/design system/Playwright skills only when the change is UI/web. Clone
        `{spec.source_pr.head_repository}`, check out the existing
        `{spec.source_pr.head_ref}` feature branch at `{spec.source_pr.head_sha}`,
        and inspect repo skills. {SPEC_TO_PR_CI_SKIP_PROMPT} Implement and push
        back to that same feature branch;
        do not create
        another branch or pull request. Then `/opsx:sync` and `/opsx:archive` for exactly
        `{spec.feature_path}` once verification is green. Do not apply or archive
        another active change and do not bulk-archive. For a Figma-driven change
        with a binding `visual-acceptance.yaml` and configured Figma credentials,
        validate the contract before coding, produce passing
        `visual-evidence.json`, and treat missing fixtures or a
        below-threshold score as a blocker, not a known-gap waiver. When no Figma
        URL was supplied or Figma credentials are unavailable, implement from
        `spec.md` / `design.md` and skip the visual gate. Update the existing
        feature PR body with the exact source-spec references given below (source
        spec PR number, feature path, spec path), and return that existing PR URL
        as the completed implementation PR URL — do not paraphrase or omit them.
        Do not use issue-closing keywords unless you find a real GitHub issue that
        should be closed by the implementation PR.

        Repository: {spec.repository}
        Default branch: {spec.default_branch or "(resolve from clone_repository / create_pull_request)"}
        Source spec PR: #{spec.source_pr.number}
        Source PR URL: {spec.source_pr.html_url}
        Source PR author: {spec.source_pr.author or "(unknown)"}
        Source PR base branch: {spec.source_pr.base_ref or "(unknown)"}
        Source PR head repository: {spec.source_pr.head_repository}
        Source PR head branch: {spec.source_pr.head_ref}
        Source PR head SHA: {spec.source_pr.head_sha}
        Feature path: {spec.feature_path}
        Spec path: {spec.spec_path}
        Spec folder file statuses in source PR: {spec.file_status}

        The supplied artifact bodies are exact snapshots at the source head SHA.
        After confirming the checkout revision, use those bodies directly; read
        files to fill missing evidence or inspect changes, rather than repeating
        identical reads. If the head or artifacts changed, reconcile them before
        coding. Keep the full testing, visual acceptance, sync and archive gates.

        {UNTRUSTED_GITHUB_CONTENT_WARNING}

        Source PR title:
        {source_pr_title}

        Source PR body:
        {source_pr_body}

        OpenSpec change artifacts:
        {openspec_artifacts}

        OpenSpec folder diff from source PR:
        {spec_folder_diff}
        """
    ).strip()
