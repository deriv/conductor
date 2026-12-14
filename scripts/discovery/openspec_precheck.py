"""Deterministic structural OpenSpec checks for verifier runs."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass

import httpx

from scripts.issue_to_pr.spec_context import validate_feature_path

_API = "https://api.github.com"
_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_PR_URL_RE = re.compile(
    r"^https://github\.com/(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/(?P<number>[1-9]\d*)$"
)
_SHA_RE = re.compile(r"^[0-9a-f]{40,64}$")
_REQUIREMENT_RE = re.compile(r"^### Requirement:\s*(.+?)\s*$", re.MULTILINE)
_SCENARIO_RE = re.compile(r"^#### Scenario:\s*(.+?)\s*$", re.MULTILINE)
_UNCHECKED_RE = re.compile(r"^\s*-\s*\[\s\]\s+(.+?)\s*$", re.MULTILINE)
_NON_ADDITIVE_DELTA_RE = re.compile(
    r"^##[ \t]+(?:REMOVED|RENAMED)[ \t]+Requirements[ \t]*$", re.MULTILINE
)
_MAX_FILE_BYTES = 500_000
_MAX_EVIDENCE_CHARS = 20_000


@dataclass(frozen=True)
class OpenSpecPrecheck:
    status: str
    evidence: str
    head_sha: str = ""

    @property
    def failed(self) -> bool:
        return self.status == "failed"


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _get_json(client: httpx.Client, path: str, token: str) -> object:
    response = client.get(f"{_API}{path}", headers=_headers(token))
    response.raise_for_status()
    return response.json()


def _read_blob(client: httpx.Client, repository: str, sha: str, token: str) -> str:
    data = _get_json(client, f"/repos/{repository}/git/blobs/{sha}", token)
    if not isinstance(data, dict) or data.get("encoding") != "base64":
        raise ValueError("GitHub returned an invalid OpenSpec blob.")
    encoded = "".join(str(data.get("content") or "").split())
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) > _MAX_FILE_BYTES:
        raise ValueError("OpenSpec artifact exceeds the 500 KB precheck limit.")
    return raw.decode("utf-8")


def _find_change_root(paths: list[str], feature_path: str) -> str | None:
    parts = feature_path.split("/")
    supplied_root = "/".join(parts[:4] if parts[2] == "archive" else parts[:3])
    if any(path == f"{supplied_root}/proposal.md" for path in paths):
        return supplied_root
    change = parts[3] if parts[2] == "archive" else parts[2]
    archived = sorted(
        {
            "/".join(path.split("/")[:4])
            for path in paths
            if path.startswith("openspec/changes/archive/")
            and len(path.split("/")) > 4
            and (
                path.split("/")[3] == change
                or path.split("/")[3].endswith(f"-{change}")
            )
        }
    )
    return archived[-1] if len(archived) == 1 else None


def run_precheck(
    *,
    repository: str,
    implementation_pr: str,
    feature_path: str,
    token: str,
) -> OpenSpecPrecheck:
    """Check structure and task completion without spending an LLM turn."""
    if not feature_path:
        return OpenSpecPrecheck("skipped", "OpenSpec path was not supplied.")
    feature_path = validate_feature_path(feature_path)
    match = _PR_URL_RE.fullmatch(implementation_pr)
    if (
        not token
        or not _REPOSITORY_RE.fullmatch(repository)
        or not match
        or match.group("repo") != repository
    ):
        return OpenSpecPrecheck("skipped", "Precheck inputs were unavailable.")

    head_sha = ""
    try:
        with httpx.Client(timeout=30.0) as client:
            pull = _get_json(
                client,
                f"/repos/{repository}/pulls/{match.group('number')}",
                token,
            )
            head_sha = str(
                ((pull if isinstance(pull, dict) else {}).get("head") or {}).get("sha")
                or ""
            )
            if not _SHA_RE.fullmatch(head_sha):
                raise ValueError("GitHub returned an invalid PR head SHA.")
            tree = _get_json(
                client,
                f"/repos/{repository}/git/trees/{head_sha}?recursive=1",
                token,
            )
            if not isinstance(tree, dict) or tree.get("truncated"):
                raise ValueError("GitHub returned a truncated repository tree.")
            entries = (tree if isinstance(tree, dict) else {}).get("tree") or []
            blobs = {
                str(item.get("path")): str(item.get("sha"))
                for item in entries
                if isinstance(item, dict)
                and item.get("type") == "blob"
                and item.get("path")
                and item.get("sha")
            }
            root = _find_change_root(list(blobs), feature_path)
            errors: list[str] = []
            if not root:
                errors.append(
                    f"OpenSpec change `{feature_path}` was not found on the PR head."
                )
                return OpenSpecPrecheck("failed", "\n".join(errors), head_sha)

            proposal_path = f"{root}/proposal.md"
            tasks_path = f"{root}/tasks.md"
            spec_paths = sorted(
                path
                for path in blobs
                if path.startswith(f"{root}/specs/") and path.endswith("/spec.md")
            )
            if proposal_path not in blobs:
                errors.append(f"Missing `{proposal_path}`.")
            if tasks_path not in blobs:
                errors.append(f"Missing `{tasks_path}`.")
            if not spec_paths:
                errors.append(f"No capability spec exists under `{root}/specs/`.")

            unchecked: list[str] = []
            if tasks_path in blobs:
                tasks = _read_blob(client, repository, blobs[tasks_path], token)
                unchecked = _UNCHECKED_RE.findall(tasks)
                errors.extend(f"Unchecked task: {item}" for item in unchecked)

            requirements = 0
            scenarios = 0
            needs_full_validation = False
            for path in spec_paths:
                text = _read_blob(client, repository, blobs[path], token)
                if _NON_ADDITIVE_DELTA_RE.search(text):
                    # Removed requirements need reason/migration, not scenarios;
                    # renames have a different schema. Delegate these to the
                    # full validator rather than reject a legitimate change.
                    needs_full_validation = True
                    continue
                blocks = list(_REQUIREMENT_RE.finditer(text))
                requirements += len(blocks)
                for index, requirement in enumerate(blocks):
                    end = (
                        blocks[index + 1].start()
                        if index + 1 < len(blocks)
                        else len(text)
                    )
                    count = len(_SCENARIO_RE.findall(text[requirement.end() : end]))
                    scenarios += count
                    if count == 0:
                        errors.append(
                            f"Requirement `{requirement.group(1)}` in `{path}` has no scenario."
                        )
            if requirements == 0 and spec_paths and not needs_full_validation:
                errors.append("No `### Requirement:` blocks were found.")
            if errors:
                return OpenSpecPrecheck("failed", "\n".join(errors), head_sha)
            if needs_full_validation:
                return OpenSpecPrecheck(
                    "skipped",
                    "Removed/renamed requirements require full OpenSpec validation.",
                    head_sha,
                )
            return OpenSpecPrecheck(
                "passed",
                (
                    f"Deterministic OpenSpec precheck passed at `{root}`: "
                    f"{requirements} requirement(s), {scenarios} scenario(s), "
                    "all tasks checked."
                ),
                head_sha,
            )
    except (httpx.HTTPError, UnicodeError, ValueError) as exc:
        return OpenSpecPrecheck(
            "skipped",
            f"Deterministic precheck unavailable: {type(exc).__name__}.",
            head_sha,
        )


def fetch_source_issue_evidence(
    *, repository: str, issue_number: int, token: str
) -> str:
    """Fetch the original quality-check evidence once for verifier reuse."""
    if not token or not _REPOSITORY_RE.fullmatch(repository) or issue_number < 1:
        return ""
    try:
        with httpx.Client(timeout=30.0) as client:
            issue = _get_json(
                client, f"/repos/{repository}/issues/{issue_number}", token
            )
            comments = _get_json(
                client,
                f"/repos/{repository}/issues/{issue_number}/comments?per_page=100",
                token,
            )
    except httpx.HTTPError:
        return ""
    parts = [str((issue if isinstance(issue, dict) else {}).get("body") or "")]
    if isinstance(comments, list):
        parts.extend(
            str(comment.get("body") or "")
            for comment in comments
            if isinstance(comment, dict)
        )
    return "\n\n--- source issue comment ---\n\n".join(parts)[:_MAX_EVIDENCE_CHARS]
