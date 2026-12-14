"""Tests for AuthorizationMiddleware's /browser-media signed-URL bypass.

Guards against a regression where cf_authorization was required even when a
valid ?exp=&sig= signed URL was present (see adk_server.serve_browser_media,
which performs the actual HMAC/expiry check once the request reaches it).
"""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.config import settings
from src.middleware.auth_middleware import AuthorizationMiddleware


def _make_client() -> TestClient:
    app = FastAPI()

    @app.get("/browser-media/{path:path}")
    def browser_media(path: str) -> dict:
        return {"ok": True}

    app.add_middleware(AuthorizationMiddleware)
    return TestClient(app)


def test_browser_media_with_signed_url_bypasses_cf_auth(monkeypatch) -> None:
    monkeypatch.setattr(
        settings,
        "PATH_AUTH_CONFIGS",
        [{"path": "/browser-media", "auth_level": "auth_only"}],
    )
    client = _make_client()

    resp = client.get("/browser-media/foo.png?exp=1&sig=abc")

    assert resp.status_code == 200


def test_browser_media_without_signed_url_still_requires_cf_auth(monkeypatch) -> None:
    monkeypatch.setattr(
        settings,
        "PATH_AUTH_CONFIGS",
        [{"path": "/browser-media", "auth_level": "auth_only"}],
    )
    client = _make_client()

    resp = client.get("/browser-media/foo.png")

    assert resp.status_code == 403


def _make_apps_client() -> TestClient:
    app = FastAPI()

    @app.post("/apps/{app_name}/users/{user_id}/sessions/{session_id}")
    def create_session(app_name: str, user_id: str, session_id: str) -> dict:
        return {"ok": True}

    app.add_middleware(AuthorizationMiddleware)
    return TestClient(app)


def test_default_config_requires_auth_on_apps(monkeypatch) -> None:
    from src.config.settings import _default_path_auth_configs

    monkeypatch.setattr(settings, "PATH_AUTH_CONFIGS", _default_path_auth_configs())
    monkeypatch.setattr(settings, "ADK_INTERNAL_SERVICE_TOKEN", "internal-token")
    client = _make_apps_client()

    assert client.post("/apps/a/users/u/sessions/s").status_code == 403
    resp = client.post(
        "/apps/a/users/u/sessions/s",
        headers={"X-Internal-Service-Token": "internal-token"},
    )
    assert resp.status_code == 200


def test_default_config_does_not_allowlist_metrics() -> None:
    from src.config.settings import _default_path_auth_configs

    paths = {c["path"] for c in _default_path_auth_configs()}
    assert "/metrics" not in paths


def test_adk_server_refuses_dev_auth(monkeypatch) -> None:
    import pytest

    from adk_server import require_dev_auth_disabled

    monkeypatch.setattr(settings, "ADK_WEB_DEV_AUTH", True)
    with pytest.raises(RuntimeError, match="ADK_WEB_DEV_AUTH"):
        require_dev_auth_disabled()

    monkeypatch.setattr(settings, "ADK_WEB_DEV_AUTH", False)
    monkeypatch.setattr(settings, "AUTHZ_STRICT_MODE", False)
    with pytest.raises(RuntimeError, match="AUTHZ_STRICT_MODE"):
        require_dev_auth_disabled()

    monkeypatch.setattr(settings, "AUTHZ_STRICT_MODE", True)
    require_dev_auth_disabled()
