"""Post-deploy health checks for external dependencies.

Each check is self-contained, wrapped in timing + exception handling, and
returns a ``CheckResult`` dict so that one failure never prevents the others
from running.  All server-side checks are executed concurrently via a thread pool.

Every integration is optional. A service with none of its settings filled in
is reported as passing with ``detail="skipped (not configured)"``; a service
with only some of its settings filled in still fails, naming what is missing.
"""

from __future__ import annotations

import subprocess  # nosec B404
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import TypedDict

import httpx
from google.cloud import bigquery

from src.config.settings import settings
from src.email.mailisk_client import list_namespaces
from src.gcp.bigquery_auth import resolve_bigquery_credentials
from src.logging import get_logger
from src.utils import github_app_auth

logger = get_logger(__name__)

_HTTP_TIMEOUT = 10.0
_HTTP_OK = 200
_GORULES_BASE_URL = "https://rules.your-org.cloud/api"
_CLICKUP_API_BASE_URL = "https://api.clickup.com/api/v2"
_DATADOG_API_BASE_URL = "https://api.datadoghq.com"
_MCP_PROTOCOL_VERSION = "2025-06-18"
_ATLAS_CLI_TIMEOUT_SECONDS = 30


class CheckResult(TypedDict):
    """Structured result for one post-deploy dependency probe."""

    name: str
    ok: bool
    detail: str
    latency_ms: int


SKIPPED_DETAIL = "skipped (not configured)"


class NotConfiguredError(Exception):
    """Raised by a probe when none of its service's settings are set."""


def _require_settings(**values: str | None) -> None:
    """Skip when every value is empty; fail when only some are.

    Keyword names are the setting names, so error messages can name them.
    """
    missing = [name for name, value in values.items() if not (value or "").strip()]
    if len(missing) == len(values):
        raise NotConfiguredError
    if missing:
        raise ValueError(f"{', '.join(missing)} is not configured")


def _time_check(name: str, fn: Callable[[], str]) -> CheckResult:
    """Run *fn*, catch any exception, and return a ``CheckResult``."""
    t0 = time.monotonic()
    try:
        detail = fn()
        latency_ms = int((time.monotonic() - t0) * 1000)
        return CheckResult(name=name, ok=True, detail=detail, latency_ms=latency_ms)
    except NotConfiguredError:
        return CheckResult(name=name, ok=True, detail=SKIPPED_DETAIL, latency_ms=0)
    except Exception as exc:
        latency_ms = int((time.monotonic() - t0) * 1000)
        logger.warning("health_check_failed", check=name, error=exc)
        return CheckResult(name=name, ok=False, detail=str(exc), latency_ms=latency_ms)


# ---------------------------------------------------------------------------
# Individual probes
# ---------------------------------------------------------------------------


def check_supabase() -> CheckResult:
    """Probe the primary Supabase REST endpoint.

    Sends a GET to ``{CORE_AUTOMATION_SUPABASE_URL}/rest/v1/`` with the
    anon/service API key.  Any HTTP response (even 401/403) means the
    instance is reachable; a network-level error means it is not.
    """

    def _probe() -> str:
        _require_settings(
            CORE_AUTOMATION_SUPABASE_URL=settings.CORE_AUTOMATION_SUPABASE_URL,
            CORE_AUTOMATION_SUPABASE_API_KEY=settings.CORE_AUTOMATION_SUPABASE_API_KEY,
        )
        url = settings.CORE_AUTOMATION_SUPABASE_URL.rstrip("/") + "/rest/v1/"
        key = settings.CORE_AUTOMATION_SUPABASE_API_KEY or ""
        resp = httpx.get(
            url,
            headers={"apikey": key},
            timeout=_HTTP_TIMEOUT,
            follow_redirects=True,
        )
        return f"HTTP {resp.status_code}"

    return _time_check("supabase", _probe)


def check_browser() -> CheckResult:
    """Probe the openclaw browser server status endpoint (``GET /``)."""

    def _probe() -> str:
        url = settings.BROWSER_SERVER_URL.rstrip("/") + "/"
        resp = httpx.get(url, timeout=_HTTP_TIMEOUT, follow_redirects=True)
        resp.raise_for_status()
        data = resp.json()
        status = data.get("status", "unknown")
        running = data.get("running", "?")
        tabs = data.get("tabs", "?")
        if status != "ok":
            raise RuntimeError(f"browser status={status!r} running={running}")
        return f"status={status} running={running} tabs={tabs}"

    return _time_check("browser_server", _probe)


def check_code_executor() -> CheckResult:
    """Probe the code-executor health endpoint (``GET /health``)."""

    def _probe() -> str:
        _require_settings(CODE_EXECUTOR_URL=settings.CODE_EXECUTOR_URL)
        base = (settings.CODE_EXECUTOR_URL or "").rstrip("/")
        resp = httpx.get(f"{base}/health", timeout=_HTTP_TIMEOUT)
        resp.raise_for_status()
        try:
            data = resp.json()
        except ValueError:
            return f"status={resp.status_code}"
        status = data.get("status", data.get("ok", "ok"))
        return f"status={status}"

    return _time_check("code_executor", _probe)


def check_bigquery() -> CheckResult:
    """Validate BigQuery ADC access with a read-only dataset listing call."""

    def _probe() -> str:
        _require_settings(BIGQUERY_PROJECT_ID=settings.BIGQUERY_PROJECT_ID)
        project_id = settings.BIGQUERY_PROJECT_ID or ""

        client = bigquery.Client(
            project=project_id, credentials=resolve_bigquery_credentials()
        )
        try:
            datasets = list(client.list_datasets(project=project_id, max_results=1))
        finally:
            client.close()

        sample = datasets[0].dataset_id if datasets else "none visible"
        return f"project={project_id}; sample_dataset={sample}"

    return _time_check("bigquery", _probe)


def check_gorules() -> CheckResult:
    """Validate GoRules API token access to the configured project."""

    def _probe() -> str:
        _require_settings(
            GO_RULES_PAT=settings.GO_RULES_PAT,
            GORULES_PROJECT_ID=settings.GORULES_PROJECT_ID,
        )
        token = settings.GO_RULES_PAT or ""
        project_id = settings.GORULES_PROJECT_ID or ""

        resp = httpx.get(
            f"{_GORULES_BASE_URL}/projects/{project_id}/environments",
            headers={"Authorization": token},
            timeout=_HTTP_TIMEOUT,
            follow_redirects=True,
        )
        resp.raise_for_status()
        environments = resp.json()
        env_count = len(environments) if isinstance(environments, list) else "unknown"
        return f"project={project_id}; environments={env_count}"

    return _time_check("gorules", _probe)


def check_clickup() -> CheckResult:
    """Validate ClickUp API token with a read-only current-user request."""

    def _probe() -> str:
        _require_settings(CLICKUP_API_TOKEN=settings.CLICKUP_API_TOKEN)
        token = settings.CLICKUP_API_TOKEN or ""

        resp = httpx.get(
            f"{_CLICKUP_API_BASE_URL}/user",
            headers={"Authorization": token, "Content-Type": "application/json"},
            timeout=_HTTP_TIMEOUT,
            follow_redirects=True,
        )
        resp.raise_for_status()
        data = resp.json()
        user = data.get("user", {}) if isinstance(data, dict) else {}
        username = user.get("username") or user.get("email") or "unknown"
        return f"user={username}"

    return _time_check("clickup", _probe)


def check_mailisk() -> CheckResult:
    """Validate Mailisk API key access by listing available namespaces."""

    def _probe() -> str:
        api_key = settings.MAILISK_API_KEY or ""
        base_url = (
            settings.MAILISK_BASE_URL or ""
        ).strip() or "https://api.mailisk.com"
        _require_settings(MAILISK_API_KEY=api_key)

        namespaces = list_namespaces(api_key, base_url)
        sample = namespaces[0].get("namespace") if namespaces else "none visible"
        return f"namespaces={len(namespaces)}; sample={sample}"

    return _time_check("mailisk", _probe)


def check_langfuse() -> CheckResult:
    """Validate Langfuse SDK authentication when telemetry is enabled."""

    def _probe() -> str:
        if not settings.ENABLE_LANGFUSE:
            raise NotConfiguredError
        _require_settings(
            LANGFUSE_PUBLIC_KEY=settings.LANGFUSE_PUBLIC_KEY,
            LANGFUSE_SECRET_KEY=settings.LANGFUSE_SECRET_KEY,
            LANGFUSE_BASE_URL=settings.LANGFUSE_BASE_URL,
        )

        from langfuse import get_client

        langfuse = get_client()
        if not langfuse.auth_check():
            raise RuntimeError("Langfuse auth_check() returned false")
        return f"enabled=true; base_url={settings.LANGFUSE_BASE_URL}; auth=ok"

    return _time_check("langfuse", _probe)


def check_atlas() -> CheckResult:
    """Validate Atlas CLI availability and token authentication."""

    def _probe() -> str:
        _require_settings(ATLAS_TOKEN=settings.ATLAS_TOKEN)
        token = settings.ATLAS_TOKEN or ""

        version_result = subprocess.run(  # nosec B603 B607
            ["atlas", "version"],
            capture_output=True,
            text=True,
            timeout=_ATLAS_CLI_TIMEOUT_SECONDS,
            check=False,
        )
        if version_result.returncode != 0:
            output = (version_result.stderr or version_result.stdout or "").strip()
            raise RuntimeError(
                f"atlas version failed with exit {version_result.returncode}: {output[:200]}"
            )

        login_result = subprocess.run(  # nosec B603 B607
            ["atlas", "login", "--token", token],
            capture_output=True,
            text=True,
            timeout=_ATLAS_CLI_TIMEOUT_SECONDS,
            check=False,
        )
        if login_result.returncode != 0:
            output = (login_result.stderr or login_result.stdout or "").strip()
            raise RuntimeError(
                f"atlas login failed with exit {login_result.returncode}: {output[:200]}"
            )

        version_output = (version_result.stdout or version_result.stderr or "").strip()
        first_line = version_output.splitlines()[0] if version_output else "installed"
        return f"cli={first_line}; login=ok"

    return _time_check("atlas", _probe)


def check_posthog() -> CheckResult:
    """Validate PostHog MCP connectivity for both configured MCP versions."""

    def _probe() -> str:
        _require_settings(POSTHOG_API_KEY=settings.POSTHOG_API_KEY)
        token = settings.POSTHOG_API_KEY.strip()

        statuses: list[str] = []
        payload = {
            "jsonrpc": "2.0",
            "id": "health-check",
            "method": "initialize",
            "params": {
                "protocolVersion": _MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {
                    "name": "conductor-post-deploy-health-check",
                    "version": "1.0.0",
                },
            },
        }

        with httpx.Client(timeout=_HTTP_TIMEOUT, follow_redirects=True) as client:
            for version in (1, 2):
                url = settings.get_posthog_mcp_url(version=version)
                resp = client.post(
                    url,
                    json=payload,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "x-posthog-mcp-version": str(version),
                        "Accept": "application/json, text/event-stream",
                    },
                )
                resp.raise_for_status()
                statuses.append(f"v{version}:HTTP {resp.status_code}")

        return (
            f"region={settings.POSTHOG_MCP_REGION}; "
            f"organization_pinned={bool(settings.POSTHOG_MCP_ORGANIZATION_ID.strip())}; "
            f"project_pinned={bool(settings.POSTHOG_MCP_PROJECT_ID.strip())}; "
            f"{', '.join(statuses)}"
        )

    return _time_check("posthog", _probe)


def check_incident_io() -> CheckResult:
    """Validate incident.io MCP connectivity with a lightweight initialize call."""

    def _probe() -> str:
        _require_settings(
            INCIDENT_IO_API_KEY=settings.INCIDENT_IO_API_KEY,
            INCIDENT_IO_MCP_URL=settings.INCIDENT_IO_MCP_URL,
        )
        token = (settings.INCIDENT_IO_API_KEY or "").strip()
        url = (settings.INCIDENT_IO_MCP_URL or "").strip()

        payload = {
            "jsonrpc": "2.0",
            "id": "health-check",
            "method": "initialize",
            "params": {
                "protocolVersion": _MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {
                    "name": "conductor-post-deploy-health-check",
                    "version": "1.0.0",
                },
            },
        }

        resp = httpx.post(
            url,
            json=payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json, text/event-stream",
            },
            timeout=_HTTP_TIMEOUT,
            follow_redirects=True,
        )
        resp.raise_for_status()
        return (
            f"url_configured={bool(url)}; "
            f"tools_filter_configured={bool(settings.INCIDENT_IO_MCP_TOOLS.strip())}; "
            f"HTTP {resp.status_code}"
        )

    return _time_check("incident_io", _probe)


def _check_datadog_credentials(
    *,
    name: str,
    label: str,
    api_key: str | None,
    app_key: str | None,
) -> CheckResult:
    """Validate Datadog API/application keys with lightweight read-only calls."""

    def _probe() -> str:
        if not api_key and not app_key:
            raise NotConfiguredError
        if not api_key:
            raise ValueError(f"{label} Datadog API key is not configured")
        if not app_key:
            raise ValueError(f"{label} Datadog application key is not configured")

        with httpx.Client(
            base_url=_DATADOG_API_BASE_URL,
            timeout=_HTTP_TIMEOUT,
            follow_redirects=True,
            headers={
                "DD-API-KEY": api_key,
                "DD-APPLICATION-KEY": app_key,
                "Accept": "application/json",
            },
        ) as client:
            validate_resp = client.get("/api/v1/validate")
            validate_resp.raise_for_status()
            validate_data = validate_resp.json()
            if validate_data.get("valid") is not True:
                raise RuntimeError(f"{label} Datadog API key is not valid")

            monitor_resp = client.get(
                "/api/v1/monitor/search",
                params={"query": "", "page": 0, "per_page": 1},
            )
            monitor_resp.raise_for_status()
            monitor_data = monitor_resp.json()

        monitor_count = monitor_data.get("metadata", {}).get("total_count", "?")
        return f"{label}; api_key=valid; monitors_visible={monitor_count}"

    return _time_check(name, _probe)


def check_datadog_core() -> CheckResult:
    """Validate Core Datadog credentials used by the system analysis agents."""
    return _check_datadog_credentials(
        name="datadog_core",
        label="Core Datadog",
        api_key=settings.CORE_DATADOG_API_KEY,
        app_key=settings.CORE_DATADOG_APPLICATION_KEY,
    )


def check_github() -> CheckResult:
    """Validate GitHub credentials and allowed-organization access.

    Each configured organization in ``ALLOWED_GITHUB_ORGS`` is probed with a
    read-only repos listing request to verify reachability. A fresh
    installation token is minted per org (App tokens are installation-scoped,
    so one org's token cannot see another org's repos).
    """

    def _org_token(org: str) -> str:
        token = github_app_auth.resolve_token(org)
        if not token:
            raise ValueError("GitHub App is not configured")
        return token

    def _probe() -> str:
        allowed_orgs = [
            org.strip()
            for org in (settings.ALLOWED_GITHUB_ORGS or "").split(",")
            if org.strip()
        ]
        if not allowed_orgs:
            if github_app_auth.is_app_configured():
                raise ValueError("ALLOWED_GITHUB_ORGS is not configured")
            raise NotConfiguredError

        with httpx.Client(timeout=_HTTP_TIMEOUT, follow_redirects=True) as client:
            rate_resp = client.get(
                "https://api.github.com/rate_limit",
                headers={"Authorization": f"Bearer {_org_token(allowed_orgs[0])}"},
            )
            rate_resp.raise_for_status()
            data = rate_resp.json()

            org_statuses: list[str] = []
            failed_orgs: list[str] = []
            for org in allowed_orgs:
                org_resp = client.get(
                    f"https://api.github.com/orgs/{org}/repos",
                    headers={"Authorization": f"Bearer {_org_token(org)}"},
                    params={"per_page": 1, "type": "all"},
                )
                if org_resp.status_code == _HTTP_OK:
                    org_statuses.append(f"{org}:ok")
                else:
                    org_statuses.append(f"{org}:HTTP {org_resp.status_code}")
                    failed_orgs.append(f"{org} (HTTP {org_resp.status_code})")

        if failed_orgs:
            raise RuntimeError("GitHub org access failed for " + ", ".join(failed_orgs))
        core = data.get("rate", data.get("resources", {}).get("core", {}))
        remaining = core.get("remaining", "?")
        limit = core.get("limit", "?")
        return f"remaining={remaining}/{limit}; orgs={', '.join(org_statuses)}"

    return _time_check("github", _probe)


# ---------------------------------------------------------------------------
# Aggregator
# ---------------------------------------------------------------------------

_ALL_CHECKS = [
    check_supabase,
    check_browser,
    check_code_executor,
    check_bigquery,
    check_gorules,
    check_clickup,
    check_mailisk,
    check_langfuse,
    check_atlas,
    check_posthog,
    check_incident_io,
    check_datadog_core,
    check_github,
]


def run_post_deploy_health_checks() -> dict:
    """Run all dependency probes concurrently and return an aggregated report.

    Returns:
        dict with keys:
            - ``overall``: ``"ok"`` when every check passed or was skipped
              because its service is not configured, ``"degraded"`` otherwise.
            - ``checks``: list of ``CheckResult`` dicts (name, ok, detail, latency_ms).

    """
    results: list[CheckResult] = [None] * len(_ALL_CHECKS)  # type: ignore[list-item]

    with ThreadPoolExecutor(max_workers=len(_ALL_CHECKS)) as pool:
        future_to_idx = {pool.submit(fn): i for i, fn in enumerate(_ALL_CHECKS)}
        for future in as_completed(future_to_idx):
            idx = future_to_idx[future]
            try:
                results[idx] = future.result()
            except Exception as exc:
                # Should not happen — each probe catches its own errors.
                name = _ALL_CHECKS[idx].__name__.replace("check_", "")
                results[idx] = CheckResult(
                    name=name, ok=False, detail=str(exc), latency_ms=0
                )

    overall = "ok" if all(r["ok"] for r in results) else "degraded"
    logger.info("post_deploy_health_check_complete", overall=overall)
    return {"overall": overall, "checks": results}
