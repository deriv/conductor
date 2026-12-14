"""Browser client for making HTTP requests to browser control server."""

import os
import time
from typing import Any

import httpx

from src.logging import get_logger

logger = get_logger(__name__)

_DEFAULT_MAX_RETRIES = 3
_DEFAULT_BACKOFF_BASE = 0.5
_RETRYABLE_STATUS_CODES = frozenset({502, 503, 504})
# 409 is returned by OpenClaw for "target not actionable" / profile-busy
# conflicts with ``recoverable: true`` in the body — the page state usually
# settles within a second or two, so a bounded retry absorbs it instead of
# surfacing a raw HTTPStatusError to the agent.
_CONFLICT_STATUS_CODE = 409


def _is_recoverable_conflict(response: httpx.Response) -> bool:
    """True when a 409 response carries OpenClaw's ``recoverable: true`` flag."""
    if response.status_code != _CONFLICT_STATUS_CODE:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and bool(body.get("recoverable"))


class BrowserClient:
    """Client for interacting with browser control server.

    Maintains a persistent ``httpx.Client`` so TCP connections are reused
    across requests, and retries transient failures with exponential backoff.
    """

    def __init__(
        self,
        base_url: str | None = None,
        timeout: int = 240,
        max_retries: int = _DEFAULT_MAX_RETRIES,
    ) -> None:
        """Initialize browser client.

        Args:
            base_url: Base URL of browser control server (None for env default)
            timeout: Request timeout in seconds (default: 240 for navigate/evaluate)
            max_retries: Maximum retry attempts for transient failures

        """
        default_url = os.getenv("BROWSER_SERVER_URL", "http://openclaw-browser:18788")
        self.base_url = base_url or default_url
        self.timeout = timeout
        self.max_retries = max_retries
        self._client: httpx.Client | None = None

    def _get_client(self) -> httpx.Client:
        if self._client is None or self._client.is_closed:
            self._client = httpx.Client(
                base_url=self.base_url,
                timeout=self.timeout,
            )
        return self._client

    def close(self) -> None:
        """Close the underlying HTTP client."""
        if self._client and not self._client.is_closed:
            self._client.close()
            self._client = None

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Issue an HTTP request with retry + exponential backoff."""
        client = self._get_client()
        last_exc: Exception | None = None

        for attempt in range(self.max_retries + 1):
            try:
                response = client.request(
                    method, path, params=params, json=json, headers=headers
                )
                if (
                    response.status_code in _RETRYABLE_STATUS_CODES
                    and attempt < self.max_retries
                ):
                    delay = _DEFAULT_BACKOFF_BASE * (2**attempt)
                    logger.warning(
                        "retryable HTTP status",
                        status=response.status_code,
                        attempt=attempt + 1,
                        delay=delay,
                        path=path,
                    )
                    time.sleep(delay)
                    continue
                if _is_recoverable_conflict(response) and attempt < self.max_retries:
                    delay = _DEFAULT_BACKOFF_BASE * (2**attempt)
                    logger.warning(
                        "recoverable browser conflict, retrying",
                        status=response.status_code,
                        attempt=attempt + 1,
                        delay=delay,
                        path=path,
                    )
                    time.sleep(delay)
                    continue
                response.raise_for_status()
                return response
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    delay = _DEFAULT_BACKOFF_BASE * (2**attempt)
                    logger.warning(
                        "connection error, retrying",
                        error=str(exc),
                        attempt=attempt + 1,
                        delay=delay,
                        path=path,
                    )
                    time.sleep(delay)
                    continue
                raise
            except httpx.HTTPStatusError:
                raise
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    delay = _DEFAULT_BACKOFF_BASE * (2**attempt)
                    logger.warning(
                        "transient HTTP error, retrying",
                        error=str(exc),
                        attempt=attempt + 1,
                        delay=delay,
                        path=path,
                    )
                    time.sleep(delay)
                    continue
                raise

        raise last_exc  # type: ignore[misc]

    # ── Convenience helpers ───────────────────────────────────────────────

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        resp = self._request("GET", path, params=params)
        return resp.json()

    def _post_json(
        self,
        path: str,
        body: Any | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        resp = self._request("POST", path, params=params, json=body)
        return resp.json()

    def _delete_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        resp = self._request("DELETE", path, params=params)
        return resp.json()

    # ── Public API ────────────────────────────────────────────────────────

    def status(self, profile: str | None = None) -> dict[str, Any]:
        """Get browser status."""
        params = {"profile": profile} if profile else {}
        return self._get_json("/", params=params)

    def start(
        self,
        profile: str | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> dict[str, Any]:
        """Start browser, optionally seeding a profile viewport."""
        params = {"profile": profile} if profile else {}
        body: dict[str, Any] = {}
        if width is not None:
            body["width"] = width
        if height is not None:
            body["height"] = height
        self._post_json("/start", body or None, params=params)
        return self.status(profile)

    def stop(self, profile: str | None = None) -> dict[str, Any]:
        """Stop browser."""
        params = {"profile": profile} if profile else {}
        self._post_json("/stop", params=params)
        return self.status(profile)

    def profiles(self) -> dict[str, Any]:
        """Get available browser profiles."""
        return self._get_json("/profiles")

    def tabs(self, profile: str | None = None) -> list[dict[str, Any]]:
        """Get open browser tabs."""
        params = {"profile": profile} if profile else {}
        data = self._get_json("/tabs", params=params)
        return data.get("tabs", [])

    def open_tab(
        self,
        url: str,
        profile: str | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> dict[str, Any]:
        """Open a new browser tab, optionally at a specific viewport size."""
        params = {"profile": profile} if profile else {}
        body: dict[str, Any] = {"url": url}
        if width is not None:
            body["width"] = width
        if height is not None:
            body["height"] = height
        return self._post_json("/tabs/open", body, params=params)

    def focus_tab(self, target_id: str, profile: str | None = None) -> dict[str, Any]:
        """Focus a browser tab."""
        params = {"profile": profile} if profile else {}
        return self._post_json("/tabs/focus", {"targetId": target_id}, params=params)

    def close_tab(
        self, target_id: str | None = None, profile: str | None = None
    ) -> dict[str, Any]:
        """Close a browser tab."""
        params = {"profile": profile} if profile else {}
        if target_id:
            self._delete_json(f"/tabs/{target_id}", params=params)
        else:
            self._post_json("/act", {"kind": "close"}, params=params)
        return {"ok": True}

    def snapshot(
        self,
        format: str = "ai",
        target_id: str | None = None,
        max_chars: int | None = None,
        profile: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Take a snapshot of the browser page."""
        params: dict[str, Any] = {"format": format}
        if profile:
            params["profile"] = profile
        if target_id:
            params["targetId"] = target_id
        if max_chars is not None:
            params["maxChars"] = max_chars

        for key in [
            "refs",
            "interactive",
            "compact",
            "depth",
            "selector",
            "frame",
            "labels",
            "mode",
            "limit",
        ]:
            if key in kwargs and kwargs[key] is not None:
                params[key] = kwargs[key]

        return self._get_json("/snapshot", params=params)

    def screenshot(
        self,
        target_id: str | None = None,
        full_page: bool = False,
        ref: str | None = None,
        element: str | None = None,
        type: str = "png",
        profile: str | None = None,
    ) -> dict[str, Any]:
        """Take a screenshot of the browser page."""
        body: dict[str, Any] = {"fullPage": full_page, "type": type}
        if target_id:
            body["targetId"] = target_id
        if ref:
            body["ref"] = ref
        if element:
            body["element"] = element

        params = {"profile": profile} if profile else {}
        resp = self._request(
            "POST",
            "/screenshot",
            params=params,
            json=body,
            headers={"Accept": "application/octet-stream"},
        )
        content_type = (resp.headers.get("content-type") or "").split(";")[0].strip()
        if content_type.startswith("image/"):
            viewport = None
            width = resp.headers.get("x-viewport-width")
            height = resp.headers.get("x-viewport-height")
            if width and height:
                viewport = {"width": int(width), "height": int(height)}
            return {
                "image_bytes": resp.content,
                "type": content_type,
                "url": resp.headers.get("x-page-url", ""),
                "error_page": resp.headers.get("x-error-page") == "1",
                "viewport": viewport,
            }
        return resp.json()

    def navigate(
        self,
        url: str,
        target_id: str | None = None,
        profile: str | None = None,
    ) -> dict[str, Any]:
        """Navigate to a URL."""
        body: dict[str, Any] = {"url": url}
        if target_id:
            body["targetId"] = target_id

        params = {"profile": profile} if profile else {}
        return self._post_json("/navigate", body, params=params)

    def console_messages(
        self,
        level: str | None = None,
        target_id: str | None = None,
        profile: str | None = None,
    ) -> dict[str, Any]:
        """Get console messages."""
        params: dict[str, Any] = {}
        if profile:
            params["profile"] = profile
        if level:
            params["level"] = level
        if target_id:
            params["targetId"] = target_id

        return self._get_json("/console", params=params)

    def pdf_save(
        self, target_id: str | None = None, profile: str | None = None
    ) -> dict[str, Any]:
        """Save page as PDF."""
        body: dict[str, Any] = {}
        if target_id:
            body["targetId"] = target_id

        params = {"profile": profile} if profile else {}
        resp = self._request("POST", "/pdf", params=params, json=body)
        content_type = (resp.headers.get("content-type") or "").split(";")[0].strip()
        if content_type == "application/pdf":
            return {"pdf_bytes": resp.content, "type": content_type}
        return resp.json()

    def arm_file_chooser(
        self,
        paths: list[str],
        ref: str | None = None,
        input_ref: str | None = None,
        element: str | None = None,
        target_id: str | None = None,
        timeout_ms: int | None = None,
        profile: str | None = None,
        files: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Arm file chooser for upload."""
        body: dict[str, Any] = {"paths": paths}
        if files:
            body["files"] = files
        if ref:
            body["ref"] = ref
        if input_ref:
            body["inputRef"] = input_ref
        if element:
            body["element"] = element
        if target_id:
            body["targetId"] = target_id
        if timeout_ms is not None:
            body["timeoutMs"] = timeout_ms

        params = {"profile": profile} if profile else {}
        return self._post_json("/hooks/file-chooser", body, params=params)

    def arm_dialog(
        self,
        accept: bool,
        prompt_text: str | None = None,
        target_id: str | None = None,
        timeout_ms: int | None = None,
        profile: str | None = None,
    ) -> dict[str, Any]:
        """Arm dialog handler."""
        body: dict[str, Any] = {"accept": accept}
        if prompt_text is not None:
            body["promptText"] = prompt_text
        if target_id:
            body["targetId"] = target_id
        if timeout_ms is not None:
            body["timeoutMs"] = timeout_ms

        params = {"profile": profile} if profile else {}
        return self._post_json("/hooks/dialog", body, params=params)

    def act(
        self, request: dict[str, Any], profile: str | None = None
    ) -> dict[str, Any]:
        """Perform browser action."""
        params = {"profile": profile} if profile else {}
        return self._post_json("/act", request, params=params)

    def network_requests(
        self,
        target_id: str | None = None,
        method: str | None = None,
        resource_type: str | None = None,
        status: str | None = None,
        url_filter: str | None = None,
        profile: str | None = None,
    ) -> dict[str, Any]:
        """Get network requests."""
        params: dict[str, Any] = {}
        if profile:
            params["profile"] = profile
        if target_id:
            params["targetId"] = target_id
        if method:
            params["method"] = method
        if resource_type:
            params["resourceType"] = resource_type
        if status:
            params["status"] = status
        if url_filter:
            params["url"] = url_filter

        return self._get_json("/network", params=params)

    def clear_network_requests(
        self, target_id: str | None = None, profile: str | None = None
    ) -> dict[str, Any]:
        """Clear network request history."""
        params: dict[str, Any] = {}
        if profile:
            params["profile"] = profile
        if target_id:
            params["targetId"] = target_id

        return self._delete_json("/network", params=params)
