"""API and AI security tools for the security reviewer agent.

- Schema-only static checks (Schemathesis, RESTler) run in the static tier.
- Live-endpoint fuzzing requires an authorized target and behaves like the
  dynamic pentest tier — it is gated by PENTEST_ENABLED and a target allowlist.
- garak runs against a local LLM or API endpoint; it is also allowlist-gated
  when hitting a remote endpoint.

ponytail: live-endpoint tools are gated at the settings level (PENTEST_ENABLED +
  PENTEST_ALLOWED_TARGETS). Static schema analysis always runs.
  Ceiling: no auth/credentialed API fuzzing in v1; upgrade path = API key store.
"""

from __future__ import annotations

from src.config.settings import settings
from src.logging import get_logger
from src.tools.security_scanners import _run_scanner, _which
from src.utils.command_line_allowed_paths import validate_path

logger = get_logger(__name__)


def _target_allowed(target: str) -> bool:
    """Return True when *target* is on the PENTEST_ALLOWED_TARGETS list."""
    allowed = settings.PENTEST_ALLOWED_TARGETS
    return any(target == t or target.startswith(t) for t in allowed)


# ---------------------------------------------------------------------------
# OpenAPI / GraphQL schema-based security testing
# ---------------------------------------------------------------------------


def run_schemathesis(schema_path_or_url: str, base_url: str = "") -> str:
    """Run Schemathesis property-based API security testing.

    Schema-only static checks (``--dry-run``) never hit a live endpoint and
    run in the static tier. Pass *base_url* to run live checks against an
    authorized target (PENTEST_ENABLED must be true and the target allowlisted).

    Args:
        schema_path_or_url: Path to an OpenAPI schema file, or a URL.
        base_url: Optional base URL for live fuzzing. Must be allowlisted.

    Returns:
        Schemathesis findings as text.

    """
    if base_url:
        if not settings.PENTEST_ENABLED:
            return (
                "[schemathesis] Live API fuzzing is disabled. "
                "Set PENTEST_ENABLED=true and add the target to PENTEST_ALLOWED_TARGETS."
            )
        if not _target_allowed(base_url):
            return (
                f"[schemathesis] Target '{base_url}' is not in PENTEST_ALLOWED_TARGETS. "
                "Add it to enable live API fuzzing."
            )
        argv = ["schemathesis", "run", schema_path_or_url, f"--base-url={base_url}"]
    # Schema-only static check — safe, no live endpoint
    elif schema_path_or_url.startswith("http"):
        argv = ["schemathesis", "run", schema_path_or_url, "--dry-run"]
    else:
        if not validate_path(schema_path_or_url):
            return f"[schemathesis] Error: path '{schema_path_or_url}' is outside the allowed directories."
        argv = ["schemathesis", "run", schema_path_or_url, "--dry-run"]

    return _run_scanner("schemathesis", argv, label="schemathesis")


def run_restler(schema_path: str, target_url: str = "") -> str:
    """Run RESTler grammar-based REST API fuzzing.

    Schema compilation is static and safe. Fuzzing requires an authorized target.

    Args:
        schema_path: Path to an OpenAPI schema file.
        target_url: Optional target URL for live fuzzing. Must be allowlisted.

    Returns:
        RESTler findings as text.

    """
    if not validate_path(schema_path):
        return (
            f"[restler] Error: path '{schema_path}' is outside the allowed directories."
        )

    if target_url:
        if not settings.PENTEST_ENABLED:
            return (
                "[restler] Live API fuzzing is disabled. "
                "Set PENTEST_ENABLED=true and add the target to PENTEST_ALLOWED_TARGETS."
            )
        if not _target_allowed(target_url):
            return f"[restler] Target '{target_url}' is not in PENTEST_ALLOWED_TARGETS."

    # RESTler is a .NET tool — invoke via its CLI or docker wrapper
    if not _which("restler"):
        return "[restler] binary not found — install RESTler (dotnet tool or Docker image)."

    argv = ["restler", "compile", "--api_spec", schema_path]
    return _run_scanner("restler", argv, label="restler")


# ---------------------------------------------------------------------------
# LLM vulnerability scanning (prompt injection, jailbreaks, data leakage)
# ---------------------------------------------------------------------------


def run_garak(model_descriptor: str) -> str:
    """Run garak LLM vulnerability scanner against a model configuration.

    Relevant for codebases that integrate LLMs (prompt injection, jailbreaks,
    data extraction). *model_descriptor* is a garak model descriptor string,
    e.g. ``openai:gpt-3.5-turbo`` or ``huggingface:mistralai/Mistral-7B-v0.1``.

    When the descriptor contains a remote endpoint the target must be allowlisted.

    Args:
        model_descriptor: Garak model descriptor (``provider:model``).
            Must not be named ``model_config`` — that kwarg is reserved by
            pydantic ``create_model`` and crashes ADK FunctionTool schema build.

    Returns:
        garak scan findings as text.

    """
    # Remote endpoints must be on the allowlist
    if ":" in model_descriptor:
        provider, _ = model_descriptor.split(":", 1)
        remote_providers = {
            "openai",
            "anthropic",
            "cohere",
            "huggingface",
            "replicate",
            "together",
        }
        if provider.lower() in remote_providers:
            if not settings.PENTEST_ENABLED:
                return (
                    "[garak] Remote LLM scanning is disabled. "
                    "Set PENTEST_ENABLED=true to enable."
                )
            if not _target_allowed(model_descriptor) and not _target_allowed(provider):
                return (
                    f"[garak] Model/provider '{model_descriptor}' is not in "
                    "PENTEST_ALLOWED_TARGETS."
                )

    return _run_scanner(
        "garak",
        ["garak", "--model_type", model_descriptor, "--probes", "all"],
        label="garak",
    )
