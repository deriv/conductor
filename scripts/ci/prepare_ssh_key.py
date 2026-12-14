"""Prepare normalized, verified SSH key material for git/gh operations in CI.

Mirrors the exact normalization + verification already proven by
`scripts/review/validate_code_review_clone.py`: a malformed `PRIVATE_SSH_KEY`
secret (CRLF or escaped ``\\n``/``\\r`` sequences) is caught immediately via
`ssh-keygen -y` instead of surfacing later as a confusing
"Permission denied (publickey)" failure deep inside a PR review run.

Usage (GitHub Actions step):
    uv run python scripts/ci/prepare_ssh_key.py

Writes the key material into an isolated temp directory and appends
GIT_SSH_COMMAND (and GIT_TERMINAL_PROMPT=0) to $GITHUB_ENV so every
subsequent step in the same job automatically uses the prepared key,
without ever touching the default ~/.ssh/id_ed25519 path.
"""

from __future__ import annotations

import os
import shlex
import stat
import subprocess  # nosec B404
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SSHMaterial:
    private_key_path: Path
    public_key_path: Path | None
    known_hosts_path: Path
    git_ssh_command: str


def normalize_secret_block(value: str) -> str:
    """Normalize CRLF and escaped ``\\n``/``\\r`` sequences in a secret block."""
    normalized = value.strip()
    if "\\n" in normalized or "\\r" in normalized:
        normalized = normalized.replace("\\r\\n", "\n").replace("\\n", "\n")
        normalized = normalized.replace("\\r", "\n")
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n").strip()
    return f"{normalized}\n"


def _run_checked(command: list[str]) -> str:
    result = subprocess.run(  # nosec B603
        command,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    if result.returncode != 0:
        stderr = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(
            f"Command failed (exit {result.returncode}): {' '.join(command)}\n{stderr}"
        )
    return result.stdout.strip()


def write_ssh_key_material(
    ssh_dir: Path,
    private_key: str,
    public_key: str = "",
) -> SSHMaterial:
    """Normalize, write, and verify SSH key material in *ssh_dir*.

    Raises RuntimeError with a helpful message if the private key does not
    parse with ssh-keygen (e.g. CRLF line endings or escaped newlines that
    were not normalized correctly).
    """
    ssh_dir.mkdir(parents=True, exist_ok=True)
    ssh_dir.chmod(stat.S_IRWXU)

    private_key_path = ssh_dir / "id_ed25519"
    private_key_path.write_text(normalize_secret_block(private_key), encoding="utf-8")
    private_key_path.chmod(stat.S_IRUSR | stat.S_IWUSR)

    public_key_path: Path | None = None
    if public_key.strip():
        public_key_path = ssh_dir / "id_ed25519.pub"
        public_key_path.write_text(
            normalize_secret_block(public_key),
            encoding="utf-8",
        )
        public_key_path.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)

    known_hosts_path = ssh_dir / "known_hosts"
    github_host_keys = _run_checked(["ssh-keyscan", "github.com"])
    known_hosts_path.write_text(f"{github_host_keys}\n", encoding="utf-8")
    known_hosts_path.chmod(stat.S_IRUSR | stat.S_IWUSR)

    try:
        _run_checked(["ssh-keygen", "-y", "-f", str(private_key_path)])
    except RuntimeError as exc:
        raise RuntimeError(
            "PRIVATE_SSH_KEY could not be parsed by ssh-keygen. "
            "Make sure the secret contains the raw private key material, not a "
            "truncated, base64-wrapped, or incorrectly escaped value.\n"
            f"{exc}"
        ) from exc

    git_ssh_command = " ".join(
        [
            "ssh",
            "-F",
            "/dev/null",
            "-i",
            shlex.quote(str(private_key_path)),
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "IdentityAgent=none",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            f"UserKnownHostsFile={shlex.quote(str(known_hosts_path))}",
        ]
    )

    return SSHMaterial(
        private_key_path=private_key_path,
        public_key_path=public_key_path,
        known_hosts_path=known_hosts_path,
        git_ssh_command=git_ssh_command,
    )


def _write_github_env(name: str, value: str) -> None:
    github_env = os.environ.get("GITHUB_ENV")
    if not github_env:
        return
    with open(github_env, "a", encoding="utf-8") as handle:
        handle.write(f"{name}={value}\n")


def main() -> int:
    private_key = os.environ.get("PRIVATE_SSH_KEY", "").strip()
    if not private_key:
        print("PRIVATE_SSH_KEY not set; skipping SSH configuration.")
        return 0

    public_key = os.environ.get("PUBLIC_SSH_KEY", "")
    ssh_dir = Path(tempfile.mkdtemp(prefix="gha_ssh_"))

    try:
        material = write_ssh_key_material(ssh_dir, private_key, public_key)
    except RuntimeError as exc:
        print(f"Failed to configure SSH key: {exc}")
        return 1

    _write_github_env("GIT_SSH_COMMAND", material.git_ssh_command)
    _write_github_env("GIT_TERMINAL_PROMPT", "0")
    print(f"SSH key configured at {material.private_key_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
