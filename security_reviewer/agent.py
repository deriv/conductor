"""Security reviewer agent."""

import os
from pathlib import Path

# Import telemetry first to ensure instrumentation happens before other imports
from src import telemetry  # noqa: F401 # isort: skip

from src.agents.callbacks import (
    StandardAgentCallbackConfig,
    StandardAgentCallbacks,
    build_standard_callbacks,
)
from src.agents.factory import (
    StandardAgentDefinition,
    create_standard_agent,
    switchable_anthropic_agent_model_config,
)
from src.callbacks.write_confirmation import (
    chain_write_confirmation_gate,
    make_review_posting_gate,
)
from src.config.settings import settings
from src.logging import get_logger

from .prompts.load_prompt import load_security_reviewer_prompt
from .tools.tool_manager import get_agent_tools

logger = get_logger(__name__)

_CI_MODE_INSTRUCTION = """
## CI MODE — AUTOMATED GITHUB ACTIONS SECURITY REVIEW (MANDATORY)

`SECURITY_REVIEWER_CI_MODE` is active. You are running in a GitHub Actions workflow, not Slack.

NON-NEGOTIABLE rules:
- You MUST call `review_pull_request` with `review_action="comment"` before finishing.
- Post the security review directly to the pull request immediately after analysis.
- Do NOT ask the user for confirmation or approval.
- Do NOT say you will post later or offer to post.
- Do NOT follow "Review Posting with Confirmation" — that section does not apply in CI mode.
- If you produce a security review without calling `review_pull_request`, the workflow fails.
- Active pentesting tools are DISABLED in CI mode — use only static and local scanner tools.

---
"""

_AUTOFIX_MODE_INSTRUCTION = """
## SPEC-TO-PR AUTOFIX MODE

Perform and post a fresh full security review even if this bot already reviewed
the same head SHA. The parent workflow needs one structured verdict for this
exact cycle.

---
"""


def _is_ci_mode() -> bool:
    return os.getenv("SECURITY_REVIEWER_CI_MODE", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def _is_autofix_mode() -> bool:
    return os.getenv("SECURITY_REVIEW_AUTOFIX_MODE", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def _build_instruction(base_instruction: str, *, unattended_ci: bool = False) -> str:
    """Inject runtime settings into the prompt."""
    ci_block = _CI_MODE_INSTRUCTION if (unattended_ci or _is_ci_mode()) else ""
    if _is_autofix_mode():
        ci_block += _AUTOFIX_MODE_INSTRUCTION
    instruction = base_instruction.replace("{CI_MODE_BLOCK}", ci_block)
    instruction = instruction.replace("{GITHUB_USERNAME}", settings.GITHUB_USERNAME)
    return instruction.replace(
        "{SECURITY_REVIEW_AUTOMATION_DOCS_URL}",
        settings.SECURITY_REVIEW_AUTOMATION_DOCS_URL,
    )


def _build_callbacks(*, unattended_ci: bool) -> StandardAgentCallbacks:
    """Standard tool callbacks plus the review-posting confirmation gate."""
    base = build_standard_callbacks(
        StandardAgentCallbackConfig(
            max_token_length=settings.MAX_TOKEN_LENGTH,
            enable_tool_result_cache=True,
        )
    )
    gate = make_review_posting_gate(ci_mode=_is_ci_mode, unattended_ci=unattended_ci)
    return StandardAgentCallbacks(
        before_tool_callback=chain_write_confirmation_gate(
            gate, base.before_tool_callback
        ),
    )


def build_agent(*, unattended_ci: bool = False):
    """Slack ``root_agent`` or a CI clone that must post the security review."""
    return create_standard_agent(
        StandardAgentDefinition(
            package_dir=Path(__file__).parent,
            prompt_file="agent_prompt.yaml",
            prompt_loader=load_security_reviewer_prompt,
            tool_provider=get_agent_tools,
            model_config=switchable_anthropic_agent_model_config(
                model=settings.SECURITY_REVIEWER_AGENT_MODEL,
                temperature=settings.SECURITY_REVIEWER_AGENT_TEMPERATURE,
                extra_headers=settings.SECURITY_REVIEWER_AGENT_EXTRA_HEADERS,
                max_tokens=settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS,
            ),
            domain_hints="repository names, PR numbers, branch names, file paths, target URLs",
            max_context_tokens=settings.MAX_CONTEXT_TOKENS,
            callbacks=_build_callbacks(unattended_ci=unattended_ci),
            instruction_builder=lambda base: _build_instruction(
                base, unattended_ci=unattended_ci
            ),
            initialization_message="Initializing Security Reviewer Agent...",
            configuration_message="Configuring Security Reviewer Agent...",
            config_logs=(
                ("Agent Model", settings.SECURITY_REVIEWER_AGENT_MODEL),
                ("Agent Temperature", settings.SECURITY_REVIEWER_AGENT_TEMPERATURE),
                ("Agent Extra Headers", settings.SECURITY_REVIEWER_AGENT_EXTRA_HEADERS),
                ("Allowed GitHub Organizations", settings.ALLOWED_GITHUB_ORGS),
                ("Pentest Enabled", settings.PENTEST_ENABLED),
            ),
            success_message="Security Reviewer Agent initialized successfully.",
        ),
        logger=logger,
    )


root_agent = build_agent()
