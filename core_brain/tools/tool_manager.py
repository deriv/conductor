"""Aggregate tools for Core Brain."""

from core_brain.tools.supabase_tools import core_brain_bundle


def get_agent_tools() -> list:
    """Return ADK tools for the Core Brain agent."""
    return core_brain_bundle()
