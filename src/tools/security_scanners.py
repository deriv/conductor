"""Static-tier security scanner tools for the security reviewer agent.

All wrappers follow the same pattern:
- Fixed argv list — no user-controlled shell interpolation.
- Path validated via ``validate_path`` before subprocess is spawned.
- Graceful degradation when the binary is absent (returns a clear message).
- Output normalized to human-readable text; the agent interprets findings.

ponytail: parsers below are plain text capture (stdout/stderr). Each tool's
  output is returned verbatim for the LLM to interpret. If structured JSON
  output is needed in future, add a ``--json`` flag and a dedicated parser.
  Ceiling: O(output_length) memory per scan — fine for repo-scale targets.
"""

from __future__ import annotations

import glob
import json
import re
import subprocess  # nosec
import tempfile
from pathlib import Path
from typing import Any

import requests  # type: ignore[import-untyped]

from src.logging import get_logger
from src.utils.command_line_allowed_paths import validate_path

logger = get_logger(__name__)

_TIMEOUT = 300  # seconds — cap long-running scans

# OSV API endpoints (reuse approach from vulnerability_checker.py)
_OSV_BATCH_URL = "https://api.osv.dev/v1/querybatch"

# Ecosystem identifiers for OSV API keyed by manifest filename patterns
_MANIFEST_ECOSYSTEMS: dict[str, tuple[str, str]] = {
    # filename_lower → (ecosystem, display_name)
    "package.json": ("npm", "npm"),
    "requirements.txt": ("PyPI", "PyPI"),
    "requirements-dev.txt": ("PyPI", "PyPI"),
    "requirements_dev.txt": ("PyPI", "PyPI"),
    "pyproject.toml": ("PyPI", "PyPI"),
    "gemfile": ("RubyGems", "RubyGems"),
    "gemfile.lock": ("RubyGems", "RubyGems"),
    "go.mod": ("Go", "Go"),
    "go.sum": ("Go", "Go"),
    "pom.xml": ("Maven", "Maven"),
    "build.gradle": ("Maven", "Maven"),
    "build.gradle.kts": ("Maven", "Maven"),
    "cargo.lock": ("crates.io", "crates.io"),
    "cargo.toml": ("crates.io", "crates.io"),
    "packages.lock.json": ("NuGet", "NuGet"),
    "composer.lock": ("Packagist", "Packagist"),
    "composer.json": ("Packagist", "Packagist"),
}


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _which(binary: str) -> str | None:
    """Return full path of *binary* or None if not found."""
    import shutil

    return shutil.which(binary)


def _run_scanner(
    binary: str,
    argv: list[str],
    *,
    cwd: str | None = None,
    timeout: int = _TIMEOUT,
    label: str | None = None,
) -> str:
    """Run a scanner binary with a fixed argv and return combined stdout+stderr.

    Returns an error string (not an exception) when the binary is absent,
    the path is disallowed, or the process times out.
    """
    tool = label or binary

    if not _which(binary):
        return f"[{tool}] binary not found — install {binary} to enable this scan."

    if cwd and not validate_path(cwd):
        return f"[{tool}] Error: path '{cwd}' is outside the allowed directories."

    safe_env = _safe_env()
    try:
        result = subprocess.run(  # nosec — argv is fully constructed here, no shell
            argv,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd or None,
            shell=False,
            env=safe_env,
        )
        output = (result.stdout or "") + (result.stderr or "")
        if not output.strip():
            return f"[{tool}] No output — scan completed with exit code {result.returncode}."
        return f"[{tool}] Exit {result.returncode}:\n{output}"
    except subprocess.TimeoutExpired:
        return f"[{tool}] Scan timed out after {timeout}s."
    except (OSError, PermissionError) as exc:
        return f"[{tool}] Failed to run: {exc}"


def _safe_env() -> dict[str, str]:
    """Return a minimal environment safe to pass to scanner subprocesses."""
    import os

    keep = {"PATH", "HOME", "USER", "TMPDIR", "TMP", "TEMP", "LANG", "LC_ALL"}
    return {k: v for k, v in os.environ.items() if k in keep}


# ---------------------------------------------------------------------------
# SAST
# ---------------------------------------------------------------------------


def run_semgrep(path: str, config: str = "auto") -> str:
    """Run Semgrep SAST on *path* with the given ruleset config.

    Args:
        path: Repository root or specific file/directory to scan.
        config: Semgrep config string (default ``auto`` for automatic rule detection).

    Returns:
        Semgrep findings as text, or an error/not-found message.

    """
    if not validate_path(path):
        return f"[semgrep] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "semgrep",
        ["semgrep", "--config", config, "--no-rewrite-rule-ids", path],
        cwd=path if Path(path).is_dir() else str(Path(path).parent),
        label="semgrep",
    )


def run_bandit(path: str) -> str:
    """Run Bandit Python SAST on *path*.

    Args:
        path: File or directory to scan (Python files only).

    Returns:
        Bandit findings as text.

    """
    if not validate_path(path):
        return f"[bandit] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "bandit",
        ["bandit", "-r", path, "-f", "text"],
        label="bandit",
    )


def run_gosec(path: str) -> str:
    """Run gosec Go SAST on *path*.

    Args:
        path: Go module root or specific package path.

    Returns:
        gosec findings as text.

    """
    if not validate_path(path):
        return f"[gosec] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "gosec",
        ["gosec", "-fmt", "text", "./..."],
        cwd=path,
        label="gosec",
    )


def run_njsscan(path: str) -> str:
    """Run njsscan Node.js / JavaScript / TypeScript SAST on *path*.

    Args:
        path: Directory containing Node.js source files.

    Returns:
        njsscan findings as text.

    """
    if not validate_path(path):
        return f"[njsscan] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "njsscan",
        ["njsscan", "--text", path],
        label="njsscan",
    )


def run_brakeman(path: str) -> str:
    """Run Brakeman Rails security scanner on *path*.

    Args:
        path: Ruby on Rails application root.

    Returns:
        Brakeman findings as text.

    """
    if not validate_path(path):
        return f"[brakeman] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "brakeman",
        ["brakeman", "-o", "/dev/stdout", "-f", "text", path],
        label="brakeman",
    )


def run_find_sec_bugs(path: str) -> str:
    """Run find-sec-bugs / SpotBugs Java security SAST on *path*.

    Args:
        path: Path to compiled Java classes or JAR file.

    Returns:
        SpotBugs / find-sec-bugs findings as text.

    """
    if not validate_path(path):
        return (
            f"[find-sec-bugs] Error: path '{path}' is outside the allowed directories."
        )
    # Invoke via spotbugs CLI with the findsecbugs plugin if available
    return _run_scanner(
        "spotbugs",
        ["spotbugs", "-textui", "-bugCategories", "SECURITY", path],
        label="find-sec-bugs",
    )


def run_codeql(path: str, language: str = "python") -> str:
    """Run CodeQL database creation and security analysis on *path*.

    This is a heavier, CI-oriented scan that requires the CodeQL CLI.
    Creates a temporary DB directory and runs the default security queries.

    Args:
        path: Repository root to analyse.
        language: CodeQL language pack (python, javascript, go, java, csharp, cpp, ruby).

    Returns:
        CodeQL SARIF results as text summary.

    """
    if not validate_path(path):
        return f"[codeql] Error: path '{path}' is outside the allowed directories."
    allowed_languages = {
        "python",
        "javascript",
        "go",
        "java",
        "csharp",
        "cpp",
        "ruby",
        "swift",
    }
    if language not in allowed_languages:
        return f"[codeql] Unsupported language '{language}'. Allowed: {sorted(allowed_languages)}"
    with tempfile.TemporaryDirectory() as db_dir:
        create_result = _run_scanner(
            "codeql",
            [
                "codeql",
                "database",
                "create",
                db_dir,
                f"--language={language}",
                f"--source-root={path}",
            ],
            label="codeql-create",
        )
        if "binary not found" in create_result or "Error" in create_result:
            return create_result
        return _run_scanner(
            "codeql",
            [
                "codeql",
                "database",
                "analyze",
                db_dir,
                f"{language}-security-and-quality.qls",
                "--format=sarif-latest",
                "--output=/dev/stdout",
            ],
            label="codeql-analyze",
        )


# ---------------------------------------------------------------------------
# Secret scanning
# ---------------------------------------------------------------------------


def run_gitleaks(path: str) -> str:
    """Run Gitleaks secret scanner on *path*.

    Args:
        path: Repository root or directory to scan.

    Returns:
        Gitleaks findings as text.

    """
    if not validate_path(path):
        return f"[gitleaks] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "gitleaks",
        ["gitleaks", "detect", "--source", path, "--no-git", "-v"],
        label="gitleaks",
    )


def run_trufflehog(path: str) -> str:
    """Run TruffleHog secret scanner (with live verification) on *path*.

    Args:
        path: Repository root or filesystem path to scan.

    Returns:
        TruffleHog findings as text.

    """
    if not validate_path(path):
        return f"[trufflehog] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "trufflehog",
        ["trufflehog", "filesystem", path, "--only-verified"],
        label="trufflehog",
    )


def run_detect_secrets(path: str) -> str:
    """Run detect-secrets baseline scan on *path*.

    Args:
        path: Repository root or directory to scan for secret additions.

    Returns:
        detect-secrets output as text.

    """
    if not validate_path(path):
        return (
            f"[detect-secrets] Error: path '{path}' is outside the allowed directories."
        )
    return _run_scanner(
        "detect-secrets",
        ["detect-secrets", "scan", path],
        label="detect-secrets",
    )


# ---------------------------------------------------------------------------
# SCA / dependency auditing
# ---------------------------------------------------------------------------


def run_dependency_audit(manifest_path: str) -> str:
    r"""Query the OSV API for known vulnerabilities in a dependency manifest.

    Supports: package.json (npm), requirements.txt/pyproject.toml (PyPI),
    Gemfile/Gemfile.lock (RubyGems), go.mod (Go), pom.xml/build.gradle (Maven),
    Cargo.lock/Cargo.toml (crates.io), packages.lock.json/\*.csproj (NuGet),
    composer.lock/composer.json (Packagist).

    Args:
        manifest_path: Absolute path to the dependency manifest file.

    Returns:
        Formatted vulnerability report from OSV, or an error/unsupported message.

    """
    if not validate_path(manifest_path):
        return f"[dependency-audit] Error: path '{manifest_path}' is outside the allowed directories."

    p = Path(manifest_path)
    if not p.is_file():
        return f"[dependency-audit] File not found: {manifest_path}"

    fname = p.name.lower()
    entry = _MANIFEST_ECOSYSTEMS.get(fname)
    if entry is None:
        supported = ", ".join(sorted(_MANIFEST_ECOSYSTEMS))
        return (
            f"[dependency-audit] Unsupported manifest '{fname}'.\n"
            f"Supported: {supported}"
        )

    ecosystem, display = entry
    content = p.read_text(encoding="utf-8", errors="replace")

    packages = _parse_manifest(content, fname, ecosystem)
    if not packages:
        return f"[dependency-audit] No pinned packages found in {manifest_path}."

    return _osv_audit(packages, ecosystem, display, manifest_path)


def _parse_manifest(content: str, fname: str, ecosystem: str) -> list[tuple[str, str]]:
    """Extract (name, version) pairs from a manifest file."""
    packages: list[tuple[str, str]] = []

    if fname == "package.json":
        try:
            data = json.loads(content)
            for section in ("dependencies", "devDependencies"):
                for pkg, ver in data.get(section, {}).items():
                    clean = re.sub(r"^[\^~>=<]", "", ver).strip()
                    if clean and not ver.startswith(("*", "file:", "git+")):
                        packages.append((pkg, clean))
        except (json.JSONDecodeError, AttributeError):
            pass

    elif fname in ("requirements.txt", "requirements-dev.txt", "requirements_dev.txt"):
        for line in content.splitlines():
            line = line.strip()
            if not line or line.startswith(("#", "-")):
                continue
            m = re.match(r"([a-zA-Z0-9_\-\.]+)==([a-zA-Z0-9_\-\.\+]+)", line)
            if m:
                packages.append((m.group(1), m.group(2)))

    elif fname == "pyproject.toml":
        in_deps = False
        for line in content.splitlines():
            s = line.strip()
            if s.startswith("[") and "dependencies" in s:
                in_deps = True
                continue
            if s.startswith("[") and in_deps:
                in_deps = False
            if in_deps:
                m = re.match(
                    r'"?([a-zA-Z0-9_\-\.]+)"?\s*=\s*"([a-zA-Z0-9_\-\.\+]+)"', s
                )
                if m:
                    packages.append((m.group(1), m.group(2)))

    elif fname in ("gemfile", "gemfile.lock"):
        for line in content.splitlines():
            m = re.match(
                r'\s*gem\s+[\'"]([a-zA-Z0-9_\-\.]+)[\'"]\s*,\s*[\'"]([a-zA-Z0-9_\-\.\+]+)[\'"]',
                line,
            )
            if m:
                packages.append((m.group(1), m.group(2)))

    elif fname in ("go.mod", "go.sum"):
        for line in content.splitlines():
            m = re.match(r"\s*([a-zA-Z0-9./\-_]+)\s+v([a-zA-Z0-9_\-\.\+]+)", line)
            if m:
                packages.append((m.group(1), m.group(2)))

    elif fname in ("pom.xml",):
        for m in re.finditer(
            r"<artifactId>([^<]+)</artifactId>.*?<version>([^<]+)</version>",
            content,
            re.DOTALL,
        ):
            packages.append((m.group(1).strip(), m.group(2).strip()))

    elif fname in ("build.gradle", "build.gradle.kts"):
        for m in re.finditer(
            r"['\"]([a-zA-Z0-9.\-_]+):([a-zA-Z0-9.\-_]+):([a-zA-Z0-9.\-_]+)['\"]",
            content,
        ):
            packages.append((f"{m.group(1)}:{m.group(2)}", m.group(3)))

    elif fname in ("cargo.lock", "cargo.toml"):
        for m in re.finditer(
            r'name\s*=\s*"([^"]+)".*?version\s*=\s*"([^"]+)"', content, re.DOTALL
        ):
            packages.append((m.group(1), m.group(2)))

    elif fname == "packages.lock.json":
        try:
            data = json.loads(content)
            for deps in data.get("dependencies", {}).values():
                for pkg, info in deps.items():
                    ver = info.get("resolved", "")
                    if ver:
                        packages.append((pkg, ver))
        except (json.JSONDecodeError, AttributeError):
            pass

    elif fname in ("composer.lock",):
        try:
            data = json.loads(content)
            for pkg in data.get("packages", []):
                name = pkg.get("name", "")
                ver = pkg.get("version", "").lstrip("v")
                if name and ver:
                    packages.append((name, ver))
        except (json.JSONDecodeError, AttributeError):
            pass

    elif fname == "composer.json":
        try:
            data = json.loads(content)
            for section in ("require", "require-dev"):
                for pkg, ver in data.get(section, {}).items():
                    clean = re.sub(r"^[^0-9]*", "", ver).strip()
                    if clean:
                        packages.append((pkg, clean))
        except (json.JSONDecodeError, AttributeError):
            pass

    return packages


def _osv_audit(
    packages: list[tuple[str, str]],
    ecosystem: str,
    display: str,
    manifest_path: str,
) -> str:
    """Batch-query OSV and format the result."""
    batch_size = 100
    queries = [
        {"package": {"name": name, "ecosystem": ecosystem}, "version": version}
        for name, version in packages
    ]

    results: list[list[dict[str, Any]]] = []
    for i in range(0, len(queries), batch_size):
        chunk = queries[i : i + batch_size]
        try:
            resp = requests.post(_OSV_BATCH_URL, json={"queries": chunk}, timeout=30)
            resp.raise_for_status()
            results.extend(r.get("vulns", []) for r in resp.json().get("results", []))
        except Exception as exc:  # noqa: BLE001
            logger.warning("osv_batch_query_failed", error=str(exc))
            results.extend([] for _ in chunk)

    critical, high, medium, low = [], [], [], []
    for (name, version), vulns in zip(packages, results):
        for vuln in vulns:
            sev = _osv_severity(vuln)
            msg = _osv_format(name, version, vuln)
            if sev == "CRITICAL":
                critical.append(msg)
            elif sev == "HIGH":
                high.append(msg)
            elif sev == "MEDIUM":
                medium.append(msg)
            else:
                low.append(msg)

    lines = [f"[dependency-audit] {display} — {manifest_path}"]
    if not any([critical, high, medium, low]):
        lines.append("No known vulnerabilities found.")
        return "\n".join(lines)
    for label, bucket in (
        ("CRITICAL", critical),
        ("HIGH", high),
        ("MEDIUM", medium),
        ("LOW", low),
    ):
        if bucket:
            lines.append(f"\n{label} ({len(bucket)}):")
            lines.extend(f"  - {m}" for m in bucket)
    return "\n".join(lines)


def _osv_severity(vuln: dict[str, Any]) -> str:
    for entry in vuln.get("severity", []):
        if entry.get("type") == "CVSS_V3":
            m = re.search(r"(\d+\.\d+)", entry.get("score", ""))
            if m:
                score = float(m.group(1))
                if score >= 9.0:
                    return "CRITICAL"
                if score >= 7.0:
                    return "HIGH"
                if score >= 4.0:
                    return "MEDIUM"
                return "LOW"
    db = vuln.get("database_specific", {}).get("severity", "").upper()
    return db if db in {"CRITICAL", "HIGH", "MEDIUM", "LOW"} else "MEDIUM"


def _osv_format(name: str, version: str, vuln: dict[str, Any]) -> str:
    vuln_id = vuln.get("id", "UNKNOWN")
    summary = vuln.get("summary", "No summary available")
    fixes = []
    for affected in vuln.get("affected", []):
        for rng in affected.get("ranges", []):
            for event in rng.get("events", []):
                if "fixed" in event:
                    fixes.append(event["fixed"])
    fix_str = f" — Fix: upgrade to {', '.join(set(fixes[:3]))}" if fixes else ""
    return f"{name}@{version}: {vuln_id} — {summary}{fix_str}"


def run_trivy(path: str) -> str:
    """Run Trivy filesystem scanner (deps + IaC + secrets) on *path*.

    Args:
        path: Filesystem path or container image reference.

    Returns:
        Trivy findings as text.

    """
    if not validate_path(path):
        return f"[trivy] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "trivy",
        ["trivy", "fs", "--security-checks", "vuln,secret,config", path],
        label="trivy",
    )


def run_grype(path: str) -> str:
    """Run Grype SCA scanner on a filesystem path or container image.

    Args:
        path: Filesystem path or image reference (e.g. ``dir:./``).

    Returns:
        Grype vulnerability findings as text.

    """
    if not validate_path(path):
        return f"[grype] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "grype",
        ["grype", f"dir:{path}", "-o", "table"],
        label="grype",
    )


def run_pip_audit(path: str) -> str:
    """Run pip-audit Python dependency vulnerability check on *path*.

    Args:
        path: Directory containing ``requirements*.txt`` or ``pyproject.toml``.

    Returns:
        pip-audit findings as text.

    """
    if not validate_path(path):
        return f"[pip-audit] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "pip-audit",
        ["pip-audit", "--desc", "-f", "columns"],
        cwd=path,
        label="pip-audit",
    )


def run_govulncheck(path: str) -> str:
    """Run govulncheck reachability-aware Go vulnerability check on *path*.

    Args:
        path: Go module root.

    Returns:
        govulncheck findings as text.

    """
    if not validate_path(path):
        return f"[govulncheck] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "govulncheck",
        ["govulncheck", "./..."],
        cwd=path,
        label="govulncheck",
    )


def run_cargo_audit(path: str) -> str:
    """Run cargo-audit Rust dependency vulnerability check on *path*.

    Args:
        path: Cargo workspace or crate root (must contain ``Cargo.lock``).

    Returns:
        cargo-audit findings as text.

    """
    if not validate_path(path):
        return f"[cargo-audit] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "cargo",
        ["cargo", "audit"],
        cwd=path,
        label="cargo-audit",
    )


def run_bundler_audit(path: str) -> str:
    """Run bundler-audit Ruby gem vulnerability check on *path*.

    Args:
        path: Ruby project root (must contain ``Gemfile.lock``).

    Returns:
        bundler-audit findings as text.

    """
    if not validate_path(path):
        return (
            f"[bundler-audit] Error: path '{path}' is outside the allowed directories."
        )
    return _run_scanner(
        "bundle-audit",
        ["bundle-audit", "check", "--update"],
        cwd=path,
        label="bundler-audit",
    )


def run_npm_audit(path: str) -> str:
    """Run npm audit on a Node.js project at *path*.

    Args:
        path: Directory containing ``package.json`` and ``node_modules``.

    Returns:
        npm audit findings as text.

    """
    if not validate_path(path):
        return f"[npm-audit] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "npm",
        ["npm", "audit", "--audit-level=low"],
        cwd=path,
        label="npm-audit",
    )


# ---------------------------------------------------------------------------
# IaC / container / cloud config
# ---------------------------------------------------------------------------


def run_checkov(path: str) -> str:
    """Run Checkov IaC security scanner on *path*.

    Covers Terraform, CloudFormation, Kubernetes, Dockerfile, GitHub Actions.

    Args:
        path: Directory or file to scan.

    Returns:
        Checkov findings as text.

    """
    if not validate_path(path):
        return f"[checkov] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "checkov",
        ["checkov", "-d", path, "--compact", "--quiet"],
        label="checkov",
    )


def run_tfsec(path: str) -> str:
    """Run tfsec Terraform security scanner on *path*.

    Args:
        path: Terraform module or workspace root.

    Returns:
        tfsec findings as text.

    """
    if not validate_path(path):
        return f"[tfsec] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "tfsec",
        ["tfsec", path, "--format", "text"],
        label="tfsec",
    )


def run_hadolint(path: str) -> str:
    """Run Hadolint Dockerfile linter / security checker on *path*.

    Args:
        path: Path to a Dockerfile (or directory containing one).

    Returns:
        Hadolint findings as text.

    """
    if not validate_path(path):
        return f"[hadolint] Error: path '{path}' is outside the allowed directories."
    dockerfile = (
        path if path.lower().endswith("dockerfile") else str(Path(path) / "Dockerfile")
    )
    return _run_scanner(
        "hadolint",
        ["hadolint", dockerfile],
        label="hadolint",
    )


def run_kubesec(path: str) -> str:
    """Run kubesec Kubernetes manifest security scanner on *path*.

    Args:
        path: Path to a Kubernetes manifest YAML file.

    Returns:
        kubesec findings as text.

    """
    if not validate_path(path):
        return f"[kubesec] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "kubesec",
        ["kubesec", "scan", path],
        label="kubesec",
    )


def run_kube_score(path: str) -> str:
    """Run kube-score Kubernetes manifest best-practices checker on *path*.

    Args:
        path: Path to a Kubernetes manifest YAML file or directory.

    Returns:
        kube-score findings as text.

    """
    if not validate_path(path):
        return f"[kube-score] Error: path '{path}' is outside the allowed directories."
    if Path(path).is_file():
        targets = [path]
    else:
        # subprocess is invoked with shell=False, so "*.yaml" would be passed to
        # kube-score as a literal filename rather than expanded — expand it here.
        targets = sorted(glob.glob(str(Path(path) / "*.yaml")))
        if not targets:
            return f"[kube-score] No .yaml manifests found in '{path}'."
    return _run_scanner(
        "kube-score",
        ["kube-score", "score", *targets],
        label="kube-score",
    )


def run_dockle(image: str) -> str:
    """Run Dockle Docker image hardening linter on *image*.

    Args:
        image: Docker image name/tag (e.g. ``myapp:latest``).

    Returns:
        Dockle findings as text.

    """
    # Image names are not filesystem paths — validate format instead
    if not re.match(r"^[a-zA-Z0-9][a-zA-Z0-9._/:\-@]*$", image):
        return f"[dockle] Invalid image reference: '{image}'"
    return _run_scanner(
        "dockle",
        ["dockle", image],
        label="dockle",
    )


# ---------------------------------------------------------------------------
# Supply chain / posture
# ---------------------------------------------------------------------------


def run_syft(path: str) -> str:
    """Run Syft to generate an SBOM for the project at *path*.

    Args:
        path: Filesystem path, directory, or container image reference.

    Returns:
        SBOM output as text (SPDX-JSON format).

    """
    if not validate_path(path):
        return f"[syft] Error: path '{path}' is outside the allowed directories."
    return _run_scanner(
        "syft",
        ["syft", f"dir:{path}", "-o", "table"],
        label="syft",
    )


def run_scorecard(repo: str) -> str:
    """Run OSSF Scorecard to assess the security posture of a GitHub repository.

    Args:
        repo: GitHub repository in ``owner/name`` format.

    Returns:
        Scorecard findings as text.

    """
    # repo is not a filesystem path — validate format
    if not re.match(r"^[a-zA-Z0-9_.\-]+/[a-zA-Z0-9_.\-]+$", repo):
        return f"[scorecard] Invalid repository format '{repo}'. Expected 'owner/repo'."
    return _run_scanner(
        "scorecard",
        ["scorecard", f"--repo={repo}", "--format=text"],
        label="scorecard",
    )
