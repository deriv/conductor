"""Tests for the shared SSH key preparation helper used by CI workflows."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.ci import prepare_ssh_key as target_module


def test_normalize_secret_block_converts_crlf_and_appends_newline() -> None:
    assert target_module.normalize_secret_block("a\r\nb\r\n") == "a\nb\n"


def test_normalize_secret_block_converts_escaped_newlines() -> None:
    assert target_module.normalize_secret_block("a\\nb\\n") == "a\nb\n"


def test_write_ssh_key_material_writes_expected_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_run_checked(command: list[str]) -> str:
        calls.append(command)
        if command[:2] == ["ssh-keyscan", "github.com"]:
            return "github.com ssh-ed25519 AAAATEST"
        return "ok"

    monkeypatch.setattr(target_module, "_run_checked", fake_run_checked)

    ssh_dir = tmp_path / ".ssh"
    material = target_module.write_ssh_key_material(
        ssh_dir, "PRIVATE\r\nKEY", "PUBLIC\r\nKEY"
    )

    assert material.private_key_path.read_text(encoding="utf-8") == "PRIVATE\nKEY\n"
    assert material.public_key_path is not None
    assert material.public_key_path.read_text(encoding="utf-8") == "PUBLIC\nKEY\n"
    assert material.known_hosts_path.read_text(encoding="utf-8").startswith(
        "github.com ssh-ed25519"
    )
    assert calls == [
        ["ssh-keyscan", "github.com"],
        ["ssh-keygen", "-y", "-f", str(material.private_key_path)],
    ]
    assert material.git_ssh_command.startswith("ssh -F /dev/null -i ")
    assert "IdentitiesOnly=yes" in material.git_ssh_command
    assert "IdentityAgent=none" in material.git_ssh_command
    assert "StrictHostKeyChecking=yes" in material.git_ssh_command


def test_write_ssh_key_material_skips_public_key_when_blank(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run_checked(command: list[str]) -> str:
        if command[:2] == ["ssh-keyscan", "github.com"]:
            return "github.com ssh-ed25519 AAAATEST"
        return "ok"

    monkeypatch.setattr(target_module, "_run_checked", fake_run_checked)

    material = target_module.write_ssh_key_material(tmp_path / ".ssh", "PRIVATE")

    assert material.public_key_path is None


def test_write_ssh_key_material_raises_helpful_error_for_invalid_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run_checked(command: list[str]) -> str:
        if command[:2] == ["ssh-keyscan", "github.com"]:
            return "github.com ssh-ed25519 AAAATEST"
        raise RuntimeError(
            "Command failed (exit 255): ssh-keygen -y -f /tmp/id_ed25519"
        )

    monkeypatch.setattr(target_module, "_run_checked", fake_run_checked)

    with pytest.raises(RuntimeError, match="PRIVATE_SSH_KEY could not be parsed"):
        target_module.write_ssh_key_material(tmp_path / ".ssh", "INVALID")


def test_main_skips_when_private_key_unset(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("PRIVATE_SSH_KEY", raising=False)

    assert target_module.main() == 0
    assert "skipping SSH configuration" in capsys.readouterr().out


def test_main_writes_github_env_and_returns_0_on_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PRIVATE_SSH_KEY", "PRIVATE")
    monkeypatch.setenv("PUBLIC_SSH_KEY", "PUBLIC")
    github_env_path = tmp_path / "github_env"
    github_env_path.write_text("", encoding="utf-8")
    monkeypatch.setenv("GITHUB_ENV", str(github_env_path))

    material = target_module.SSHMaterial(
        private_key_path=tmp_path / "id_ed25519",
        public_key_path=tmp_path / "id_ed25519.pub",
        known_hosts_path=tmp_path / "known_hosts",
        git_ssh_command="ssh -F /dev/null -i /tmp/id_ed25519",
    )
    calls: list[tuple[Path, str, str]] = []

    def fake_write_ssh_key_material(
        ssh_dir: Path, private_key: str, public_key: str = ""
    ) -> target_module.SSHMaterial:
        calls.append((ssh_dir, private_key, public_key))
        return material

    monkeypatch.setattr(
        target_module, "write_ssh_key_material", fake_write_ssh_key_material
    )

    assert target_module.main() == 0
    assert calls == [(calls[0][0], "PRIVATE", "PUBLIC")]

    env_contents = github_env_path.read_text(encoding="utf-8")
    assert "GIT_SSH_COMMAND=ssh -F /dev/null -i /tmp/id_ed25519" in env_contents
    assert "GIT_TERMINAL_PROMPT=0" in env_contents


def test_main_returns_1_on_invalid_key(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PRIVATE_SSH_KEY", "INVALID")

    def fake_write_ssh_key_material(
        ssh_dir: Path, private_key: str, public_key: str = ""
    ) -> target_module.SSHMaterial:
        raise RuntimeError("PRIVATE_SSH_KEY could not be parsed by ssh-keygen. boom")

    monkeypatch.setattr(
        target_module, "write_ssh_key_material", fake_write_ssh_key_material
    )

    assert target_module.main() == 1
    assert "Failed to configure SSH key" in capsys.readouterr().out
