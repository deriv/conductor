"""ADK long-term memory backends."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.memory.supabase import SupabaseMemoryService

__all__ = ["SupabaseMemoryService"]


def __getattr__(name: str) -> SupabaseMemoryService:
    if name == "SupabaseMemoryService":
        from src.memory.supabase import SupabaseMemoryService

        return SupabaseMemoryService
    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)
