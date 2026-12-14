"""Offload sync ADK tools so they do not freeze the FastAPI event loop.

ADK's ``FunctionTool`` invokes sync callables inline on the uvicorn loop.
Long code-executor waits (e.g. TestMu Playwright) then block Slack
``ensure_session`` TCP connects. Wrap sync tools with :func:`offload_sync_tool`
so ADK awaits ``asyncio.to_thread`` instead — same pattern as migration
BigQuery tools.

:func:`install_function_tool_offload` also patches
``FunctionTool._invoke_callable`` so ``FunctionTool(sync_fn)`` constructed at
runtime (toolsets' ``get_tools``) cannot skip the wrap.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import inspect
import typing
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from google.adk.tools.function_tool import FunctionTool

# ponytail: dedicated pool so 100 SSE × TestMu/npm does not starve Supabase
# on the default asyncio.to_thread executor. Ceiling: 32 concurrent tools.
_TOOL_IO = ThreadPoolExecutor(max_workers=32, thread_name_prefix="adk-tools")


def _run_in_tool_pool(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Schedule *fn* on the tool pool, copying ContextVars (session workspace)."""
    ctx = contextvars.copy_context()
    loop = asyncio.get_running_loop()
    return loop.run_in_executor(_TOOL_IO, lambda: ctx.run(fn, *args, **kwargs))


_ADK_META_ATTRS = ("name", "description", "parameters", "label")
_function_tool_offload_installed = False


def _is_async_callable(target: Callable[..., Any]) -> bool:
    """Match ADK FunctionTool._invoke_callable's async detection."""
    if inspect.iscoroutinefunction(target):
        return True
    # Need the type's __call__, not callable() — we care if that method is async.
    try:
        return inspect.iscoroutinefunction(type(target).__call__)
    except AttributeError:
        return False


async def _offloaded_invoke_callable(
    _self: Any,
    target: Callable[..., Any],
    args_to_call: dict[str, Any],
) -> Any:
    """ADK FunctionTool invocation that never runs sync callables on the loop."""
    if _is_async_callable(target):
        return await target(**args_to_call)
    return await _run_in_tool_pool(target, **args_to_call)


def install_function_tool_offload() -> None:
    """Patch ADK so every FunctionTool offloads sync ``func`` to a worker.

    Registration-time :func:`offload_sync_tool` cannot see FunctionTools built
    later inside ``BaseToolset.get_tools``. Patching the class method covers
    those. Idempotent.
    """
    global _function_tool_offload_installed
    if _function_tool_offload_installed:
        return
    FunctionTool._invoke_callable = _offloaded_invoke_callable  # type: ignore[method-assign]
    _function_tool_offload_installed = True


def offload_sync_tool[F: Callable[..., Any]](fn: F) -> Callable[..., Any]:
    """Return an async ADK tool that runs *fn* in a worker thread.

    Preserves ``__name__`` / ``__doc__`` / signature for ADK schema generation,
    plus factory-set metadata (``name``, ``description``, ``parameters``,
    ``label``). Already-async callables and ADK toolset/AgentTool objects are
    returned unchanged. ``FunctionTool`` instances wrapping a sync callable are
    rebuilt around an offloaded func.

    Resolves postponed annotations on the original *fn* onto the wrapper so ADK
    schema generation does not re-evaluate names like ``ToolContext`` against
    this module's globals (which would raise ``NameError``).
    """
    if asyncio.iscoroutinefunction(fn):
        return fn

    if isinstance(fn, FunctionTool):
        wrapped_func = offload_sync_tool(fn.func)
        if wrapped_func is fn.func:
            return fn
        return FunctionTool(
            wrapped_func,
            require_confirmation=fn._require_confirmation,
        )

    # SkillToolset / MCPToolset / AgentTool — not plain FunctionTools.
    if hasattr(fn, "get_tools") or hasattr(fn, "agent"):
        return fn
    if not (inspect.isfunction(fn) or inspect.ismethod(fn)):
        # Bound factory callables often set __name__; treat as offloadable.
        if not callable(fn) or not hasattr(fn, "__name__"):
            return fn

    @functools.wraps(fn)
    async def _wrapper(*args: Any, **kwargs: Any) -> Any:
        return await _run_in_tool_pool(fn, *args, **kwargs)

    # Materialize annotations using *fn*'s globals before ADK rebinds FunctionType
    # with this wrapper's globals (where ToolContext etc. are not defined).
    hints = typing.get_type_hints(fn)
    _wrapper.__annotations__ = dict(hints)
    sig = inspect.signature(fn)
    _wrapper.__signature__ = sig.replace(  # type: ignore[attr-defined]
        parameters=[
            p.replace(annotation=hints.get(p.name, p.annotation))
            for p in sig.parameters.values()
        ],
        return_annotation=hints.get("return", sig.return_annotation),
    )

    for attr in _ADK_META_ATTRS:
        if hasattr(fn, attr):
            setattr(_wrapper, attr, getattr(fn, attr))

    return _wrapper


install_function_tool_offload()
