"""Tests for the business-context settings field validators."""

from __future__ import annotations

import pytest

from src.config.settings import Settings


def _settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


@pytest.mark.parametrize(
    "repo",
    [
        "your-org/business-facts-directory",
        "your-org/business-context",
        "some-org/some-repo.name",
        "a/b",
    ],
)
def test_business_context_repo_accepts_owner_repo_shape(repo: str) -> None:
    assert (
        _settings(
            SPEC_AGENT_BUSINESS_CONTEXT_REPO=repo
        ).SPEC_AGENT_BUSINESS_CONTEXT_REPO
        == repo
    )


@pytest.mark.parametrize(
    "repo",
    [
        "no-slash",
        "../../etc/passwd",
        "org/repo?x=1",
        "org//repo",
        "org/repo/extra",
        "org/репо",  # Unicode letters must not pass — `\w` is Unicode-aware
        "../foo",  # a bare ".." segment must not slip through
        "org/..",
        "./org/repo",
        "org/repo.",  # trailing dot — GitHub repo names never end with one
        "org-/repo",  # trailing hyphen on a segment
    ],
)
def test_business_context_repo_rejects_malformed_values(repo: str) -> None:
    with pytest.raises(ValueError, match="owner/repo"):
        _settings(SPEC_AGENT_BUSINESS_CONTEXT_REPO=repo)


def test_business_context_repo_accepts_empty_string() -> None:
    """Empty string is the unconfigured default; operators set this via env var."""
    assert (
        _settings(SPEC_AGENT_BUSINESS_CONTEXT_REPO="").SPEC_AGENT_BUSINESS_CONTEXT_REPO
        == ""
    )


@pytest.mark.parametrize("ref", ["main", "v1.2.3", "feature/foo", "a" * 256])
def test_business_context_ref_accepts_safe_values(ref: str) -> None:
    assert (
        _settings(SPEC_AGENT_BUSINESS_CONTEXT_REF=ref).SPEC_AGENT_BUSINESS_CONTEXT_REF
        == ref
    )


@pytest.mark.parametrize(
    "ref",
    [
        "",
        "../escape",
        "main; rm -rf /",
        "a" * 257,
        "has space",
        "//main",
        "main/",
        "feature//branch",
        "/leading",
    ],
)
def test_business_context_ref_rejects_malformed_values(ref: str) -> None:
    with pytest.raises(ValueError, match="invalid ref format"):
        _settings(SPEC_AGENT_BUSINESS_CONTEXT_REF=ref)


@pytest.mark.parametrize(
    "url", ["https://api.github.com", "https://github.example/api/v3/"]
)
def test_github_api_base_url_accepts_https(url: str) -> None:
    assert _settings(GITHUB_API_BASE_URL=url).GITHUB_API_BASE_URL == url.rstrip("/")


@pytest.mark.parametrize(
    "url",
    [
        "http://api.github.com",
        "http://169.254.169.254",
        "ftp://api.github.com",
        "api.github.com",
        "",
    ],
)
def test_github_api_base_url_rejects_non_https(url: str) -> None:
    """A non-https value could send a live GitHub App token to a plaintext
    or attacker-controlled host (CWE-918/CWE-295) — reject at startup.
    """
    with pytest.raises(ValueError, match="https"):
        _settings(GITHUB_API_BASE_URL=url)


@pytest.mark.parametrize(
    "field",
    [
        "SPEC_AGENT_BUSINESS_CONTEXT_HTTP_TIMEOUT_SECONDS",
        "SPEC_AGENT_BUSINESS_CONTEXT_TRANSFER_TIMEOUT_SECONDS",
        "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_INTERVAL_SECONDS",
    ],
)
@pytest.mark.parametrize("value", [0, -1])
def test_business_context_seconds_fields_reject_non_positive(
    field: str, value: int
) -> None:
    with pytest.raises(ValueError, match="positive number of seconds"):
        _settings(**{field: value})


def test_business_context_sync_paths_rejects_blank_entry() -> None:
    with pytest.raises(ValueError, match="blank entries"):
        _settings(SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS=["constitution.md", "  "])


def test_business_context_http_timeout_may_equal_transfer_timeout() -> None:
    settings = _settings(
        SPEC_AGENT_BUSINESS_CONTEXT_HTTP_TIMEOUT_SECONDS=30,
        SPEC_AGENT_BUSINESS_CONTEXT_TRANSFER_TIMEOUT_SECONDS=30,
    )
    assert settings.SPEC_AGENT_BUSINESS_CONTEXT_HTTP_TIMEOUT_SECONDS == 30


def test_business_context_http_timeout_rejects_exceeding_transfer_timeout() -> None:
    """A per-read timeout longer than the wall-clock transfer deadline could
    let a single slow read overshoot that deadline before it's ever checked.
    """
    with pytest.raises(ValueError, match="must not exceed"):
        _settings(
            SPEC_AGENT_BUSINESS_CONTEXT_HTTP_TIMEOUT_SECONDS=60,
            SPEC_AGENT_BUSINESS_CONTEXT_TRANSFER_TIMEOUT_SECONDS=30,
        )


@pytest.mark.parametrize(
    "url",
    [
        "http://raw.githubusercontent.com/your-org/x/a.json",
        "ftp://raw.githubusercontent.com/your-org/x/a.json",
        "not-a-url",
    ],
)
def test_core_openapi_url_rejects_non_https(url: str) -> None:
    with pytest.raises(ValueError, match="https URL"):
        _settings(SPEC_CODER_CORE_OPENAPI_URL=url)


def test_core_openapi_url_accepts_empty_string() -> None:
    """Empty string is the unconfigured default; operators set this via env var."""
    assert _settings(SPEC_CODER_CORE_OPENAPI_URL="").SPEC_CODER_CORE_OPENAPI_URL == ""
