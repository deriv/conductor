"""Auth hardening from the 2026-11-19 security review.

Covers the path-prefix boundary, the removed signed-URL key fallback, and the
Cloudflare audience fail-open.
"""

import pytest

from src.middleware.auth_middleware import AuthLevel, PathAuthConfig


class TestPathBoundary:
    """A public prefix must not cover a longer, unrelated path."""

    @pytest.mark.parametrize(
        "path",
        ["/healthcheck-admin", "/health-export", "/healthz-internal", "/healthXYZ"],
    )
    def test_public_prefix_does_not_leak_to_sibling_paths(self, path):
        config = PathAuthConfig(path_prefix="/health", auth_level=AuthLevel.NONE)
        assert config.matches(path) is False

    @pytest.mark.parametrize("path", ["/health", "/health/", "/health/live"])
    def test_prefix_still_matches_itself_and_children(self, path):
        config = PathAuthConfig(path_prefix="/health", auth_level=AuthLevel.NONE)
        assert config.matches(path) is True

    @pytest.mark.parametrize("path", ["/", "/run_sse", "/anything/at/all"])
    def test_root_catch_all_still_matches_everything(self, path):
        config = PathAuthConfig(path_prefix="/", auth_level=AuthLevel.AUTH_WITH_GROUP)
        assert config.matches(path) is True

    def test_browser_media_children_match(self):
        config = PathAuthConfig(
            path_prefix="/browser-media", auth_level=AuthLevel.AUTH_ONLY
        )
        assert config.matches("/browser-media/browser/shot.png") is True
        assert config.matches("/browser-media-public") is False


class TestSignedUrlKey:
    """The signing key has no fallback: the CF audience tag is not a secret."""

    def test_missing_key_raises_instead_of_deriving_one(self, monkeypatch):
        from src.utils import signed_url

        monkeypatch.setattr(
            signed_url.settings, "SLACK_AUTH_SECRET_KEY", "", raising=False
        )
        monkeypatch.setattr(
            signed_url.settings, "OPENAI_API_KEY", "sk-test", raising=False
        )
        monkeypatch.setattr(
            signed_url.settings, "CF_ACCESS_AUDIENCE_TAG", "public-tag", raising=False
        )

        with pytest.raises(
            ValueError, match="SLACK_AUTH_SECRET_KEY must be configured"
        ):
            signed_url.sign_media_url("/browser-media/x.png")

    def test_sign_and_verify_round_trip_with_a_real_key(self, monkeypatch):
        from src.utils import signed_url

        monkeypatch.setattr(
            signed_url.settings, "SLACK_AUTH_SECRET_KEY", "a-real-secret", raising=False
        )
        signed = signed_url.sign_media_url("/browser-media/x.png")
        path, _, query = signed.partition("?")
        params = dict(pair.split("=", 1) for pair in query.split("&"))
        signed_url.verify_media_url_sig(path, params["sig"], params["exp"])

    def test_tampered_path_fails_verification(self, monkeypatch):
        from src.utils import signed_url

        monkeypatch.setattr(
            signed_url.settings, "SLACK_AUTH_SECRET_KEY", "a-real-secret", raising=False
        )
        signed = signed_url.sign_media_url("/browser-media/x.png")
        _, _, query = signed.partition("?")
        params = dict(pair.split("=", 1) for pair in query.split("&"))

        with pytest.raises(ValueError, match="signature mismatch"):
            signed_url.verify_media_url_sig(
                "/browser-media/other.png", params["sig"], params["exp"]
            )


class TestCloudflareAudience:
    """A blank audience tag must not silently disable audience verification."""

    def test_validator_refuses_to_decode_without_an_audience(self):
        from fastapi import HTTPException

        from src.auth.auth_validator import CloudflareAccessValidator

        validator = CloudflareAccessValidator.__new__(CloudflareAccessValidator)
        validator.cf_access_team_domain = "https://team.cloudflareaccess.com"
        validator.cf_access_audience_tag = ""
        import threading

        validator._keys_lock = threading.Lock()
        validator.public_keys = {"kid": object()}

        with pytest.raises(HTTPException) as exc:
            validator.decode_token_payload("any.jwt.token")
        assert exc.value.status_code == 503

    def test_settings_reject_team_domain_without_audience(self):
        from src.config.settings import Settings

        with pytest.raises(ValueError, match="CF_ACCESS_AUDIENCE_TAG must be set"):
            Settings(
                CF_ACCESS_TEAM_DOMAIN="https://team.cloudflareaccess.com",
                CF_ACCESS_AUDIENCE_TAG="",
            )

    def test_settings_accept_a_complete_pair(self):
        from src.config.settings import Settings

        settings = Settings(
            CF_ACCESS_TEAM_DOMAIN="https://team.cloudflareaccess.com",
            CF_ACCESS_AUDIENCE_TAG="abc123",
        )
        assert settings.CF_ACCESS_AUDIENCE_TAG == "abc123"

    def test_settings_accept_both_empty(self):
        from src.config.settings import Settings

        settings = Settings(CF_ACCESS_TEAM_DOMAIN="", CF_ACCESS_AUDIENCE_TAG="")
        assert settings.CF_ACCESS_TEAM_DOMAIN == ""
