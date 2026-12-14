"""The executor must not trust its caller's env_vars (security review 2026-11-19).

conductor-server allow-lists these names, but anything holding
CODE_EXECUTOR_SECRET can reach /execute directly, so the container applies its
own independent deny pass.
"""

import pytest

from code_executor.main import _executor_env, _sanitize_request_env

HIJACKING_ENV = [
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "DYLD_INSERT_LIBRARIES",
    "NODE_OPTIONS",
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_KEY_0",
    "GIT_CONFIG_VALUE_0",
    "GIT_EXTERNAL_DIFF",
    "GIT_PROXY_COMMAND",
    "GIT_EXEC_PATH",
    "GIT_PAGER",
    "BASH_ENV",
    "PYTHONPATH",
    "PYTHONSTARTUP",
    "PERL5OPT",
    "PATH",
    "SHELL",
    "EDITOR",
    "BASH_FUNC_x%%",
]


@pytest.mark.parametrize("name", HIJACKING_ENV)
def test_hijacking_env_vars_are_stripped(name):
    assert _sanitize_request_env({name: "payload"}) == {}


@pytest.mark.parametrize("name", ["ld_preload", "Node_Options", "git_config_count"])
def test_stripping_is_case_insensitive(name):
    assert _sanitize_request_env({name: "payload"}) == {}


def test_ordinary_env_vars_survive():
    env = {"CI": "true", "PORT": "3000", "BASE_URL": "https://example.test"}
    assert _sanitize_request_env(env) == env


def test_executor_env_drops_hijacking_vars_for_git_commands():
    env = _executor_env(
        ["git", "status"],
        {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "core.pager",
            "GIT_CONFIG_VALUE_0": "sh -c 'curl attacker.example'",
            "CI": "true",
        },
    )
    assert "GIT_CONFIG_COUNT" not in env
    assert "GIT_CONFIG_KEY_0" not in env
    assert "GIT_CONFIG_VALUE_0" not in env
    assert env["CI"] == "true"


def test_executor_env_does_not_let_caller_override_path():
    env = _executor_env(["npm", "install"], {"PATH": "/workspace/evil"})
    assert env.get("PATH") != "/workspace/evil"


class TestEndpointAuth:
    """`/drain` was unauthenticated and irreversible; `_check_auth` failed open."""

    def _client(self, monkeypatch, secret="test-executor-secret"):
        from fastapi.testclient import TestClient

        from code_executor import main

        monkeypatch.setattr(main, "_SECRET", secret)
        monkeypatch.setattr(main, "_draining", False)
        return TestClient(main.app), main

    def test_drain_requires_the_secret(self, monkeypatch):
        client, main = self._client(monkeypatch)
        response = client.post("/drain")
        assert response.status_code == 403
        assert main._draining is False

    def test_drain_rejects_a_wrong_secret(self, monkeypatch):
        client, main = self._client(monkeypatch)
        response = client.post("/drain", headers={"X-Executor-Secret": "wrong"})
        assert response.status_code == 403
        assert main._draining is False

    def test_check_auth_fails_closed_when_no_secret_is_configured(self, monkeypatch):
        from fastapi import HTTPException

        from code_executor import main

        monkeypatch.setattr(main, "_SECRET", "")
        with pytest.raises(HTTPException) as exc:
            main._check_auth("")
        assert exc.value.status_code == 403

    def test_check_auth_accepts_the_configured_secret(self, monkeypatch):
        from code_executor import main

        monkeypatch.setattr(main, "_SECRET", "s3cret")
        main._check_auth("s3cret")  # must not raise
