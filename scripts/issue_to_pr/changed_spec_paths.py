"""Detect OpenSpec feature paths from PR file lists.

Standalone module (no project imports) so GitHub Actions callers can sparse-checkout
only this file and stay aligned with Spec-to-PR OpenSpec-only path rules.

The CLI reads a JSON array of ``{filename, status}`` objects from stdin.
Pass ``--exclude-archive`` to omit ``openspec/changes/archive/`` paths (Spec-to-PR
dispatch); omit the flag when a caller still needs archived change roots.
Pass ``--require-empty`` to exit 1 when any matching feature path remains
(merge gate: active spec must be archived).
"""

from __future__ import annotations

import json
import re
import sys

SPEC_FOLDER_FILE_STATUSES = frozenset({"added", "modified", "renamed"})

OPENSPEC_CAPABILITY_PATTERN = re.compile(
    r"^openspec/changes/(?:(archive)/)?([^/]+)/specs/([^/]+)/.+"
)
OPENSPEC_CHANGE_ARTIFACT_NAMES = (
    "proposal",
    "design",
    "tasks",
    "research",
    "data-model",
    "quickstart",
)
OPENSPEC_CHANGE_ARTIFACT_AT_CHANGE_ROOT = re.compile(
    r"^openspec/changes/(?:(archive)/)?([^/]+)/"
    r"(?P<artifact>proposal|design|tasks|research|data-model|quickstart)\.md$"
)
OPENSPEC_CHANGE_ARTIFACT_AT_SPECS_ROOT = re.compile(
    r"^openspec/changes/(?:(archive)/)?([^/]+)/specs/"
    r"(?P<artifact>proposal|design|tasks|research|data-model|quickstart)\.md$"
)


def openspec_feature_path(archive: str | None, change: str, capability: str) -> str:
    prefix = "openspec/changes/"
    if archive:
        prefix += "archive/"
    return f"{prefix}{change}/specs/{capability}"


def openspec_change_path(archive: str | None, change: str) -> str:
    prefix = "openspec/changes/"
    if archive:
        prefix += "archive/"
    return f"{prefix}{change}"


def _openspec_change_root(path: str) -> str | None:
    parts = path.split("/")
    if len(parts) < 3 or parts[0] != "openspec" or parts[1] != "changes":
        return None
    if parts[2] == "archive":
        return "/".join(parts[:4]) if len(parts) >= 4 else None
    return "/".join(parts[:3])


def _is_openspec_capability_path(path: str) -> bool:
    parts = path.split("/")
    if parts[0] != "openspec" or parts[1] != "changes":
        return False
    if parts[2] == "archive":
        return len(parts) == 6 and parts[4] == "specs"
    return len(parts) == 5 and parts[3] == "specs"


def _collapse_nested_openspec_paths(paths: list[str]) -> list[str]:
    """Drop capability paths when their parent OpenSpec change root is also present.

    A feature PR often touches change artifacts (proposal/design/tasks) and
    capability specs under the same change. Dispatching both levels starts two
    hub runs for one feature; the change root already includes all nested files.
    """
    change_roots = {
        root for path in paths if (root := _openspec_change_root(path)) == path
    }
    if not change_roots:
        return paths
    return [
        path
        for path in paths
        if not (
            _is_openspec_capability_path(path)
            and _openspec_change_root(path) in change_roots
        )
    ]


def find_changed_spec_features(
    files: list[dict], *, include_archive: bool = True
) -> list[str]:
    """Return distinct OpenSpec feature paths touched by added/modified/renamed PR files.

    ``include_archive=False`` drops ``openspec/changes/archive/`` paths so an
    implementation PR that archives the change it just applied does not
    re-dispatch Spec-to-PR. Verifier / lookup callers keep the default.
    """
    changed_features: dict[str, str] = {}

    for file_info in files:
        if file_info.get("status") not in SPEC_FOLDER_FILE_STATUSES:
            continue
        filename = file_info.get("filename") or ""

        cap_match = OPENSPEC_CAPABILITY_PATTERN.match(filename)
        if cap_match:
            archive, change, capability = (
                cap_match.group(1),
                cap_match.group(2),
                cap_match.group(3),
            )
            if archive and not include_archive:
                continue
            feature_path = openspec_feature_path(archive, change, capability)
            changed_features.setdefault(feature_path, feature_path)
            continue

        for pattern in (
            OPENSPEC_CHANGE_ARTIFACT_AT_CHANGE_ROOT,
            OPENSPEC_CHANGE_ARTIFACT_AT_SPECS_ROOT,
        ):
            artifact_match = pattern.match(filename)
            if not artifact_match:
                continue
            archive, change = artifact_match.group(1), artifact_match.group(2)
            if archive and not include_archive:
                break
            change_path = openspec_change_path(archive, change)
            changed_features.setdefault(change_path, change_path)
            break

    return _collapse_nested_openspec_paths(list(changed_features.values()))


def main() -> int:
    """Read PR file JSON from stdin; print JSON array of feature paths to stdout."""
    include_archive = "--exclude-archive" not in sys.argv
    require_empty = "--require-empty" in sys.argv
    files = json.load(sys.stdin)
    if not isinstance(files, list):
        print("Expected JSON array of PR file objects", file=sys.stderr)
        return 1
    paths = find_changed_spec_features(files, include_archive=include_archive)
    if require_empty:
        if paths:
            print(
                "Active OpenSpec changes remain on the feature branch: "
                + json.dumps(paths),
                file=sys.stderr,
            )
            return 1
        return 0
    json.dump(paths, sys.stdout)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
