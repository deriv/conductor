"""Unit tests for Playwright dependency pinning."""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from discovery_agent.tools import playwright as pw
from src.utils.command_line_constants import PLAYWRIGHT_TEST_PIN


def _write_package_json(tmp_path: Path, spec: str) -> None:
    (tmp_path / "package.json").write_text(
        json.dumps({"devDependencies": {"@playwright/test": spec}}),
        encoding="utf-8",
    )


def test_pin_playwright_test_skips_when_already_exact(tmp_path: Path) -> None:
    _write_package_json(tmp_path, PLAYWRIGHT_TEST_PIN)
    installed = tmp_path / "node_modules" / "@playwright" / "test"
    installed.mkdir(parents=True)
    (installed / "package.json").write_text(
        json.dumps({"version": PLAYWRIGHT_TEST_PIN}), encoding="utf-8"
    )

    with patch.object(pw, "_run_routed_playwright_cmd") as mock_run:
        assert pw._pin_playwright_test(str(tmp_path)) == ""
        mock_run.assert_not_called()


def test_pin_playwright_test_installs_exact_when_ranged(tmp_path: Path) -> None:
    _write_package_json(tmp_path, "^1.61.0")
    mock_result = MagicMock(returncode=0, stdout="", stderr="")

    with patch.object(
        pw, "_run_routed_playwright_cmd", return_value=mock_result
    ) as mock_run:
        assert pw._pin_playwright_test(str(tmp_path)) == ""
        mock_run.assert_called_once_with(
            [
                "npm",
                "install",
                "--save-exact",
                f"@playwright/test@{PLAYWRIGHT_TEST_PIN}",
            ],
            cwd=str(tmp_path),
        )


def test_pin_playwright_test_skips_when_not_a_dependency(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(
        json.dumps({"name": "app"}), encoding="utf-8"
    )

    with patch.object(pw, "_run_routed_playwright_cmd") as mock_run:
        assert pw._pin_playwright_test(str(tmp_path)) == ""
        mock_run.assert_not_called()


# --- CF Access headers in the script environment (_build_ci_env) --------------

_APP_MAP = json.dumps(
    {
        "test-home-agent.your-app.com": {
            "client_id": "your-cf-id",
            "client_secret": "your-cf-secret",
        }
    }
)


def _clean_cf_env(monkeypatch) -> None:
    for name in (
        "CF_ACCESS_DOMAIN_MAP",
        "BASE_URL",
        "PERF_EXTRA_HTTP_HEADERS",
        "MAILISK_API_KEY",
        "TEST_PASSWORD",
    ):
        monkeypatch.delenv(name, raising=False)


def test_build_ci_env_injects_resolved_cf_headers_for_mapped_base_url(
    tmp_path: Path, monkeypatch
) -> None:
    _clean_cf_env(monkeypatch)
    monkeypatch.setenv("CF_ACCESS_DOMAIN_MAP", _APP_MAP)
    monkeypatch.setenv("BASE_URL", "https://test-home-agent.your-app.com/home")

    env = pw._build_ci_env(str(tmp_path))

    headers = json.loads(env["PERF_EXTRA_HTTP_HEADERS"])
    assert headers == {  # nosec
        "CF-Access-Client-Id": "your-cf-id",
        "CF-Access-Client-Secret": "your-cf-secret",
    }


def test_build_ci_env_reads_base_url_from_dotenv(tmp_path: Path, monkeypatch) -> None:
    _clean_cf_env(monkeypatch)
    monkeypatch.setenv("CF_ACCESS_DOMAIN_MAP", _APP_MAP)
    (tmp_path / ".env").write_text(
        "BASE_URL=https://test-home-agent.your-app.com\n", encoding="utf-8"
    )

    env = pw._build_ci_env(str(tmp_path))

    headers = json.loads(env["PERF_EXTRA_HTTP_HEADERS"])
    assert headers["CF-Access-Client-Id"] == "your-cf-id"  # nosec


def test_build_ci_env_skips_injection_for_unmapped_base_url(
    tmp_path: Path, monkeypatch
) -> None:
    _clean_cf_env(monkeypatch)
    monkeypatch.setenv("CF_ACCESS_DOMAIN_MAP", _APP_MAP)
    monkeypatch.setenv("BASE_URL", "https://preview.example.com")

    env = pw._build_ci_env(str(tmp_path))

    assert "PERF_EXTRA_HTTP_HEADERS" not in env


def test_build_ci_env_explicit_extra_headers_win(tmp_path: Path, monkeypatch) -> None:
    _clean_cf_env(monkeypatch)
    monkeypatch.setenv("CF_ACCESS_DOMAIN_MAP", _APP_MAP)
    monkeypatch.setenv("BASE_URL", "https://test-home-agent.your-app.com")
    monkeypatch.setenv("PERF_EXTRA_HTTP_HEADERS", json.dumps({"X-Explicit": "1"}))

    env = pw._build_ci_env(str(tmp_path))

    assert json.loads(env["PERF_EXTRA_HTTP_HEADERS"]) == {"X-Explicit": "1"}  # nosec


def test_build_ci_env_strips_cf_access_vars_and_passes_secret_filter(
    tmp_path: Path, monkeypatch
) -> None:
    """CF_ACCESS_* names would make run_command reject the whole call."""
    from src.tools.command_line_allowed_paths import _is_secret_env_var_name

    _clean_cf_env(monkeypatch)
    monkeypatch.setenv("CF_ACCESS_DOMAIN_MAP", _APP_MAP)
    monkeypatch.setenv("CF_ACCESS_CLIENT_ID", "your-cf-id")
    monkeypatch.setenv("BASE_URL", "https://test-home-agent.your-app.com")

    env = pw._build_ci_env(str(tmp_path))

    assert not any(name.startswith("CF_ACCESS_") for name in env)
    assert not _is_secret_env_var_name("PERF_EXTRA_HTTP_HEADERS")  # nosec


def test_build_ci_env_drops_secret_named_process_vars(
    tmp_path: Path, monkeypatch
) -> None:
    _clean_cf_env(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")

    env = pw._build_ci_env(str(tmp_path))

    assert "OPENAI_API_KEY" not in env
    assert "SLACK_BOT_TOKEN" not in env


def test_build_ci_env_keeps_allowlisted_test_credentials(
    tmp_path: Path, monkeypatch
) -> None:
    _clean_cf_env(monkeypatch)
    monkeypatch.setenv("TEST_PASSWORD", "pw-from-pod")
    (tmp_path / ".env").write_text("MAILISK_API_KEY=mk-from-dotenv\n", encoding="utf-8")

    env = pw._build_ci_env(str(tmp_path))

    assert env["TEST_PASSWORD"] == "pw-from-pod"  # nosec
    assert env["MAILISK_API_KEY"] == "mk-from-dotenv"  # nosec


def test_build_ci_env_output_passes_the_subprocess_secret_filter(
    tmp_path: Path, monkeypatch
) -> None:
    """Every name in the merged env must survive run_command's validation."""
    from src.tools.command_line_allowed_paths import _is_secret_env_var_name

    _clean_cf_env(monkeypatch)
    monkeypatch.setenv("CF_ACCESS_DOMAIN_MAP", _APP_MAP)
    monkeypatch.setenv("BASE_URL", "https://test-home-agent.your-app.com")
    monkeypatch.setenv("TEST_PASSWORD", "pw")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    env = pw._build_ci_env(str(tmp_path))

    rejected = [name for name in env if _is_secret_env_var_name(name)]
    assert rejected == []


class TestBuildCiEnvFiltering:
    """A product's .env must survive; execution hijacking must not.

    Regression: an allow-list here silently dropped DATABASE_URL and friends,
    which the playwright-core skill tells agents to put in a test .env.
    """

    def _build(self, tmp_path, dotenv: str, monkeypatch):
        from discovery_agent.tools import playwright as pw

        (tmp_path / ".env").write_text(dotenv)
        monkeypatch.setattr(pw.os, "environ", {"HOME": "/root", "PATH": "/usr/bin"})
        return pw._build_ci_env(str(tmp_path))

    def test_product_env_vars_survive(self, tmp_path, monkeypatch):
        env = self._build(
            tmp_path,
            "DATABASE_URL=postgresql://localhost:5432/test_db\n"
            "NEXTAUTH_URL=http://localhost:3000\n"
            "ADMIN_EMAIL=admin@test.com\n"
            "APP_NAME=demo\n",
            monkeypatch,
        )
        assert env["DATABASE_URL"] == "postgresql://localhost:5432/test_db"
        assert env["NEXTAUTH_URL"] == "http://localhost:3000"
        assert env["ADMIN_EMAIL"] == "admin@test.com"
        assert env["APP_NAME"] == "demo"
        assert env["CI"] == "true"

    def test_execution_hijacking_vars_are_dropped(self, tmp_path, monkeypatch):
        env = self._build(
            tmp_path,
            "BASE_URL=https://example.test\n"
            "LD_PRELOAD=/evil.so\n"
            "NODE_OPTIONS=--require=/evil.js\n"
            "GIT_CONFIG_COUNT=1\n",
            monkeypatch,
        )
        assert env["BASE_URL"] == "https://example.test"
        assert "LD_PRELOAD" not in env
        assert "NODE_OPTIONS" not in env
        assert "GIT_CONFIG_COUNT" not in env

    def test_path_from_process_env_is_not_forwarded(self, tmp_path, monkeypatch):
        env = self._build(tmp_path, "BASE_URL=https://example.test\n", monkeypatch)
        assert "PATH" not in env
