"""Tests for Core Brain hybrid search in supabase_tools."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from core_brain.tools import supabase_tools


def test_query_core_brain_messages_hybrid_rpc() -> None:
    client = MagicMock()
    rpc_builder = MagicMock()
    rpc_builder.execute.return_value = MagicMock(
        data=[
            {
                "channel_id": "C1",
                "message_ts": "1.0",
                "thread_root_ts": "1.0",
                "user_id": "U1",
                "sender_name": "Sample User",
                "text": "deploy staging",
                "synced_at": "2024-01-01T00:00:00+00:00",
                "similarity": 0.9,
                "hybrid_score": 0.95,
                "fts_rank": 0.1,
            }
        ]
    )
    client.rpc.return_value = rpc_builder

    with (
        patch.object(supabase_tools, "_get_client", return_value=client),
        patch.object(
            supabase_tools, "_resolve_channel_filter", return_value=(["C1"], None)
        ),
        patch.object(
            supabase_tools, "_execute_with_retry", side_effect=lambda fn, ctx: fn()
        ),
        patch.object(supabase_tools.settings, "CORE_BRAIN_EMBEDDING_ENABLED", True),
        patch.object(supabase_tools, "embed_texts", return_value=[[0.1, 0.2]]),
        patch.object(supabase_tools, "_expand_thread_contexts", return_value=[]),
    ):
        result = supabase_tools.query_core_brain_messages(query="deploy", limit=10)

    client.rpc.assert_called_once()
    assert client.rpc.call_args.args[0] == "hybrid_match_core_brain_messages"  # nosec
    assert result["count"] == 1  # nosec
    assert result["rows"][0]["hybrid_score"] == 0.95  # nosec


def test_query_core_brain_messages_fts_fallback_on_embed_failure() -> None:
    client = MagicMock()
    rpc_builder = MagicMock()
    rpc_builder.execute.return_value = MagicMock(
        data=[
            {
                "channel_id": "C1",
                "message_ts": "1.0",
                "thread_root_ts": "1.0",
                "user_id": "U1",
                "sender_name": "Sample User",
                "text": "JIRA-456",
                "synced_at": "2024-01-01T00:00:00+00:00",
                "fts_rank": 0.5,
            }
        ]
    )
    client.rpc.return_value = rpc_builder

    with (
        patch.object(supabase_tools, "_get_client", return_value=client),
        patch.object(
            supabase_tools, "_resolve_channel_filter", return_value=(["C1"], None)
        ),
        patch.object(
            supabase_tools, "_execute_with_retry", side_effect=lambda fn, ctx: fn()
        ),
        patch.object(supabase_tools.settings, "CORE_BRAIN_EMBEDDING_ENABLED", True),
        patch.object(
            supabase_tools, "embed_texts", side_effect=RuntimeError("embed down")
        ),
        patch.object(supabase_tools, "_expand_thread_contexts", return_value=[]),
    ):
        result = supabase_tools.query_core_brain_messages(query="JIRA-456", limit=5)

    assert client.rpc.call_args.args[0] == "fts_match_core_brain_messages"  # nosec
    assert result["count"] == 1  # nosec
