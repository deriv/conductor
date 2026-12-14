"""Which specialist agents this deployment has the services for.

Every integration is optional, so a specialist whose backing service is not
configured is hidden from the orchestrator roster, the Slack classifier, the
App Home tiles and the orchestrator's transfer targets. The orchestrator is
told which specialists are unavailable (and why) so it can say so instead of
routing to an agent that can only answer "not configured".

Rules stay deliberately coarse: an agent is hidden only when it cannot do its
core job at all. Optional extras (a second mobile app, a design system, one of
several observability sources) never hide an agent.
"""

from __future__ import annotations

from collections.abc import Callable

# ADK runtime names that differ from the registry ``agent_id``.
_ADK_NAME_ALIASES = {"web_quality_automation_engineer": "discovery_agent"}


def _settings():
    # Imported lazily: agent_registry (which imports this module) is itself
    # imported while ``Settings()`` is being constructed.
    from src.config.settings import settings

    return settings


def _filled(*values: object) -> bool:
    return all(str(v or "").strip() for v in values)


def _github_app() -> str | None:
    from src.utils import github_app_auth

    if github_app_auth.is_app_configured():
        return None
    return "GitHub App (GITHUB_APP_ID, GITHUB_APP_PRIVATE_KEY)"


def _supabase() -> str | None:
    s = _settings()
    if _filled(s.CORE_AUTOMATION_SUPABASE_URL, s.CORE_AUTOMATION_SUPABASE_API_KEY):
        return None
    return "Supabase (CORE_AUTOMATION_SUPABASE_URL, CORE_AUTOMATION_SUPABASE_API_KEY)"


def _business_rules_write() -> str | None:
    if missing := _github_app():
        return missing
    s = _settings()
    if _filled(s.GITHUB_ORG, s.BUSINESS_RULES_GITHUB_REPOSITORY):
        return None
    return "GITHUB_ORG and BUSINESS_RULES_GITHUB_REPOSITORY"


def _business_rules_read() -> str | None:
    if _settings().BUSINESS_RULES_DB_BACKEND == "supabase":
        return _supabase()
    return None


def _api_builder_write() -> str | None:
    if missing := _github_app():
        return missing
    if _filled(_settings().API_BUILDER_GITHUB_REPOSITORY):
        return None
    return "API_BUILDER_GITHUB_REPOSITORY"


def _api_builder_read() -> str | None:
    if _settings().BUILDSHIP_DB_BACKEND == "supabase":
        return _supabase()
    return None


def _system_analysis() -> str | None:
    s = _settings()
    if (
        _filled(s.CORE_DATADOG_API_KEY, s.CORE_DATADOG_APPLICATION_KEY)
        or _filled(s.INCIDENT_IO_API_KEY)
        or _filled(s.BIGQUERY_PROJECT_ID)
        or _filled(s.POSTHOG_API_KEY)
    ):
        return None
    return (
        "at least one of Datadog (CORE_DATADOG_API_KEY + "
        "CORE_DATADOG_APPLICATION_KEY), incident.io (INCIDENT_IO_API_KEY), "
        "BigQuery (BIGQUERY_PROJECT_ID) or PostHog (POSTHOG_API_KEY)"
    )


# agent_id → check returning what is missing, or None when available.
# Agents not listed here are always available.
_REQUIREMENTS: dict[str, Callable[[], str | None]] = {
    "business_rules_agent": _business_rules_write,
    "business_rules_readonly_agent": _business_rules_read,
    "api_builder_agent": _api_builder_write,
    "api_builder_readonly_agent": _api_builder_read,
    "api_agent": _supabase,
    "system_analysis_agent": _system_analysis,
    "code_review_agent": _github_app,
    "security_review_agent": _github_app,
    "issue_to_pr_agent": _github_app,
    "spec_coder_agent": _github_app,
    "modify_pr_agent": _github_app,
    "release_automation_agent": _github_app,
    "github_project_agent": _github_app,
    "bughunt_agent": _github_app,
}


def missing_requirement(agent_id: str) -> str | None:
    """Return what *agent_id* still needs configured, or ``None`` if available."""
    check = _REQUIREMENTS.get(_ADK_NAME_ALIASES.get(agent_id, agent_id))
    return check() if check else None


def is_agent_available(agent_id: str) -> bool:
    """Return True when the services *agent_id* depends on are configured."""
    return missing_requirement(agent_id) is None
