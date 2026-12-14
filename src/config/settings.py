"""Central configuration settings for the application.

This module contains all environment variables used across the application.
It serves as the single source of truth for configuration.
"""

import json
import os
import re
from typing import Any, ClassVar
from urllib.parse import urlparse

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _parse_email_list(raw: str) -> frozenset[str]:
    """Parse a comma-separated email list into a lower-cased set."""
    return frozenset(
        item.strip().lower() for item in (raw or "").split(",") if item.strip()
    )


def _default_path_auth_configs() -> list[dict[str, Any]]:
    """Return the built-in default ``PATH_AUTH_CONFIGS`` list.

    Used both as the field default factory (when the env var is unset) and as
    the validator's empty-string fallback so the two paths stay in sync.
    """
    return [
        # Explicit public paths — everything else defaults to deny
        {"path": "/health", "auth_level": "none"},
        {"path": "/healthz", "auth_level": "none"},
        # Internal hooks — the middleware skips Cloudflare auth, and each route
        # handler requires X-Internal-Service-Token (ADK_INTERNAL_SERVICE_TOKEN)
        {
            "path": "/internal/core-brain/slack-message-sync",
            "auth_level": "none",
        },
        {
            "path": "/internal/slack/proactive-classify",
            "auth_level": "none",
        },
        {
            "path": "/internal/slack/feedback",
            "auth_level": "none",
        },
        {
            "path": "/internal/slack/reply-stamp",
            "auth_level": "none",
        },
        {
            "path": "/internal/slack/access-request/resolve",
            "auth_level": "auth_only",
        },
        # ADK-server-specific paths (must be covered before the catch-all)
        {"path": "/run_sse", "auth_level": "auth_only"},
        # /apps is used for internal service-to-service session management
        # (Slack bot → ADK server). The middleware accepts either a valid
        # X-Internal-Service-Token (internal Docker callers carry no Cloudflare
        # headers) or a CF JWT, and the route handler re-checks both. Keep this
        # auth_only so any future /apps/* route is not public by default.
        {"path": "/apps", "auth_level": "auth_only"},
        {"path": "/browser-media", "auth_level": "auth_only"},
        # Dedicated specialist HTTP paths
        {"path": "/business-rules-readonly", "auth_level": "auth_only"},
        {"path": "/business-rules", "auth_level": "auth_with_group"},
        {"path": "/code-reviewer", "auth_level": "auth_only"},
        {"path": "/api-builder-readonly", "auth_level": "auth_only"},
        {"path": "/discovery-agent", "auth_level": "auth_with_group"},
        {"path": "/cron", "auth_level": "auth_with_group"},
        {"path": "/release-automation", "auth_level": "auth_with_group"},
        {"path": "/issue-to-pr", "auth_level": "auth_with_group"},
        {"path": "/system-analyst", "auth_level": "auth_only"},
        {"path": "/api-agent", "auth_level": "auth_only"},
        {"path": "/github-project", "auth_level": "auth_with_group"},
        {"path": "/spec-coder", "auth_level": "auth_with_group"},
        # Catch-all: require auth for any path not matched above
        {"path": "/", "auth_level": "auth_with_group"},
    ]


def _default_orchestrator_specialist_modules() -> dict[str, str]:
    """ADK ``agent.name`` → ``package.module:attr`` for Slack orchestrator stubs.

    Order is the historic eager sub-agent list. Keys are live ADK names
    (``web_quality_automation_engineer``, ``code_review_agent``), not always
    the ``AgentInfo.agent_id``.
    """
    return {
        "business_rules_agent": "business_rules.agent:root_agent",
        "business_rules_readonly_agent": "business_read_only.agents.business_agent:business_read_only_agent",
        "api_builder_readonly_agent": "api_builder_read_only.agent:root_agent",
        "code_review_agent": "code_reviewer.agent:root_agent",
        "security_review_agent": "security_reviewer.agent:root_agent",
        "api_builder_agent": "api_builder.agent:root_agent",
        "web_quality_automation_engineer": "discovery_agent.agent:agent",
        "release_automation_agent": "release_automation_agent.agent:root_agent",
        "system_analysis_agent": "system_analysis_agent.agent:root_agent",
        "issue_to_pr_agent": "issue_to_pr_agent.agent:root_agent",
        "spec_agent": "spec_agent.agent:root_agent",
        "spec_coder_agent": "spec_coder_agent.agent:root_agent",
        "bughunt_agent": "bughunt_agent.agent:root_agent",
        "github_project_agent": "github_project_agent.agent:root_agent",
        "api_agent": "api_agent.agent:root_agent",
        "modify_pr_agent": "modify_pr_agent.agent:root_agent",
    }


class Settings(BaseSettings):
    """Application-wide settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # Path authentication configurations (JSON format)
    # Format: [{"path": "/health", "auth_level": "none"}, {"path": "/business-rules-readonly", "auth_level": "auth_only", "groups": []}]
    # Valid auth_levels: "none", "auth_only", "auth_with_group"
    #
    # When the env var is unset, ``default_factory`` supplies the built-in
    # configuration directly. Pydantic v2 does NOT run "before" validators on
    # default values, so the empty-string fallback inside the validator only
    # applies to explicit env input — relying solely on the validator to
    # produce defaults silently leaves the middleware with zero rules and
    # forces every path into deny-by-default.
    PATH_AUTH_CONFIGS: list[dict[str, Any]] = Field(
        default_factory=_default_path_auth_configs
    )

    @field_validator("PATH_AUTH_CONFIGS", mode="before")
    @classmethod
    def parse_path_auth_configs(cls, v: Any) -> list[dict[str, Any]]:
        """Parse PATH_AUTH_CONFIGS from JSON string or return default configuration.

        Args:
            v: The raw value from environment variable

        Returns:
            List of path authentication configuration dictionaries

        """
        # If it's already a list (from dict initialization), return as is
        if isinstance(v, list):
            return v

        # If it's an empty string or None, return the built-in default
        if not v or v == "":
            return _default_path_auth_configs()

        # Try to parse as JSON
        try:
            parsed = json.loads(v)
            if not isinstance(parsed, list):
                raise ValueError("PATH_AUTH_CONFIGS must be a JSON array")
            return parsed
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON in PATH_AUTH_CONFIGS: {e}") from e

    # ===================================
    # LLM Configuration
    # ===================================
    # OpenAI/LiteLLM Base Configuration
    OPENAI_BASE_URL: str = Field(
        default="",  # Set to your LLM API base URL (e.g. https://api.openai.com/v1)
        validation_alias=AliasChoices("OPENAI_BASE_URL", "LITELLM_BASE_URL"),
    )
    OPENAI_API_KEY: str = Field(
        default="",
        validation_alias=AliasChoices("OPENAI_API_KEY", "LITELLM_API_KEY"),
    )
    OPENAI_MODEL: str = "claude-sonnet-5"
    # Cloudflare Access service-token credentials forwarded on every outgoing
    # LiteLLM request to unblock Cloudflare rules.
    # Both values must be set; if either is empty the headers are omitted.
    LITELLM_CF_CLIENT_ID: str = ""
    LITELLM_CF_CLIENT_SECRET: str = ""

    @property
    def litellm_cloudflare_headers(self) -> dict[str, str]:
        """Return Cloudflare Access service-token headers for outgoing LiteLLM calls.

        Returns an empty dict when either LITELLM_CF_CLIENT_ID or
        LITELLM_CF_CLIENT_SECRET is unset so callers can safely merge without
        conditionals at every call site.
        """
        if self.LITELLM_CF_CLIENT_ID and self.LITELLM_CF_CLIENT_SECRET:
            return {
                "CF-Access-Client-Id": self.LITELLM_CF_CLIENT_ID,
                "CF-Access-Client-Secret": self.LITELLM_CF_CLIENT_SECRET,
            }
        return {}

    @property
    def litellm_context_fallback_extra(self) -> dict[str, Any]:
        """Merged into every ``LiteLlm`` ``additional_kwargs`` for context overflow fallback."""
        return {
            "context_window_fallback_dict": {
                "claude-sonnet-5": "code-junkie",
                "grok-4.6": "code-junkie",
            }
        }

    # Business Rules Agent (write path — keep a capable default)
    BUSINESS_RULES_AGENT_MODEL: str = "code-junkie"
    BUSINESS_RULES_AGENT_TEMPERATURE: float = 0.0
    BUSINESS_RULES_AGENT_EXTRA_HEADERS: dict[str, Any] = {}
    BUSINESS_RULES_AGENT_FALLBACK_MODELS: str = "code-junkie"
    # Read-only GoRules leaf agents (business_read_only package)
    BUSINESS_READ_ONLY_LEAF_AGENT_MODEL: str = "code-junkie"

    # Read-only BuildShip leaf agents (api_builder_read_only package)
    API_BUILDER_READONLY_AGENT_MODEL: str = "code-junkie"
    # Read-only business_rules Slack orchestrator (sub-agent router)
    BUSINESS_READ_ONLY_ORCHESTRATOR_MODEL: str = "code-junkie"
    # Slack engineer_manager orchestrator (Anthropic ID or LiteLLM-prefixed string)
    SLACK_ORCHESTRATOR_LLM_MODEL: str = "code-junkie"
    # Per-agent override for MAX_CONTEXT_TOKENS (summarization trigger threshold).
    # engineer_manager registers ~100 tools across every specialist agent it can
    # route to; system instruction + tool declarations alone run ~55-60k tokens,
    # already over the global MAX_CONTEXT_TOKENS default. Without this override
    # ContextSummarizationPlugin falls back to the global default and hard-stops
    # every conversation (even a brand-new one) with "conversation has grown too
    # large". Consumed by ContextSummarizationPlugin's live-settings override map.
    ENGINEER_MANAGER_MAX_CONTEXT_TOKENS: int = 500_000
    # Dedicated model for the proactive Slack message classifier.
    # Defaults to a cheaper model since classification is a simple routing task.
    SLACK_PROACTIVE_CLASSIFY_MODEL: str = "fast-cheap"
    # Max output tokens for ``build_anthropic_model`` on agents without a
    # dedicated per-agent max (e.g. read-only leaves).
    ANTHROPIC_AGENT_DEFAULT_MAX_TOKENS: int = 32678
    # Max output tokens for agents whose turns (extended thinking + tool-call
    # narration + a long final answer, e.g. PR descriptions, code diffs,
    # incident/security reports) routinely exceed ANTHROPIC_AGENT_DEFAULT_MAX_TOKENS.
    # Matches claude-sonnet-5's output ceiling.
    ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS: int = 128_000

    # BigQuery (optional post-deploy health check)
    BIGQUERY_PROJECT_ID: str = ""  # Your Google Cloud project ID
    # Path to a service-account key file. Leave empty to use Application Default
    # Credentials. For local testing, set this to a key path
    # or prefer GOOGLE_APPLICATION_CREDENTIALS_JSON below.
    GOOGLE_APPLICATION_CREDENTIALS: str = ""
    # Inline SA JSON — local-testing bypass when ambient credentials are unavailable.
    # Prefer this over committing a key file; never log the value.
    GOOGLE_APPLICATION_CREDENTIALS_JSON: str = ""
    BIGQUERY_MAX_BYTES_BILLED: int = int(
        os.getenv("BIGQUERY_MAX_BYTES_BILLED", "53687091200")
    )  # 50 GB
    BIGQUERY_QUERY_TIMEOUT_SECONDS: float = float(
        os.getenv("BIGQUERY_QUERY_TIMEOUT_SECONDS", "120")
    )

    # Datadog MCP — primary Datadog org (system analysis / incident analyst agents).
    # Leave CORE_DATADOG_API_KEY blank to disable the Datadog MCP integration.
    CORE_DATADOG_MCP_URL: str | None = None
    CORE_DATADOG_API_KEY: str | None = None
    CORE_DATADOG_APPLICATION_KEY: str | None = None
    CORE_DATADOG_MCP_TIMEOUT: float = 30.0
    CORE_DATADOG_MCP_SSE_READ_TIMEOUT: float = 60.0
    CORE_DATADOG_MCP_MAX_RETRIES: int = 2

    @field_validator("CORE_DATADOG_MCP_URL")
    @classmethod
    def validate_core_datadog_mcp_url(cls, v: str | None) -> str | None:
        """Reject non-HTTPS URLs to prevent credential exfiltration.

        The API key and application key are transmitted as HTTP headers on
        every MCP request, so a plaintext URL would leak them on the wire.
        """
        if v and not v.startswith("https://"):
            raise ValueError("CORE_DATADOG_MCP_URL must be an HTTPS URL")
        return v

    # Incident Investigation Agent
    INCIDENT_INVESTIGATION_ORCHESTRATOR_MODEL: str = os.getenv(
        "INCIDENT_INVESTIGATION_ORCHESTRATOR_MODEL", "code-junkie"
    )
    INCIDENT_INVESTIGATION_ORCHESTRATOR_TEMPERATURE: float = float(
        os.getenv("INCIDENT_INVESTIGATION_ORCHESTRATOR_TEMPERATURE", "0.0")
    )
    INCIDENT_INVESTIGATION_ORCHESTRATOR_EXTRA_HEADERS: dict[str, Any] = {}
    INCIDENT_ANALYSIS_LEAF_AGENT_MODEL: str = os.getenv(
        "INCIDENT_ANALYSIS_LEAF_AGENT_MODEL", "code-junkie"
    )
    INCIDENT_ANALYSIS_LEAF_AGENT_TEMPERATURE: float = float(
        os.getenv("INCIDENT_ANALYSIS_LEAF_AGENT_TEMPERATURE", "0.0")
    )
    INCIDENT_ANALYSIS_LEAF_AGENT_EXTRA_HEADERS: dict[str, Any] = {}

    # Incident analyst (system_analysis_agent) — Knowledge Base (Supabase-backed index)
    CORE_INCIDENT_KB_SUPABASE_TABLE: str = os.getenv(
        "CORE_INCIDENT_KB_SUPABASE_TABLE", "buildship_core_api_files"
    )
    CORE_INCIDENT_KB_BRANCHES: str = os.getenv(
        "CORE_INCIDENT_KB_BRANCHES",
        "",  # Branches for incident knowledge base
    )
    # Override the Supabase project used exclusively by the Incident KB tools.
    # Defaults to None, in which case the storage class falls back to the
    # project that already has the ``buildship_core_api_files`` table:
    #   • if CORE_AUTOMATION_SUPABASE_URL hosts the table (QA env) →
    #     explicitly set CORE_INCIDENT_KB_SUPABASE_URL to that URL so the
    #     storage class picks up CORE_AUTOMATION_SUPABASE_API_KEY
    #     automatically (no secret change required).
    CORE_INCIDENT_KB_SUPABASE_URL: str | None = os.getenv(
        "CORE_INCIDENT_KB_SUPABASE_URL", None
    )
    CORE_INCIDENT_KB_SUPABASE_API_KEY: str | None = os.getenv(
        "CORE_INCIDENT_KB_SUPABASE_API_KEY", None
    )

    # Incident analyst (system_analysis_agent) — Datadog service filters.
    # Comma-separated list of ``service:<name>`` tags used to scope every
    # Datadog query issued by the default incident analyst.  Multiple
    # values are combined into a compound OR filter at runtime so logs/events
    # from both runtime environments are reachable.
    # Leave empty to query all services (no scoping).
    CORE_INCIDENT_ANALYST_DATADOG_SERVICES: str = os.getenv(
        "CORE_INCIDENT_ANALYST_DATADOG_SERVICES",
        "",  # Your Datadog service filter
    )

    # Shared Xano .xs catalog — one table for every Xano repository listed in
    # the sync-xano-files Edge Function's XANO_SYNC_SOURCES, keyed by
    # source_repo. Queried via src.tools.xano_files_kb.
    XANO_SUPABASE_TABLE: str = os.getenv("XANO_SUPABASE_TABLE", "xano_files")
    # Alias → "owner/repo" allowlist for the xano_kb_* tools (JSON object env
    # var). Only repos listed here (by alias or full path) can be queried.
    XANO_SERVICE_REPOS: dict[str, str] = {
        "example-service": "your-org/your-xano-repo",
    }
    # Repo (alias or full path) bound to the default xano_* tool set used by
    # supabase_xano_kb_bundle. Empty → stub tools reporting "not configured".
    XANO_DEFAULT_SOURCE_REPO: str = "example-service"
    # Upper bound for search / find_callers result counts per call.
    XANO_SEARCH_MAX_LIMIT: int = 20

    # OpenAPI catalog — populated by the sync-core-openapi Edge Function.
    # Read by src.tools.home_openapi_tool (fetch_home_core_openapi), used by
    # api_agent / spec_agent / spec_coder_agent.
    CORE_OPENAPI_SUPABASE_TABLE: str = os.getenv(
        "CORE_OPENAPI_SUPABASE_TABLE", "openapi_endpoints"
    )
    CORE_OPENAPI_SYNC_STATE_TABLE: str = os.getenv(
        "CORE_OPENAPI_SYNC_STATE_TABLE", "openapi_sync_state"
    )

    # Traffic Incident Analyst — Datadog service filter.
    TRAFFIC_INCIDENT_ANALYST_DATADOG_SERVICE: str = os.getenv(
        "TRAFFIC_INCIDENT_ANALYST_DATADOG_SERVICE",
        "service:your-edge-logs",
    )

    # M2M Auth KB — Supabase knowledge-base for your M2M auth service
    # repository. Populated by the sync-m2m-auth Edge Function (scheduled by
    # public.register_sync_cron_jobs()).
    M2M_AUTH_KB_SUPABASE_TABLE: str = os.getenv(
        "M2M_AUTH_KB_SUPABASE_TABLE", "m2m_auth_files"
    )
    M2M_AUTH_KB_SEARCH_MAX_LIMIT: int = int(
        os.getenv("M2M_AUTH_KB_SEARCH_MAX_LIMIT", "20")
    )
    # source_repo value written by sync-m2m-auth (M2M_AUTH_GITHUB_OWNER/REPO).
    M2M_AUTH_SOURCE_REPO: str = os.getenv(
        "M2M_AUTH_SOURCE_REPO", "your-org/your-m2m-auth-repo"
    )

    # Service Dependency Graph — structured edge list parsed from
    # template/modules/user-pool-clients.yml in your M2M auth service repo.
    # Populated by the sync-service-dependency-graph Edge Function (scheduled
    # by public.register_sync_cron_jobs()).
    SERVICE_DEPENDENCY_GRAPH_SUPABASE_TABLE: str = os.getenv(
        "SERVICE_DEPENDENCY_GRAPH_SUPABASE_TABLE", "service_dependency_edges"
    )
    SERVICE_DEPENDENCY_GRAPH_SEARCH_MAX_LIMIT: int = int(
        os.getenv("SERVICE_DEPENDENCY_GRAPH_SEARCH_MAX_LIMIT", "20")
    )

    # Service Repository Registry — agent-updatable tally of confirmed
    # service-to-GitHub-repository mappings used by spec_agent's Delivery
    # Flow. Seeded from supabase/seed/service_repo_registry.csv and updated
    # at runtime via spec_agent/tools/service_repo_registry_tools.py.
    SERVICE_REPO_REGISTRY_SUPABASE_TABLE: str = os.getenv(
        "SERVICE_REPO_REGISTRY_SUPABASE_TABLE", "service_repo_registry"
    )

    # Maximum character length for Datadog search query strings.
    # Applies to both search_datadog_logs and search_datadog_events.
    DATADOG_QUERY_MAX_LENGTH: int = 2000

    # ------------------------------------------------------------------
    # Datadog output compaction (health analysis)
    # ------------------------------------------------------------------
    # Library-level defaults used by src.tools.datadog_compaction.  These are
    # the fallback values applied whenever a caller does not pass an explicit
    # override to the compaction helpers / toolset builders.
    #
    # DATADOG_LOG_TOP_K: number of top error-signature groups the log
    #   compactor returns (ranked by count).
    # DATADOG_METRIC_MAX_POINTS: cap on raw metric data points retained per
    #   series after compaction.  0 = aggregates only (drop the raw pointlist);
    #   a positive value keeps a downsampled slice (first, last, and peak always
    #   retained) so the agent can inspect the series shape.
    DATADOG_LOG_TOP_K: int = 10
    DATADOG_METRIC_MAX_POINTS: int = 0

    # System Analysis agents — Datadog compaction policy.
    # These specialists share ONE Datadog toolset for both proactive health
    # analysis and incident investigation.  Metrics + monitors are compacted so
    # long (3-7 day) health windows do not overflow the LLM context, while logs
    # are kept raw so incident root-causing retains individual lines / trace IDs.
    #
    # SYSTEM_ANALYSIS_DATADOG_COMPACT_FOR_HEALTH: master switch for compacting
    #   metric/monitor (and optionally log) responses for these agents.
    # SYSTEM_ANALYSIS_DATADOG_COMPACT_LOGS: when False, logs are returned raw.
    # SYSTEM_ANALYSIS_DATADOG_METRIC_MAX_POINTS: downsampled raw metric points
    #   returned to these agents (alongside the aggregates) so they can still
    #   inspect the 3-7 day series shape within a bounded context budget.
    SYSTEM_ANALYSIS_DATADOG_COMPACT_FOR_HEALTH: bool = True
    SYSTEM_ANALYSIS_DATADOG_COMPACT_LOGS: bool = False
    SYSTEM_ANALYSIS_DATADOG_METRIC_MAX_POINTS: int = 48

    # incident.io MCP — Incident Investigation Agent (read-only).
    # Leave INCIDENT_IO_API_KEY blank to disable the incident.io MCP integration;
    # the agent will still boot with its remaining (non-MCP) tools.
    # INCIDENT_IO_MCP_TOOLS is an optional comma-separated allowlist of MCP tool
    # names (e.g. "list_incidents,get_incident"); empty exposes every tool the
    # MCP server advertises.
    INCIDENT_IO_MCP_URL: str | None = "https://mcp.incident.io/mcp"
    INCIDENT_IO_API_KEY: str | None = None
    INCIDENT_IO_MCP_TIMEOUT: float = 30.0
    INCIDENT_IO_MCP_SSE_READ_TIMEOUT: float = 60.0
    INCIDENT_IO_MCP_MAX_RETRIES: int = 2
    INCIDENT_IO_MCP_TOOLS: str = ""

    @field_validator("INCIDENT_IO_MCP_URL")
    @classmethod
    def validate_incident_io_mcp_url(cls, v: str | None) -> str | None:
        """Reject non-HTTPS URLs to prevent API key exfiltration.

        The API key is transmitted as an Authorization: Bearer header on every
        MCP request, so a plaintext URL would leak it on the wire.
        """
        if v and not v.startswith("https://"):
            raise ValueError("INCIDENT_IO_MCP_URL must be an HTTPS URL")
        return v

    # API Builder Agent
    API_BUILDER_AGENT_MODEL: str = "code-junkie"
    API_BUILDER_AGENT_TEMP: float = 0.0
    API_BUILDER_AGENT_EXTRA_HEADERS: dict[str, Any] = {}

    @property
    def fallback_models_list(self) -> list[str]:
        """Parse comma-separated fallback models into LiteLLM-ready identifiers.

        Entries that already include a provider prefix (``/``) are left unchanged.
        Bare ids (including ``claude-...``) are prefixed with ``openai/`` for the
        OpenAI-compatible LiteLLM proxy.
        """
        if not self.BUSINESS_RULES_AGENT_FALLBACK_MODELS:
            return []
        result: list[str] = []
        for model in self.BUSINESS_RULES_AGENT_FALLBACK_MODELS.split(","):
            m = model.strip()
            if not m:
                continue
            if "/" in m:
                result.append(m)
            else:
                result.append(f"openai/{m}")
        return result

    # Code Reviewer Agent
    CODE_REVIEWER_AGENT_MODEL: str = "code-junkie"
    CODE_REVIEWER_AGENT_TEMPERATURE: float = 0.0
    CODE_REVIEWER_AGENT_EXTRA_HEADERS: dict[str, Any] = {}

    # Security Reviewer Agent
    SECURITY_REVIEWER_AGENT_MODEL: str = "code-junkie"
    SECURITY_REVIEWER_AGENT_TEMPERATURE: float = 0.0
    SECURITY_REVIEWER_AGENT_EXTRA_HEADERS: dict[str, Any] = {}

    # review_pull_request: when False (the default) a requested APPROVE review is
    # posted as a plain COMMENT, so the bot never counts toward branch-protection
    # approvals. Set REVIEWER_ALLOW_APPROVE=true to let reviewers post APPROVE.
    REVIEWER_ALLOW_APPROVE: bool = False

    # Pentest settings — deny by default; intrusive tools need PENTEST_INTRUSIVE=true as well.
    PENTEST_ENABLED: bool = False
    PENTEST_INTRUSIVE: bool = False
    PENTEST_ALLOWED_TARGETS: list[str] = []

    # Enable the security review pass inside the issue-to-PR review-fix loop.
    ISSUE_TO_PR_SECURITY_REVIEW_ENABLED: bool = True

    # Release Automation Agent
    RELEASE_AUTOMATION_AGENT_MODEL: str = "code-junkie"
    RELEASE_AUTOMATION_AGENT_TEMPERATURE: float = 0.0
    RELEASE_AUTOMATION_AGENT_EXTRA_HEADERS: dict[str, Any] = {}

    GITHUB_PROJECT_AGENT_MODEL: str = "code-junkie"
    GITHUB_PROJECT_AGENT_TEMPERATURE: float = 0.0
    GITHUB_PROJECT_AGENT_EXTRA_HEADERS: dict[str, Any] = {}
    # Optional comma-separated org allowlist for gh project tools; empty uses ALLOWED_GITHUB_ORGS.
    GITHUB_PROJECT_AGENT_ALLOWED_ORGS: str = ""
    # Default board when the user omits owner or project_number.
    GITHUB_PROJECT_AGENT_DEFAULT_OWNER: str = (
        ""  # Default GitHub org for project board agent
    )
    GITHUB_PROJECT_AGENT_DEFAULT_PROJECT_NUMBER: int = 16
    GITHUB_PROJECT_AGENT_DEFAULT_PROJECT_TITLE: str = ""  # Default project board title

    # API Agent (read-only API contract / authentication reference)
    API_AGENT_MODEL: str = "code-junkie"
    API_AGENT_TEMPERATURE: float = 0.0
    API_AGENT_EXTRA_HEADERS: dict[str, Any] = {}
    # Release Automation GitHub tools are restricted to these repositories (comma-separated, format: owner/repo).
    RELEASE_AUTOMATION_ALLOWED_REPO: str = (
        ""  # Comma-separated list of repos allowed for release automation
    )
    # Senders allowed to trigger release workflows without a person replying
    # "yes" in the thread (comma-separated). Matched against the signed Slack
    # auth identity (whitelisted bots resolve to their bot/user id, e.g.
    # B0123ABCD), never against message text. Cron runs are always unattended.
    RELEASE_AUTOMATION_UNATTENDED_SENDER_IDS: str = ""
    # TestDino read-only API credentials used to enrich release test reports.
    RELEASE_AUTOMATION_TESTDINO_ACCESS_TOKEN: str | None = None
    RELEASE_AUTOMATION_TESTDINO_PROJECT_ID: str | None = None
    # get_workflow_run_output: cap combined log text returned to the LLM (GitHub job
    # logs can be huge). Previously a single global head cap caused the first job to
    # fill the entire budget so later jobs and the tail of Playwright/Jest output
    # never appeared.
    RELEASE_AUTOMATION_MAX_COMBINED_LOG_OUTPUT_CHARS: int = Field(
        default=96_000,
        ge=1_000,
        le=2_000_000,
    )
    # Per-job ceiling when splitting the combined budget across jobs.
    RELEASE_AUTOMATION_MAX_PER_JOB_LOG_OUTPUT_CHARS: int = Field(
        default=44_000,
        ge=500,
        le=500_000,
    )
    # GitHub List jobs for a workflow run API (per_page max is 100).
    RELEASE_AUTOMATION_GITHUB_JOBS_PER_PAGE: int = Field(default=100, ge=1, le=100)
    # Bound pagination requests (page count × per_page ≤ jobs fetched).
    RELEASE_AUTOMATION_GITHUB_JOBS_MAX_PAGINATION_PAGES: int = Field(
        default=20,
        ge=1,
        le=100,
    )
    # wait_for_workflow_completion polling. Deployment-configurable (env var), not
    # a tool parameter, so an agent can't shorten the timeout or poll interval
    # on a call-by-call basis.
    RELEASE_AUTOMATION_WORKFLOW_WAIT_POLL_INTERVAL_SECONDS: int = Field(
        default=5,
        ge=1,
        le=300,
    )
    RELEASE_AUTOMATION_WORKFLOW_WAIT_TIMEOUT_MINUTES: int = Field(
        default=480,  # 8 hours
        ge=1,
        le=1440,
    )

    # Issue-to-PR Agent
    ISSUE_TO_PR_AGENT_MODEL: str = "grok-4.6"
    ISSUE_TO_PR_AGENT_TEMPERATURE: float = 0.0
    ISSUE_TO_PR_AGENT_EXTRA_HEADERS: dict[str, Any] = {}
    ISSUE_TO_PR_MAX_CONTEXT_TOKENS: int = Field(default=200_000, gt=0)
    # Single source of truth for the issue-to-PR shared workflow setup guide (blob URL).
    ISSUE_TO_PR_SHARED_WORKFLOW_DOC_URL: str = ""  # URL to your conductor instance docs
    # Inject OpenSpec Core Profile default-flow guidance (explore→…→archive).
    ISSUE_TO_PR_INCLUDE_OPENSPEC_COMMANDS_BLOCK: bool = True
    ISSUE_TO_PR_CODE_REVIEW_HUB_REPO: str = (
        ""  # Repo that hosts the shared code-review workflow
    )
    ISSUE_TO_PR_MAX_REVIEW_CYCLES: int = 5
    ISSUE_TO_PR_GO_SERVICE_TEMPLATE_REPO: str = ""  # Go service template repo

    # Issue-to-Spec Agent (classifies issues labeled create-spec or builder, then runs the
    # Spec Agent Planner to propose an OpenSpec change when the issue qualifies).
    ISSUE_TO_SPEC_CLASSIFIER_MODEL: str = "code-junkie"
    ISSUE_TO_SPEC_CLASSIFIER_TEMPERATURE: float = 0.0
    # Single source of truth for the issue-to-spec shared workflow setup guide (blob URL).
    ISSUE_TO_SPEC_SHARED_WORKFLOW_DOC_URL: str = (
        ""  # URL to your conductor instance docs
    )

    # Spec Agent
    # Single source of truth for the Spec-to-PR org workflow rollout guide (blob URL).
    SPEC_TO_PR_ORG_WORKFLOW_DOC_URL: str = ""  # URL to your conductor instance docs
    SPEC_AGENT_MODEL: str = "grok-4.6"
    SPEC_AGENT_TEMPERATURE: float = 0.0
    SPEC_AGENT_EXTRA_HEADERS: dict[str, Any] = {}
    SPEC_AGENT_DESIGN_SYSTEM_README_URL: str = ""  # URL to your design system README
    # Business context store: the figure register every product reads
    # (constitution, facts/, generated specs) — see fetch_business_context.
    # Repo containing business context facts.
    # Like SPEC_AGENT_DESIGN_SYSTEM_README_URL above, these are plain pydantic-settings
    # fields (BaseSettings reads a matching env var by field name automatically)
    # rather than explicit os.getenv() calls — both are equally overridable via
    # the env; os.getenv() is only needed when a value must be resolved at
    # class-definition time (e.g. to feed a default= expression).
    # Requests against this repo go through the shared GITHUB_API_BASE_URL
    # setting below (its https://-only validate_github_api_base_url guards the
    # SSRF/plaintext-token surface for every GitHub-App-authenticated tool,
    # not just this one).
    SPEC_AGENT_BUSINESS_CONTEXT_REPO: str = ""  # Repo containing business context facts
    SPEC_AGENT_BUSINESS_CONTEXT_REF: str = "main"
    # Per-request HTTP timeout for fetch_business_context/fetch_file_for_cache
    # (both the agent's live-fetch tool call and the background syncer share
    # this value) — configurable rather than hardcoded, in case GitHub load
    # makes the default too tight for either call site.
    SPEC_AGENT_BUSINESS_CONTEXT_HTTP_TIMEOUT_SECONDS: int = 10
    # Wall-clock cap on the *whole* streamed transfer, independent of the
    # per-read timeout above (httpx's scalar timeout= only bounds each
    # individual read, not the total transfer duration — a connection that
    # keeps satisfying each read just under that limit could otherwise hold
    # the thread open indefinitely). Kept as a separate setting rather than
    # derived from HTTP_TIMEOUT_SECONDS so raising the per-read timeout for a
    # slow host doesn't silently also need this one recomputed.
    SPEC_AGENT_BUSINESS_CONTEXT_TRANSFER_TIMEOUT_SECONDS: int = 30

    @field_validator(
        "SPEC_AGENT_BUSINESS_CONTEXT_HTTP_TIMEOUT_SECONDS",
        "SPEC_AGENT_BUSINESS_CONTEXT_TRANSFER_TIMEOUT_SECONDS",
        "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_INTERVAL_SECONDS",
    )
    @classmethod
    def validate_business_context_positive_seconds(cls, v: int) -> int:
        """Reject a non-positive value at startup rather than letting it
        silently disable the timeout/deadline it's meant to enforce (``httpx``
        treats ``timeout=0`` as *no timeout*).
        """
        if v <= 0:
            raise ValueError(f"must be a positive number of seconds, got {v!r}")
        return v

    @model_validator(mode="after")
    def validate_business_context_timeout_ordering(self) -> "Settings":
        """The wall-clock transfer deadline is only checked between reads
        (see ``_github_request``), so a single read allowed to run longer
        than that deadline — i.e. a per-read timeout greater than it — could
        overshoot the deadline before the loop gets a chance to enforce it.
        """
        if (
            self.SPEC_AGENT_BUSINESS_CONTEXT_HTTP_TIMEOUT_SECONDS
            > self.SPEC_AGENT_BUSINESS_CONTEXT_TRANSFER_TIMEOUT_SECONDS
        ):
            raise ValueError(
                "SPEC_AGENT_BUSINESS_CONTEXT_HTTP_TIMEOUT_SECONDS "
                f"({self.SPEC_AGENT_BUSINESS_CONTEXT_HTTP_TIMEOUT_SECONDS}) "
                "must not exceed "
                "SPEC_AGENT_BUSINESS_CONTEXT_TRANSFER_TIMEOUT_SECONDS "
                f"({self.SPEC_AGENT_BUSINESS_CONTEXT_TRANSFER_TIMEOUT_SECONDS})"
            )
        return self

    @field_validator("SPEC_AGENT_BUSINESS_CONTEXT_REPO")
    @classmethod
    def validate_business_context_repo(cls, v: str) -> str:
        """Require an `owner/repo`-shaped value.

        fetch_business_context interpolates this directly into a GitHub
        Contents API URL; rejecting a malformed value here (rather than
        letting it reach the URL) turns a misconfiguration into a clear
        startup error instead of a confusing auth/404 failure at call time.
        """
        # ASCII-only charset (not `\w`, which is Unicode-aware by default and
        # would let a typo'd non-ASCII value pass validation only to fail
        # later with a confusing 404) — mirrors GitHub's actual repo-name
        # charset. Each segment must start AND end with an alphanumeric, so a
        # bare ".."/"." segment (e.g. "../foo" or "org/..") and a trailing
        # dot/hyphen (e.g. "org/repo.") can't slip through — GitHub repo/org
        # names never start or end with a dot or hyphen.
        if v and not re.fullmatch(
            r"[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?"
            r"/[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?",
            v,
        ):
            raise ValueError(
                f"SPEC_AGENT_BUSINESS_CONTEXT_REPO must be 'owner/repo'-shaped, got {v!r}"
            )
        return v

    @field_validator("SPEC_AGENT_BUSINESS_CONTEXT_REF")
    @classmethod
    def validate_business_context_ref(cls, v: str) -> str:
        """Restrict to safe git-ref characters (branch/tag/sha), no `..`
        traversal, and no leading/trailing/doubled slashes (not a valid ref
        shape — would otherwise pass this charset check only to 404 later).
        """
        if (
            not re.fullmatch(r"[A-Za-z0-9._/-]{1,256}", v)
            or ".." in v
            or "//" in v
            or v.startswith("/")
            or v.endswith("/")
        ):
            raise ValueError(
                f"SPEC_AGENT_BUSINESS_CONTEXT_REF has an invalid ref format: {v!r}"
            )
        return v

    # Background syncer (daemon thread via BackgroundSyncListener, same pattern as
    # ORG_SKILLS_SYNC_*) — keeps the curated "always read" docs/dirs below warm in
    # a local cache so fetch_business_context can serve them without a live GitHub
    # call on every turn. Never blocks agent turns. A directory entry is
    # expanded recursively at sync time via
    # business_context_tool.list_directory_files. Do not point a root at
    # ``facts/`` itself — that tree is the figure register plus Python, not
    # just markdown, and would blow the directory-file cap.
    SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED: bool = False
    SPEC_AGENT_BUSINESS_CONTEXT_SYNC_INTERVAL_SECONDS: int = 300  # 5 minutes
    SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ON_STARTUP: bool = True
    SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS: list[str] = [
        "constitution.md",
        "AGENTS.md",
        "facts/README.md",
        "facts/openspec/specs/README.md",
    ]

    @field_validator("SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS")
    @classmethod
    def validate_business_context_sync_paths(cls, v: list[str]) -> list[str]:
        """Reject a blank/whitespace-only entry at startup.

        Full traversal/charset validation happens per-path at sync time via
        ``business_context_tool.normalize_repo_path`` (that module imports
        this settings module, so it can't be called from here); this is a
        cheap sanity check so an obviously-empty entry fails fast instead of
        surfacing as a confusing "empty path" error deep in a sync cycle.
        """
        if any(not path.strip() for path in v):
            raise ValueError(
                f"SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS must not contain "
                f"blank entries, got {v!r}"
            )
        return v

    # Per-agent override for MAX_CONTEXT_TOKENS (summarization trigger threshold).
    # Kept at Grok's short-context card (200k).  xAI doubles the whole request
    # at 200k prompt tokens; ``GROK_SHORT_CONTEXT_MAX_PROMPT_TOKENS`` also
    # clamps Grok regardless of this value.
    SPEC_AGENT_MAX_CONTEXT_TOKENS: int = 200_000
    # Per-agent override for MAX_TOKEN_LENGTH (tool-result truncation guard).
    # OpenSpec artifacts and repo exploration can produce large tool outputs;
    # raise the cap above the global default.
    SPEC_AGENT_MAX_TOKEN_LENGTH: int = 500_000
    # Max output tokens for the model response (build_anthropic_model's max_tokens).
    # Large OpenSpec proposals/specs can exceed ANTHROPIC_AGENT_DEFAULT_MAX_TOKENS;
    # use claude-opus-4-8's output ceiling instead.
    SPEC_AGENT_MAX_TOKENS: int = 128_000
    SPEC_AGENT_INCLUDE_OPENSPEC_COMMANDS_BLOCK: bool = True
    SPEC_AGENT_INCLUDE_MULTI_REPO_SKILLS: bool = False
    # Whether the spec-grilling discovery skill is available in interactive
    # sessions. Defaults on. spec_agent.tools.tool_manager.get_agent_tools()
    # ANDs this with `not is_ci_mode()`, so the skill is always excluded from
    # unattended Issue-to-Spec CI runs regardless of this setting — set this
    # to False only to disable grilling in interactive/Slack sessions too.
    SPEC_AGENT_INCLUDE_GRILLING_SKILL: bool = True
    SPEC_AGENT_ORG_SKILL_NAMES: list[str] = [
        "prd-development",
        "reference-design-capture",
        "website-cloning",
        "product-mockup",
        "spec-authoring",
        "feature-verification",
        "security-clearance",
    ]

    # Discovery Agent (Web Quality Automation Engineer). Org-skills loaded on
    # demand: feature-verification in web-quality-check verify mode (checkpoint 2);
    # daily-bughunt for weekday full hunts; usability-review (Krug) on hunts and
    # verify-mode usability passes.
    DISCOVERY_AGENT_ORG_SKILL_NAMES: list[str] = [
        "feature-verification",
        "daily-bughunt",
        "usability-review",
    ]

    # Shared OpenSpec / org-skills
    OPENSPEC_LIFECYCLE_SKILL_NAMES: list[str] = [
        "openspec-propose",
        "openspec-apply-change",
        "openspec-sync-specs",
        "openspec-archive-change",
        "openspec-explore",
    ]
    OPENSPEC_COMMANDS_SKILL_NAME: str = "openspec-commands"
    ORG_SKILLS_GIT_URL: str = ""  # Git URL for org-level skills repo
    ORG_SKILLS_REF: str = "main"
    ORG_SKILLS_DIR_NAME: str = "skills"
    # Background syncer (daemon thread via BackgroundSyncListener) — never blocks
    # agent turns. After each sync, registered SkillToolsets are reloaded in place.
    # Off by default: enable after pointing skills-lock.json "source" (or
    # ORG_SKILLS_GIT_URL) at a skills repo your GitHub App / SSH key can read.
    ORG_SKILLS_SYNC_ENABLED: bool = False
    ORG_SKILLS_SYNC_INTERVAL_SECONDS: int = 300  # 5 minutes
    ORG_SKILLS_SYNC_ON_STARTUP: bool = True

    # OpenSpec standard spec directory. Skills are vendored
    # into src/agents/skills/ — not org-skills, so the org-skills syncer must
    # not list these names. Planner + issue-to-pr get authoring/conversion;
    # implementers (spec_coder / modify_pr) get spec-standard only.
    SPEC_DIRECTORY_REPO: str = ""  # Repo containing API/service specs
    SPEC_DIRECTORY_SKILL_NAMES: list[str] = [
        "spec-standard",
        "code-to-spec",
        "convert-spec",
    ]
    SPEC_CODER_SPEC_DIRECTORY_SKILL_NAMES: list[str] = [
        "spec-standard",
    ]

    # Spec-based Coder Agent (Executor + Verifier). Env: SPEC_CODER_*; WEBSITE_BUILDER_* still accepted.
    SPEC_CODER_AGENT_MODEL: str = Field(
        default="grok-4.6",
        validation_alias=AliasChoices(
            "SPEC_CODER_AGENT_MODEL", "WEBSITE_BUILDER_AGENT_MODEL"
        ),
    )
    SPEC_CODER_AGENT_TEMPERATURE: float = Field(
        default=0.0,
        validation_alias=AliasChoices(
            "SPEC_CODER_AGENT_TEMPERATURE", "WEBSITE_BUILDER_AGENT_TEMPERATURE"
        ),
    )
    SPEC_CODER_AGENT_EXTRA_HEADERS: dict[str, Any] = Field(
        default_factory=dict,
        validation_alias=AliasChoices(
            "SPEC_CODER_AGENT_EXTRA_HEADERS", "WEBSITE_BUILDER_AGENT_EXTRA_HEADERS"
        ),
    )
    # Configured ceiling, NOT the effective one.  Clamped at runtime to what the
    # model accepts (window - SPEC_CODER_AGENT_MAX_TOKENS - safety margin) by
    # ``src.config.context_budget.resolve_hard_input_ceiling``, so raising this
    # alone buys no extra context.  On Grok, ``GROK_SHORT_CONTEXT_MAX_PROMPT_TOKENS``
    # further caps the prompt below the 200k whole-request 2x price band.
    SPEC_CODER_AGENT_MAX_CONTEXT_TOKENS: int = Field(
        default=1_000_000,
        validation_alias=AliasChoices(
            "SPEC_CODER_AGENT_MAX_CONTEXT_TOKENS",
            "WEBSITE_BUILDER_AGENT_MAX_CONTEXT_TOKENS",
        ),
    )
    SPEC_CODER_AGENT_MAX_TOKEN_LENGTH: int = Field(
        default=800_000,
        validation_alias=AliasChoices(
            "SPEC_CODER_AGENT_MAX_TOKEN_LENGTH",
            "WEBSITE_BUILDER_AGENT_MAX_TOKEN_LENGTH",
        ),
    )
    # Max output tokens for the model response (build_anthropic_model's max_tokens).
    # Large multi-file code changes can exceed ANTHROPIC_AGENT_DEFAULT_MAX_TOKENS;
    # use claude-sonnet-5's output ceiling instead.
    SPEC_CODER_AGENT_MAX_TOKENS: int = Field(
        default=128_000,
        validation_alias=AliasChoices(
            "SPEC_CODER_AGENT_MAX_TOKENS",
            "WEBSITE_BUILDER_AGENT_MAX_TOKENS",
        ),
    )
    SPEC_CODER_CORE_OPENAPI_URL: str = Field(
        default="",  # URL to your OpenAPI spec (e.g. https://your-api.example.com/openapi.json)
        validation_alias=AliasChoices(
            "SPEC_CODER_CORE_OPENAPI_URL", "WEBSITE_BUILDER_CORE_OPENAPI_URL"
        ),
    )

    @field_validator("SPEC_CODER_CORE_OPENAPI_URL")
    @classmethod
    def validate_core_openapi_url(cls, v: str) -> str:
        """Reject a non-https URL at startup (documented source must stay HTTPS)."""
        parsed = urlparse(v)
        if v and (parsed.scheme != "https" or not parsed.netloc):
            raise ValueError(
                f"SPEC_CODER_CORE_OPENAPI_URL must be an https URL, got {v!r}"
            )
        return v

    SPEC_CODER_DESIGN_SYSTEM_README_URL: str = Field(
        default="",  # URL to your design system README (e.g. https://your-repo.example.com/main/README.md)
        validation_alias=AliasChoices(
            "SPEC_CODER_DESIGN_SYSTEM_README_URL",
            "WEBSITE_BUILDER_DESIGN_SYSTEM_README_URL",
        ),
    )
    SPEC_CODER_DESIGN_SYSTEM_PACKAGES: list[str] = Field(
        default=[
            # Separate, real, npm-installable stack (page-level blocks: Hero, Navbar,
            # Footer, Stats, CTABanner, etc.
        ],
        validation_alias=AliasChoices(
            "SPEC_CODER_DESIGN_SYSTEM_PACKAGES",
            "WEBSITE_BUILDER_DESIGN_SYSTEM_PACKAGES",
        ),
    )
    SPEC_CODER_AGENT_SKILL_NAMES: list[str] = Field(
        default=[
            "spec-based-coder",
            "website-builder",
            "website-cloning",
        ],
        validation_alias=AliasChoices(
            "SPEC_CODER_AGENT_SKILL_NAMES", "WEBSITE_BUILDER_AGENT_SKILL_NAMES"
        ),
    )
    SPEC_CODER_ORG_SKILL_NAMES: list[str] = Field(
        default=[
            "feature-verification",
            "security-clearance",
        ],
        validation_alias=AliasChoices(
            "SPEC_CODER_ORG_SKILL_NAMES", "WEBSITE_BUILDER_ORG_SKILL_NAMES"
        ),
    )
    SPEC_CODER_PLAYWRIGHT_SKILL_NAMES: list[str] = Field(
        default=[
            "playwright-core",
            "playwright-generator",
            "playwright-planner",
            "playwright-healer",
            "playwright-pom",
            "playwright-snapshot",
        ],
        validation_alias=AliasChoices(
            "SPEC_CODER_PLAYWRIGHT_SKILL_NAMES",
            "WEBSITE_BUILDER_PLAYWRIGHT_SKILL_NAMES",
        ),
    )
    SPEC_CODER_SHARED_SKILL_NAMES: list[str] = Field(
        default=["service-dependency-guide"],
        validation_alias=AliasChoices(
            "SPEC_CODER_SHARED_SKILL_NAMES", "WEBSITE_BUILDER_SHARED_SKILL_NAMES"
        ),
    )
    SPEC_CODER_DEFAULT_REPO: str = Field(
        default="",  # Default repo for discovery agent,
        validation_alias=AliasChoices(
            "SPEC_CODER_DEFAULT_REPO", "WEBSITE_BUILDER_DEFAULT_REPO"
        ),
    )
    SPEC_CODER_DEFAULT_FRAMEWORK: str = Field(
        default="nextjs",
        validation_alias=AliasChoices(
            "SPEC_CODER_DEFAULT_FRAMEWORK", "WEBSITE_BUILDER_DEFAULT_FRAMEWORK"
        ),
    )
    SPEC_CODER_INCLUDE_OPENSPEC_COMMANDS_BLOCK: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "SPEC_CODER_INCLUDE_OPENSPEC_COMMANDS_BLOCK",
            "WEBSITE_BUILDER_INCLUDE_OPENSPEC_COMMANDS_BLOCK",
        ),
    )
    SPEC_CODER_INCLUDE_POSTHOG: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "SPEC_CODER_INCLUDE_POSTHOG", "WEBSITE_BUILDER_INCLUDE_POSTHOG"
        ),
    )
    SPEC_CODER_INCLUDE_FIGMA: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "SPEC_CODER_INCLUDE_FIGMA", "WEBSITE_BUILDER_INCLUDE_FIGMA"
        ),
    )
    SPEC_CODER_COVERAGE_THRESHOLD: float = Field(
        default=0.8,
        validation_alias=AliasChoices(
            "SPEC_CODER_COVERAGE_THRESHOLD", "WEBSITE_BUILDER_COVERAGE_THRESHOLD"
        ),
    )
    SPEC_AGENT_INCLUDE_POSTHOG: bool = True
    SPEC_AGENT_INCLUDE_FIGMA: bool = True

    # Figma work is fail-closed: these are minimum acceptance scores, not
    # reporting-only diagnostics. Individual visual-acceptance.yaml targets may
    # raise (but should not lower) them during planning.
    FIGMA_VISUAL_MATCH_MIN_SCORE: float = Field(default=0.95, ge=0.0, le=1.0)
    FIGMA_DOM_MATCH_MIN_SCORE: float = Field(default=0.95, ge=0.0, le=1.0)
    FIGMA_STYLE_MATCH_MIN_SCORE: float = Field(default=0.95, ge=0.0, le=1.0)

    # Figma local tools (Planner + Spec-based Coder), backed by Figma's REST
    # API + a personal access token (see src/tools/figma_tools.py) — no
    # OAuth flow required. Leave FIGMA_ACCESS_TOKEN blank to disable.
    FIGMA_ACCESS_TOKEN: str = ""
    # Optional comma-separated allowlist of Figma tool function names
    # (e.g. "figma_get_design_context,figma_get_screenshot"); empty = all tools
    FIGMA_TOOLS: str = ""

    # Slack Research Agent (read-only; invoked as an AgentTool by any agent via
    # agent_utilities_bundle to look up/read the Slack workspace, never post)
    SLACK_RESEARCH_AGENT_MODEL: str = "code-junkie"
    SLACK_RESEARCH_AGENT_TEMPERATURE: float = 0.0
    SLACK_RESEARCH_AGENT_EXTRA_HEADERS: dict[str, Any] = {}

    # Web Quality Automation Engineer
    WEB_QUALITY_AUTOMATION_ENGINEER_MODEL: str = "grok-4.6"
    WEB_QUALITY_AUTOMATION_ENGINEER_TEMPERATURE: float = 0.0
    WEB_QUALITY_AUTOMATION_ENGINEER_EXTRA_HEADERS: dict[str, Any] = {}
    WEB_QUALITY_AUTOMATION_ENGINEER_MAX_RETRIES: int = 5
    WEB_QUALITY_AUTOMATION_ENGINEER_MAX_TOKEN_LENGTH: int = 100000
    WEB_QUALITY_AUTOMATION_ENGINEER_MAX_CONTEXT_TOKENS: int = 200000
    # Single source of truth for the web quality check shared workflow setup guide (blob URL).
    WEB_QUALITY_CHECK_SHARED_WORKFLOW_DOC_URL: str = (
        ""  # URL to your conductor instance docs
    )

    # Verifier — the quality-automation workflow that verifies a spec-driven change
    # against a deployed preview (web quality check mode=verify). The dispatch target
    # itself lives in ai-spec-to-pr-dispatch.yml as Actions vars, since Actions cannot
    # read these settings; this is only the setup-guide URL surfaced in errors.
    VERIFIER_SHARED_WORKFLOW_DOC_URL: str = ""  # URL to your conductor instance docs
    # Caps for re-injected file/skill caches after context summarization (chars).
    DISCOVERY_FILE_CACHE_MAX_CHARS_PER_FILE: int = 24_000
    DISCOVERY_FILE_CACHE_MAX_TOTAL_CHARS: int = 120_000
    DISCOVERY_SKILL_CACHE_MAX_CHARS_PER_SKILL: int = 64_000
    DISCOVERY_SKILL_CACHE_MAX_TOTAL_CHARS: int = 192_000
    # Hard cap on the number of entries retained in the underlying cache dicts
    # themselves (src/callbacks/context_manager.py), on top of the per-injection
    # char caps above. Without this, a long thread that keeps discovering new
    # files/skills grows the cache without bound — ballooning token cost turn
    # over turn and busting Anthropic prompt caching every single turn, since
    # the ever-differently-truncated injected block sits upstream of the
    # cache_control breakpoint (src/config/model_factory.py). Oldest entries
    # are evicted first. This is a single global setting, not a per-agent
    # override — every agent that opts into the shared tool-result cache
    # (StandardAgentCallbackConfig.enable_tool_result_cache) gets the same cap.
    # DISCOVERY_FILE_CACHE_MAX_ENTRIES governs BOTH cache users that share
    # context_manager.py's _FILE_CACHE_STATE_KEY dict: read_text_file results
    # AND load_skill_resource results. Lowering it to limit file-read memory
    # also evicts skill-resource entries sooner, and vice versa.
    # Known limitation (see _normalize_cache_path's docstring for the full
    # reasoning): cache-key matching normalizes relative-path spelling
    # (e.g. "./src/foo.py" vs "src/foo.py") but not absolute-vs-relative
    # variants of the same file — a read via one form and a later write via
    # the other won't invalidate the stale entry.
    # Setting either cap to 0 disables that cache entirely (every entry is
    # evicted immediately after being stored, per _evict_oldest) rather than
    # making it unlimited — use a large number (e.g. 10_000) for that instead.
    DISCOVERY_FILE_CACHE_MAX_ENTRIES: int = 60
    DISCOVERY_SKILL_CACHE_MAX_ENTRIES: int = 20

    # QA Manager (bughunt_agent) — dumps a bughunt Slack channel to a text file for verification.
    BUGHUNT_AGENT_MODEL: str = "code-junkie"
    BUGHUNT_AGENT_TEMPERATURE: float = 0.0
    BUGHUNT_AGENT_EXTRA_HEADERS: dict[str, Any] = {}
    # Multimodal model used to describe images attached in Slack messages.
    # Leave empty to reuse BUGHUNT_AGENT_MODEL.
    BUGHUNT_VISION_MODEL: str = "code-junkie"
    # Local directory where per-run channel text dumps are written. Contains emails
    # (PII) — this path is gitignored and must never be committed.
    BUGHUNT_DUMP_DIR: str = "tmp/bughunt_dumps"
    # Soft wall-clock budget (seconds) per fetch_channel_dump tool call. On expiry
    # the call checkpoints the current batch and returns next_cursor so the agent
    # can resume without hitting the ADK tool timeout.
    BUGHUNT_DUMP_CALL_BUDGET_S: float = 90.0
    # Skip describing images larger than this (bytes) to bound vision cost/latency.
    BUGHUNT_MAX_IMAGE_BYTES: int = 5_242_880

    # Encoded ID (e.g. "S00000058") of the Slack user group invited into newly
    # created bughunt channels. The tool itself (``slack_invite_usergroup_members``)
    # is generic and reads no settings; the ``daily-qa-common`` skill
    # substitutes this value via the ``{BUGHUNT_SLACK_USERGROUP_ID}`` skill
    # placeholder (see ``_skill_placeholder_values`` in src/tools/bundles.py)
    # and passes it explicitly, right after ``slack_create_channel`` — never
    # automatic. Empty = the skill passes "" and the tool no-ops.
    # Requires the ``usergroups:read`` and ``channels:manage`` scopes.
    BUGHUNT_SLACK_USERGROUP_ID: str = ""
    # Max characters of the dump fed back to the agent for summarization (the
    # written .txt file always has the untruncated full dump). Each dump line now
    # carries a [msg:]/[thread:]/[link:]/[applink:] evidence tag (~150-250 extra
    # chars/message, more for thread replies), so this is sized well above the
    # old 40_000 to keep typical channels from tripping the truncation fallback
    # purely due to that per-line overhead.
    BUGHUNT_PREVIEW_MAX_CHARS: int = 100_000
    # Target token budget for each raw transcript chunk sent to the structured
    # issue extractor. Keep comfortably below model context limits so every
    # thread reply/reaction inside a chunk is read instead of summarized away.
    BUGHUNT_EXTRACT_CHUNK_TOKENS: int = 8_000
    # Retry each structured extraction chunk before split-by-unit fallback.
    BUGHUNT_EXTRACT_CHUNK_RETRIES: int = 1
    # Target token budget per page returned by get_bughunt_transcript (Q&A
    # reads, not extraction). Must stay comfortably under MAX_TOKEN_LENGTH so
    # the before-tool callback never rejects the result as RESULT_TOO_LONG;
    # large channels (100k+ tokens) page across multiple chunk_index calls
    # instead of failing outright.
    BUGHUNT_TRANSCRIPT_READ_CHUNK_TOKENS: int = 80_000
    # "owner/repo" where extracted bugs are filed as GitHub issues.
    BUGHUNT_ISSUE_REPO: str = ""  # Repo where bug hunt issues are filed
    # Title-overlap dedup thresholds (overlap coefficient |A∩B| / min(|A|, |B|)
    # against open issues in BUGHUNT_ISSUE_REPO). At or above the skip
    # threshold the candidate is treated as the same bug and NOT filed; between
    # the related and skip thresholds it is filed with a "possibly related"
    # note. Keep related < skip.
    BUGHUNT_DEDUP_TITLE_RELATED_THRESHOLD: float = 0.5
    BUGHUNT_DEDUP_TITLE_SKIP_THRESHOLD: float = 0.8
    # Per-agent override for MAX_CONTEXT_TOKENS (summarization trigger threshold).
    # Bughunt dumps are large; raise the threshold so context is not summarized
    # away too early. Consumed by ContextSummarizationPlugin's live-settings map.
    BUGHUNT_MAX_CONTEXT_TOKENS: int = 150_000

    # Slack channel ID the fan-in summary is posted to once every job tagged
    # into a bughunt batch (CronJob.metadata.bughuntBatch) has finished.
    BUGHUNT_BATCH_SUMMARY_SLACK_CHANNEL: str | None = None

    # Per-session workspace file tools (agent scratchpad). Bounds keep reads and
    # listings from flooding the model context or accepting oversized writes.
    WORKSPACE_FILE_MAX_BYTES: int = 2_000_000
    WORKSPACE_FILE_READ_MAX_LINES: int = 500
    WORKSPACE_LIST_MAX_ITEMS: int = 500

    PLAYWRIGHT_BEST_PRACTICES_PATH: str = "docs/playwright/best_practices.md"
    BROWSER_SERVER_URL: str = "http://openclaw-browser:18788"
    BROWSER_MEDIA_PATH: str = "/tmp/browser-media"  # nosec
    BROWSER_PROFILE_PREFIX: str = "session"
    # Native mobile app GitHub repo (clone / PR work).
    MOBILE_APP_REPO: str = ""  # Your mobile app repo
    # mobile_tool: uploaded custom_ids + hub screenshot size cap.
    MOBILE_TOOL_ANDROID_APP: str = ""  # Android app name in TestMu
    MOBILE_TOOL_IOS_APP: str = ""  # iOS app name in TestMu
    # Optional second mobile app.
    SECONDARY_APP_REPO: str = ""  # Your second mobile app repo
    MOBILE_TOOL_SECONDARY_ANDROID_APP: str = "your-android-app"
    MOBILE_TOOL_SECONDARY_IOS_APP: str = "your-ios-app"
    # Second-app upload fixtures (custom_id). start resolves them to media IDs.
    MOBILE_TOOL_SECONDARY_UPLOAD_VALID: str = "secondary_upload_valid"
    MOBILE_TOOL_SECONDARY_UPLOAD_INVALID: str = "secondary_upload_invalid"
    MOBILE_TOOL_SCREENSHOT_MAX_BYTES: int = 8 * 1024 * 1024
    # Markdown PDF tables: first row with >= this many cells get .pdf-wide-table styling (portrait).
    PDF_WIDE_TABLE_COLUMN_THRESHOLD: int = Field(
        default=9,
        ge=1,
        le=256,
        description="Minimum first-row cell count to apply wide-table PDF typography.",
    )

    @field_validator("WEB_QUALITY_AUTOMATION_ENGINEER_EXTRA_HEADERS", mode="before")
    @classmethod
    def parse_web_quality_automation_engineer_extra_headers_json(
        cls, v: Any
    ) -> dict[str, Any]:
        """Parse WEB_QUALITY_AUTOMATION_ENGINEER_EXTRA_HEADERS from JSON string when loaded from env."""
        if isinstance(v, str):
            return json.loads(v)
        return v

    # ===================================
    # PostHog MCP Configuration
    # ===================================
    # Personal API key created with the "MCP Server" preset in PostHog. Leave empty to disable.
    POSTHOG_API_KEY: str = ""
    # Region: "us" -> https://mcp.posthog.com/mcp, "eu" -> https://mcp-eu.posthog.com/mcp
    POSTHOG_MCP_REGION: str = "eu"
    # Optional pins — when set, PostHog auto-excludes switch-organization / switch-project tools.
    # LOW-6: Do not hardcode the real org ID — set POSTHOG_MCP_ORGANIZATION_ID via env var.
    POSTHOG_MCP_ORGANIZATION_ID: str = ""
    POSTHOG_MCP_PROJECT_ID: str = ""
    # Tool scoping (comma-separated). Defaults are a curated "website improvement analyst" set.
    # Set either to "" to remove that filter, or supply a custom comma-separated list.
    POSTHOG_MCP_FEATURES: str = "workspace,error_tracking,insights,sql,persons,cohorts,surveys,dashboards,events"
    # PostHog ships two MCP server versions selected via the
    # ``x-posthog-mcp-version`` header (see PostHog's "Implementing MCP tools"
    # handbook). v1 is the legacy CRUD/list/get surface; v2 is SQL-first and
    # exposes query wrappers + ``execute-sql`` / ``read-data-schema`` instead
    # of most list/get tools. To get full coverage, agents open one MCP
    # toolset per version with disjoint tool allowlists.
    #
    # ``switch-organization`` is intentionally absent from v1: PostHog
    # auto-excludes it whenever ``POSTHOG_MCP_ORGANIZATION_ID`` is pinned.
    POSTHOG_MCP_V1_TOOLS: str = (
        "organizations-list,projects-get,switch-project,"
        "session-recording-get,query-session-recordings-list,"
        "query-error-tracking-issues,error-tracking-issues-list,"
        "entity-search"
    )
    POSTHOG_MCP_V2_TOOLS: str = (
        "query-funnel,query-paths,query-retention,query-trends,query-trends-actors,"
        "query-logs,read-data-schema,execute-sql,read-data-warehouse-schema"
    )

    @field_validator("POSTHOG_MCP_REGION")
    @classmethod
    def _validate_posthog_region(cls, v: str) -> str:
        """Normalize and validate POSTHOG_MCP_REGION."""
        v = (v or "us").strip().lower()
        if v not in {"us", "eu"}:
            raise ValueError("POSTHOG_MCP_REGION must be 'us' or 'eu'")
        return v

    _POSTHOG_MCP_V2: ClassVar[int] = 2

    def get_posthog_mcp_url(self, version: int = 1) -> str:
        """Return the resolved PostHog MCP endpoint URL for the given server version.

        The version itself is communicated to PostHog via the
        ``x-posthog-mcp-version`` request header (set by
        :func:`src.tools.posthog_mcp.build_posthog_mcp_toolset`). The URL only
        differs between versions in the ``tools=`` allowlist that gets
        forwarded to the server, since v1 and v2 expose disjoint tool sets.
        """
        base = (
            "https://mcp-eu.posthog.com/mcp"
            if self.POSTHOG_MCP_REGION.lower() == "eu"
            else "https://mcp.posthog.com/mcp"
        )
        if version == self._POSTHOG_MCP_V2:
            tools = self.POSTHOG_MCP_V2_TOOLS.strip()
        else:
            tools = self.POSTHOG_MCP_V1_TOOLS.strip()

        # ``urllib.parse.urlencode`` would percent-encode the commas inside
        # ``tools=`` / ``features=``, which the PostHog server tolerates but
        # the docs show unencoded. Build the query string manually so the URL
        # stays human-readable while still escaping the individual values.
        params: list[str] = []
        if self.POSTHOG_MCP_FEATURES.strip():
            params.append(f"features={self.POSTHOG_MCP_FEATURES.strip()}")
        if tools:
            params.append(f"tools={tools}")
        if self.POSTHOG_MCP_ORGANIZATION_ID.strip():
            params.append(f"organization_id={self.POSTHOG_MCP_ORGANIZATION_ID.strip()}")
        if self.POSTHOG_MCP_PROJECT_ID.strip():
            params.append(f"project_id={self.POSTHOG_MCP_PROJECT_ID.strip()}")
        return f"{base}?{'&'.join(params)}" if params else base

    @property
    def posthog_mcp_enabled(self) -> bool:
        """True only when a PostHog API key is configured."""
        return bool(self.POSTHOG_API_KEY.strip())

    # ===================================
    # TestMu AI (formerly LambdaTest) MCP
    # ===================================
    # Username / access key from the TestMu profile page.
    TESTMU_USERNAME: str = ""
    TESTMU_ACCESS_KEY: str = ""
    TESTMU_MCP_URL: str = "https://mcp.lambdatest.com/mcp"
    TESTMU_MCP_CONNECT_TIMEOUT: float = 60.0
    TESTMU_MCP_SSE_READ_TIMEOUT: float = 60.0
    TESTMU_MCP_MAX_RETRIES: int = 3
    # Seconds for hub idleTimeout injected into hyperexecute.yaml / lambdatest.yml
    # when absent. Unset → normalize leaves idleTimeout alone.
    TESTMU_IDLE_TIMEOUT: int | None = None
    # TestMu MCP allowlist (comma-separated unprefixed tool names).
    TESTMU_MCP_TOOLS: str = (
        "generateHyperExecuteYAML,answerHyperExecuteQuery,"
        "getHyperExecuteJobInfo,getHyperExecuteJobSessions,"
        "getHyperExecuteJobArtifacts,getHyperExecuteJobLiveStream,"
        "getAutomationTestDetails,getAutomationTestCommandLogs,"
        "getAutomationTestNetworkLogs,getAutomationTestBrowserConsoleLogs,"
        "getAutomationTestSeleniumLogs,"
        "getSmartUIScreenshotInfo,downloadSmartUIDomFiles,getSmartUIResources,"
        "summarizeSmartUIPixelDiff,summarizeSmartUILayoutDiff,"
        "summarizeSmartUIDomDiff,analyzeSmartUIHumanDiff,analyzeSmartUIRun,"
        "uploadSmartUIScreenshots,"
        "getAccessibilityReport,getAccessibilityScanReport,"
        "getAccessibilityScanIssues,analyzeAppViaTunnel,buildLocalAppForAnalysis,"
        "upload_app"
    )

    @property
    def testmu_username(self) -> str:
        """Resolved TestMu / LambdaTest username (never log)."""
        return self.TESTMU_USERNAME.strip()

    @property
    def testmu_access_key(self) -> str:
        """Resolved TestMu / LambdaTest access key (never log)."""
        return self.TESTMU_ACCESS_KEY.strip()

    @property
    def testmu_mcp_enabled(self) -> bool:
        """True only when TestMu credentials are configured."""
        return bool(self.testmu_username and self.testmu_access_key)

    # Alias used by mobile_tool / hub_screenshot (interactive device path).
    @property
    def testmu_enabled(self) -> bool:
        """True when TestMu username + access key are set."""
        return self.testmu_mcp_enabled

    # Max screenshots persisted-to-disk (and thus eligible for Slack upload)
    # per TestMu screenshot tool call. ``None`` means no limit; ``0``
    # disables persistence entirely. See TestMuMediaPlugin.
    TESTMU_SLACK_MAX_SCREENSHOTS: int | None = None
    # Reject any single TestMu screenshot larger than this (bytes) —
    # guards against a runaway download/decode filling disk or Slack context.
    TESTMU_SCREENSHOT_MAX_BYTES: int = 8 * 1024 * 1024

    # ADK Run Configuration (hard cap on model turns per session)
    ADK_MAX_LLM_CALLS: int = 5000
    # Anthropic prompt cache (ADK ContextCacheConfig on App). Caching starts on
    # the 2nd turn; min_tokens gates on the prior prompt's billed token count.
    ADK_CONTEXT_CACHE_INTERVALS: int = 10
    ADK_CONTEXT_CACHE_TTL_SECONDS: int = 1800
    ADK_CONTEXT_CACHE_MIN_TOKENS: int = 1024
    # Bound events loaded in get_session. Summaries live in session.state
    # (_ctx_summary); this only trims the event list. None = load all events.
    ADK_SESSION_NUM_RECENT_EVENTS: int | None = 200
    # Reflect-and-retry: consecutive soft tool failures (error dicts / exceptions)
    # per tool per invocation before the model is told to stop retrying that tool.
    # See src/plugins/reflect_and_retry.py and https://adk.dev/integrations/reflect-and-retry/
    REFLECT_AND_RETRY_MAX_RETRIES: int = 3

    # Seconds between SSE keep-alive comments emitted by /run_sse while the
    # agent is busy and producing no events (e.g. waiting on a slow long-running
    # tool). These ``: heartbeat`` lines keep bytes
    # flowing so downstream HTTP clients (slack bot) do not hit their read
    # timeout during a legitimately long wait. Must be comfortably smaller than
    # the client read timeout.
    ADK_SSE_HEARTBEAT_INTERVAL_SECONDS: float = 15.0

    # Constrained dynamic agent workflows. The Slack tool is registered when
    # this is True. The allowlist is reviewed read-only specialists only.
    DYNAMIC_WORKFLOWS_ENABLED: bool = True
    DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS: list[str] = Field(
        default_factory=lambda: [
            "api_builder_readonly_agent",
            "bughunt_agent",
            "business_rules_readonly_agent",
            "system_analysis_agent",
        ]
    )
    DYNAMIC_WORKFLOWS_AGENT_MODULES: dict[str, str] = Field(
        default_factory=lambda: {
            "api_builder_readonly_agent": "api_builder_read_only.agent:root_agent",
            "bughunt_agent": "bughunt_agent.agent:root_agent",
            "business_rules_readonly_agent": "business_read_only.agent:root_agent",
            "system_analysis_agent": "system_analysis_agent.agent:root_agent",
        }
    )
    DYNAMIC_WORKFLOWS_MAX_NODES: int = Field(default=8, gt=0)
    DYNAMIC_WORKFLOWS_MAX_DEPTH: int = Field(default=4, gt=0)
    DYNAMIC_WORKFLOWS_MAX_INSTRUCTION_CHARS: int = Field(default=4_000, gt=0)
    DYNAMIC_WORKFLOWS_MAX_DEPENDENCY_INPUT_CHARS: int = Field(default=40_000, gt=0)
    DYNAMIC_WORKFLOWS_MAX_PARALLELISM: int = Field(default=4, gt=0)
    DYNAMIC_WORKFLOWS_MAX_PLANNING_ATTEMPTS: int = Field(default=2, gt=0)
    DYNAMIC_WORKFLOWS_MAX_RUNTIME_SECONDS: int = Field(default=900, gt=0)

    # Extended Thinking Configuration (master off = no Anthropic/LiteLLM thinking).
    THINKING_MODE_ENABLED: bool = False
    # Budget for agents that still use extended thinking (output-priced).
    THINKING_BUDGET_TOKENS: int = 2000
    # When True, LiteLLM-backed standard agents inject Anthropic-style thinking.
    THINKING_LITELLM_ENABLED: bool = False
    # Direct-Anthropic agents: orchestrator vs discovery (cost vs quality trade-off).
    THINKING_ANTHROPIC_ORCHESTRATOR_ENABLED: bool = False
    THINKING_ANTHROPIC_DISCOVERY_ENABLED: bool = False

    # Log estimated USD per LLM turn (shared callback on standard agents).
    LLM_COST_TRACKING_ENABLED: bool = True

    # Anthropic / LiteLLM prompt caching (beta header + injection points on proxy).
    # Defaults on; set ANTHROPIC_PROMPT_CACHE_ENABLED / LITELLM_ANTHROPIC_PROMPT_CACHE_ENABLED
    # to false if your gateway does not support them.
    ANTHROPIC_PROMPT_CACHE_ENABLED: bool = True
    LITELLM_ANTHROPIC_PROMPT_CACHE_ENABLED: bool = True

    # Per-attempt timeout (seconds) for LLM completions routed through the
    # LiteLLM proxy (agent turns and auxiliary calls: context summarization,
    # session naming). Without this a stalled/slow gateway response hangs the
    # whole agent turn indefinitely (no upstream cancellation), which surfaces
    # as the downstream slack-bot ReadTimeout. Set <= 0 to disable the bound.
    LLM_REQUEST_TIMEOUT_SECONDS: float = 300
    # Number of automatic retries LiteLLM performs on a failed/timed-out
    # completion before surfacing the error. Keep small so a persistently slow
    # gateway fails fast instead of multiplying the timeout. Set < 0 to leave
    # LiteLLM's own default untouched.
    LLM_NUM_RETRIES: int = 2

    # Optional: comma-separated auth names from AGENT_NAME_MAP values to show in
    # Slack orchestrator "Your Team" when set; empty = full team (all sub-agents).
    ORCHESTRATOR_AGENT_TEAM_FILTER: str = ""

    @property
    def orchestrator_team_filter_list(self) -> list[str]:
        """Parse ``ORCHESTRATOR_AGENT_TEAM_FILTER`` into auth-name tokens."""
        raw = self.ORCHESTRATOR_AGENT_TEAM_FILTER.strip()
        if not raw:
            return []
        return [x.strip() for x in raw.split(",") if x.strip()]

    # Slack orchestrator lazy specialists (ADK name → ``package.module:attr``).
    # Leave unset so new agents added in the default below are picked up.
    # Override via JSON only to restrict/extend the catalog.
    ORCHESTRATOR_SPECIALIST_MODULES: dict[str, str] = Field(
        default_factory=_default_orchestrator_specialist_modules
    )

    @field_validator("ORCHESTRATOR_SPECIALIST_MODULES", mode="before")
    @classmethod
    def parse_orchestrator_specialist_modules(cls, v: Any) -> dict[str, str]:
        """Parse ORCHESTRATOR_SPECIALIST_MODULES from JSON or use the default catalog."""
        if isinstance(v, dict):
            return v or _default_orchestrator_specialist_modules()
        if isinstance(v, str):
            if not v.strip():
                return _default_orchestrator_specialist_modules()
            try:
                parsed = json.loads(v)
            except json.JSONDecodeError as e:
                raise ValueError(
                    f"Invalid JSON in ORCHESTRATOR_SPECIALIST_MODULES: {e}"
                ) from e
            if not isinstance(parsed, dict):
                raise ValueError(
                    "ORCHESTRATOR_SPECIALIST_MODULES must be a JSON object"
                )
            return parsed or _default_orchestrator_specialist_modules()
        return _default_orchestrator_specialist_modules()

    # Metadata-only specialist catalog search (search_agent_capabilities).
    AGENT_CAPABILITY_SEARCH_MAX_QUERY_CHARS: int = Field(default=500, ge=1)
    AGENT_CAPABILITY_SEARCH_DEFAULT_MAX_RESULTS: int = Field(default=5, ge=1)
    AGENT_CAPABILITY_SEARCH_HARD_CAP_MAX_RESULTS: int = Field(default=10, ge=1)
    AGENT_CAPABILITY_SEARCH_MIN_TOKEN_LEN: int = Field(default=2, ge=1)

    # Context Management
    # Summarization trigger threshold for ContextSummarizationPlugin / context
    # manager. Effective limit is 90% of this value. Investigation runs with
    # heavy tool output (Datadog/Xano/dashboard dumps) overflowed the old 50k
    # ceiling repeatedly and spent most of the turn re-summarizing instead of
    # finishing. Raise high enough for multi-step incident work while still
    # leaving headroom under Claude Sonnet's ~200k context window.
    MAX_CONTEXT_TOKENS: int = 150_000
    MAX_TOKEN_LENGTH: int = 100000
    MAX_LINES_LIMIT: int = 500
    CONTEXT_SUMMARIZATION_MODEL: str = "grok-4.6"
    CONTEXT_SUMMARIZATION_TEMPERATURE: float = 0.0
    # Number of most-recent messages to keep verbatim after summarization
    CONTEXT_SUMMARY_PRESERVE_RECENT_MESSAGES: int = 4
    # Max new tokens for summarization / compression LLM calls (``context_manager``,
    # ``discovery_agent.callbacks.context_compression``, business_read_only continuation).
    CONTEXT_SUMMARIZATION_MAX_TOKENS: int = 32768
    CONTEXT_SUMMARIZATION_MAX_TOKENS_GOAL: int = 4096
    CONTEXT_SUMMARIZATION_MAX_TOKENS_STEPS: int = 8192
    CONTEXT_SUMMARIZATION_MAX_TOKENS_GOAL_DETECT: int = 32
    # Per-attempt timeout (seconds) for context-summarization LLM calls. The
    # shared auxiliary default (120s) was too tight for large overflow
    # transcripts — production calls ran >360s through LiteLLM's internal
    # retries, failed, and dropped the run onto the lossy goal-steps fallback.
    CONTEXT_SUMMARIZATION_TIMEOUT: float = 120.0
    # Zero extra retries: a second 120s hang was spending the turn re-summarizing.
    CONTEXT_SUMMARIZATION_TIMEOUT_RETRIES: int = 0
    # Character threshold above which the user's goal is LLM-summarized before pinning
    GOAL_SUMMARIZE_THRESHOLD: int = 2000

    # --- Context budget (see src/config/context_budget.py) ---------------
    # Per-model hard context windows, keyed by bare model id, e.g.
    # {"claude-sonnet-5": 1000000}. Merged over the built-in table in
    # ``src.config.context_budget`` so a newly released model can be taught its
    # window without a code change. A window set too HIGH here reintroduces the
    # unrecoverable provider 400 the budget guard exists to prevent.
    MODEL_CONTEXT_WINDOWS: dict[str, int] = Field(default_factory=dict)
    # Headroom subtracted from every model window on top of the reserved output
    # tokens. Absorbs the gap between our tiktoken estimate and the provider's
    # true count, plus request framing we never see (cache-control blocks,
    # tool-choice, system wrappers). Raise if 400s still appear at the ceiling.
    CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS: int = 32_000
    # xAI Grok doubles input/cache/output for the whole request once prompt
    # tokens reach this threshold (currently 200k on grok-4.5/4.6).  The budget
    # guard stays strictly below it.  Set 0 to disable.
    GROK_SHORT_CONTEXT_MAX_PROMPT_TOKENS: int = Field(default=200_000, ge=0)

    @field_validator("MODEL_CONTEXT_WINDOWS", mode="before")
    @classmethod
    def _parse_model_context_windows(cls, v: Any) -> Any:  # noqa: ANN401
        """Accept a JSON object string so the value can come from an env var."""
        if isinstance(v, str):
            if not v.strip():
                return {}
            try:
                parsed = json.loads(v)
            except json.JSONDecodeError as e:
                raise ValueError(f"Invalid JSON in MODEL_CONTEXT_WINDOWS: {e}") from e
            if not isinstance(parsed, dict):
                raise ValueError("MODEL_CONTEXT_WINDOWS must be a JSON object")
            return parsed
        return v

    # Session Name Generator Configuration
    SESSION_NAME_GENERATOR_MODEL: str = "code-junkie"

    # ===================================
    # GitHub Configuration
    # ===================================
    # GitHub App — installation tokens for API/git HTTPS and webhook HMAC.
    # See docs/core_automation/github-app-setup-guide.md and
    # src/utils/github_app_auth.py. GitHub Actions secrets cannot start with
    # GITHUB_; use CONDUCTOR_GITHUB_APP_* there. GITHUB_APP_* is accepted
    # as an env alias.
    CONDUCTOR_GITHUB_APP_ID: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "CONDUCTOR_GITHUB_APP_ID",
            "GITHUB_APP_ID",
            "GITHUB_APP_CLIENT_ID",
        ),
    )
    CONDUCTOR_GITHUB_APP_PRIVATE_KEY: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "CONDUCTOR_GITHUB_APP_PRIVATE_KEY",
            "GITHUB_APP_PRIVATE_KEY",
        ),
    )
    GITHUB_APP_INSTALLATIONS: str | None = None
    # Changed FOR API GATEWAY AGENT
    GITHUB_ORG: str = ""  # Your GitHub organization
    GITHUB_USERNAME: str = ""  # GitHub bot username
    GIT_USER_EMAIL: str = ""  # Git author email
    # Supabase Storage bucket used by upload_screenshot_to_github to host
    # screenshots that are embedded as images in GitHub issues.  The bucket
    # is created automatically as a public bucket on first use if it does not
    # already exist.
    DISCOVERY_SCREENSHOTS_BUCKET: str = "screenshots"
    # Private Supabase Storage bucket (CORE_AUTOMATION project) for agent-authored
    # canvases. Created automatically on first use. The bucket stays private.
    AGENT_HTML_BUCKET: str = "agent-html"
    # Optional base URL for shareable canvas and conversation links.
    # This repository does not ship a viewer. Leave empty to omit those links.
    DASHBOARD_URL: str = ""
    # Sub-agent that turns a description into a styled HTML page (Asana design
    # system). Exposed to agents that include the ``design_and_publish_html`` tool.
    HTML_DESIGNER_MODEL: str = os.getenv("HTML_DESIGNER_MODEL", "code-junkie")
    HTML_DESIGNER_TEMPERATURE: float = float(
        os.getenv("HTML_DESIGNER_TEMPERATURE", "0.3")
    )
    BUSINESS_RULES_GITHUB_REPOSITORY: str = "business-rules"
    BUSINESS_RULES_STAGING_BRANCH: str = "conductor-staging"
    BUSINESS_RULES_PRODUCTION_BRANCH: str = "conductor-production"
    API_BUILDER_GITHUB_REPOSITORY: str = ""
    API_BUILDER_SYNC_BRANCHES: str = (
        ""  # Comma-separated list of database environment branches
    )
    ALLOWED_GITHUB_ORGS: str = ""  # Comma-separated list of allowed GitHub orgs
    # Discovery agent — web app (public pages, Playwright/E2E)
    QUALITY_AUTOMATION_REPO: str = ""  # Repo for quality automation workflows
    # Background sync of quality-automation skills/ into a local mirror (non-blocking).
    QA_SKILLS_SYNC_ENABLED: bool = False
    QA_SKILLS_SYNC_INTERVAL_SECONDS: int = 300
    QA_SKILLS_SYNC_REPO: str = ""  # Repo to sync QA skills from
    QA_SKILLS_SYNC_BRANCH: str = "main"
    QA_SKILLS_SYNC_PATH: str = "/tmp/quality-automation-skills-mirror"  # nosec B108
    DISCOVERY_STAGING_BASE_URL: str | None = None
    DISCOVERY_PRODUCTION_BASE_URL: str | None = None
    DISCOVERY_BUG_REPORT_REPO: str = ""  # Repo where bugs are filed
    DISCOVERY_APP_FIX_REPO: str = ""  # Repo for app fix PRs
    DISCOVERY_AUTO_FIX_ENABLED: bool = True
    DISCOVERY_AUTO_FIX_ALLOWED_REPOS: str = ""
    DISCOVERY_AUTO_FIX_HUB_REPO: str = ""  # Hub repo for auto-fix workflows
    # Comma-separated owner/repo allowlist for discovery GitHub Actions tools
    # (list/trigger/wait). Includes auto-fix hub, end-to-end, and mobile app repos.
    DISCOVERY_GITHUB_ACTIONS_ALLOWED_REPOS: str = (
        ""  # Comma-separated list of repos allowed for discovery agent
    )

    @property
    def GITHUB_APP_ID(self) -> str | None:
        """Alias for ``CONDUCTOR_GITHUB_APP_ID`` (``src/utils/github_app_auth``)."""
        return self.CONDUCTOR_GITHUB_APP_ID

    @property
    def GITHUB_APP_PRIVATE_KEY(self) -> str | None:
        """Alias for ``CONDUCTOR_GITHUB_APP_PRIVATE_KEY`` (``src/utils/github_app_auth``)."""
        return self.CONDUCTOR_GITHUB_APP_PRIVATE_KEY

    # ===================================
    # Supabase Configuration
    # ===================================
    SUPABASE_URL: str = ""
    SUPABASE_API_KEY: str | None = None
    # LOW-5: Deprecated — prefer service-role API key auth (SUPABASE_API_KEY)
    # over email/password auth which is weaker and may be removed in a future version.
    SUPABASE_EMAIL: str | None = None
    SUPABASE_PASSWORD: str | None = None

    # Conductor Supabase (sessions, knowledge bases, artifacts)
    CORE_AUTOMATION_SUPABASE_URL: str = ""
    CORE_AUTOMATION_SUPABASE_API_KEY: str | None = None

    # Supabase Retry Configuration
    # Max attempts for transient server/network errors (5xx, OSError) in table-CRUD helpers
    SUPABASE_MAX_RETRIES: int = 3
    # Base delay (seconds) for exponential backoff on transient errors (actual delay adds jitter)
    SUPABASE_BACKOFF_BASE: float = 2.0
    # HTTP status codes treated as transient and worth retrying (bot_logger httpx calls)
    SUPABASE_RETRYABLE_STATUS_CODES: list[int] = [429, 502, 503, 504]
    # Max attempts for append_event (covers both CAS conflicts and transient server errors)
    SUPABASE_APPEND_EVENT_MAX_RETRIES: int = 5
    # Base delay (seconds) for append_event CAS-conflict retries (kept short; concurrency races)
    SUPABASE_APPEND_EVENT_CAS_BACKOFF_BASE: float = 0.1
    # Per-request HTTP timeout (seconds) for the postgrest httpx client used by
    # SupabaseSessionService.  postgrest-py's default (5s) is too tight under load
    # and frequently triggers httpx.ReadTimeout on append_event; retries will still
    # kick in on timeout, but a saner default reduces spurious retries.
    SUPABASE_HTTP_TIMEOUT: float = 30.0

    # ===================================
    # ADK Storage Schema & Long-Term Memory (conversation-history Supabase)
    # ===================================
    # Sentinel for the global app-level row in storage_app_states (composite PK).
    STORAGE_GLOBAL_APP_USER_EMAIL: str = ""
    # Discovery agent credential/procedure store (always targets this app_name row).
    DISCOVERY_AGENT_MEMORY_APP_NAME: str = "discovery_agent"
    DISCOVERY_AGENT_CREDENTIALS_STATE_KEY: str = "_credentials"
    DISCOVERY_AGENT_PROCEDURES_STATE_KEY: str = "_procedures"
    # Supabase-backed ADK memory service (SupabaseMemoryService).
    ADK_MEMORY_SERVICE_SCHEME: str = "supabase"
    ADK_MEMORY_SERVICE_ENABLED: bool = True
    # Default URI for local `adk web --memory_service_uri=...` (scheme from ADK_MEMORY_SERVICE_SCHEME).
    ADK_MEMORY_SERVICE_URI: str = "supabase://"
    # Default SQLite DB path when using patched-sqlite:// without an explicit path.
    ADK_SQLITE_SESSION_DB_PATH: str = ".adk/session.db"
    # Embedding-based semantic search for load_memory (Core Brain pattern; migration 006).
    # Set ADK_MEMORY_EMBEDDING_ENABLED=false to use keyword fallback only.
    ADK_MEMORY_EMBEDDING_ENABLED: bool = True
    ADK_MEMORY_EMBEDDING_MODEL: str = "text-embedding-3-large"
    ADK_MEMORY_EMBEDDING_DIMS: int = 1536
    ADK_MEMORY_EMBEDDING_BATCH_SIZE: int = 50
    # Per-request HTTP timeout (seconds) for LiteLLM embedding calls in embed_texts.
    ADK_MEMORY_EMBEDDING_TIMEOUT: float = 30.0
    # Cosine similarity threshold for match_storage_memories RPC (0–1; higher = stricter).
    ADK_MEMORY_SEMANTIC_THRESHOLD: float = 0.3
    # Max results for semantic search and empty-query recent-memory fetch.
    ADK_MEMORY_SEARCH_LIMIT: int = 20
    # auto_inject_memories: how many recalled snippets to prepend, and how
    # much of each snippet (and of the user-turn query) to keep.
    ADK_MEMORY_SNIPPET_LIMIT: int = Field(default=8, ge=1)
    ADK_MEMORY_SNIPPET_CHARS: int = Field(default=400, ge=1)
    ADK_MEMORY_AUTO_INJECT_MIN_QUERY_CHARS: int = Field(default=8, ge=1)
    ADK_MEMORY_AUTO_INJECT_QUERY_CHARS: int = Field(default=500, ge=1)
    # Periodic reconciler: re-indexes sessions whose background memory save was
    # lost (SIGKILL/OOM between turn end and save completion). Zero per-turn
    # latency; heals the gap every ADK_MEMORY_RECONCILE_INTERVAL_SECONDS.
    ADK_MEMORY_RECONCILE_ENABLED: bool = True
    ADK_MEMORY_RECONCILE_INTERVAL_SECONDS: float = 300.0
    ADK_MEMORY_RECONCILE_LOOKBACK_HOURS: float = 24.0
    ADK_MEMORY_RECONCILE_BATCH_SIZE: int = 100
    # Hybrid FTS + semantic RRF weights (ADK memory and Core Brain search RPCs).
    HYBRID_SEARCH_RRF_K: int = 50
    HYBRID_SEARCH_FTS_WEIGHT: float = 1.0
    HYBRID_SEARCH_SEMANTIC_WEIGHT: float = 1.0

    # ===================================
    # Core Brain (Slack channel archive + general Q&A)
    # ===================================
    # JSON list of Slack channels to archive (one or many). Each object requires "id";
    # optional "name" is a display label for prompts. Example:
    # [{"id":"C01234567","name":"#eng"},{"id":"C08999012","name":"#incidents"}]
    # Leave empty or "[]" to disable Core Brain archive sync.
    CORE_BRAIN_CHANNELS: str = ""
    CORE_BRAIN_MESSAGES_TABLE: str = "core_brain_slack_messages"
    CORE_BRAIN_SYNC_POINTER_TABLE: str = "core_brain_sync_pointer"
    CORE_BRAIN_POLL_INTERVAL_SECONDS: int = 5
    CORE_BRAIN_INITIAL_LOOKBACK_SECONDS: int = 7776000  # 90 days
    CORE_BRAIN_SYNC_PAGE_SIZE: int = 200
    CORE_BRAIN_SYNC_MAX_PAGES_PER_RUN: int = 50
    # Max messages loaded per Slack thread when expanding query_core_brain_messages hits.
    CORE_BRAIN_THREAD_CONTEXT_MAX_MESSAGES: int = 80
    # Coalesce rapid Slack events before calling Slack history API (0 = fire immediately per event).
    CORE_BRAIN_EVENT_SYNC_DEBOUNCE_SECONDS: float = 2.0
    # Embedding generation for semantic search via LiteLLM.
    # Set CORE_BRAIN_EMBEDDING_ENABLED=false to skip embedding flush (lexical fallback only).
    CORE_BRAIN_EMBEDDING_ENABLED: bool = True
    # LiteLLM model string for embedding (must match the vector column dimension in the DB).
    CORE_BRAIN_EMBEDDING_MODEL: str = "text-embedding-3-large"
    # Output dimension requested from the model (must be ≤ 2000 for pgvector HNSW indexes).
    # text-embedding-3-large supports Matryoshka dimension reduction; 1536 gives better
    # quality than text-embedding-3-small at the same storage cost.
    CORE_BRAIN_EMBEDDING_DIMS: int = 1536
    # Number of messages embedded per API call during the background flush.
    CORE_BRAIN_EMBEDDING_BATCH_SIZE: int = 50
    # Cosine similarity threshold for match_core_brain_messages RPC (0–1; higher = stricter).
    CORE_BRAIN_SEMANTIC_THRESHOLD: float = 0.3
    # When true, each sync also fetches replies for any thread whose latest_reply is newer
    # than the sync pointer — catches new replies on old threads missed by conversations.history.
    CORE_BRAIN_SYNC_THREAD_REPLIES: bool = True
    # Minimum spacing between Core Brain Slack Web API calls (seconds). Archive sync shares
    # SLACK_BOT_TOKEN with the Slack Bolt app; bursty history/replies calls can hit Slack rate
    # limits and delay the bot. Set to 0 to disable pacing.
    CORE_BRAIN_SLACK_API_MIN_INTERVAL_SECONDS: float = 3600.0

    # ===================================
    # Monitoring & Observability
    # ===================================
    LANGFUSE_PUBLIC_KEY: str | None = None
    LANGFUSE_SECRET_KEY: str | None = None
    LANGFUSE_BASE_URL: str = "https://cloud.langfuse.com"  # Langfuse instance URL
    ENABLE_LANGFUSE: bool = False
    # Bound the one-time startup auth check so a slow/unreachable Langfuse
    # endpoint can't stall pod readiness (telemetry is skipped on timeout).
    LANGFUSE_AUTH_CHECK_TIMEOUT_SECONDS: float = 5.0
    # Batch-export tuning applied via env ``setdefault`` before the Langfuse
    # client is created — an explicit env var always wins. Bounds how many
    # spans (and how much prompt/completion payload) sit in memory waiting to
    # export, and how long a single export HTTP call may take.
    LANGFUSE_FLUSH_AT: int = 100
    LANGFUSE_FLUSH_INTERVAL_SECONDS: float = 5.0
    LANGFUSE_EXPORT_TIMEOUT_SECONDS: int = 10
    # Drop heavy prompt/completion message attributes from ADK spans. Large
    # contexts make attribute serialization the biggest agent-side Langfuse
    # cost (CPU per turn + queue memory); enable when that matters more than
    # trace fidelity. Counts/headers remain on the spans.
    LANGFUSE_HIDE_INPUT_MESSAGES: bool = False
    LANGFUSE_HIDE_OUTPUT_MESSAGES: bool = False
    # Trace direct (non-ADK) LiteLLM calls agent-side as metadata-only
    # generations. These calls skip proxy-side Langfuse logging via `no-log`
    # (the production timeout source), so without this they are invisible in
    # Langfuse. Spans carry model/origin/payload-size/token counts only —
    # never prompt or completion text — so the large-payload cost that
    # motivated `no-log` does not come back.
    LANGFUSE_TRACE_LITELLM_CALLS: bool = True
    # On graceful shutdown, flush queued spans with this bound so the last
    # batch isn't lost during deploys (0 disables the flush).
    LANGFUSE_SHUTDOWN_FLUSH_TIMEOUT_SECONDS: float = 5.0

    # ===================================
    # Bot Configuration
    # ===================================
    BOT_ID: str = "conductor"
    # Slack @mention handle shown in user-facing copy (must match bot display name in CONDUCTOR_APP_MANIFEST.json).
    BOT_SLACK_HANDLE: str = "@Conductor"
    BOT_ENVIRONMENT: str = "development"

    # ===================================
    # Server Configuration
    # ===================================
    HOST: str = "0.0.0.0"  # nosec
    PORT: int = 8000
    ENVIRONMENT: str = "development"
    LOG_LEVEL: str = "INFO"
    CORS_ORIGINS: str = ""  # Empty = deny all cross-origin requests by default; set explicitly in production

    # ===================================
    # Interpreter Sandboxing
    # ===================================
    # Wrap interpreted scripts (python, node) with a sandbox when one of the
    # following values is set.  Requires the chosen tool to be installed on the
    # host / container.
    #   "firejail"  — use firejail (Linux; lightweight, no root needed).
    #   "nsjail"    — use nsjail (Linux; stricter, requires install).
    #   ""          — disabled (default); scripts still pass static analysis.
    SANDBOX_INTERPRETER: str = ""

    # ===================================
    # Per-session code executor (separate service)
    # ===================================
    # run_command forwards commands to the code-executor service over HTTP.
    # Each session gets an isolated workspace directory under
    # CODE_EXECUTOR_WORKSPACE_PATH/exec/<session_id> on the shared volume that
    # both conductor-server and code-executor mount.
    # Required; execution fails if CODE_EXECUTOR_URL is empty.
    CODE_EXECUTOR_URL: str = ""
    # Shared secret sent as X-Executor-Secret header.  Must match the value
    # set in the code-executor container's CODE_EXECUTOR_SECRET env var.
    CODE_EXECUTOR_SECRET: str = ""
    # Mount point of the shared workspace volume (same path on both containers).
    # Set to /workspace in production deployments; defaults to /tmp for local
    # dev without a dedicated volume.
    CODE_EXECUTOR_WORKSPACE_PATH: str = "/tmp"  # nosec B108 — local-dev-only default, overridden in prod
    # Idle minutes before a session workspace is reaped (last-activity = dir mtime).
    CODE_EXECUTOR_SESSION_TTL_MINUTES: int = 480
    # Ceiling for /execute subprocess timeout (seconds). Clients may request less;
    # HyperExecute / TestMu cloud runs use up to this value.
    CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS: int = 3600
    # Default /execute subprocess timeout when the command is not HyperExecute.
    CODE_EXECUTOR_DEFAULT_COMMAND_TIMEOUT_SECONDS: int = 300
    # /execute subprocess timeout for ``hyperexecute`` commands (capped by max).
    CODE_EXECUTOR_TESTMU_COMMAND_TIMEOUT_SECONDS: int = 1800
    # /execute subprocess timeout for website production builds (``npm run build``
    # and friends — capped by max). The 300s default is too tight for Next.js
    # builds (static generation across pages/locales); give them more room.
    CODE_EXECUTOR_BUILD_COMMAND_TIMEOUT_SECONDS: int = 1200

    # ===================================
    # Authorization strict-mode flag.
    # When True (the default), tool-level access checks fail *closed* when no
    # authorization context has been set — preventing accidental allow-all in
    # production if a code path forgets to call set_authorization_context.
    # Set AUTHZ_STRICT_MODE=false only in local dev or unit-test environments.
    AUTHZ_STRICT_MODE: bool = True

    # Grant every unauthenticated tool call write access to all agents. This
    # exists only for the local ``adk web`` dev UI, which has no Slack/Okta or
    # Cloudflare auth step. docker-compose sets it on the ``adk-web`` service
    # only. Never enable it on adk-server, slack-bot or any shared deployment:
    # it turns any missing authorization context into full write access.
    ADK_WEB_DEV_AUTH: bool = False

    # ===================================
    # RAG Configuration
    # ===================================
    # GoRules Documentation Paths
    GORULES_DOCS_FOLDER: str = "docs/gorules/documentations"
    GORULES_BEST_PRACTICES_FOLDER: str = "docs/gorules/best_practices"
    # When set (positive int), concatenated best-practices markdown is truncated to
    # this many characters before injection into the business_rules prompt. When
    # None, the full concatenated text is injected (no truncation).
    GORULES_BEST_PRACTICES_MAX_CHARS: int | None = None
    # BuildShip Documentation Paths
    BUILDSHIP_DOCS_FOLDER: str = "docs/buildship/documentations"
    BUILDSHIP_BEST_PRACTICES_FOLDER: str = "docs/buildship/best_practices"

    # RAG Query Settings
    RAG_SCORE_THRESHOLD: float = 0.1
    RAG_TOP_K: int = 10
    RAG_EMBEDDING_MODEL: str = "text-embedding-3-large"
    RAG_QUERY_EXPANSION_MODEL: str = "fast-cheap"
    RAG_QUERY_EXPANSION_TEMPERATURE: float = 1.0

    # ===================================
    # Business Read-Only Agent Configuration
    # ===================================
    # GoRules agent reads from Supabase (sync-business-rules Edge Function).
    BUSINESS_RULES_DB_BACKEND: str = "supabase"
    # Uses CORE_AUTOMATION_SUPABASE_URL / CORE_AUTOMATION_SUPABASE_API_KEY.
    BUSINESS_RULES_SUPABASE_TABLE: str = "business_rule_files"
    GORULES_STORAGE_SCOPE: str = "gorules"
    GORULES_ALLOWED_FILE_PREFIX: str = "rules/version1/"
    GORULES_PROJECT_ID: str = ""  # GoRules project UUID (optional)
    GO_RULES_PAT: str = (
        ""  # Personal Access Token for GoRules API (optional for slack_app)
    )

    # ===================================
    # API Builder Read-Only Agent Configuration
    # ===================================
    # Shared BuildShip workflow storage settings
    # "supabase" reads from a centrally indexed Supabase/Postgres table and
    # skips local DB rebuilds. Set BUILDSHIP_DB_BACKEND="sqlite" to use the
    # previous local SQLite behaviour.
    BUILDSHIP_DB_BACKEND: str = "supabase"
    # Uses CORE_AUTOMATION_SUPABASE_URL / CORE_AUTOMATION_SUPABASE_API_KEY.
    BUILDSHIP_SUPABASE_TABLE: str = "buildship_workflow_files"

    # BuildShip Workflow Database Settings
    BUILDSHIP_DB_BASE_PATH: str = "/tmp/buildship_workflows"  # nosec

    # BuildShip GitHub Listener Settings
    BUILDSHIP_GITHUB_OWNER: str = ""  # GitHub org containing BuildShip workflow repos
    BUILDSHIP_GITHUB_REPO: str = ""
    BUILDSHIP_WORKFLOWS_DIR_PATH: str = (
        "workflows"  # Root of repo or specific subdirectory
    )

    # BuildShip Supported Branches/Environments
    BUILDSHIP_SUPPORTED_BRANCHES: str = (
        ""  # Comma-separated DB environment branch names
    )

    @property
    def buildship_supported_branches_list(self) -> list[str]:
        """Parse comma-separated supported branches into a list."""
        if not self.BUILDSHIP_SUPPORTED_BRANCHES:
            return []
        return [
            branch.strip()
            for branch in self.BUILDSHIP_SUPPORTED_BRANCHES.split(",")
            if branch.strip()
        ]

    # ===================================
    # Cron Scheduler Configuration
    # ===================================
    # Supabase table name for persisted cron jobs.
    # Uses CORE_AUTOMATION_SUPABASE_URL / CORE_AUTOMATION_SUPABASE_API_KEY.
    CRON_JOBS_TABLE: str = "cron_jobs"

    # Maximum number of jobs returned by the list_cron_jobs tool.
    # Kept intentionally small to avoid filling the LLM context window.
    CRON_LIST_JOBS_PER_PAGE: int = 10

    # On SIGTERM the cron scheduler stops firing immediately, then adk_server
    # awaits CronSchedulerService.drain(timeout=GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS)
    # (src/shutdown.py). That bound matches uvicorn's SSE abort so a long cron
    # run cannot keep the pod Terminating. Cron is not resumed on the new pod;
    # _fire_async only advances nextRunAtMs after a run completes, so a job
    # with wakeMode=now is re-fired by _maybe_wake_now on the next pod's startup.
    # Jobs with any other wakeMode are skipped until their next scheduled fire.

    # Maps every agent ID the cron scheduler may invoke to its Python import path.
    # Format: "package.module:attribute"
    # To register a new agent, add an entry here — no changes to adk_server.py required.
    CRON_AGENT_MODULES: dict[str, str] = {
        "business_rules_agent": "business_rules.agent:root_agent",
        "business_rules_readonly_agent": "business_read_only.agent:root_agent",
        "api_builder_readonly_agent": "api_builder_read_only.agent:root_agent",
        "api_builder_agent": "api_builder.agent:root_agent",
        "code_review_agent": "code_reviewer.agent:root_agent",
        "code_reviewer_agent": "code_reviewer.agent:root_agent",
        "security_review_agent": "security_reviewer.agent:root_agent",
        "security_reviewer_agent": "security_reviewer.agent:root_agent",
        "web_quality_automation_engineer": "discovery_agent.agent:agent",
        "discovery_agent": "discovery_agent.agent:agent",
        "release_automation_agent": "release_automation_agent.agent:root_agent",
        "system_analysis_agent": "system_analysis_agent.agent:root_agent",
        "issue_to_pr_agent": "issue_to_pr_agent.agent:root_agent",
        "spec_agent": "spec_agent.agent:root_agent",
        "spec_coder_agent": "spec_coder_agent.agent:root_agent",
        "modify_pr_agent": "modify_pr_agent.agent:root_agent",
        "bughunt_agent": "bughunt_agent.agent:root_agent",
        "github_project_agent": "github_project_agent.agent:root_agent",
        "api_agent": "api_agent.agent:root_agent",
    }

    # Optional comma-separated allow-list to activate only a subset of CRON_AGENT_MODULES.
    # Leave empty (default) to activate every entry in CRON_AGENT_MODULES.
    # Override via env var, e.g.: CRON_ALLOWED_AGENT_IDS="business_rules_agent,web_quality_automation_engineer"
    CRON_ALLOWED_AGENT_IDS: str = ""

    # Comma-separated Python module prefixes that the cron scheduler is allowed to import.
    # Prevents arbitrary module loading when CRON_AGENT_MODULES is overridden via env var.
    # Extend this list (via CRON_ALLOWED_MODULE_PREFIXES env var) when adding new agent packages.
    CRON_ALLOWED_MODULE_PREFIXES: str = (
        "bughunt_agent.,"
        "business_rules.,"
        "business_read_only.,"
        "api_builder.,"
        "api_builder_read_only.,"
        "code_reviewer.,"
        "discovery_agent.,"
        "release_automation_agent.,"
        "issue_to_pr_agent.,"
        "system_analysis_agent.,"
        "security_reviewer.,"
        "spec_agent.,"
        "spec_coder_agent.,"
        "github_project_agent.,"
        "api_agent.,"
        "modify_pr_agent."
    )

    @property
    def cron_allowed_module_prefixes(self) -> frozenset[str]:
        """Return the frozenset of allowed module prefixes for cron agent loading."""
        return frozenset(
            p.strip() for p in self.CRON_ALLOWED_MODULE_PREFIXES.split(",") if p.strip()
        )

    @property
    def cron_allowed_agent_ids(self) -> list[str]:
        """Return the active agent IDs for the cron scheduler.

        Returns all keys from CRON_AGENT_MODULES when CRON_ALLOWED_AGENT_IDS is empty,
        otherwise returns the parsed allow-list.
        """
        raw = self.CRON_ALLOWED_AGENT_IDS.strip()
        if not raw:
            return list(self.CRON_AGENT_MODULES.keys())
        return [aid.strip() for aid in raw.split(",") if aid.strip()]

    # ===================================
    # Slack Bot Configuration
    # ===================================
    # Slack Tokens
    SLACK_BOT_TOKEN: str = ""
    SLACK_APP_TOKEN: str = ""

    # Phase 2 Slack agent tools (reactions read, canvases, emoji search,
    # private-channel parity). Enable ONLY after the extended OAuth scopes
    # (reactions:read, canvases:read, canvases:write, emoji:read,
    # groups:history, groups:read) have been added to the Slack app manifest,
    # the app reinstalled, and the grants verified via auth.test.
    SLACK_EXTENDED_SCOPES_ENABLED: bool = False

    # Scoped exception to the "bot never auto-joins channels" invariant
    # (see src/tools/slack_toolkit.py): auto-join newly created public
    # channels whose name starts with SLACK_AUTOJOIN_CHANNEL_PREFIX (e.g.
    # bughunt_*), via the channel_created event. Requires the channels:join
    # scope and the channel_created event subscription in the Slack app
    # manifest.
    SLACK_AUTOJOIN_ENABLED: bool = True
    SLACK_AUTOJOIN_CHANNEL_PREFIX: str = "bughunt_"

    # Feature flag for the channel-search tool (``slack_search_channels``).
    # Disabled for now: the underlying substring search over conversations.list
    # does not reliably resolve channels (e.g. bot not invited / private), so
    # exposing it causes confusing dead-ends. Re-enable once the search feature
    # is properly implemented.
    SLACK_SEARCH_CHANNELS_ENABLED: bool = False

    # ADK Configuration for Slack Bot
    DEFAULT_AGENT_IMPORT_PATHS: dict[str, str] = {
        "slack_orchestrator": "slack_orchestrator.agent:root_agent",
        "issue_to_pr_agent": "issue_to_pr_agent.agent:root_agent",
    }
    APPLICATION_MAX_MESSAGE_LENGTH: int = 20_000
    APPLICATION_MAX_IDENTIFIER_LENGTH: int = 128
    ADK_AGENT_APP_NAME: str = "slack_orchestrator"
    # Wall-clock cap for a Slack SSE run (default 24 hours). Heartbeats keep
    # the socket alive, so this is not a per-read timeout.
    SLACKBOT_TIMEOUT: float = 86400
    # Replay turns that never reached the ADK server (connect-phase transport
    # errors) into the next message of the same thread, so thread context is
    # not silently lost when the agent's session history is empty.
    SLACK_FAILED_TURN_REPLAY_ENABLED: bool = True
    # Max age of a stashed failed turn before it is dropped instead of replayed.
    SLACK_FAILED_TURN_TTL_SECONDS: float = 86400.0  # 24 hours
    # Bounds for the earlier-thread context injected on the bot's first turn in
    # a thread it did not start (see
    # ``SlackEventHandler._fetch_new_thread_context``).  Messages are dropped
    # oldest-first when either bound is exceeded so the most recent — and
    # usually most relevant — context is always kept.
    SLACK_THREAD_CONTEXT_MAX_MESSAGES: int = 50
    SLACK_THREAD_CONTEXT_MAX_CHARS: int = 12000
    ADK_STREAM_MAX_CONNECTIONS: int = 100  # Max concurrent SSE streams to ADK
    ADK_STREAM_QUEUE_TIMEOUT: float = (
        600.0  # Seconds a queued request waits for a free slot (0 = fail immediately)
    )
    # Read timeout for lightweight session-management calls (ensure_session,
    # feedback, stop, etc.). Must survive ADK-server saturation: when many SSE
    # streams are active the server event loop can starve quick DB calls well
    # past 60s, which previously surfaced as httpx.ReadTimeout to Slack users.
    ADK_SESSION_READ_TIMEOUT: float = 180.0

    # Slack Socket Mode listener pool size (slack_sdk ``concurrency``). Bolt
    # sends the envelope ack only after the listener returns, so each pool
    # worker must never be occupied by slow work; a larger pool is cheap
    # insurance against bursts of inbound events.
    SLACK_SOCKET_MODE_CONCURRENCY: int = 32
    # Worker pool that runs the *pre-run* stage of every event (reactions,
    # typing status, Okta auth, Supabase in-flight persist) after the listener
    # has already acked and returned. Sized for concurrent slow I/O, not CPU.
    SLACK_DISPATCH_MAX_WORKERS: int = 16
    # TTL for the inbound event dedupe cache. Slack re-delivers envelopes whose
    # ack arrived late (>3s); the same event identity is dropped on retry for
    # this long. Must exceed Slack's maximum retry window.
    SLACK_EVENT_DEDUPE_TTL_SECONDS: float = 600.0
    # Max seconds a single Slack Web API call may sleep honouring a 429
    # Retry-After header. Slack can ask for 30-60s+; sleeping that long on a
    # time-critical call is worse than failing fast and letting the caller
    # degrade (the run itself continues without e.g. the eyes reaction).
    SLACK_API_RATE_LIMIT_MAX_WAIT_SECONDS: float = 5.0
    # Explicit timeout for the Slack bot's durable Supabase stores (in-flight
    # turns, failed turns) on the event pickup path. Shorter than the shared
    # SUPABASE_HTTP_TIMEOUT (30s): these calls sit between the Slack ack and
    # the run submission, so a slow Supabase must stall pickup for at most a
    # few seconds before the caller degrades.
    SLACK_DURABLE_STORE_TIMEOUT_SECONDS: float = 10.0

    # Max accepted request-body size for the ADK server's /run_sse endpoint
    # (MED-4: bounds memory used by attacker-controlled payloads). Must be
    # large enough for the Slack bot's worst-case multi-modal payload:
    # SLACK_IMAGE_MAX_COUNT images compressed to
    # SLACK_IMAGE_COMPRESS_TARGET_BYTES each, base64-inlined (+~33%), plus
    # text/session overhead — currently ~5 MB worst case, so 10 MiB leaves
    # comfortable headroom while still bounding memory.
    ADK_RUN_SSE_MAX_BODY_BYTES: int = 10_485_760  # 10 MiB

    # Python GC tuning for the long-lived adk_server process. At startup
    # (end of FastAPI lifespan, after all singletons are up) gc.freeze()
    # moves the startup object graph — module imports, long-lived singletons,
    # permanent by construction — out of GC tracking so every gen-2
    # collection stops re-walking hundreds of thousands of objects that can
    # never be collected. GC_GEN0_THRESHOLD then relaxes the default gen-0
    # threshold (700 allocations) to cut GC cycle frequency on an
    # allocation-heavy async server. Both are env-tunable so the behaviour
    # can be rolled back from the ConfigMap without a rebuild.
    GC_FREEZE_ON_STARTUP: bool = True
    GC_GEN0_THRESHOLD: int = 50_000

    # Image attachment settings for multi-modal support
    SLACK_IMAGE_ALLOWED_MIME_TYPES: list[str] = [
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
    ]
    SLACK_IMAGE_MAX_SIZE_BYTES: int = 5_242_880  # 5 MB per image
    SLACK_IMAGE_MAX_COUNT: int = 5  # Max images per message
    # Bot-side compression applied to downloaded images before they are
    # base64-inlined into the /run_sse payload. Raw 5 MB images would inflate
    # to ~6.7 MB of base64 and blow past ADK_RUN_SSE_MAX_BODY_BYTES (HTTP 413),
    # so anything above the target is downscaled/re-encoded to JPEG first.
    # 1568 px matches the model-side cap (context_manager downscales images to
    # ~1.15 MP for the model anyway), so no usable detail is lost.
    SLACK_IMAGE_COMPRESS_MAX_DIMENSION_PX: int = 1568
    SLACK_IMAGE_COMPRESS_TARGET_BYTES: int = 700_000

    # Text file attachment settings (any readable text-based file)
    SLACK_TEXT_FILE_ALLOWED_MIME_TYPES: list[str] = [
        "text/plain",
        "text/markdown",
        "text/x-markdown",
        "text/html",
        "text/csv",
        "text/xml",
        "text/yaml",
        "text/javascript",
        "text/x-python",
        "text/x-sh",
        "application/json",
        "application/xml",
        "application/x-yaml",
        "application/javascript",
        "application/x-python",
        "application/pdf",
    ]
    SLACK_TEXT_FILE_ALLOWED_FILETYPES: list[str] = [
        "md",
        "text",
        "python",
        "javascript",
        "typescript",
        "go",
        "ruby",
        "java",
        "c",
        "cpp",
        "cs",
        "php",
        "rust",
        "swift",
        "kotlin",
        "shell",
        "sql",
        "json",
        "yaml",
        "toml",
        "xml",
        "html",
        "css",
        "csv",
        "log",
        "pdf",
    ]
    SLACK_TEXT_FILE_MAX_COUNT: int = 3  # Max text files per message

    # Large-file staging via Supabase Storage.
    # Files whose size falls between SLACK_LARGE_FILE_THRESHOLD_BYTES and
    # SLACK_LARGE_FILE_MAX_SIZE_BYTES are uploaded to the private
    # SLACK_UPLOAD_BUCKET instead of being injected directly into context.
    # Files above SLACK_LARGE_FILE_MAX_SIZE_BYTES are rejected.
    SLACK_LARGE_FILE_THRESHOLD_BYTES: int = 51_200  # 50 KB
    SLACK_LARGE_FILE_MAX_SIZE_BYTES: int = 52_428_800  # 50 MB
    SLACK_UPLOAD_BUCKET: str = "slack-uploads"  # private Supabase Storage bucket
    SLACK_UPLOAD_CACHE_DIR: str = "/tmp/slack-uploads-cache"  # nosec B108 — ADK-server-local cache
    # Inline ``post_file_to_slack(content=…)`` must stay small: larger CSVs blow
    # the model output budget mid tool-call. Over these limits, agents must
    # ``write_file`` under /tmp and use ``file_path`` instead.
    POST_FILE_TO_SLACK_MAX_INLINE_CHARS: int = 8_000
    POST_FILE_TO_SLACK_MAX_INLINE_LINES: int = 100

    # PDF extraction settings
    SLACK_PDF_MAX_SIZE_BYTES: int = (
        52_428_800  # 50 MB — matches SLACK_LARGE_FILE_MAX_SIZE_BYTES
    )
    # Inline-vs-stage threshold for PDF images (not a drop cap).
    # At or below this count, images are base64-inlined into the agent request;
    # above it, every image is staged in Supabase and fetched on demand via
    # get_pdf_image. No image is ever discarded either way.
    SLACK_PDF_MAX_IMAGES: int = 10
    # Staging is a synchronous HTTP upload per image; a PDF with hundreds of
    # images would otherwise block the whole pipeline for minutes. Uploads
    # run concurrently up to this many workers instead of one at a time.
    SLACK_PDF_IMAGE_STAGE_CONCURRENCY: int = 10

    # Slack Status Indicator Configuration
    SLACK_STATUS_ENABLED: bool = True  # Enable native Slack typing indicator
    SLACK_STATUS_MESSAGE: str = (
        "is generating response..."  # Status text shown in thread
    )

    # Slash command that shows the Conductor usage guide (must match the Slack app manifest).
    SLACK_HELP_COMMAND: str = "/conductor-help"

    # URL linked from the Conductor App Home "Request access" button.
    # Set to an empty string to hide the button entirely.
    SLACK_ACCESS_REQUEST_URL: str = ""

    # Setup guide for automatic PR reviews via the shared GitHub workflow (default branch: master).
    CODE_REVIEW_AUTOMATION_DOCS_URL: str = ""  # URL to your code review docs (e.g. https://your-docs.example.com/code-review)

    # Setup guide for automatic security reviews via the shared GitHub workflow.
    SECURITY_REVIEW_AUTOMATION_DOCS_URL: str = ""  # URL to your security review docs (e.g. https://your-docs.example.com/security-review)

    @field_validator("SLACK_HELP_COMMAND")
    @classmethod
    def validate_slack_help_command(cls, v: str) -> str:
        """Slash commands must start with ``/``."""
        v = v.strip()
        if not v.startswith("/"):
            raise ValueError("SLACK_HELP_COMMAND must start with /")
        return v

    @field_validator("SLACK_ACCESS_REQUEST_URL")
    @classmethod
    def validate_access_request_url(cls, v: str) -> str:
        """Accept empty string (hides the button) or any https:// URL."""
        if v and not v.startswith("https://"):
            raise ValueError(
                "SLACK_ACCESS_REQUEST_URL must start with https:// (or be empty to hide the button)"
            )
        return v

    @field_validator("CODE_REVIEW_AUTOMATION_DOCS_URL")
    @classmethod
    def validate_code_review_automation_docs_url(cls, v: str) -> str:
        """Accept empty string (hides the link) or any https:// URL."""
        if v and not v.startswith("https://"):
            raise ValueError(
                "CODE_REVIEW_AUTOMATION_DOCS_URL must start with https:// "
                "(or be empty to hide the link)"
            )
        return v

    @field_validator("SECURITY_REVIEW_AUTOMATION_DOCS_URL")
    @classmethod
    def validate_security_review_automation_docs_url(cls, v: str) -> str:
        """Accept empty string (hides the link) or any https:// URL."""
        if v and not v.startswith("https://"):
            raise ValueError(
                "SECURITY_REVIEW_AUTOMATION_DOCS_URL must start with https:// "
                "(or be empty to hide the link)"
            )
        return v

    # Built-in Slack user authorization — the default, no identity provider.
    # Comma-separated email addresses (matched case-insensitively against the
    # email on the user's Slack profile). Write users reach every agent; read
    # users reach only the read-only agents. Anyone else may only submit an
    # access request. Ignored when Okta is configured.
    CONDUCTOR_WRITE_USERS: str = ""
    CONDUCTOR_READ_USERS: str = ""

    # Optional Okta integration for Slack bot authorization (replaces the
    # built-in user lists when OKTA_DOMAIN and OKTA_API_TOKEN are set).
    OKTA_DOMAIN: str = ""  # e.g., https://your-domain.okta.com
    OKTA_API_TOKEN: str = ""  # Okta API token for authorization checks
    OKTA_READ_GROUP: str = "conductor read"  # Okta group name for read-only access
    OKTA_WRITE_GROUP: str = "conductor write"  # Okta group name for full access
    # Agents read-level users can reach (built-in lists and Okta alike).
    OKTA_READ_ONLY_AGENTS: str = Field(
        default="business_read_only,api_builder_readonly,api_agent,slack_orchestrator",
        validation_alias=AliasChoices(
            "CONDUCTOR_READ_ONLY_AGENTS", "OKTA_READ_ONLY_AGENTS"
        ),
    )

    @field_validator("OKTA_DOMAIN")
    @classmethod
    def validate_okta_domain(cls, v: str) -> str:
        """Validate OKTA_DOMAIN is an HTTPS URL."""
        if v and not v.startswith("https://"):
            raise ValueError("OKTA_DOMAIN must be an HTTPS URL")
        return v.rstrip("/")

    # Okta Rate Limiting Configuration
    OKTA_RATE_LIMIT_MAX_REQUESTS: int = 20  # Maximum requests per user per window
    OKTA_RATE_LIMIT_WINDOW: int = 60  # Rate limit window in seconds

    # Okta Authorization Timeout Configuration
    OKTA_AUTHORIZATION_TIMEOUT: float = (
        10.0  # Timeout for Okta authorization checks in seconds
    )

    # Slack Bot Authorization Data Security
    SLACK_AUTH_SECRET_KEY: str = ""  # Secret key for signing authorization data (HMAC)
    SLACK_AUTH_DATA_TTL: int = (
        300  # Time-to-live for auth data in seconds (default: 5 minutes)
    )

    # Shared secret for internal service-to-service calls from the Slack bot to the
    # ADK server (e.g. session creation). Both services must have the same value set.
    # Leave empty to disable internal token auth (not recommended in production).
    ADK_INTERNAL_SERVICE_TOKEN: str = ""

    # Cloudflare Access JWT validation
    # CF_ACCESS_TEAM_DOMAIN: e.g. https://yourteam.cloudflareaccess.com
    # CF_ACCESS_AUDIENCE_TAG: the application audience tag from Cloudflare Access
    CF_ACCESS_TEAM_DOMAIN: str = ""
    CF_ACCESS_AUDIENCE_TAG: str = ""

    @model_validator(mode="after")
    def validate_cloudflare_access_pair(self) -> "Settings":
        """Refuse a team domain without an audience tag.

        PyJWT skips audience verification entirely when ``audience`` is falsy.
        With a team domain configured and the tag blank, every JWT the
        Cloudflare Access account issues validates here — including one minted
        for an unrelated, less-privileged application in the same tenant — so
        every ``auth_only`` path would accept it. Fail at startup instead.
        """
        if (
            self.CF_ACCESS_TEAM_DOMAIN.strip()
            and not self.CF_ACCESS_AUDIENCE_TAG.strip()
        ):
            raise ValueError(
                "CF_ACCESS_AUDIENCE_TAG must be set when CF_ACCESS_TEAM_DOMAIN is "
                "configured: without it the JWT audience claim is not verified and "
                "any token from the Cloudflare Access account is accepted."
            )
        return self

    # LOW-1: Cleared real bot IDs — set SLACK_BOTS_USER_ID via env var.
    # Comma-separated list of Slack bot user IDs that are directly authorized with full write access
    # e.g. "B0000000015,B0000000014"
    SLACK_BOTS_USER_ID: str = ""

    # Per-bot authorization scopes (JSON).
    # Maps each bot/workflow ID to its permitted agents and access level.
    # Any bot in SLACK_BOTS_USER_ID that does NOT have an entry here falls back
    # to the default scope defined below.
    # Format: {"<bot_id>": {"allowed_agents": ["agent1", "agent2"], "access_level": "write"}}
    # LOW-1: Cleared real bot IDs — set SLACK_BOTS_SCOPES via env var (JSON string).
    SLACK_BOTS_SCOPES: dict[str, dict] = {}

    @field_validator("SLACK_BOTS_SCOPES", mode="before")
    @classmethod
    def parse_slack_bots_scopes(cls, v: Any) -> dict[str, dict]:
        """Parse SLACK_BOTS_SCOPES from a JSON string."""
        if isinstance(v, dict):
            return v
        if isinstance(v, str) and v:
            try:
                parsed = json.loads(v)
                if not isinstance(parsed, dict):
                    raise ValueError("SLACK_BOTS_SCOPES must be a JSON object")
                return parsed
            except json.JSONDecodeError as e:
                raise ValueError(f"Invalid JSON in SLACK_BOTS_SCOPES: {e}") from e
        return {}

    # Default scope for whitelisted bots that are NOT listed in SLACK_BOTS_SCOPES.
    SLACK_BOTS_DEFAULT_ALLOWED_AGENTS: str = "release_automation"
    SLACK_BOTS_DEFAULT_ACCESS_LEVEL: str = "write"

    # LOW-1: Cleared real channel/user IDs — set via env var.
    # Comma-separated channel IDs that trigger the announce_release_v2 flow.
    SLACK_ANNOUNCE_RELEASE_V2_CHANNEL_ID: str = ""
    # LOW-1: Cleared real workflow/bot IDs — set via env var.
    # Comma-separated Slack workflow or bot user IDs allowed to post release notifications.
    SLACK_ANNOUNCE_RELEASE_V2_USER_IDS: str = ""

    # Conductor access request workflow (approval-gated post to announce channel).
    SLACK_ANNOUNCE_ACCESS_REQUEST_CHANNEL_ID: str = ""
    ACCESS_REQUEST_APPROVER_USER_IDS: str = ""
    ACCESS_REQUEST_IAM_MENTIONS: str = ""  # mrkdwn: <!subteam^S...> and/or <@U...>
    ACCESS_REQUEST_STUCK_APPROVED_MINUTES: int = 5

    # Proactive channel watch: classify new messages in listed channels (comma-separated IDs).
    SLACK_PROACTIVE_WATCH_CHANNEL_IDS: str = ""
    SLACK_PROACTIVE_CLASSIFY_ENABLED: bool = False
    SLACK_PROACTIVE_CONFIDENCE_THRESHOLD: float = 0.75

    # Agent name mapping for authorization (ADK names → Okta auth names).
    # Default is derived from AGENT_REGISTRY so new agents are not omitted.
    AGENT_NAME_MAP: dict[str, str] = Field(
        default_factory=lambda: __import__(
            "src.config.agent_registry",
            fromlist=["build_agent_name_map"],
        ).build_agent_name_map()
    )

    @field_validator("AGENT_NAME_MAP", mode="before")
    @classmethod
    def parse_agent_name_map(cls, v: Any) -> dict[str, str]:
        """Parse AGENT_NAME_MAP from JSON string, handling common JSON issues.

        Args:
            v: The raw value from environment variable

        Returns:
            Dictionary mapping agent names to authorization names

        """
        from src.config.agent_registry import build_agent_name_map

        # If it's already a dict (from dict initialization), return as is
        if isinstance(v, dict):
            return v or build_agent_name_map()

        # If it's a string, try to parse as JSON
        if isinstance(v, str):
            if not v.strip():
                return build_agent_name_map()
            # Clean up common JSON issues: trailing commas
            import re

            # Remove trailing commas before closing braces/brackets
            cleaned = re.sub(r",(\s*[}\]])", r"\1", v)

            try:
                parsed = json.loads(cleaned)
                if not isinstance(parsed, dict):
                    raise ValueError("AGENT_NAME_MAP must be a JSON object")
                return parsed
            except json.JSONDecodeError as e:
                raise ValueError(f"Invalid JSON in AGENT_NAME_MAP: {e}") from e

        return build_agent_name_map()

    # Orchestrator read-only agent configuration
    # Maps authorization names to agent descriptions for read-only users.
    # Format: JSON string with auth_name -> description mapping.
    # Default is derived from the agent registry (read_only=True entries).
    # Override via env var to restrict which read-only agents are exposed,
    # e.g.: ORCHESTRATOR_READ_ONLY_AGENTS='{"business_read_only": "..."}'
    ORCHESTRATOR_READ_ONLY_AGENTS: dict[str, str] = Field(
        default_factory=lambda: __import__(
            "src.config.agent_registry",
            fromlist=["build_default_read_only_agents_config"],
        ).build_default_read_only_agents_config()
    )

    @field_validator("ORCHESTRATOR_READ_ONLY_AGENTS", mode="before")
    @classmethod
    def parse_orchestrator_read_only_agents(cls, v: Any) -> dict[str, str]:
        """Parse ORCHESTRATOR_READ_ONLY_AGENTS from JSON string.

        Args:
            v: The raw value from environment variable

        Returns:
            Dictionary mapping authorization names to agent descriptions

        """
        # If it's already a dict (from dict initialization), return as is
        if isinstance(v, dict):
            return v

        # If it's a string, try to parse as JSON
        if isinstance(v, str):
            # Clean up common JSON issues: trailing commas
            import re

            # Remove trailing commas before closing braces/brackets
            cleaned = re.sub(r",(\s*[}\]])", r"\1", v)

            try:
                parsed = json.loads(cleaned)
                if not isinstance(parsed, dict):
                    raise ValueError(
                        "ORCHESTRATOR_READ_ONLY_AGENTS must be a JSON object"
                    )
                return parsed
            except json.JSONDecodeError as e:
                raise ValueError(
                    f"Invalid JSON in ORCHESTRATOR_READ_ONLY_AGENTS: {e}"
                ) from e

        # Fallback to default if None or empty — derived from the agent registry
        from src.config.agent_registry import build_default_read_only_agents_config

        return build_default_read_only_agents_config()

    # Orchestrator agent name (used to skip authorization check for orchestrator itself)
    ORCHESTRATOR_AGENT_NAME: str = "engineer_manager"

    @property
    def conductor_write_users_set(self) -> frozenset[str]:
        """Lower-cased emails from ``CONDUCTOR_WRITE_USERS``."""
        return _parse_email_list(self.CONDUCTOR_WRITE_USERS)

    @property
    def conductor_read_users_set(self) -> frozenset[str]:
        """Lower-cased emails from ``CONDUCTOR_READ_USERS``."""
        return _parse_email_list(self.CONDUCTOR_READ_USERS)

    @property
    def okta_read_only_agents_list(self) -> list[str]:
        """Parse comma-separated read-only agents into a list."""
        if not self.OKTA_READ_ONLY_AGENTS:
            return []
        return [
            agent.strip()
            for agent in self.OKTA_READ_ONLY_AGENTS.split(",")
            if agent.strip()
        ]

    @staticmethod
    def _is_valid_core_brain_slack_channel_id(channel_id: str) -> bool:
        """Reject obviously invalid Slack channel IDs (allowlist-style)."""
        if not channel_id or len(channel_id) < 3 or len(channel_id) > 32:
            return False
        if channel_id[0] not in "CDG":
            return False
        tail = channel_id[1:].replace("_", "")
        return tail.isalnum()

    @property
    def core_brain_slack_channels(self) -> list[tuple[str, str]]:
        """Resolved Slack channels as ``(channel_id, display_name)`` from ``CORE_BRAIN_CHANNELS``."""
        raw = self.CORE_BRAIN_CHANNELS.strip()
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if not isinstance(data, list):
            return []
        out: list[tuple[str, str]] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            cid = str(item.get("id", "")).strip()
            if not self._is_valid_core_brain_slack_channel_id(cid):
                continue
            name = str(item.get("name", "")).strip()
            out.append((cid, name))
        return out

    @property
    def core_brain_slack_channel_ids(self) -> list[str]:
        """Slack channel IDs configured for Core Brain (order preserved)."""
        return [c[0] for c in self.core_brain_slack_channels]

    @property
    def slack_proactive_watch_channel_ids(self) -> frozenset[str]:
        """Channel IDs where proactive relevance classification is allowed."""
        if not self.SLACK_PROACTIVE_WATCH_CHANNEL_IDS.strip():
            return frozenset()
        return frozenset(
            cid.strip()
            for cid in self.SLACK_PROACTIVE_WATCH_CHANNEL_IDS.split(",")
            if cid.strip()
        )

    @property
    def slack_proactive_enabled(self) -> bool:
        """True when proactive watch is configured and the master switch is on."""
        return bool(
            self.SLACK_PROACTIVE_CLASSIFY_ENABLED
            and self.slack_proactive_watch_channel_ids
        )

    HTTP_ERROR_MESSAGE: str = "Sorry, <@{user_id}>, my brain (the ADK agent) seems to be having issues, please contact support if the issue persists."
    RESUME_FAILED_MESSAGE: str = (
        "Sorry <@{user_id}>, I couldn't continue the previous turn "
        "(no saved conversation to resume). Please send your message again."
    )
    REQUEST_ERROR_MESSAGE: str = (
        "Sorry, I couldn't connect to my brain. Please contact support."
    )
    POOL_TIMEOUT_MESSAGE: str = (
        "Sorry <@{user_id}>, I'm handling too many requests right now. "
        "Please try again in a moment."
    )
    UNEXPECTED_ERROR_MESSAGE: str = "An unexpected error occurred: {error}"
    EMPTY_MENTION_MESSAGE: str = (
        "Hi <@{user_id}>! You mentioned me, but I didn't see a question. "
        "Try '@BotName What is...?'"
    )
    STILL_PROCESSING_MESSAGE: str = (
        "I'm still working on your previous request, <@{user_id}>! "
        "I'll get to your new message as soon as I'm done."
    )
    QUEUE_WAIT_MESSAGE: str = (
        "There's {ahead_count} ahead of you in the queue, <@{user_id}> — "
        "I'll start as soon as a slot opens."
    )
    QUEUE_WAIT_NEXT_MESSAGE: str = (
        "Waiting for an agent slot, <@{user_id}> — you're next in line and "
        "I'll start as soon as one opens."
    )
    QUEUE_WAIT_HIGH_VOLUME_MESSAGE: str = (
        "I'm handling a high volume of requests right now, <@{user_id}>. "
        "{ahead_detail}I'll start as soon as a slot opens."
    )

    # Agent evaluation judges route through the configured LiteLLM proxy.
    # Empty by default so sending eval evidence to a model requires an explicit
    # deployment-level allowlist.
    AGENT_EVAL_JUDGE_ALLOWED_MODELS: str = (
        "grok-4.6,gpt-5.6-luna,deepseek-v4-pro,glm-5.3"
    )

    # ===================================
    # Mailisk Configuration
    # ===================================
    MAILISK_API_KEY: str | None = None
    MAILISK_BASE_URL: str = "https://api.mailisk.com"

    # ===================================
    # Other Configuration
    # ===================================
    ADK_BASE_URL: str | None = None

    @field_validator("ADK_BASE_URL")
    @classmethod
    def validate_adk_base_url(cls, v: str | None) -> str | None:
        """Strip whitespace and trailing slashes so env-var newlines never poison URLs."""
        if v is None:
            return v
        return v.strip().rstrip("/")

    TEMP_PATH: str = "/tmp"  # nosec
    ATLAS_TOKEN: str | None = None
    CLICKUP_API_TOKEN: str = ""
    GITHUB_API_BASE_URL: str = "https://api.github.com"
    GITHUB_API_VERSION: str = "2022-11-28"

    @field_validator("GITHUB_API_BASE_URL")
    @classmethod
    def validate_github_api_base_url(cls, v: str) -> str:
        """Require https:// so a misconfigured value can't send a live GitHub
        App installation token to a plaintext or attacker-controlled host
        (e.g. an internal metadata endpoint) — CWE-918/CWE-295.
        """
        cleaned = v.strip().rstrip("/")
        parsed = urlparse(cleaned)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ValueError(f"GITHUB_API_BASE_URL must be an https:// URL, got {v!r}")
        return cleaned

    # Security Configuration
    ALLOWED_DOMAINS: str = "api.github.com,raw.githubusercontent.com,github.com,api.clickup.com"  # Comma-separated list of allowed external domains
    ALLOWED_PATHS: str = "/tmp"  # nosec B108

    # ===================================
    # Performance Testing Configuration
    # ===================================

    # --- Playwright spec thresholds ---
    PERF_PLAYWRIGHT_TESTS_DIR: str = "tests/performance"
    PERF_LCP_THRESHOLD_MS: int = 2500
    PERF_CLS_THRESHOLD: float = 0.1
    PERF_INP_THRESHOLD_MS: int = 200
    PERF_FCP_THRESHOLD_MS: int = 2000
    PERF_TTI_THRESHOLD_MS: int = 3500
    PERF_TBT_THRESHOLD_MS: int = 200
    PERF_JS_BUNDLE_BUDGET_KB: int = 400
    PERF_UNUSED_JS_MAX_PERCENT: int = 20
    PERF_LAZY_ASSET_LOAD_MS: int = 1000
    PERF_AJAX_RESPONSE_MS: int = 500
    PERF_LONG_TASK_MAX_MS: int = 50
    PERF_ANIMATION_MIN_FPS: int = 55
    PERF_MEMORY_HEAP_GROWTH_MB: int = 50
    PERF_REACT_MAX_RERENDERS: int = 2
    PERF_THIRD_PARTY_FCP_DELAY_MS: int = 500
    PERF_MAX_HTTP_REDIRECTS: int = 0

    # --- ISR revalidation ---
    PERF_ISR_REVALIDATE_SECONDS: int = 60

    # --- Lighthouse ---
    PERF_LIGHTHOUSERC_PATH: str = "lighthouserc.json"
    PERF_LIGHTHOUSE_MIN_SCORE: float = 0.8

    # --- Tool execution ---
    PERF_TOOL_TIMEOUT_SECONDS: int = 300

    @property
    def allowed_domains_list(self) -> list[str]:
        """Parse comma-separated allowed domains into a list."""
        if not self.ALLOWED_DOMAINS:
            return []
        return [
            domain.strip()
            for domain in self.ALLOWED_DOMAINS.split(",")
            if domain.strip()
        ]

    @property
    def allowed_paths_list(self) -> list[str]:
        """Parse comma-separated allowed paths into a list."""
        if not self.ALLOWED_PATHS:
            return []
        return [path.strip() for path in self.ALLOWED_PATHS.split(",") if path.strip()]


settings = Settings()
