"""MCP toolset subclass that preserves JSON Schema fidelity for non-Gemini models.

Background
----------
``google.adk.tools.mcp_tool.MCPTool._get_declaration`` converts the MCP server's
raw JSON Schema ``inputSchema`` into a Gemini proto ``Schema`` via
``_to_gemini_schema`` before any model sees it. When the agent is backed by
Anthropic Claude, ``function_declaration_to_tool_param`` then converts that proto
``Schema`` **back** into a dict via ``model_dump()``. That round-trip is lossy
for anything deeper than the top-level object:

* nested ``type`` values are emitted as the proto enum names (``"STRING"``,
  ``"INTEGER"``, ``"OBJECT"``, ``"ARRAY"``, ``"BOOLEAN"``) instead of the
  lowercase spellings JSON Schema requires;
* ``anyOf`` / ``oneOf`` / ``allOf`` become ``any_of`` / ``one_of`` / ``all_of``;
* OpenAPI ``nullable: true`` survives as-is rather than being folded into
  ``type: [..., "null"]``.

Anthropic's ``messages.create`` call validates every tool's ``input_schema``
against JSON Schema draft 2020-12 up front and 400s the entire turn on the
first offender — so one malformed PostHog tool crashes the whole agent.

Fix
---
``FunctionDeclaration`` already supports a ``parameters_json_schema`` field.
When that is set, ``function_declaration_to_tool_param`` forwards it to
Anthropic verbatim and skips the lossy proto conversion. So we:

1. Subclass :class:`MCPToolset` (``SanitizedMCPToolset``).
2. After the parent returns its :class:`MCPTool` list, swap each tool's
   ``_get_declaration`` for one that builds a :class:`FunctionDeclaration`
   carrying the **sanitized raw** ``inputSchema`` via ``parameters_json_schema``.
3. The sanitizer is defensive: it strips the ``$schema`` identifier and
   normalises the few OpenAPI-ism leaks (``nullable``, ``any_of``/``one_of``/
   ``all_of``, ``max_length``/``min_length``/... snake_case keywords,
   uppercase ``type`` values) so future MCP servers with non-conformant
   schemas don't re-break the agent.

The sanitizer never mutates the MCPTool's raw ``inputSchema`` in place; it
operates on a deep copy so tool execution still sees the original schema.
"""

from __future__ import annotations

import asyncio
import copy
from typing import Any, override

from google.adk.tools.base_tool import BaseTool
from google.adk.tools.function_tool import FunctionTool
from google.adk.tools.mcp_tool.mcp_toolset import MCPToolset
from google.genai import types

from src.logging import get_logger

logger = get_logger(__name__)


_SNAKE_TO_CAMEL: dict[str, str] = {
    "any_of": "anyOf",
    "one_of": "oneOf",
    "all_of": "allOf",
    "max_length": "maxLength",
    "min_length": "minLength",
    "max_items": "maxItems",
    "min_items": "minItems",
    "max_properties": "maxProperties",
    "min_properties": "minProperties",
    "unique_items": "uniqueItems",
    "additional_properties": "additionalProperties",
    "pattern_properties": "patternProperties",
    "exclusive_minimum": "exclusiveMinimum",
    "exclusive_maximum": "exclusiveMaximum",
    "multiple_of": "multipleOf",
    "property_names": "propertyNames",
    "content_encoding": "contentEncoding",
    "content_media_type": "contentMediaType",
}

_PROTO_TYPE_TO_JSON_TYPE: dict[str, str] = {
    "STRING": "string",
    "INTEGER": "integer",
    "NUMBER": "number",
    "BOOLEAN": "boolean",
    "OBJECT": "object",
    "ARRAY": "array",
    "NULL": "null",
}


def _normalise_type_value(value: Any) -> Any:  # noqa: ANN401
    """Return ``value`` with any proto-style uppercase type names replaced."""
    if isinstance(value, str):
        return _PROTO_TYPE_TO_JSON_TYPE.get(value, value)
    if isinstance(value, list):
        return [_normalise_type_value(v) for v in value]
    return value


def _sanitize_schema(schema: Any) -> Any:  # noqa: ANN401
    """Recursively normalise ``schema`` into JSON Schema draft-2020-12 shape.

    Operates on a structure of nested dicts/lists already decoded from JSON.
    The caller is responsible for passing a deep copy when the original must
    stay unchanged.
    """
    if isinstance(schema, list):
        return [_sanitize_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema

    schema.pop("$schema", None)

    # snake_case → camelCase for standard JSON Schema keywords that the proto
    # round-trip (or OpenAPI-flavoured MCP servers) may emit in snake form.
    for snake, camel in list(_SNAKE_TO_CAMEL.items()):
        if snake in schema and camel not in schema:
            schema[camel] = schema.pop(snake)

    if "type" in schema:
        schema["type"] = _normalise_type_value(schema["type"])

    # OpenAPI 3.0 ``nullable: true`` → JSON Schema union with "null".
    if schema.pop("nullable", False) is True:
        current = schema.get("type")
        if isinstance(current, str) and current != "null":
            schema["type"] = [current, "null"]
        elif isinstance(current, list) and "null" not in current:
            schema["type"] = [*current, "null"]
        elif current is None:
            schema["type"] = "null"

    for key, value in list(schema.items()):
        schema[key] = _sanitize_schema(value)

    return schema


def _unwrap_nested_tool_args(args: Any) -> dict[str, Any]:
    """Flatten ``{"args": {...}}`` when the LLM double-wraps tool parameters.

    Some models emit ``{"args": {"platformType": ...}}`` instead of passing
    schema fields at the top level. MCP servers validate against the flat shape.
    """
    unwrapped: Any = args if isinstance(args, dict) else {}
    while (
        isinstance(unwrapped, dict)
        and set(unwrapped.keys()) == {"args"}
        and isinstance(unwrapped.get("args"), dict)
    ):
        unwrapped = unwrapped["args"]
    return unwrapped if isinstance(unwrapped, dict) else {}


def _build_patched_declaration(
    tool: BaseTool,
    raw_input_schema: dict[str, Any],
) -> types.FunctionDeclaration:
    """Return a :class:`FunctionDeclaration` that carries the raw JSON schema.

    The returned declaration sets :attr:`FunctionDeclaration.parameters_json_schema`
    so Anthropic (and any other backend that forwards it verbatim) sees the
    original, non-lossy schema. The Gemini-specific ``parameters`` field is
    intentionally left unset; for Gemini-backed agents the default proto
    conversion path can be reintroduced at the cost of a second sanitiser.
    """
    return types.FunctionDeclaration(
        name=tool.name,
        description=tool.description or "",
        parameters_json_schema=raw_input_schema,
    )


class SanitizedMCPToolset(MCPToolset):
    """MCPToolset that emits JSON-Schema-preserving tool declarations.

    Every tool returned by :meth:`get_tools` has its ``_get_declaration`` bound
    to a closure that:

    * takes a deep copy of the schema returned by :meth:`_resolve_input_schema`
      (defaults to the MCP server's raw ``inputSchema`` so the underlying tool
      is untouched — runtime tool dispatch still validates arguments against
      the original schema),
    * runs :func:`_sanitize_schema` on that copy,
    * returns a :class:`FunctionDeclaration` with ``parameters_json_schema``
      set to the sanitised dict.

    The net effect: downstream Anthropic/OpenAI adapters receive a valid
    JSON Schema draft-2020-12 object for every MCP tool, regardless of which
    ADK version is installed or which feature flags are enabled.

    Subclasses can override :meth:`_resolve_input_schema` to substitute a
    per-tool flat schema (e.g. when the upstream MCP advertises a recursive
    ``$ref`` chain that ADK's Gemini schema converter cannot walk). The
    override is applied **before** sanitisation so the same draft-2020-12
    normalisation runs against both server-supplied and replacement schemas.
    """

    def _resolve_input_schema(self, tool: BaseTool) -> dict[str, Any] | None:
        """Return the JSON Schema dict to sanitise for ``tool``.

        Default implementation reads the raw ``inputSchema`` exposed by the
        underlying MCP tool. Subclasses can override this to inject a flat
        replacement schema for specific tools without re-implementing the
        sanitiser/closure plumbing in :meth:`get_tools`. Returning ``None``
        causes :meth:`get_tools` to leave the tool's existing declaration
        untouched.
        """
        raw_mcp_tool = getattr(tool, "_mcp_tool", None)
        if raw_mcp_tool is None:
            return None
        raw_input_schema = getattr(raw_mcp_tool, "inputSchema", None)
        return raw_input_schema if isinstance(raw_input_schema, dict) else None

    def _wrap_tool_run_async(self, tool: BaseTool) -> None:
        """Unwrap double-nested ``args`` before delegating to the MCP tool."""
        original_run = tool.run_async

        async def _run(*, args: dict[str, Any], tool_context: Any) -> Any:
            flat_args = _unwrap_nested_tool_args(args)
            if flat_args is not args:
                logger.info(
                    "SanitizedMCPToolset: unwrapped nested tool args",
                    tool=getattr(tool, "name", "?"),
                )
            return await original_run(args=flat_args, tool_context=tool_context)

        tool.run_async = _run  # type: ignore[method-assign]

    @override
    async def get_tools(
        self,
        readonly_context: Any | None = None,
    ) -> list[BaseTool]:
        tools = await super().get_tools(readonly_context)
        for tool in tools:
            self._wrap_tool_run_async(tool)
            raw_input_schema = self._resolve_input_schema(tool)
            if raw_input_schema is None:
                continue
            try:
                sanitised = _sanitize_schema(copy.deepcopy(raw_input_schema))
            except Exception as exc:
                logger.warning(
                    f"SanitizedMCPToolset: failed to sanitise schema for tool "
                    f"'{getattr(tool, 'name', '?')}': {exc}"
                )
                continue
            declaration = _build_patched_declaration(tool, sanitised)
            tool._get_declaration = lambda _decl=declaration: _decl  # type: ignore[assignment]
        return tools


class McpToolsUnavailableError(RuntimeError):
    """MCP ``get_tools`` failed after retries; tools are not actually available."""


def _mcp_unavailable_tool(detail: str, toolset_id: int) -> BaseTool:
    """Return a stub tool so the model sees a typed MCP failure instead of ``[]``."""

    async def mcp_tools_unavailable() -> str:
        return (
            "MCP tools are unavailable: "
            f"{detail}. Do not assume Datadog/PostHog/TestMu tools exist. "
            "Retry with a smaller query or continue without these tools."
        )

    mcp_tools_unavailable.__name__ = f"mcp_tools_unavailable_{toolset_id % 10000}"
    mcp_tools_unavailable.__doc__ = (
        "Placeholder returned when the MCP server failed to list tools. "
        f"Last error: {detail[:300]}"
    )
    return FunctionTool(mcp_tools_unavailable)


# Initial sleep between MCP ``get_tools`` retry attempts. Subsequent retries
# scale exponentially (``base * 2 ** attempt``). Mirrors the backoff constant
# used by the other MCP toolsets.
_RETRY_BACKOFF_SECONDS: float = 1.0


class RetryingSanitizedMCPToolSet(SanitizedMCPToolset):
    """SanitizedMCPToolset with bounded exponential-backoff retry in get_tools.

    When ADK's Streamable HTTP transport loses the GET SSE stream the
    underlying ``MCPToolset.get_tools`` raises an exception (or returns tools
    backed by a dead session). This subclass wraps that call in a retry loop
    identical to the retry loop used by the other MCP toolsets:

    * Up to ``max_retries`` additional attempts after the first failure.
    * Between each attempt the stale ``_mcp_session_manager`` is closed so
      the next attempt opens a completely fresh HTTP session rather than
      reusing the broken one.
    * Exponential back-off (``_RETRY_BACKOFF_SECONDS × 2ⁿ``) between attempts.
    * ``asyncio.CancelledError`` is always re-raised immediately so task
      cancellation propagates correctly.
    * On terminal failure returns a typed ``mcp_tools_unavailable_*`` tool
      (fail-soft) so the agent boots, sees the error, and does not hallucinate
      missing Datadog/PostHog/TestMu tools.
    """

    def __init__(
        self,
        *args: Any,
        max_retries: int = 2,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._max_retries = max(0, max_retries)

    @override
    async def get_tools(
        self,
        readonly_context: Any | None = None,
    ) -> list[BaseTool]:
        """Return tools with bounded retry and session reset on failure."""
        last_exc: BaseException | None = None
        for attempt in range(self._max_retries + 1):
            try:
                return await super().get_tools(readonly_context)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt >= self._max_retries:
                    break
                backoff = _RETRY_BACKOFF_SECONDS * (2**attempt)
                logger.warning(
                    "MCP get_tools attempt %d/%d failed (%s); "
                    "recycling session and retrying in %.1fs.",
                    attempt + 1,
                    self._max_retries + 1,
                    type(exc).__name__,
                    backoff,
                )
                try:
                    await self._mcp_session_manager.close()
                except Exception as close_exc:  # noqa: BLE001
                    logger.warning(
                        "Error closing stale MCP session before retry (continuing): %s",
                        type(close_exc).__name__,
                    )
                await asyncio.sleep(backoff)

        err_detail = ""
        if last_exc is not None:
            cause = getattr(last_exc, "__cause__", None)
            err_detail = f"{type(last_exc).__name__}: {last_exc}"
            if cause is not None:
                err_detail = f"{err_detail} (cause: {cause!r})"
        logger.warning(
            "MCP unavailable after %d attempt(s); returning typed unavailable tool. %s",
            self._max_retries + 1,
            err_detail or "unknown",
        )
        return [_mcp_unavailable_tool(err_detail or "unknown", id(self))]
