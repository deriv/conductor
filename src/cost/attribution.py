"""Classify cost source / model / tokens for Langfuse attribution."""

from __future__ import annotations

import re
from contextlib import suppress
from typing import Any

from src.utils.github import normalize_repo_slug

# Seeded into storage_sessions.state so the Cost dashboard can read workflow
# attribution after sessions are deleted (messages remain; join may miss).
COST_ATTRIBUTION_STATE_KEY = "cost_attribution"

# Canonical Cost slug: lowercase owner/repo, exactly two path segments.
_REPO_SLUG_RE = re.compile(r"^[a-z0-9._-]+/[a-z0-9._-]+$")
_GITHUB_HOST = "github.com/"
# Tool args that are a slug or URL even without a github.com substring.
_REPO_ARG_KEYS = frozenset(
    {
        "repo_url",
        "repository",
        "url",
        "issue_url",
        "pr_url",
        "html_url",
        "pull_request_url",
        "github_url",
        "github_issue_url",
        "spec_pr_url",
        "implementation_pr_url",
    }
)
_TOOL_ARG_WALK_MAX_DEPTH = 4


def canonical_repository_slug(value: str | None) -> str | None:
    """Return lowercase ``owner/repo`` or None when the value is not a repo slug."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    lowered = raw.lower()
    host_at = lowered.replace("git@", "").replace(":", "/", 1).find(_GITHUB_HOST)
    if host_at >= 0:
        rest = (
            lowered.replace("git@", "")
            .replace(":", "/", 1)[host_at + len(_GITHUB_HOST) :]
            .split("?", 1)[0]
            .split("#", 1)[0]
        )
        parts = [p for p in rest.split("/") if p]
        if len(parts) < 2:
            return None
        slug = f"{parts[0]}/{parts[1].removesuffix('.git')}"
        return slug if _REPO_SLUG_RE.fullmatch(slug) else None
    slug = normalize_repo_slug(raw).lower().removesuffix(".git")
    return slug if _REPO_SLUG_RE.fullmatch(slug) else None


def github_repository_slug_in_text(value: str | None) -> str | None:
    """Return owner/repo when ``value`` contains a GitHub URL (issue/PR/clone)."""
    if value is None or "github.com" not in str(value).lower():
        return None
    return canonical_repository_slug(value)


def repository_slug_from_tool_args(tool_args: Any) -> str | None:
    """First canonical repo from known keys or any nested GitHub URL."""
    return _slug_from_mapping(tool_args, depth=0)


def _slug_from_mapping(data: Any, *, depth: int) -> str | None:
    if depth > _TOOL_ARG_WALK_MAX_DEPTH or data is None:
        return None
    if isinstance(data, str):
        return github_repository_slug_in_text(data)
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, str) and str(key).lower() in _REPO_ARG_KEYS:
                slug = canonical_repository_slug(value)
                if slug:
                    return slug
        for value in data.values():
            slug = _slug_from_mapping(value, depth=depth + 1)
            if slug:
                return slug
        return None
    if isinstance(data, list | tuple):
        for item in data:
            slug = _slug_from_mapping(item, depth=depth + 1)
            if slug:
                return slug
    return None


def stamp_session_repository(state: Any, repository: str | None) -> None:
    """Write canonical repository onto session ``cost_attribution`` (later stamps update)."""
    slug = canonical_repository_slug(repository)
    if slug is None or state is None:
        return
    _stamp_session_attr(state, "repository", slug)


def stamp_session_domain(state: Any, domain: str | None) -> None:
    """Write the run's target host onto session ``cost_attribution``.

    Domain is stored raw (normalized host); host → project resolution happens
    in Postgres at query time, so re-mapping projects never touches the ledger.
    """
    host = (domain or "").strip().lower()[:300]
    if not host or state is None:
        return
    _stamp_session_attr(state, "domain", host)


def _stamp_session_attr(state: Any, key: str, value: str) -> None:
    raw: dict[str, Any] = {}
    try:
        existing = state.get(COST_ATTRIBUTION_STATE_KEY)
        if isinstance(existing, dict):
            raw = dict(existing)
    except Exception:  # noqa: BLE001 — fail open
        raw = {}
    raw[key] = value
    try:
        state[COST_ATTRIBUTION_STATE_KEY] = raw
    except Exception:  # noqa: BLE001 — fail open
        return


def normalize_model_name(model: str | None) -> str:
    """Strip provider prefixes so openai/claude-x and claude-x share one bucket."""
    if not model or not str(model).strip():
        return "unknown"
    name = str(model).strip()
    for prefix in ("openai/", "anthropic/", "google/", "vertex_ai/", "bedrock/"):
        if name.lower().startswith(prefix):
            name = name[len(prefix) :]
            break
    return name or "unknown"


def workflow_for_agent(app_name: str | None) -> str:
    """Workflow label from agent/app id — pass through, no allowlist mapping."""
    return (app_name or "").strip()


def cost_attribution_state(
    *,
    cost_source: str,
    entrypoint: str,
    workflow: str | None = None,
    actor_id: str | None = None,
    actor_label: str | None = None,
    repository: str | None = None,
    domain: str | None = None,
) -> dict[str, Any]:
    """Session ``state`` fragment for Cost / Langfuse attribution."""
    attrs: dict[str, str] = {
        "cost_source": cost_source,
        "entrypoint": entrypoint,
    }
    if workflow:
        attrs["workflow"] = workflow
    if actor_id:
        attrs["actor_id"] = actor_id
    if actor_label:
        attrs["actor_label"] = actor_label
    slug = canonical_repository_slug(repository)
    if slug:
        attrs["repository"] = slug
    host = (domain or "").strip().lower()
    if host:
        attrs["domain"] = host[:300]
    return {COST_ATTRIBUTION_STATE_KEY: attrs}


def classify_cost_source(
    *,
    user_id: str | None = None,
    entrypoint: str | None = None,
    cost_source: str | None = None,
) -> str:
    """Return cost source bucket for dashboard aggregation."""
    if cost_source in {
        "cron",
        "ci_browser",
        "github_actions",
        "slack",
        "dashboard",
        "other",
    }:
        return cost_source

    uid = (user_id or "").strip()
    if uid.startswith("cron:"):
        return "cron"
    if uid.startswith("ci-browser-job-"):
        return "ci_browser"
    if uid.startswith("github-actions-"):
        return "github_actions"

    ep = (entrypoint or "").strip().lower()
    if ep in {"github_actions", "ci", "gha"}:
        return "github_actions"
    if ep in {"slack", "adk_server"}:
        return "slack"
    if ep in {"dashboard", "investigate", "talk-to-pr"}:
        return "dashboard"
    if ep == "cron":
        return "cron"
    if ep == "ci_browser":
        return "ci_browser"

    return "other"


def extract_token_counts(usage_metadata: Any) -> dict[str, int]:
    """Pull token counts from ADK / LiteLLM usage metadata (no dollar pricing)."""
    if usage_metadata is None:
        return {
            "input_tokens": 0,
            "cached_input_tokens": 0,
            "cache_write_tokens": 0,
            "output_tokens": 0,
        }

    def _attr(*names: str) -> int:
        for name in names:
            raw = getattr(usage_metadata, name, None)
            if raw is None and isinstance(usage_metadata, dict):
                raw = usage_metadata.get(name)
            if raw is not None:
                try:
                    return max(0, int(raw))
                except (TypeError, ValueError):
                    continue
        return 0

    prompt = _attr("prompt_token_count", "prompt_tokens", "input_tokens")
    cached = _attr(
        "cached_content_token_count",
        "cache_read_input_tokens",
        "prompt_cache_hit_tokens",
    )
    candidates = _attr("candidates_token_count", "completion_tokens", "output_tokens")
    cache_write = (
        (
            getattr(usage_metadata, "cache_tokens_details", None)
            and getattr(
                getattr(usage_metadata, "cache_tokens_details", None),
                "cache_write_tokens",
                None,
            )
        )
        or getattr(usage_metadata, "cache_creation_input_token_count", None)
        or getattr(usage_metadata, "cache_creation_input_tokens", None)
        or getattr(usage_metadata, "prompt_cache_creation_tokens", None)
        or 0
    )
    details = getattr(usage_metadata, "prompt_tokens_details", None)
    if details is not None:
        if cached <= 0:
            cached = max(0, int(getattr(details, "cached_tokens", 0) or 0))
        if not cache_write:
            cache_write = getattr(details, "cache_creation_tokens", None) or 0

    cached = max(0, min(int(cached), prompt)) if prompt else max(0, int(cached))
    candidates = max(0, int(candidates))
    cache_write = max(0, int(cache_write or 0))
    # LiteLLM prompt_token_count includes cache reads and writes.
    base_input = max(0, prompt - cached - cache_write)

    return {
        "input_tokens": base_input,
        "cached_input_tokens": cached,
        "cache_write_tokens": cache_write,
        "output_tokens": candidates,
    }


def extract_model_name(callback_context: Any, llm_response: Any) -> str:
    """Best-effort model alias from response or agent config."""
    for candidate in (
        getattr(llm_response, "model", None),
        getattr(llm_response, "model_version", None),
    ):
        if candidate:
            return normalize_model_name(str(candidate))

    with suppress(Exception):
        invocation = getattr(callback_context, "_invocation_context", None)
        agent = getattr(invocation, "agent", None) if invocation else None
        model_obj = getattr(agent, "model", None) if agent else None
        if isinstance(model_obj, str) and model_obj:
            return normalize_model_name(model_obj)
        model_str = getattr(model_obj, "model", None) if model_obj else None
        if model_str:
            return normalize_model_name(str(model_str))

    return "unknown"


def job_id_from_user_id(user_id: str | None) -> str | None:
    """Extract cron job UUID from ``cron:{job_id}`` user ids."""
    if not user_id or not user_id.startswith("cron:"):
        return None
    rest = user_id[len("cron:") :]
    return rest.split(":", 1)[0] or None
