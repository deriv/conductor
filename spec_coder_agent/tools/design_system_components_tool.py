"""Discover design-system component exports from node_modules or npm."""

from __future__ import annotations

import json
import re
import tarfile
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.request import urlopen

from src.config.settings import settings

_EXPORT_RE = re.compile(
    r"export\s+(?:declare\s+)?(?:type|interface|const|function|class|enum)\s+(\w+)"
    r"|export\s+\{\s*([^}]+)\s*\}"
    r"|export\s+\{([^}]+)\}\s+from"
)

# npm registry hosts that may appear on package dist.tarball URLs.
_NPM_TARBALL_HOSTS = frozenset({"registry.npmjs.org", "registry.npmjs.com"})
_MAX_TARBALL_BYTES = 50 * 1024 * 1024
_MAX_EXTRACTED_BYTES = 200 * 1024 * 1024


def _packages() -> list[str]:
    return list(settings.SPEC_CODER_DESIGN_SYSTEM_PACKAGES)


def _parse_exports_from_dts(text: str) -> list[str]:
    names: set[str] = set()
    for match in _EXPORT_RE.finditer(text):
        if match.group(1):
            names.add(match.group(1))
            continue
        blob = match.group(2) or match.group(3) or ""
        for part in blob.split(","):
            token = part.strip().split(" as ")[-1].strip()
            if token and re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", token):
                names.add(token)
    return sorted(names)


def _is_allowed_npm_tarball_url(url: str) -> bool:
    """Return True when *url* is https and host is an allowlisted npm registry."""
    parsed = urlparse(url)
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    return host in _NPM_TARBALL_HOSTS


def _assert_tar_within_size_limit(
    tar: tarfile.TarFile, max_bytes: int = _MAX_EXTRACTED_BYTES
) -> None:
    """Reject tarballs whose declared uncompressed file sizes exceed *max_bytes*."""
    total = 0
    for member in tar.getmembers():
        if not member.isfile():
            continue
        if member.size < 0:
            raise ValueError("invalid tar member size")
        total += member.size
        if total > max_bytes:
            raise ValueError(
                f"npm tarball exceeds extraction size limit ({max_bytes} bytes)"
            )


def _read_local_package(repo_root: Path, package: str) -> dict[str, Any] | None:
    pkg_dir = repo_root / "node_modules" / Path(*package.split("/"))
    if not pkg_dir.is_dir():
        return None
    version = "unknown"
    pkg_json = pkg_dir / "package.json"
    if pkg_json.is_file():
        try:
            version = json.loads(pkg_json.read_text(encoding="utf-8")).get(
                "version", "unknown"
            )
        except json.JSONDecodeError:
            pass
    dts_candidates = [
        pkg_dir / "dist" / "index.d.ts",
        pkg_dir / "index.d.ts",
        pkg_dir / "dist" / "types" / "index.d.ts",
    ]
    components: list[dict[str, str]] = []
    for dts in dts_candidates:
        if dts.is_file():
            for name in _parse_exports_from_dts(dts.read_text(encoding="utf-8")):
                components.append({"name": name, "exportPath": package})
            break
    return {
        "package": package,
        "version": version,
        "source": "node_modules",
        "components": components,
    }


def _fetch_npm_latest(package: str) -> dict[str, Any]:
    """Fetch latest package metadata and parse type exports from the tarball."""
    meta_url = f"https://registry.npmjs.org/{package}/latest"
    with urlopen(meta_url, timeout=20) as resp:  # nosec B310 # noqa: S310 (fixed npm registry host)
        meta = json.loads(resp.read().decode("utf-8"))
    version = meta.get("version", "unknown")
    tarball = (meta.get("dist") or {}).get("tarball")
    components: list[dict[str, str]] = []
    if tarball:
        if not _is_allowed_npm_tarball_url(tarball):
            raise ValueError(
                f"refusing to fetch npm tarball from non-allowlisted URL: {tarball!r}"
            )
        with urlopen(tarball, timeout=60) as resp:  # nosec B310 # noqa: S310 (host allowlisted above)
            data = resp.read(_MAX_TARBALL_BYTES + 1)
        if len(data) > _MAX_TARBALL_BYTES:
            raise ValueError(
                f"npm tarball exceeds download size limit ({_MAX_TARBALL_BYTES} bytes)"
            )
        with tempfile.TemporaryDirectory() as tmp:
            tar_path = Path(tmp) / "pkg.tgz"
            tar_path.write_bytes(data)
            with tarfile.open(tar_path, "r:gz") as tar:
                _assert_tar_within_size_limit(tar)
                tar.extractall(path=tmp, filter="data")  # noqa: S202
            for dts in Path(tmp).rglob("*.d.ts"):
                if dts.name in {"index.d.ts"} or "dist" in dts.parts:
                    for name in _parse_exports_from_dts(
                        dts.read_text(encoding="utf-8", errors="ignore")
                    ):
                        components.append({"name": name, "exportPath": package})
                    if components:
                        break
    # de-dupe
    seen: set[str] = set()
    unique: list[dict[str, str]] = []
    for item in components:
        if item["name"] not in seen:
            seen.add(item["name"])
            unique.append(item)
    return {
        "package": package,
        "version": version,
        "source": "npm",
        "components": unique,
    }


def list_design_system_components(
    package: str | None = None,
    query: str | None = None,
    include_props: bool = False,  # noqa: ARG001 — reserved for future .d.ts prop parse
    repo_path: str | None = None,
) -> str:
    """List exported design system components from installed packages or npm latest.

    ALWAYS call before inventing UI primitives so recommendations stay aligned
    with the live design system package exports (not a hardcoded catalog).

    Args:
        package: Optional single package name; default = all configured design system packages.
        query: Optional case-insensitive name substring filter.
        include_props: Reserved; prop extraction may be added later.
        repo_path: Optional clone root to prefer ``node_modules`` over npm.

    Returns:
        JSON string with package/version/components.

    """
    targets = [package] if package else _packages()
    if package and package not in _packages():
        return json.dumps(
            {
                "ok": False,
                "error": f"Package not in SPEC_CODER_DESIGN_SYSTEM_PACKAGES: {package}",
                "allowed": _packages(),
            }
        )

    root = Path(repo_path).expanduser() if repo_path else None
    results: list[dict[str, Any]] = []
    for pkg in targets:
        entry = None
        if root is not None:
            entry = _read_local_package(root, pkg)
        if entry is None:
            try:
                entry = _fetch_npm_latest(pkg)
            except Exception as exc:  # noqa: BLE001
                entry = {
                    "package": pkg,
                    "version": None,
                    "source": "error",
                    "error": str(exc),
                    "components": [],
                }
        if query:
            q = query.lower()
            entry["components"] = [
                c for c in entry.get("components", []) if q in c["name"].lower()
            ]
        results.append(entry)

    return json.dumps({"ok": True, "packages": results}, indent=2)
