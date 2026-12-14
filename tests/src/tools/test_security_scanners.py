"""Tests for the static-tier security scanner tools."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))


# ---------------------------------------------------------------------------
# _run_scanner helper
# ---------------------------------------------------------------------------


def test_run_scanner_returns_not_found_when_binary_absent():
    from src.tools.security_scanners import _run_scanner

    with patch("src.tools.security_scanners._which", return_value=None):
        result = _run_scanner("nonexistent-tool", ["nonexistent-tool", "--help"])
    assert "binary not found" in result  # nosec


def test_run_scanner_returns_path_error_for_disallowed_path():
    from src.tools.security_scanners import _run_scanner

    with patch("src.tools.security_scanners._which", return_value="/usr/bin/semgrep"):
        with patch("src.tools.security_scanners.validate_path", return_value=False):
            result = _run_scanner(
                "semgrep", ["semgrep", "/evil/../etc/passwd"], cwd="/evil"
            )
    assert "allowed directories" in result  # nosec


def test_run_scanner_returns_timeout_message():
    from src.tools.security_scanners import _run_scanner

    with patch("src.tools.security_scanners._which", return_value="/usr/bin/semgrep"):
        with patch("src.tools.security_scanners.validate_path", return_value=True):
            with patch(
                "subprocess.run", side_effect=subprocess.TimeoutExpired("semgrep", 1)
            ):
                result = _run_scanner("semgrep", ["semgrep", "."], timeout=1)
    assert "timed out" in result  # nosec


# ---------------------------------------------------------------------------
# run_dependency_audit — ecosystem detection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "filename,expected_ecosystem",
    [
        ("package.json", "npm"),
        ("requirements.txt", "PyPI"),
        ("Gemfile", "RubyGems"),
        ("go.mod", "Go"),
        ("pom.xml", "Maven"),
        ("Cargo.lock", "crates.io"),
        ("packages.lock.json", "NuGet"),
        ("composer.lock", "Packagist"),
    ],
)
def test_dependency_audit_detects_ecosystem(filename, expected_ecosystem, tmp_path):
    """run_dependency_audit should detect the ecosystem from the manifest filename."""
    from src.tools.security_scanners import _MANIFEST_ECOSYSTEMS

    # Assert the mapping exists — no network call needed for this test.
    ecosystem, _ = _MANIFEST_ECOSYSTEMS.get(filename.lower(), (None, None))
    if ecosystem is None:
        # Case-sensitive lookup in map
        ecosystem, _ = _MANIFEST_ECOSYSTEMS.get(filename, (None, None))
    assert ecosystem == expected_ecosystem  # nosec


def test_dependency_audit_rejects_disallowed_path():
    from src.tools.security_scanners import run_dependency_audit

    with patch("src.tools.security_scanners.validate_path", return_value=False):
        result = run_dependency_audit("/etc/passwd")
    assert "allowed directories" in result  # nosec


def test_dependency_audit_rejects_unsupported_manifest(tmp_path):
    from src.tools.security_scanners import run_dependency_audit

    f = tmp_path / "Makefile"
    f.write_text("build:\n\tmake\n")
    with patch("src.tools.security_scanners.validate_path", return_value=True):
        result = run_dependency_audit(str(f))
    assert "Unsupported manifest" in result  # nosec


# ---------------------------------------------------------------------------
# run_semgrep path validation
# ---------------------------------------------------------------------------


def test_run_semgrep_rejects_disallowed_path():
    from src.tools.security_scanners import run_semgrep

    with patch("src.tools.security_scanners.validate_path", return_value=False):
        result = run_semgrep("/etc")
    assert "allowed directories" in result  # nosec


# ---------------------------------------------------------------------------
# Fixed argv — no shell interpolation
# ---------------------------------------------------------------------------


def test_run_bandit_argv_is_fixed():
    """run_bandit must always pass -r and -f text; no user data in argv."""
    captured = []

    def fake_run(argv, **kwargs):
        captured.append(argv)
        raise subprocess.TimeoutExpired(argv[0], 1)

    from src.tools.security_scanners import run_bandit

    with patch("src.tools.security_scanners._which", return_value="/usr/bin/bandit"):
        with patch("src.tools.security_scanners.validate_path", return_value=True):
            with patch("subprocess.run", side_effect=fake_run):
                run_bandit("/tmp/safe")  # nosec
    assert captured[0] == ["bandit", "-r", "/tmp/safe", "-f", "text"]  # nosec


# ---------------------------------------------------------------------------
# run_kube_score — glob expansion (subprocess uses shell=False, so a literal
# "*.yaml" argv entry is never expanded by the shell and must be expanded in
# Python before being handed to kube-score).
# ---------------------------------------------------------------------------


def test_run_kube_score_rejects_disallowed_path():
    from src.tools.security_scanners import run_kube_score

    with patch("src.tools.security_scanners.validate_path", return_value=False):
        result = run_kube_score("/etc")
    assert "allowed directories" in result  # nosec


def test_run_kube_score_expands_glob_for_directory(tmp_path):
    """A directory argument must be expanded into real file paths, not '*.yaml'."""
    (tmp_path / "deployment.yaml").write_text("kind: Deployment\n")
    (tmp_path / "service.yaml").write_text("kind: Service\n")
    (tmp_path / "notes.txt").write_text("ignore me\n")

    captured = []

    def fake_run(argv, **kwargs):
        captured.append(argv)
        raise subprocess.TimeoutExpired(argv[0], 1)

    from src.tools.security_scanners import run_kube_score

    with patch(
        "src.tools.security_scanners._which", return_value="/usr/bin/kube-score"
    ):
        with patch("src.tools.security_scanners.validate_path", return_value=True):
            with patch("subprocess.run", side_effect=fake_run):
                run_kube_score(str(tmp_path))  # nosec

    argv = captured[0]
    assert argv[:2] == ["kube-score", "score"]  # nosec
    assert "*.yaml" not in argv  # nosec — literal glob must never reach argv
    assert str(tmp_path / "deployment.yaml") in argv  # nosec
    assert str(tmp_path / "service.yaml") in argv  # nosec
    assert str(tmp_path / "notes.txt") not in argv  # nosec


def test_run_kube_score_uses_single_file_directly(tmp_path):
    manifest = tmp_path / "pod.yaml"
    manifest.write_text("kind: Pod\n")

    captured = []

    def fake_run(argv, **kwargs):
        captured.append(argv)
        raise subprocess.TimeoutExpired(argv[0], 1)

    from src.tools.security_scanners import run_kube_score

    with patch(
        "src.tools.security_scanners._which", return_value="/usr/bin/kube-score"
    ):
        with patch("src.tools.security_scanners.validate_path", return_value=True):
            with patch("subprocess.run", side_effect=fake_run):
                run_kube_score(str(manifest))  # nosec

    assert captured[0] == ["kube-score", "score", str(manifest)]  # nosec


def test_run_kube_score_reports_no_manifests_found(tmp_path):
    from src.tools.security_scanners import run_kube_score

    with patch("src.tools.security_scanners.validate_path", return_value=True):
        result = run_kube_score(str(tmp_path))
    assert "No .yaml manifests found" in result  # nosec
