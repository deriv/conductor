"""Resolve the agent from ADK callback contexts across supported versions."""

from typing import Any


def callback_agent(context: object) -> Any:
    """ADK 2 exposes agent_name publicly and the agent on invocation context."""
    agent = getattr(context, "agent", None)
    if agent is not None:
        return agent
    invocation = getattr(context, "_invocation_context", None)
    return getattr(invocation, "agent", None)
