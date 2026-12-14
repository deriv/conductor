"""Route tool subprocess calls through shared ``run_command`` routing.

Slack and hub CI jobs both run on conductor-server; commands go to the
code-executor container (``CODE_EXECUTOR_URL``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from src.tools.command_line_allowed_paths import command_failed
from src.utils.ci_shell_routing import apply_ci_shell_routing

_EXIT_CODE_RE = re.compile(r"^Command failed with exit code (-?\d+):\n(.*)", re.DOTALL)

_RoutingPolicy = Literal["allowed", "tmp", "strict"]


@dataclass(frozen=True, slots=True)
class RoutedCommandResult:
    """Structured result mirroring ``subprocess.run`` fields."""

    stdout: str
    stderr: str
    returncode: int

    @property
    def combined(self) -> str:
        return "\n".join(part for part in (self.stdout, self.stderr) if part)


def parse_run_command_output(output: str) -> RoutedCommandResult:
    """Convert a ``run_command`` string into stdout/stderr/returncode."""
    if not command_failed(output):
        return RoutedCommandResult(stdout=output, stderr="", returncode=0)

    if output.startswith("Command not found:"):
        return RoutedCommandResult(stdout="", stderr=output, returncode=127)

    if output.startswith("Command timed out"):
        return RoutedCommandResult(stdout="", stderr=output, returncode=124)

    match = _EXIT_CODE_RE.match(output)
    if match:
        return RoutedCommandResult(
            stdout="",
            stderr=match.group(2),
            returncode=int(match.group(1)),
        )

    return RoutedCommandResult(stdout="", stderr=output, returncode=1)


def _invoke_run_command(
    policy: _RoutingPolicy,
    command: list[str],
    working_directory: str | None,
    input_text: str | None,
    env_vars: dict[str, str] | None,
) -> str:
    if policy == "tmp":
        from src.tools.command_line_tmp_only import run_command
    elif policy == "strict":
        from src.tools.command_line_strict import run_command
    else:
        from src.tools.command_line_allowed_paths import run_command

    if policy == "tmp":
        return run_command(command, working_directory, input_text)
    return run_command(command, working_directory, input_text, env_vars)


def run_routed_command(
    command: list[str],
    *,
    working_directory: str | None = None,
    input_text: str | None = None,
    env_vars: dict[str, str] | None = None,
) -> RoutedCommandResult:
    """Run via allowed-path routing (write agents and discovery tools)."""
    apply_ci_shell_routing()
    raw = _invoke_run_command(
        "allowed", command, working_directory, input_text, env_vars
    )
    return parse_run_command_output(raw)


def run_routed_tmp_command(
    command: list[str],
    *,
    working_directory: str | None = None,
    input_text: str | None = None,
) -> RoutedCommandResult:
    """Run via /tmp-only routing (api_builder validator tools)."""
    raw = _invoke_run_command("tmp", command, working_directory, input_text, None)
    return parse_run_command_output(raw)


def run_routed_command_blocking(
    command: list[str],
    *,
    working_directory: str | None = None,
    input_text: str | None = None,
    env_vars: dict[str, str] | None = None,
) -> RoutedCommandResult:
    """Backward-compatible alias; routing is synchronous now."""
    return run_routed_command(
        command,
        working_directory=working_directory,
        input_text=input_text,
        env_vars=env_vars,
    )


def run_routed_tmp_command_blocking(
    command: list[str],
    *,
    working_directory: str | None = None,
    input_text: str | None = None,
) -> RoutedCommandResult:
    """Backward-compatible alias; routing is synchronous now."""
    return run_routed_tmp_command(
        command, working_directory=working_directory, input_text=input_text
    )
