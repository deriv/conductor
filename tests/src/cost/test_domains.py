"""URL → domain attribution helpers for Cost project split."""

from src.cost.domains import (
    first_url_host,
    github_repo_from_text,
    is_ephemeral_host,
    normalize_host,
)


class TestNormalizeHost:
    def test_full_url(self) -> None:
        assert (
            normalize_host("https://staging-your-app.com/login?x=1#top")
            == "staging-your-app.com"
        )

    def test_case_and_www(self) -> None:
        assert normalize_host("HTTPS://WWW.YOUR-APP.COM/") == "your-app.com"

    def test_port_and_userinfo(self) -> None:
        assert normalize_host("https://user:pass@your-app.com:8443/app") == (
            "your-app.com"
        )

    def test_bare_host(self) -> None:
        assert normalize_host("your-app.com") == "your-app.com"

    def test_trailing_dot_and_comma(self) -> None:
        assert normalize_host("your-app.com.") == "your-app.com"
        assert normalize_host("https://your-app.com,") == "your-app.com"

    def test_rejects_garbage(self) -> None:
        assert normalize_host("") is None
        assert normalize_host(None) is None
        assert normalize_host("not a url") is None
        assert normalize_host("localhost") is None


class TestIsEphemeralHost:
    def test_preview_platforms(self) -> None:
        assert is_ephemeral_host("my-pr-34.vercel.app")
        assert is_ephemeral_host("site.netlify.app")
        assert is_ephemeral_host("repo.pages.dev")

    def test_stable_hosts(self) -> None:
        assert not is_ephemeral_host("your-app.com")
        assert not is_ephemeral_host("staging-your-app.com")
        assert not is_ephemeral_host(None)
        # Suffix must match a label boundary.
        assert not is_ephemeral_host("vercel.app.evil.com")
        assert not is_ephemeral_host("notvercel.app")


class TestFirstUrlHost:
    def test_picks_first_site_url(self) -> None:
        text = "Check https://your-app.com and then https://your-app.com"
        assert first_url_host(text) == "your-app.com"

    def test_skips_github_links(self) -> None:
        text = (
            "See https://github.com/your-org/your-app/issues/7 — "
            "deployed at https://staging-your-app.com"
        )
        assert first_url_host(text) == "staging-your-app.com"

    def test_skips_ephemeral_previews(self) -> None:
        text = "Preview: https://my-pr-34.vercel.app against https://your-app.com"
        assert first_url_host(text) == "your-app.com"

    def test_only_ephemeral_returns_none(self) -> None:
        assert first_url_host("Preview: https://my-pr-34.vercel.app") is None

    def test_no_url(self) -> None:
        assert first_url_host("run the usual checks") is None
        assert first_url_host(None) is None


class TestGithubRepoFromText:
    def test_issue_url(self) -> None:
        text = "fix https://github.com/Your-Org/Your-App/issues/7 please"
        assert github_repo_from_text(text) == "your-org/your-app"

    def test_ssh_style(self) -> None:
        assert github_repo_from_text("git@github.com:your-org/conductor.git") == (
            "your-org/conductor"
        )

    def test_no_github_link(self) -> None:
        assert github_repo_from_text("check https://your-app.com") is None
        assert github_repo_from_text(None) is None
