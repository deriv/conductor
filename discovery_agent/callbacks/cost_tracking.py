"""Re-export shared cost tracking (canonical implementation in ``src.callbacks``)."""

from __future__ import annotations

from src.callbacks.cost_tracking import (
    compute_turn_cost,
    track_llm_turn_cost_after_model,
)

# Backwards-compatible name used by discovery_agent callbacks.
track_session_cost_after_model = track_llm_turn_cost_after_model

__all__ = [
    "compute_turn_cost",
    "track_llm_turn_cost_after_model",
    "track_session_cost_after_model",
]
