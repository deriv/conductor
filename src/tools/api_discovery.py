"""Safe, structured API discovery from the browser's per-tab network log.

The browser service keeps a raw network log so its UI tool can troubleshoot a
page.  This module turns that log into a planning-friendly endpoint inventory
without returning credentials, cookies, query values, or request-body values
to the model.  It intentionally describes observed traffic; it is not an API
contract validator and it never replays a request.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from google.adk.tools.tool_context import ToolContext

from src.browser.browser_tool import _derive_session_profile
from src.browser.client import BrowserClient
from src.config.settings import settings

_API_RESOURCE_TYPES = frozenset({"fetch", "xhr"})
_SENSITIVE_HEADER_NAMES = frozenset(
    {
        "authorization",
        "cookie",
        "set-cookie",
        "proxy-authorization",
        "x-api-key",
        "x-auth-token",
        "x-csrf-token",
    }
)
_SENSITIVE_FIELD_RE = re.compile(
    r"(?:api[_-]?key|auth(?:orization)?|cookie|csrf|secret|password|passcode|"
    r"token|session|email|phone|address|ssn)",
    re.IGNORECASE,
)
_UUID_SEGMENT_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_NUMERIC_SEGMENT_RE = re.compile(r"^\d+$")


def _effective_profile(tool_context: ToolContext, profile: str | None) -> str:
    """Use the same invocation-scoped profile as ``browser_tool`` by default."""
    if profile and profile.strip():
        return profile.strip()
    invocation_id = getattr(tool_context, "invocation_id", "") or ""
    return _derive_session_profile(invocation_id)


def _normalise_path(path: str) -> str:
    """Replace common identifier path segments so equivalent endpoints group."""
    parts = path.split("/")
    normalised: list[str] = []
    for part in parts:
        if _UUID_SEGMENT_RE.fullmatch(part) or _NUMERIC_SEGMENT_RE.fullmatch(part):
            normalised.append(":id")
        else:
            normalised.append(part)
    return "/".join(normalised) or "/"


def _endpoint_key(url: str) -> tuple[str, list[str]]:
    """Return an origin/path key and query-field names, never query values."""
    parsed = urlsplit(url)
    host = parsed.hostname or "unknown-host"
    port = f":{parsed.port}" if parsed.port else ""
    origin = f"{parsed.scheme or 'https'}://{host}{port}"
    query_fields = sorted(
        {name for name, _ in parse_qsl(parsed.query, keep_blank_values=True)}
    )
    return f"{origin}{_normalise_path(parsed.path)}", query_fields


def _header_summary(headers: Any) -> dict[str, Any]:
    """Preserve useful header names while never returning their values."""
    if not isinstance(headers, dict):
        return {"names": [], "has_sensitive_headers": False}
    names = sorted(str(name).lower() for name in headers)
    return {
        "names": [name for name in names if name not in _SENSITIVE_HEADER_NAMES],
        "has_sensitive_headers": any(name in _SENSITIVE_HEADER_NAMES for name in names),
    }


def _content_type(headers: Any) -> str | None:
    if not isinstance(headers, dict):
        return None
    for name, value in headers.items():
        if str(name).lower() == "content-type" and value:
            return str(value).split(";", 1)[0].strip().lower()
    return None


def _value_schema(value: Any, *, depth: int = 0) -> Any:
    """Infer a value-free JSON-like schema from a captured request body."""
    if depth >= 5:
        return {"type": "truncated"}
    if isinstance(value, dict):
        return {
            "type": "object",
            "properties": {
                str(key): (
                    {"type": "redacted"}
                    if _SENSITIVE_FIELD_RE.search(str(key))
                    else _value_schema(item, depth=depth + 1)
                )
                for key, item in sorted(value.items(), key=lambda item: str(item[0]))
            },
        }
    if isinstance(value, list):
        sample = value[0] if value else None
        return {"type": "array", "items": _value_schema(sample, depth=depth + 1)}
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, int):
        return {"type": "integer"}
    if isinstance(value, float):
        return {"type": "number"}
    return {"type": "string"}


def _body_schema(body: Any, content_type: str | None) -> Any | None:
    """Return field/type information only; never return captured body values."""
    if not isinstance(body, str) or not body:
        return None
    if content_type and "json" in content_type:
        try:
            return _value_schema(json.loads(body))
        except (TypeError, ValueError):
            return {"type": "unparseable-json"}
    if content_type == "application/x-www-form-urlencoded":
        return {
            "type": "form",
            "fields": {
                name: (
                    {"type": "redacted"}
                    if _SENSITIVE_FIELD_RE.search(name)
                    else {"type": "string"}
                )
                for name, _ in parse_qsl(body, keep_blank_values=True)
            },
        }
    return {"type": "opaque", "content_type": content_type or "unknown"}


def reset_crawled_api_capture(
    tool_context: ToolContext,
    target_id: str,
    profile: str | None = None,
) -> dict[str, str]:
    """Clear one crawled page's network history before exercising a user flow.

    ``target_id`` is required to ensure an agent never clears traffic captured
    by another tab.  Call this after opening the starting page, then use
    ``browser_tool`` to exercise real UI flows before calling
    ``get_crawled_api_endpoints``.
    """
    target_id = target_id.strip()
    if not target_id:
        raise ValueError("target_id is required; refusing to clear every browser tab.")
    client = BrowserClient(settings.BROWSER_SERVER_URL)
    try:
        client.clear_network_requests(
            target_id=target_id,
            profile=_effective_profile(tool_context, profile),
        )
    finally:
        client.close()
    return {"status": "cleared", "target_id": target_id}


def get_crawled_api_endpoints(
    tool_context: ToolContext,
    target_id: str | None = None,
    profile: str | None = None,
    url_filter: str | None = None,
    include_non_api: bool = False,
    max_endpoints: int = 100,
) -> dict[str, Any]:
    """Summarize sanitized API endpoints observed during a browser crawl.

    By default only XHR and fetch requests are included.  The output groups
    equivalent calls by method and normalized origin/path, lists query-field
    names, request-body field/type schemas, response status/content types, and
    whether authentication material was observed.  Credentials, cookies,
    query values, and request-body values are never returned.

    Response bodies, HAR exports, WebSocket messages, and requests made before
    the browser tab was created are outside this tool's capture scope.
    """
    if max_endpoints < 1 or max_endpoints > 500:
        raise ValueError("max_endpoints must be between 1 and 500.")

    client = BrowserClient(settings.BROWSER_SERVER_URL)
    try:
        payload = client.network_requests(
            target_id=target_id.strip() if target_id else None,
            url_filter=url_filter.strip() if url_filter else None,
            profile=_effective_profile(tool_context, profile),
        )
    finally:
        client.close()

    requests = payload.get("requests", []) if isinstance(payload, dict) else []
    endpoints: dict[tuple[str, str], dict[str, Any]] = {}
    skipped = 0
    for request in requests:
        if not isinstance(request, dict):
            continue
        resource_type = str(request.get("resourceType") or "unknown").lower()
        if not include_non_api and resource_type not in _API_RESOURCE_TYPES:
            skipped += 1
            continue
        url = request.get("url")
        method = str(request.get("method") or "GET").upper()
        if not isinstance(url, str) or not url:
            continue
        endpoint, query_fields = _endpoint_key(url)
        key = (method, endpoint)
        item = endpoints.setdefault(
            key,
            {
                "method": method,
                "endpoint": endpoint,
                "query_fields": set(),
                "resource_types": set(),
                "observations": 0,
                "statuses": set(),
                "request_content_types": set(),
                "response_content_types": set(),
                "request_header_names": set(),
                "response_header_names": set(),
                "auth_observed": False,
                "request_body_schemas": [],
            },
        )
        request_headers = _header_summary(request.get("headers"))
        response_headers = _header_summary(request.get("responseHeaders"))
        request_content_type = _content_type(request.get("headers"))
        response_content_type = _content_type(request.get("responseHeaders"))
        schema = _body_schema(request.get("postData"), request_content_type)

        item["query_fields"].update(query_fields)
        item["resource_types"].add(resource_type)
        item["observations"] += 1
        if request.get("statusCode") is not None:
            item["statuses"].add(int(request["statusCode"]))
        if request_content_type:
            item["request_content_types"].add(request_content_type)
        if response_content_type:
            item["response_content_types"].add(response_content_type)
        item["request_header_names"].update(request_headers["names"])
        item["response_header_names"].update(response_headers["names"])
        item["auth_observed"] = (
            item["auth_observed"]
            or request_headers["has_sensitive_headers"]
            or response_headers["has_sensitive_headers"]
        )
        if schema and schema not in item["request_body_schemas"]:
            item["request_body_schemas"].append(schema)

    serialised: list[dict[str, Any]] = []
    for item in endpoints.values():
        serialised.append(
            {
                **{
                    name: value
                    for name, value in item.items()
                    if name
                    not in {
                        "query_fields",
                        "resource_types",
                        "statuses",
                        "request_content_types",
                        "response_content_types",
                        "request_header_names",
                        "response_header_names",
                    }
                },
                "query_fields": sorted(item["query_fields"]),
                "resource_types": sorted(item["resource_types"]),
                "statuses": sorted(item["statuses"]),
                "request_content_types": sorted(item["request_content_types"]),
                "response_content_types": sorted(item["response_content_types"]),
                "request_header_names": sorted(item["request_header_names"]),
                "response_header_names": sorted(item["response_header_names"]),
            }
        )
    serialised.sort(
        key=lambda item: (-item["observations"], item["method"], item["endpoint"])
    )
    return {
        "endpoints": serialised[:max_endpoints],
        "total_observed_requests": len(requests),
        "skipped_non_api_requests": skipped,
        "truncated": len(serialised) > max_endpoints,
        "limitations": [
            "Response bodies and WebSocket messages are not captured.",
            "The inventory only reflects flows exercised after the capture was reset.",
            "Credentials, cookies, query values, and request-body values are deliberately redacted.",
        ],
    }
