"""Write a coherent OpenSpec artifact set in one model round trip."""

from __future__ import annotations

import re

from src.tools.file_system_allowed_paths import write_file

from .openspec_tools import (
    OpenSpecToolError,
    _require_write,
    _resolve_project_path,
    _validate_token,
    openspec_validate_item,
)

_ARTIFACT_PATH = re.compile(
    r"(?:proposal|design|tasks)\.md|specs/[A-Za-z0-9_-]+/spec\.md"
)


def openspec_write_artifacts(
    project_path: str, change_name: str, artifacts: dict[str, str]
) -> dict:
    """Write supplied relative artifact paths, then validate the existing change.

    Initialize the project and create the change first. Supply related artifacts
    together once evidence is sufficient; this never invents content or marks a
    PR complete. Partial writes are reported explicitly and can be corrected by
    ordinary file tools. Validation failure retains the drafts for repair.
    """
    if error := _require_write("openspec_write_artifacts"):
        return error
    try:
        project = _resolve_project_path(project_path)
        change = _validate_token(change_name, "change_name")
    except OpenSpecToolError as exc:
        return {"ok": False, "error": str(exc)}
    if not artifacts or any(
        not _ARTIFACT_PATH.fullmatch(path)
        or not isinstance(content, str)
        or not content.strip()
        for path, content in artifacts.items()
    ):
        return {
            "ok": False,
            "error": "Supply nonempty proposal/design/tasks.md or specs/<capability>/spec.md artifacts.",
        }
    root = project / "openspec" / "changes" / change
    targets = {path: (root / path).resolve() for path in artifacts}
    if any(
        not target.is_relative_to(project) or not target.is_relative_to(root.resolve())
        for target in targets.values()
    ):
        return {"ok": False, "error": "Artifact path escapes the project/change."}
    written = []
    for path, content in artifacts.items():
        result = write_file(str(targets[path]), content)
        if result.get("error") or result.get("success") is not True:
            return {
                "ok": False,
                "written": written,
                "failed_path": path,
                "error": result,
            }
        written.append(path)
    validation = openspec_validate_item(
        project_path=project_path, item_name=change, item_type="change", strict=True
    )
    return {
        "ok": bool(validation.get("ok")),
        "written": written,
        "validation": validation,
    }
