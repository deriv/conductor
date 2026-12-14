"""Unit tests for cost attribution helpers."""

from __future__ import annotations

from types import SimpleNamespace

from src.cost.attribution import (
    COST_ATTRIBUTION_STATE_KEY,
    classify_cost_source,
    cost_attribution_state,
    extract_token_counts,
    job_id_from_user_id,
    normalize_model_name,
    workflow_for_agent,
)


class TestNormalizeModelName:
    def test_strips_openai_prefix(self) -> None:
        assert normalize_model_name("openai/claude-haiku-4-5") == "claude-haiku-4-5"  # nosec

    def test_empty_is_unknown(self) -> None:
        assert normalize_model_name("") == "unknown"  # nosec
        assert normalize_model_name(None) == "unknown"  # nosec


class TestClassifyCostSource:
    def test_cron_prefix(self) -> None:
        assert classify_cost_source(user_id="cron:abc-123") == "cron"  # nosec

    def test_ci_browser_prefix(self) -> None:
        assert (  # nosec
            classify_cost_source(user_id="ci-browser-job-deadbeef") == "ci_browser"
        )

    def test_github_actions_prefix(self) -> None:
        assert (  # nosec
            classify_cost_source(user_id="github-actions-alice") == "github_actions"
        )

    def test_explicit_overrides(self) -> None:
        assert (  # nosec
            classify_cost_source(user_id="uuid", cost_source="github_actions")
            == "github_actions"
        )

    def test_entrypoint_slack(self) -> None:
        assert classify_cost_source(entrypoint="slack") == "slack"  # nosec


class TestTokenCounts:
    def test_token_split(self) -> None:
        usage = SimpleNamespace(
            prompt_token_count=1000,
            cached_content_token_count=200,
            candidates_token_count=50,
        )
        tokens = extract_token_counts(usage)
        assert tokens["input_tokens"] == 800  # nosec
        assert tokens["cached_input_tokens"] == 200  # nosec
        assert tokens["output_tokens"] == 50  # nosec


class TestJobIdFromUserId:
    def test_cron(self) -> None:
        assert job_id_from_user_id("cron:job-uuid:run1") == "job-uuid"  # nosec

    def test_non_cron(self) -> None:
        assert job_id_from_user_id("github-actions-x") is None  # nosec


class TestWorkflowForAgent:
    def test_passes_through_app_name(self) -> None:
        assert workflow_for_agent("discovery_agent") == "discovery_agent"  # nosec
        assert workflow_for_agent("spec_agent") == "spec_agent"  # nosec
        assert workflow_for_agent("  x  ") == "x"  # nosec

    def test_blank_is_empty(self) -> None:
        assert workflow_for_agent("") == ""  # nosec
        assert workflow_for_agent(None) == ""  # nosec


class TestCostAttributionState:
    def test_nests_under_state_key(self) -> None:
        state = cost_attribution_state(
            cost_source="ci_browser",
            entrypoint="ci_browser",
            workflow="discovery",
        )
        assert state[COST_ATTRIBUTION_STATE_KEY]["workflow"] == "discovery"  # nosec
        assert state[COST_ATTRIBUTION_STATE_KEY]["cost_source"] == "ci_browser"  # nosec

    def test_omits_blank_workflow(self) -> None:
        state = cost_attribution_state(cost_source="cron", entrypoint="cron")
        assert "workflow" not in state[COST_ATTRIBUTION_STATE_KEY]  # nosec

    def test_canonicalizes_repository(self) -> None:
        state = cost_attribution_state(
            cost_source="ci_browser",
            entrypoint="ci_browser",
            repository="https://github.com/Org/Repo.git",
        )
        assert (  # nosec
            state[COST_ATTRIBUTION_STATE_KEY]["repository"] == "org/repo"
        )

    def test_omits_invalid_repository(self) -> None:
        state = cost_attribution_state(
            cost_source="slack",
            entrypoint="slack",
            repository="not-a-repo",
        )
        assert "repository" not in state[COST_ATTRIBUTION_STATE_KEY]  # nosec

    def test_stores_domain_lowercased(self) -> None:
        state = cost_attribution_state(
            cost_source="ci_browser",
            entrypoint="ci_browser",
            domain="Staging-Home.YOUR-APP.com",
        )
        assert (  # nosec
            state[COST_ATTRIBUTION_STATE_KEY]["domain"] == "staging-home.your-app.com"
        )

    def test_omits_blank_domain(self) -> None:
        state = cost_attribution_state(cost_source="cron", entrypoint="cron")
        assert "domain" not in state[COST_ATTRIBUTION_STATE_KEY]  # nosec


class TestStampSessionDomain:
    def test_stamps_and_preserves_existing_attrs(self) -> None:
        from src.cost.attribution import stamp_session_domain

        state: dict = {
            COST_ATTRIBUTION_STATE_KEY: {"cost_source": "slack", "entrypoint": "slack"}
        }
        stamp_session_domain(state, "Your-App.COM")
        attrs = state[COST_ATTRIBUTION_STATE_KEY]
        assert attrs["domain"] == "your-app.com"  # nosec
        assert attrs["cost_source"] == "slack"  # nosec

    def test_blank_is_noop(self) -> None:
        from src.cost.attribution import stamp_session_domain

        state: dict = {COST_ATTRIBUTION_STATE_KEY: {"cost_source": "cron"}}
        stamp_session_domain(state, "  ")
        assert "domain" not in state[COST_ATTRIBUTION_STATE_KEY]  # nosec


class TestCanonicalRepositorySlug:
    def test_lowercases_and_strips_git(self) -> None:
        from src.cost.attribution import canonical_repository_slug

        assert canonical_repository_slug("Org/Repo") == "org/repo"  # nosec
        assert (  # nosec
            canonical_repository_slug("https://github.com/Org/Repo.git") == "org/repo"
        )
        assert (  # nosec
            canonical_repository_slug("git@github.com:Org/Repo.git") == "org/repo"
        )

    def test_rejects_invalid(self) -> None:
        from src.cost.attribution import canonical_repository_slug

        assert canonical_repository_slug(None) is None  # nosec
        assert canonical_repository_slug("") is None  # nosec
        assert canonical_repository_slug("nopath") is None  # nosec
        assert canonical_repository_slug("a/b/c") is None  # nosec

    def test_issue_url_uses_owner_repo_not_issues_number(self) -> None:
        from src.cost.attribution import canonical_repository_slug

        assert (  # nosec
            canonical_repository_slug("https://github.com/org/repo/issues/12")
            == "org/repo"
        )

    def test_extracts_github_url_from_surrounding_text(self) -> None:
        from src.cost.attribution import canonical_repository_slug

        assert (  # nosec
            canonical_repository_slug(
                "please look at https://github.com/org/repo/issues/12 thanks"
            )
            == "org/repo"
        )


class TestStampSessionRepository:
    def test_clone_updates_later_stamp(self) -> None:
        from src.cost.attribution import (
            COST_ATTRIBUTION_STATE_KEY,
            stamp_session_repository,
        )

        state: dict = {
            COST_ATTRIBUTION_STATE_KEY: {"cost_source": "slack", "entrypoint": "adk"}
        }
        stamp_session_repository(state, "https://github.com/org/first.git")
        assert state[COST_ATTRIBUTION_STATE_KEY]["repository"] == "org/first"  # nosec
        stamp_session_repository(state, "org/second")
        assert state[COST_ATTRIBUTION_STATE_KEY]["repository"] == "org/second"  # nosec
        assert state[COST_ATTRIBUTION_STATE_KEY]["cost_source"] == "slack"  # nosec


class TestGithubRepositorySlugInText:
    def test_requires_github_host(self) -> None:
        from src.cost.attribution import github_repository_slug_in_text

        assert github_repository_slug_in_text("org/repo") is None  # nosec
        assert github_repository_slug_in_text("see src/cost") is None  # nosec
        assert (  # nosec
            github_repository_slug_in_text(
                "fix https://github.com/org/repo/pull/3 please"
            )
            == "org/repo"
        )


class TestRepositorySlugFromToolArgs:
    def test_known_key_slug(self) -> None:
        from src.cost.attribution import repository_slug_from_tool_args

        assert (  # nosec
            repository_slug_from_tool_args({"repository": "Org/Repo"}) == "org/repo"
        )

    def test_nested_github_url(self) -> None:
        from src.cost.attribution import repository_slug_from_tool_args

        assert (  # nosec
            repository_slug_from_tool_args(
                {"pull": {"html_url": "https://github.com/org/repo/pull/9"}}
            )
            == "org/repo"
        )

    def test_ignores_file_paths(self) -> None:
        from src.cost.attribution import repository_slug_from_tool_args

        assert repository_slug_from_tool_args({"path": "src/cost"}) is None  # nosec
