"""Tests for the shared, opt-in tool-result cache in src.callbacks.context_manager.

Mirrors tests/discovery_agent/callbacks/test_skill_cache_summarization.py and
test_error_handling.py's cache tests, but against the generic factories that
spec_agent/spec_coder_agent opt into via enable_tool_result_cache=True.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from unittest.mock import AsyncMock, MagicMock

import pytest
from google.adk.models.llm_request import LlmRequest
from google.genai import types

import src.tools as _tools_pkg
from src.callbacks.context_manager import (
    _CACHE_CLEARING_TOOL_NAMES,
    _CACHE_INVALIDATING_TOOL_PATH_ARGS,
    _CREDS_BLOCK_HEADER,
    _FILE_CACHE_STATE_KEY,
    _MEMORY_ACK_TEXT,
    _PROC_BLOCK_HEADER,
    _SKILL_CACHE_SECTION_MARKER,
    _SKILL_CACHE_STATE_KEY,
    _evict_oldest,
    _inject_file_cache_context,
    _inject_skill_cache_context,
    _normalize_cache_path,
    _strip_long_term_memory_messages,
    _strip_reinjectable_cache_messages,
    _touch_lru,
    make_handle_mcp_errors,
)
from src.config.settings import settings


def _make_tool(name: str) -> MagicMock:
    tool = MagicMock()
    tool.name = name
    tool.run_async = AsyncMock(return_value={"content": "hello world", "path": "f.py"})
    return tool


def _make_tool_context() -> MagicMock:
    ctx = MagicMock()
    ctx.session.id = "session-1"
    ctx.invocation_id = "inv-1"
    ctx.state = {}
    return ctx


@pytest.mark.asyncio
async def test_read_text_file_cached_and_served_from_cache_when_enabled() -> None:
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    tool = _make_tool("read_text_file")
    ctx = _make_tool_context()
    args = {"file_path": "foo.py", "start_line": 1, "max_lines": 0}

    first = await handle_mcp_errors(tool, args, ctx)
    # The first (real) call result passes through spotlighting.
    assert "hello world" in first["content"]
    assert tool.run_async.call_count == 1
    assert _FILE_CACHE_STATE_KEY in ctx.state

    second = await handle_mcp_errors(tool, args, ctx)
    # Cache hit returns the pre-spotlight raw result stored on the first call.
    assert second == {"content": "hello world", "path": "f.py"}
    # Second call must be served from cache, not a real re-read.
    assert tool.run_async.call_count == 1


@pytest.mark.asyncio
async def test_oversized_result_is_rejected_and_never_cached() -> None:
    """A result exceeding max_token_length must be rejected before it can
    reach the cache. Caching first and checking the token count afterwards
    would let a later cache HIT for the same args return the full oversized
    result directly, bypassing this check entirely on every call after the
    first.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=1, enable_tool_result_cache=True
    )
    tool = _make_tool("read_text_file")
    ctx = _make_tool_context()
    args = {"file_path": "foo.py", "start_line": 1, "max_lines": 0}

    first = await handle_mcp_errors(tool, args, ctx)
    assert first["error"] == "RESULT_TOO_LONG"
    assert ctx.state.get(_FILE_CACHE_STATE_KEY, {}) == {}

    second = await handle_mcp_errors(tool, args, ctx)
    assert second["error"] == "RESULT_TOO_LONG"
    # A real re-read both times — never served from a cached oversized result.
    assert tool.run_async.call_count == 2


@pytest.mark.asyncio
async def test_read_text_file_not_cached_when_disabled() -> None:
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=False
    )
    tool = _make_tool("read_text_file")
    ctx = _make_tool_context()
    args = {"file_path": "foo.py", "start_line": 1, "max_lines": 0}

    await handle_mcp_errors(tool, args, ctx)
    await handle_mcp_errors(tool, args, ctx)

    assert tool.run_async.call_count == 2
    assert _FILE_CACHE_STATE_KEY not in ctx.state


@pytest.mark.asyncio
async def test_load_skill_cached_and_served_from_cache_when_enabled() -> None:
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    tool = MagicMock()
    tool.name = "load_skill"
    tool.run_async = AsyncMock(
        return_value={"skill_name": "web-discovery", "instructions": "RULES"}
    )
    ctx = _make_tool_context()
    args = {"skill_name": "web-discovery"}

    first = await handle_mcp_errors(tool, args, ctx)
    # The first (real) call result passes through spotlighting.
    assert "RULES" in first["instructions"]
    assert ctx.state[_SKILL_CACHE_STATE_KEY]["web-discovery"] == "RULES"

    second = await handle_mcp_errors(tool, args, ctx)
    assert second == {"skill_name": "web-discovery", "instructions": "RULES"}
    assert tool.run_async.call_count == 1


@pytest.mark.asyncio
async def test_load_skill_resource_uses_canonical_file_path_for_cache_key() -> None:
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    tool = _make_tool("load_skill_resource")

    async def load_requested_resource(*, args: dict, tool_context: object) -> dict:
        del tool_context
        return {
            "skill_name": args["skill_name"],
            "file_path": args["file_path"],
            "content": f"content:{args['file_path']}",
        }

    tool.run_async = AsyncMock(side_effect=load_requested_resource)
    ctx = _make_tool_context()

    for file_path in ("references/reporting.md", "references/signup.md"):
        await handle_mcp_errors(
            tool,
            {"skill_name": "web-discovery", "file_path": file_path},
            ctx,
        )

    assert set(ctx.state[_FILE_CACHE_STATE_KEY]) == {
        "web-discovery/references/reporting.md",
        "web-discovery/references/signup.md",
    }

    await handle_mcp_errors(
        tool,
        {
            "skill_name": "web-discovery",
            "file_path": "references/reporting.md",
        },
        ctx,
    )
    assert tool.run_async.call_count == 2


@pytest.mark.asyncio
async def test_load_skill_resource_rejects_mismatched_response_identity() -> None:
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    tool = _make_tool("load_skill_resource")
    tool.run_async = AsyncMock(
        return_value={
            "skill_name": "daily-your-org-qa-common",
            "file_path": "references/reporting.md",
            "content": "wrong resource",
        }
    )
    ctx = _make_tool_context()

    result = await handle_mcp_errors(
        tool,
        {
            "skill_name": "web-discovery",
            "file_path": "references/signup.md",
        },
        ctx,
    )

    assert result["error"] == "SKILL_RESOURCE_MISMATCH"
    assert _FILE_CACHE_STATE_KEY not in ctx.state


@pytest.mark.asyncio
async def test_browser_save_path_invalidates_cached_file_read() -> None:
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    tool = _make_tool("browser_tool")
    tool.run_async = AsyncMock(return_value={"ok": True})
    ctx = _make_tool_context()
    ctx.state = {
        _FILE_CACHE_STATE_KEY: {
            "/tmp/capture.txt:1:0": {"content": "old capture"},
            "web-discovery/references/reporting.md": {"content": "keep"},
        }
    }

    await handle_mcp_errors(
        tool,
        {"action": "snapshot", "savePath": "/tmp/capture.txt"},
        ctx,
    )

    cache = ctx.state[_FILE_CACHE_STATE_KEY]
    assert "/tmp/capture.txt:1:0" not in cache
    assert "web-discovery/references/reporting.md" in cache


@pytest.mark.asyncio
async def test_file_cache_evicts_oldest_entries_beyond_max() -> None:
    """A long thread that keeps discovering new files must not grow the
    injected FILE CACHE block without bound — that both balloons token cost
    and busts Anthropic prompt caching every turn (see
    settings.DISCOVERY_FILE_CACHE_MAX_ENTRIES's docstring).
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    tool = _make_tool("read_text_file")
    ctx = _make_tool_context()

    for i in range(settings.DISCOVERY_FILE_CACHE_MAX_ENTRIES + 10):
        await handle_mcp_errors(
            tool, {"file_path": f"file_{i}.py", "start_line": 1, "max_lines": 0}, ctx
        )

    file_cache = ctx.state[_FILE_CACHE_STATE_KEY]
    assert len(file_cache) == settings.DISCOVERY_FILE_CACHE_MAX_ENTRIES
    # Oldest entries were evicted; most recent ones survive.
    assert "file_0.py:1:0" not in file_cache
    assert f"file_{settings.DISCOVERY_FILE_CACHE_MAX_ENTRIES + 9}.py:1:0" in file_cache


@pytest.mark.asyncio
async def test_skill_cache_evicts_oldest_entries_beyond_max() -> None:
    """Mirrors test_file_cache_evicts_oldest_entries_beyond_max for the
    load_skill cache — the two eviction code paths are symmetric, but were
    previously only covered for files; a future refactor that skips
    _evict_oldest on the skill-cache store path would otherwise go
    undetected.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    tool = MagicMock()
    tool.name = "load_skill"
    tool.run_async = AsyncMock(
        return_value={"skill_name": "placeholder", "instructions": "RULES"}
    )
    ctx = _make_tool_context()

    for i in range(settings.DISCOVERY_SKILL_CACHE_MAX_ENTRIES + 5):
        await handle_mcp_errors(tool, {"skill_name": f"skill_{i}"}, ctx)

    skill_cache = ctx.state[_SKILL_CACHE_STATE_KEY]
    assert len(skill_cache) == settings.DISCOVERY_SKILL_CACHE_MAX_ENTRIES
    assert "skill_0" not in skill_cache
    assert f"skill_{settings.DISCOVERY_SKILL_CACHE_MAX_ENTRIES + 4}" in skill_cache


@pytest.mark.asyncio
async def test_file_cache_hit_refreshes_lru_position_so_hot_file_survives() -> None:
    """A cache HIT must move the entry to the newest position (true LRU),
    not leave it at its original insertion slot — otherwise a frequently
    re-read "hot" file is the first evicted once the cap is hit, while a
    rarely-touched file that merely happened to be inserted more recently
    survives. See _touch_lru.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    tool = _make_tool("read_text_file")
    ctx = _make_tool_context()
    max_entries = settings.DISCOVERY_FILE_CACHE_MAX_ENTRIES

    for i in range(max_entries):
        await handle_mcp_errors(
            tool, {"file_path": f"file_{i}.py", "start_line": 1, "max_lines": 0}, ctx
        )

    # Re-read the OLDEST entry — a cache hit that must refresh its position.
    await handle_mcp_errors(
        tool, {"file_path": "file_0.py", "start_line": 1, "max_lines": 0}, ctx
    )
    assert tool.run_async.call_count == max_entries  # still a hit, no real re-read

    # One more new entry pushes the cache one over the cap, forcing an eviction.
    await handle_mcp_errors(
        tool, {"file_path": "new_file.py", "start_line": 1, "max_lines": 0}, ctx
    )

    file_cache = ctx.state[_FILE_CACHE_STATE_KEY]
    assert len(file_cache) == max_entries
    # file_0.py was touched after being oldest — it must survive.
    assert "file_0.py:1:0" in file_cache
    # file_1.py was never touched again after its initial insert — it's now
    # the true oldest and must be the one evicted instead.
    assert "file_1.py:1:0" not in file_cache


class TestTouchLru:
    """_touch_lru returns whether it actually reordered anything, so callers
    can skip persisting a no-op touch. ADK's session State only marks a key
    dirty for persistence via an explicit __setitem__ call — mutating an
    in-place dict doesn't get diffed — so reassigning on every hit (not just
    ones that actually reordered something) would add a real, measurable
    extra persistence write to what should be caching's cheap, no-I/O path.
    """

    def test_returns_false_and_is_a_noop_when_key_already_newest(self) -> None:
        cache = {"a": 1, "b": 2, "c": 3}
        assert _touch_lru(cache, "c") is False
        assert list(cache.items()) == [("a", 1), ("b", 2), ("c", 3)]

    def test_returns_true_and_reorders_when_key_is_not_newest(self) -> None:
        cache = {"a": 1, "b": 2, "c": 3}
        assert _touch_lru(cache, "a") is True
        assert list(cache.items()) == [("b", 2), ("c", 3), ("a", 1)]

    def test_returns_false_and_is_a_noop_when_key_is_missing(self) -> None:
        """All current callers guard with `if key in cache` first, so this is
        unreachable in practice today — but a future caller that forgets the
        guard must get a safe no-op, not a KeyError from cache.pop(key).
        """
        cache = {"a": 1, "b": 2}
        assert _touch_lru(cache, "missing") is False
        assert list(cache.items()) == [("a", 1), ("b", 2)]


class TestNormalizeCachePath:
    """A malformed tool call can pass file_path=None explicitly (args.get(key,
    default) does not fall back from an explicit None) — _normalize_cache_path
    must not let that stringify into a real-looking "None:..." cache key.
    """

    def test_none_normalizes_to_empty_string(self) -> None:
        assert _normalize_cache_path(None) == ""

    def test_empty_string_normalizes_to_empty_string(self) -> None:
        assert _normalize_cache_path("") == ""

    def test_dotted_relative_path_normalizes_like_plain_path(self) -> None:
        assert _normalize_cache_path("./src/foo.py") == "src/foo.py"

    def test_leading_dotdot_path_normalizes_to_empty_string(self) -> None:
        """A path that still starts with ".." after normpath has nothing to
        cancel against, so it could resolve to the same file as an
        already-cached plain-relative key without any way to prove it —
        normalize to "" (the same "never cache/match under an ambiguous key"
        treatment as a missing file_path) rather than risk a write under
        this spelling silently failing to invalidate a stale read.
        """
        assert _normalize_cache_path("../../workspace/src/foo.py") == ""


@pytest.mark.asyncio
async def test_read_text_file_with_none_file_path_is_never_cached() -> None:
    """A read_text_file call with a missing/None file_path must never be
    cached at all — not under a "None:..." key, and not under a shared,
    meaningless ":<start>:<max>" key either, since a *different* malformed
    call at the same line range could later spuriously cache-hit and be
    served stale content from an unrelated earlier malformed call.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    tool = _make_tool("read_text_file")
    ctx = _make_tool_context()

    await handle_mcp_errors(
        tool, {"file_path": None, "start_line": 1, "max_lines": 0}, ctx
    )
    await handle_mcp_errors(
        tool, {"file_path": None, "start_line": 1, "max_lines": 0}, ctx
    )

    # Never cached at all, so it's a real tool call every time.
    assert tool.run_async.call_count == 2
    file_cache = ctx.state.get(_FILE_CACHE_STATE_KEY, {})
    assert "None:1:0" not in file_cache
    assert ":1:0" not in file_cache


@pytest.mark.asyncio
async def test_load_skill_resource_with_missing_args_is_never_cached() -> None:
    """A load_skill_resource call with missing/None skill_name and/or file_path
    must never be cached — otherwise two different malformed calls collide
    under the same "None/None" or "/" key and one serves the other's stale
    result. Mirrors test_read_text_file_with_none_file_path_is_never_cached
    for the read_text_file side of the shared cache.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    tool = _make_tool("load_skill_resource")
    tool.run_async = AsyncMock(return_value={"content": "hello"})
    ctx = _make_tool_context()

    await handle_mcp_errors(tool, {"skill_name": None, "file_path": None}, ctx)
    await handle_mcp_errors(tool, {"skill_name": None, "file_path": None}, ctx)

    # Never cached at all, so it's a real tool call every time.
    assert tool.run_async.call_count == 2
    file_cache = ctx.state.get(_FILE_CACHE_STATE_KEY, {})
    assert "None/None" not in file_cache
    assert "/" not in file_cache


@pytest.mark.asyncio
async def test_load_skill_with_missing_skill_name_is_never_cached() -> None:
    """A load_skill call with a missing/None skill_name must never be cached —
    otherwise two different malformed calls collide under the same "" key
    and one serves the other's stale instructions. Mirrors
    test_read_text_file_with_none_file_path_is_never_cached and
    test_load_skill_resource_with_missing_args_is_never_cached for the
    load_skill side of the shared cache.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    tool = _make_tool("load_skill")
    tool.run_async = AsyncMock(
        return_value={"skill_name": None, "instructions": "do the thing"}
    )
    ctx = _make_tool_context()

    await handle_mcp_errors(tool, {"skill_name": None}, ctx)
    await handle_mcp_errors(tool, {"skill_name": None}, ctx)

    # Never cached at all, so it's a real tool call every time.
    assert tool.run_async.call_count == 2
    skill_cache = ctx.state.get(_SKILL_CACHE_STATE_KEY, {})
    assert "" not in skill_cache


@pytest.mark.asyncio
async def test_tool_call_removes_legacy_poisoned_cache_entries() -> None:
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    tool = _make_tool("load_skill")
    ctx = _make_tool_context()
    ctx.state = {
        _SKILL_CACHE_STATE_KEY: {
            "": "stale daily org rules",
            "web-discovery": "current web rules",
        },
        _FILE_CACHE_STATE_KEY: {
            "daily-your-org-qa-common/": {"content": "stale resource"},
            "/tmp/keep.txt:1:0": {"content": "keep"},
        },
    }

    result = await handle_mcp_errors(tool, {"skill_name": "web-discovery"}, ctx)

    assert result["instructions"] == "current web rules"
    assert "" not in ctx.state[_SKILL_CACHE_STATE_KEY]
    assert "daily-your-org-qa-common/" not in ctx.state[_FILE_CACHE_STATE_KEY]
    assert "/tmp/keep.txt:1:0" in ctx.state[_FILE_CACHE_STATE_KEY]
    tool.run_async.assert_not_awaited()


class _SpyDict(dict):
    """A dict that counts __setitem__ calls, to assert a state write did or
    didn't happen — a plain dict (what _make_tool_context().state normally
    is) can't be asserted against for "was this key ever (re)assigned".
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)
        self.setitem_count = 0

    def __setitem__(self, key: object, value: object) -> None:
        self.setitem_count += 1
        super().__setitem__(key, value)


@pytest.mark.asyncio
async def test_write_file_on_uncached_path_does_not_write_state() -> None:
    """A write_file call for a path that was never read via read_text_file
    drops nothing from the cache — so, mirroring _touch_lru's conditional
    reassignment on a cache hit, it must not pay a state-persistence write
    either. Most write_file/edit_file/delete_file/move_file calls target a
    file the model never read in this session, so this is the common case.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    ctx = _make_tool_context()
    ctx.state = _SpyDict()

    write_tool = _make_tool("write_file")
    await handle_mcp_errors(
        write_tool, {"file_path": "never/read.py", "content": "new"}, ctx
    )

    assert _FILE_CACHE_STATE_KEY not in ctx.state
    assert ctx.state.setitem_count == 0


@pytest.mark.asyncio
async def test_write_file_invalidates_stale_read_text_file_cache_entry() -> None:
    """After a write/edit/move/delete, a later read of the same path (even at
    a different line range) must not be served pre-mutation cached content.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    read_tool = _make_tool("read_text_file")
    ctx = _make_tool_context()

    await handle_mcp_errors(
        read_tool, {"file_path": "src/foo.py", "start_line": 1, "max_lines": 0}, ctx
    )
    assert "src/foo.py:1:0" in ctx.state[_FILE_CACHE_STATE_KEY]

    write_tool = _make_tool("write_file")
    await handle_mcp_errors(
        write_tool, {"file_path": "src/foo.py", "content": "new content"}, ctx
    )

    # The stale cache entry for the mutated file must be gone.
    assert "src/foo.py:1:0" not in ctx.state[_FILE_CACHE_STATE_KEY]

    # A later read at a *different* line range must hit the real tool, not a
    # stale cache entry that happens to still be keyed differently.
    await handle_mcp_errors(
        read_tool, {"file_path": "src/foo.py", "start_line": 1, "max_lines": 0}, ctx
    )
    assert read_tool.run_async.call_count == 2


@pytest.mark.asyncio
async def test_move_file_invalidates_cache_for_both_source_and_destination() -> None:
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    read_tool = _make_tool("read_text_file")
    ctx = _make_tool_context()

    await handle_mcp_errors(
        read_tool, {"file_path": "old/path.py", "start_line": 1, "max_lines": 0}, ctx
    )
    ctx.state[_FILE_CACHE_STATE_KEY]["new/path.py:1:0"] = {"content": "stale"}
    assert "old/path.py:1:0" in ctx.state[_FILE_CACHE_STATE_KEY]
    assert "new/path.py:1:0" in ctx.state[_FILE_CACHE_STATE_KEY]

    move_tool = _make_tool("move_file")
    await handle_mcp_errors(
        move_tool,
        {"source_path": "old/path.py", "destination_path": "new/path.py"},
        ctx,
    )

    assert "old/path.py:1:0" not in ctx.state[_FILE_CACHE_STATE_KEY]
    assert "new/path.py:1:0" not in ctx.state[_FILE_CACHE_STATE_KEY]


@pytest.mark.asyncio
async def test_write_file_invalidates_cache_entry_with_differently_spelled_path() -> (
    None
):
    """A read using one path spelling and a later write using an equivalent
    but differently-spelled path (e.g. a leading "./") must still invalidate
    the stale entry — both the cache key and the invalidation lookup are
    normalized the same way (see _normalize_cache_path).
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    read_tool = _make_tool("read_text_file")
    ctx = _make_tool_context()

    await handle_mcp_errors(
        read_tool, {"file_path": "src/foo.py", "start_line": 1, "max_lines": 0}, ctx
    )
    assert "src/foo.py:1:0" in ctx.state[_FILE_CACHE_STATE_KEY]

    write_tool = _make_tool("write_file")
    await handle_mcp_errors(
        write_tool, {"file_path": "./src/foo.py", "content": "new content"}, ctx
    )

    assert "src/foo.py:1:0" not in ctx.state[_FILE_CACHE_STATE_KEY]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "extra_args"),
    [
        ("edit_file", {"search_pattern": "old", "replace_with": "new"}),
        ("delete_file", {}),
    ],
)
async def test_edit_and_delete_file_invalidate_stale_cache_entry(
    tool_name: str, extra_args: dict
) -> None:
    """edit_file/delete_file share _invalidate_file_cache_for_path with
    write_file/move_file (see _CACHE_INVALIDATING_TOOL_PATH_ARGS) — verify
    each independently instead of relying on write_file's coverage alone.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    read_tool = _make_tool("read_text_file")
    ctx = _make_tool_context()

    await handle_mcp_errors(
        read_tool, {"file_path": "src/bar.py", "start_line": 1, "max_lines": 0}, ctx
    )
    assert "src/bar.py:1:0" in ctx.state[_FILE_CACHE_STATE_KEY]

    mutating_tool = _make_tool(tool_name)
    await handle_mcp_errors(
        mutating_tool, {"file_path": "src/bar.py", **extra_args}, ctx
    )

    assert "src/bar.py:1:0" not in ctx.state[_FILE_CACHE_STATE_KEY]


@pytest.mark.asyncio
async def test_write_file_invalidation_does_not_touch_skill_resource_cache() -> None:
    """load_skill_resource keys ("skill_name/path") must never be dropped by
    a read_text_file-path invalidation, even when the skill/path string
    happens to resemble the mutated file path.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    ctx = _make_tool_context()
    # A skill-resource key that shares a prefix with the file path below,
    # to prove the "src/foo.py:" prefix match can't accidentally catch it.
    ctx.state[_FILE_CACHE_STATE_KEY] = {"src/foo.py/readme.md": {"content": "docs"}}

    write_tool = _make_tool("write_file")
    await handle_mcp_errors(
        write_tool, {"file_path": "src/foo.py", "content": "new content"}, ctx
    )

    assert "src/foo.py/readme.md" in ctx.state[_FILE_CACHE_STATE_KEY]


@pytest.mark.asyncio
async def test_write_file_invalidation_does_not_evict_skill_with_colon_in_name() -> (
    None
):
    """A load_skill_resource key for a skill name containing a colon (e.g.
    "v2:my-skill" -> key "v2:my-skill/readme.md") must not be evicted by a
    write to a bare-named file ("v2") that happens to share that prefix.

    The plain startswith(f"{file_path}:") prefix check alone can't tell
    "v2:my-skill/readme.md" apart from a real read_text_file key here — both
    start with "v2:" — so _invalidate_file_cache_for_path also requires the
    matched key to end in the ":<digits>:<digits>" suffix every real
    read_text_file key has.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    ctx = _make_tool_context()
    ctx.state[_FILE_CACHE_STATE_KEY] = {"v2:my-skill/readme.md": {"content": "docs"}}

    write_tool = _make_tool("write_file")
    await handle_mcp_errors(write_tool, {"file_path": "v2", "content": "new"}, ctx)

    assert "v2:my-skill/readme.md" in ctx.state[_FILE_CACHE_STATE_KEY]


@pytest.mark.asyncio
async def test_write_file_error_result_does_not_invalidate_cache() -> None:
    """A write_file call that fails (returns an error) must not evict the
    still-valid cache entry for that path — the file on disk never changed,
    so the cached content is still accurate.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    read_tool = _make_tool("read_text_file")
    ctx = _make_tool_context()

    await handle_mcp_errors(
        read_tool, {"file_path": "src/foo.py", "start_line": 1, "max_lines": 0}, ctx
    )
    assert "src/foo.py:1:0" in ctx.state[_FILE_CACHE_STATE_KEY]

    failing_write_tool = MagicMock()
    failing_write_tool.name = "write_file"
    failing_write_tool.run_async = AsyncMock(
        return_value={"error": "permission denied"}
    )
    await handle_mcp_errors(
        failing_write_tool, {"file_path": "src/foo.py", "content": "new"}, ctx
    )

    assert "src/foo.py:1:0" in ctx.state[_FILE_CACHE_STATE_KEY]


@pytest.mark.asyncio
async def test_write_file_with_non_dict_result_still_invalidates_cache() -> None:
    """Every current file_system_*.py write_file/edit_file/delete_file/
    move_file variant is type-annotated to return dict[str, Any], but the
    invalidation guard must not silently no-op if a future variant returned
    a plain string on success instead — that would reintroduce the exact
    stale-cache bug this PR fixes for apply_patch/run_command, just for the
    path-based registry instead. A non-dict result is treated the same as
    apply_patch/run_command's unconditional clear: invalidate regardless,
    since the worst case is an avoidable re-read, not stale content served
    forever.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    read_tool = _make_tool("read_text_file")
    ctx = _make_tool_context()

    await handle_mcp_errors(
        read_tool, {"file_path": "src/foo.py", "start_line": 1, "max_lines": 0}, ctx
    )
    assert "src/foo.py:1:0" in ctx.state[_FILE_CACHE_STATE_KEY]

    string_returning_write_tool = MagicMock()
    string_returning_write_tool.name = "write_file"
    string_returning_write_tool.run_async = AsyncMock(return_value="ok, file written")
    await handle_mcp_errors(
        string_returning_write_tool, {"file_path": "src/foo.py", "content": "new"}, ctx
    )

    assert "src/foo.py:1:0" not in ctx.state[_FILE_CACHE_STATE_KEY]


def test_apply_patch_and_run_command_are_registered_as_cache_clearing() -> None:
    """apply_patch/run_command can't use _CACHE_INVALIDATING_TOOL_PATH_ARGS
    like write_file/edit_file/delete_file/move_file: both return a plain
    string (not a dict), and neither takes a clean file_path-style arg
    (apply_patch's only arg is the *patch file's own* path, not the files it
    patches; run_command takes an arbitrary command list). Pins that both
    are still covered via the cache-clearing fallback instead of being
    silently forgotten because they don't fit the usual shape.
    """
    assert "apply_patch" in _CACHE_CLEARING_TOOL_NAMES
    assert "run_command" in _CACHE_CLEARING_TOOL_NAMES


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_name", ["apply_patch", "run_command", "openspec_write_artifacts"]
)
async def test_apply_patch_and_run_command_clear_entire_file_cache(
    tool_name: str,
) -> None:
    """Neither tool can be targeted at a specific cached file_path (see
    test_apply_patch_and_run_command_are_registered_as_cache_clearing), so
    instead of leaving stale content behind indefinitely after either runs,
    calling either clears the whole file cache.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    read_tool = _make_tool("read_text_file")
    ctx = _make_tool_context()

    await handle_mcp_errors(
        read_tool, {"file_path": "src/foo.py", "start_line": 1, "max_lines": 0}, ctx
    )
    assert ctx.state[_FILE_CACHE_STATE_KEY]  # non-empty

    mutating_tool = MagicMock()
    mutating_tool.name = tool_name
    # apply_patch/run_command return a plain string, not a dict.
    mutating_tool.run_async = AsyncMock(return_value="ok")
    await handle_mcp_errors(mutating_tool, {}, ctx)

    assert ctx.state[_FILE_CACHE_STATE_KEY] == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["apply_patch", "run_command"])
async def test_apply_patch_and_run_command_clear_cache_even_with_oversized_output(
    tool_name: str,
) -> None:
    """Cache clearing must run even when the mutating tool's own output is
    too large to return to the model (RESULT_TOO_LONG). A verbose
    git-apply log or chatty shell command's stdout doesn't make the file
    mutation on disk any less real — the oversized-result rejection is
    about what the caller receives, not whether a real mutation happened,
    and must never skip invalidation/clearing as a side effect.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    read_tool = _make_tool("read_text_file")
    ctx = _make_tool_context()

    await handle_mcp_errors(
        read_tool, {"file_path": "src/foo.py", "start_line": 1, "max_lines": 0}, ctx
    )
    assert ctx.state[_FILE_CACHE_STATE_KEY]  # non-empty

    mutating_tool = MagicMock()
    mutating_tool.name = tool_name
    # Large enough to exceed max_token_length=100_000 on its own.
    mutating_tool.run_async = AsyncMock(
        return_value="a very long command output " * 100_000
    )
    result = await handle_mcp_errors(mutating_tool, {}, ctx)

    assert result["error"] == "RESULT_TOO_LONG"
    assert ctx.state[_FILE_CACHE_STATE_KEY] == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["apply_patch", "run_command"])
async def test_apply_patch_and_run_command_clear_entire_skill_cache(
    tool_name: str,
) -> None:
    """apply_patch/run_command can rewrite a skill definition file (e.g. a
    SKILL.md instructions file) just as easily as any other file on disk, so
    the cache-clearing fallback must clear the load_skill instructions cache
    alongside the file cache — otherwise the agent keeps following
    pre-patch skill instructions for the rest of the session.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    load_skill_tool = _make_tool("load_skill")
    load_skill_tool.run_async = AsyncMock(
        return_value={"skill_name": "my-skill", "instructions": "do the thing"}
    )
    ctx = _make_tool_context()

    await handle_mcp_errors(load_skill_tool, {"skill_name": "my-skill"}, ctx)
    assert ctx.state[_SKILL_CACHE_STATE_KEY]  # non-empty

    mutating_tool = MagicMock()
    mutating_tool.name = tool_name
    # apply_patch/run_command return a plain string, not a dict.
    mutating_tool.run_async = AsyncMock(return_value="ok")
    await handle_mcp_errors(mutating_tool, {}, ctx)

    assert ctx.state[_SKILL_CACHE_STATE_KEY] == {}


@pytest.mark.asyncio
async def test_write_file_invalidates_even_with_oversized_result() -> None:
    """Same principle as the apply_patch/run_command case above, applied to
    the path-based registry: a write_file call whose own result happens to
    be oversized must still invalidate the cache entry for that path before
    the RESULT_TOO_LONG rejection, not instead of it.
    """
    handle_mcp_errors = make_handle_mcp_errors(
        max_token_length=100_000, enable_tool_result_cache=True
    )
    read_tool = _make_tool("read_text_file")
    ctx = _make_tool_context()

    await handle_mcp_errors(
        read_tool, {"file_path": "src/foo.py", "start_line": 1, "max_lines": 0}, ctx
    )
    assert "src/foo.py:1:0" in ctx.state[_FILE_CACHE_STATE_KEY]

    oversized_write_tool = MagicMock()
    oversized_write_tool.name = "write_file"
    # Large enough to exceed max_token_length=100_000 on its own.
    oversized_write_tool.run_async = AsyncMock(
        return_value={"success": True, "echo": "way too much content " * 100_000}
    )
    result = await handle_mcp_errors(
        oversized_write_tool, {"file_path": "src/foo.py", "content": "new"}, ctx
    )

    assert result["error"] == "RESULT_TOO_LONG"
    assert "src/foo.py:1:0" not in ctx.state[_FILE_CACHE_STATE_KEY]


class TestEvictOldest:
    """Direct unit tests for _evict_oldest's edge cases (settings misconfig)."""

    def test_positive_cap_evicts_down_to_cap(self) -> None:
        cache = {f"k{i}": i for i in range(10)}
        _evict_oldest(cache, 5)
        assert cache == {f"k{i}": i for i in range(5, 10)}

    def test_zero_cap_empties_cache_without_crashing(self) -> None:
        cache = {"a": 1, "b": 2, "c": 3}
        _evict_oldest(cache, 0)
        assert cache == {}

    def test_negative_cap_empties_cache_without_crashing(self) -> None:
        cache = {"a": 1, "b": 2, "c": 3}
        _evict_oldest(cache, -5)
        assert cache == {}

    def test_negative_cap_on_already_empty_cache_does_not_raise(self) -> None:
        cache: dict = {}
        _evict_oldest(cache, -5)  # must not raise StopIteration
        assert cache == {}


def test_inject_skill_cache_always_injects_all_cached_skills() -> None:
    summary = types.Content(
        role="user",
        parts=[
            types.Part(
                text="[CONTEXT SUMMARY — completed history only.]\n\nExplored the site."
            )
        ],
    )
    llm_request = LlmRequest(contents=[summary])
    callback_context = MagicMock()
    callback_context.state = {
        _SKILL_CACHE_STATE_KEY: {
            "web-discovery": "WEB DISCOVERY RULES",
            "spec-based-coder": "CODER RULES",
        }
    }

    _inject_skill_cache_context(callback_context, llm_request)

    text = llm_request.contents[0].parts[0].text
    assert "### Skill: web-discovery" in text
    assert "### Skill: spec-based-coder" in text
    assert _SKILL_CACHE_SECTION_MARKER in text


def test_inject_file_cache_appends_to_context_summary() -> None:
    summary = types.Content(
        role="user",
        parts=[types.Part(text="[CONTEXT SUMMARY — completed history only.]\n\nok")],
    )
    llm_request = LlmRequest(contents=[summary])
    callback_context = MagicMock()
    callback_context.state = {
        _FILE_CACHE_STATE_KEY: {"src/foo.py:1:0": {"content": "print('hi')"}}
    }

    _inject_file_cache_context(callback_context, llm_request)

    text = llm_request.contents[0].parts[0].text
    assert "src/foo.py" in text
    assert "print('hi')" in text


def test_inject_file_cache_shows_full_key_for_skill_resource_with_colon_in_skill_name() -> (
    None
):
    """A load_skill_resource cache key ("skill_name/path") can itself contain
    a colon if the skill name does — e.g. "v2:my-skill/readme.md". Splitting
    on ":" like a read_text_file key would take "v2" as file_path in the
    section header, displaying a misleading truncated identifier instead of
    the real skill-resource key. The header must show the full key for any
    entry that isn't shaped like a read_text_file key.
    """
    summary = types.Content(
        role="user",
        parts=[types.Part(text="[CONTEXT SUMMARY — completed history only.]\n\nok")],
    )
    llm_request = LlmRequest(contents=[summary])
    callback_context = MagicMock()
    callback_context.state = {
        _FILE_CACHE_STATE_KEY: {
            "v2:my-skill/readme.md": {"content": "skill resource content"}
        }
    }

    _inject_file_cache_context(callback_context, llm_request)

    text = llm_request.contents[0].parts[0].text
    assert '"v2:my-skill/readme.md"' in text
    assert '### "v2"' not in text


def test_inject_file_cache_marks_truncated_content_with_reload_instruction() -> None:
    """A file whose cached content exceeds the per-file char cap must be
    marked [TRUNCATED] with an explicit read_text_file() call-to-action.

    The section header otherwise tells the model "do NOT re-read" every
    listed entry — without this per-entry override, a truncated file would
    silently look complete and the agent would act on partial content with
    no signal to reload it.
    """
    oversized_content = "x" * (settings.DISCOVERY_FILE_CACHE_MAX_CHARS_PER_FILE + 1)
    summary = types.Content(
        role="user",
        parts=[types.Part(text="[CONTEXT SUMMARY — completed history only.]\n\nok")],
    )
    llm_request = LlmRequest(contents=[summary])
    callback_context = MagicMock()
    callback_context.state = {
        _FILE_CACHE_STATE_KEY: {"src/big.py:1:0": {"content": oversized_content}}
    }

    _inject_file_cache_context(callback_context, llm_request)

    text = llm_request.contents[0].parts[0].text
    assert "[TRUNCATED" in text
    assert 'read_text_file(file_path="src/big.py"' in text


def test_inject_file_cache_marks_truncated_skill_resource_with_correct_reload_instruction() -> (
    None
):
    """_FILE_CACHE_STATE_KEY is shared by read_text_file ("path:start:max"
    keys) and load_skill_resource ("skill_name/path" keys, no trailing
    ":<int>:<int>"). A truncated load_skill_resource entry must be told to
    reload via load_skill_resource(skill_name=..., file_path=...), not via
    read_text_file with a nonsensical file_path — the two key shapes share
    this injection loop and must not be conflated.
    """
    oversized_content = "x" * (settings.DISCOVERY_FILE_CACHE_MAX_CHARS_PER_FILE + 1)
    summary = types.Content(
        role="user",
        parts=[types.Part(text="[CONTEXT SUMMARY — completed history only.]\n\nok")],
    )
    llm_request = LlmRequest(contents=[summary])
    callback_context = MagicMock()
    callback_context.state = {
        _FILE_CACHE_STATE_KEY: {
            "web-discovery/readme.md": {"content": oversized_content}
        }
    }

    _inject_file_cache_context(callback_context, llm_request)

    text = llm_request.contents[0].parts[0].text
    assert "[TRUNCATED" in text
    assert (
        'load_skill_resource(skill_name="web-discovery", file_path="readme.md")' in text
    )
    assert "read_text_file(" not in text


def test_cache_injection_removes_legacy_poisoned_entries() -> None:
    state: dict = {
        _SKILL_CACHE_STATE_KEY: {
            "": "stale skill instructions",
            "web-discovery": "current skill instructions",
        },
        _FILE_CACHE_STATE_KEY: {
            "daily-your-org-qa-common/": {"content": "stale resource content"},
            "/tmp/keep.txt:1:0": {"content": "current file content"},
        },
    }
    summary = types.Content(
        role="user",
        parts=[types.Part(text="[CONTEXT SUMMARY — completed history only.]\n\nok")],
    )
    llm_request = LlmRequest(contents=[summary])
    callback_context = MagicMock()
    callback_context.state = state

    _inject_file_cache_context(callback_context, llm_request)
    _inject_skill_cache_context(callback_context, llm_request)

    text = llm_request.contents[0].parts[0].text
    assert "stale skill instructions" not in text
    assert "stale resource content" not in text
    assert "current skill instructions" in text
    assert "current file content" in text
    assert "" not in state[_SKILL_CACHE_STATE_KEY]
    assert "daily-your-org-qa-common/" not in state[_FILE_CACHE_STATE_KEY]


def test_inject_skill_cache_marks_truncated_instructions_with_reload_instruction() -> (
    None
):
    """Cached skill instructions exceeding the per-skill char cap must be
    marked [TRUNCATED] with an explicit load_skill() call-to-action — the
    header otherwise tells the model these skills are "ALREADY LOADED" and
    to follow them "without calling load_skill again".
    """
    oversized_instructions = "y" * (
        settings.DISCOVERY_SKILL_CACHE_MAX_CHARS_PER_SKILL + 1
    )
    summary = types.Content(
        role="user",
        parts=[types.Part(text="[CONTEXT SUMMARY — completed history only.]\n\nok")],
    )
    llm_request = LlmRequest(contents=[summary])
    callback_context = MagicMock()
    callback_context.state = {
        _SKILL_CACHE_STATE_KEY: {"web-discovery": oversized_instructions}
    }

    _inject_skill_cache_context(callback_context, llm_request)

    text = llm_request.contents[0].parts[0].text
    assert "[TRUNCATED" in text
    assert 'load_skill(skill_name="web-discovery")' in text


def test_strip_reinjectable_cache_messages_removes_standalone_pair() -> None:
    contents = [
        types.Content(role="model", parts=[types.Part(text="[Skill cache loaded.]")]),
        types.Content(
            role="user",
            parts=[
                types.Part(
                    text=(
                        "[SKILL CACHE — previously loaded skills, follow]\n"
                        f"{_SKILL_CACHE_SECTION_MARKER}\n### Skill: x\nbody\n"
                    )
                )
            ],
        ),
        types.Content(role="user", parts=[types.Part(text="keep this message")]),
    ]

    kept = _strip_reinjectable_cache_messages(contents)

    assert len(kept) == 1
    assert kept[0].parts[0].text == "keep this message"


def test_strip_long_term_memory_messages_removes_credential_block_and_ack() -> None:
    """Injected credential/procedure blocks must never survive into a summary.

    Mirrors discovery_agent's inject_credentials_into_context, which any
    opted-in agent (spec_agent, spec_coder_agent) now reuses as-is.
    """
    contents = [
        types.Content(
            role="user",
            parts=[
                types.Part(
                    text=(
                        f"{_CREDS_BLOCK_HEADER}\n"
                        "  - username = qa_user_1\n"
                        "  - password = s3cr3t\n"
                    )
                )
            ],
        ),
        types.Content(role="model", parts=[types.Part(text=_MEMORY_ACK_TEXT)]),
        types.Content(
            role="user",
            parts=[types.Part(text=f"{_PROC_BLOCK_HEADER}\n  - login\n")],
        ),
        types.Content(role="user", parts=[types.Part(text="real user message")]),
    ]

    kept = _strip_long_term_memory_messages(contents)

    assert len(kept) == 1
    assert kept[0].parts[0].text == "real user message"


def test_strip_long_term_memory_messages_is_noop_without_markers() -> None:
    contents = [
        types.Content(role="user", parts=[types.Part(text="hello")]),
        types.Content(role="model", parts=[types.Part(text="hi there")]),
    ]

    kept = _strip_long_term_memory_messages(contents)

    assert kept == contents


# ---------------------------------------------------------------------------
# _CACHE_INVALIDATING_TOOL_PATH_ARGS is a manually maintained registry (see
# its comment in context_manager.py). Rather than just trusting that comment,
# this asserts every public function across the file_system_*.py tool
# variants is explicitly categorized — either as a cache-invalidating
# mutation (in the registry) or as a known non-mutating tool (below) — so a
# future new tool (e.g. a patch/truncate-style function) can't silently
# start serving stale cached content just because nobody remembered to add
# it to the registry.
# ---------------------------------------------------------------------------
def _discover_file_system_tool_modules() -> tuple:
    """Discover every src.tools.file_system_*.py module dynamically instead
    of hand-listing them, so a new variant added later is automatically
    covered by test_every_public_file_system_tool_is_categorized_for_
    cache_invalidation without anyone remembering to update this file too —
    the exact kind of silent-drift the registry test itself exists to catch.
    """
    return tuple(
        importlib.import_module(module_info.name)
        for module_info in pkgutil.iter_modules(
            _tools_pkg.__path__, prefix=f"{_tools_pkg.__name__}."
        )
        if module_info.name.rsplit(".", 1)[-1].startswith("file_system_")
    )


_FILE_SYSTEM_TOOL_MODULES = _discover_file_system_tool_modules()

_KNOWN_NON_INVALIDATING_FILE_SYSTEM_TOOLS = frozenset(
    {
        # Reads / listings — never leave stale read_text_file cache content.
        "read_text_file",
        "read_file_content",
        "read_file_bytes",
        "read_media_file",
        "search_files",
        "get_file_info",
        "file_size",
        "list_directory_with_sizes",
        "directory_tree",
        # create_directory doesn't touch existing file content.
        "create_directory",
        # Path/permission helpers, not agent-facing mutation tools.
        "is_sensitive_path",
        "normalize_real_path",
        "is_path_within_allowed_dirs",
        "is_git_directory",
        "executor_session_for_path",
        "executor_path_info",
        # Error-message formatter — reads directory listings only, never mutates.
        "file_not_found_message",
    }
)


def test_file_system_tool_module_discovery_finds_known_modules() -> None:
    """Sanity-checks _discover_file_system_tool_modules against a baseline
    of modules known at the time this test was written. Discovery is
    dynamic specifically so a *new* file_system_*.py variant is
    automatically covered without anyone remembering to update this file —
    so this asserts the baseline is a *subset* of what's discovered, not
    exact equality, to avoid re-imposing that same maintenance burden on
    this test. If pkgutil discovery itself silently broke instead (e.g. a
    packaging change makes src.tools.__path__ resolve wrong), the
    categorization test below would otherwise silently pass with an empty
    module list rather than failing loudly — this catches that case.
    """
    discovered_names = {module.__name__ for module in _FILE_SYSTEM_TOOL_MODULES}
    assert discovered_names >= {
        "src.tools.file_system_allowed_paths",
        "src.tools.file_system_common",
        "src.tools.file_system_review_strict",
        "src.tools.file_system_tmp_only",
    }


def test_every_public_file_system_tool_is_categorized_for_cache_invalidation() -> None:
    """Fails if a new public function appears in any file_system_*.py
    variant without being explicitly added to either
    _CACHE_INVALIDATING_TOOL_PATH_ARGS (if it mutates file content) or
    _KNOWN_NON_INVALIDATING_FILE_SYSTEM_TOOLS above (if it deliberately
    doesn't need cache invalidation).
    """
    known = set(_CACHE_INVALIDATING_TOOL_PATH_ARGS) | (
        _KNOWN_NON_INVALIDATING_FILE_SYSTEM_TOOLS
    )
    uncategorized: set[str] = set()
    for module in _FILE_SYSTEM_TOOL_MODULES:
        for name, obj in inspect.getmembers(module, inspect.isfunction):
            if name.startswith("_") or obj.__module__ != module.__name__:
                continue
            if name not in known:
                uncategorized.add(f"{module.__name__}.{name}")

    assert not uncategorized, (
        "New file-system tool(s) found with no cache-invalidation "
        f"categorization: {sorted(uncategorized)}. Add each to either "
        "_CACHE_INVALIDATING_TOOL_PATH_ARGS in src/callbacks/context_manager.py "
        "(if it mutates file content a read_text_file cache entry could go "
        "stale against) or to this test's "
        "_KNOWN_NON_INVALIDATING_FILE_SYSTEM_TOOLS (if it deliberately "
        "doesn't need invalidation)."
    )
