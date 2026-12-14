"""Tests for the spec_agent business-context fetch tool."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from spec_agent.tools import business_context_tool


@pytest.fixture(autouse=True)
def _isolated_cache_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the module's cache dir at a fresh tmp_path for every test.

    Without this, tests would share the process-wide memoized cache dir
    ``get_cache_dir()`` creates on first use — flaky/order-dependent across
    tests. ``test_get_cache_dir_*`` in the dedicated cache-dir test module
    covers the real ``tempfile.mkdtemp()``-backed implementation.
    """
    monkeypatch.setattr(business_context_tool, "get_cache_dir", lambda: tmp_path)


class _FakeStreamResponse:
    """Stand-in for the object ``httpx.stream(...)`` yields as a context manager.

    ``_github_request`` builds a *real* ``httpx.Response`` out of whatever
    this yields, so downstream code (``.text``, ``.content``, ``.headers``,
    ``.raise_for_status()``) behaves exactly as it would against a genuine
    GitHub response — only the network call itself is faked.
    """

    def __init__(
        self,
        text: str,
        *,
        content_type: str,
        status_code: int,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.headers = httpx.Headers(
            {"content-type": content_type, **(extra_headers or {})}
        )
        self.request = httpx.Request("GET", "https://api.github.com/fake")
        self.url = self.request.url
        self._text = text

    def iter_bytes(self):
        yield self._text.encode("utf-8")

    def __enter__(self) -> _FakeStreamResponse:
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False


def _mock_stream(
    text: str,
    *,
    content_type: str = "application/vnd.github.v3.raw; charset=utf-8",
    status_code: int = 200,
    extra_headers: dict[str, str] | None = None,
) -> Mock:
    """Build a Mock for ``business_context_tool.httpx.stream``.

    Calling it returns a context manager yielding a ``_FakeStreamResponse``
    whose ``iter_bytes()`` produces *text* as UTF-8 bytes in one chunk.
    """
    return Mock(
        return_value=_FakeStreamResponse(
            text,
            content_type=content_type,
            status_code=status_code,
            extra_headers=extra_headers,
        )
    )


def test_fetch_business_context_raises_when_no_credentials_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without the GitHub App configured, fail fast with a clear error."""
    monkeypatch.setattr(
        business_context_tool.github_app_auth, "resolve_token", lambda org: None
    )

    with pytest.raises(ValueError, match="No GitHub credentials available"):
        business_context_tool.fetch_business_context()


def test_fetch_business_context_raises_mint_failed_not_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A mint connect-timeout is a mint failure, not missing credentials."""

    def _raise(_org: str) -> None:
        raise httpx.ConnectTimeout("timed out")

    monkeypatch.setattr(business_context_tool.github_app_auth, "resolve_token", _raise)

    with pytest.raises(ValueError, match="token mint failed") as exc_info:
        business_context_tool.fetch_business_context()

    assert "No GitHub credentials available" not in str(exc_info.value)
    assert exc_info.value.__cause__ is None


def test_fetch_business_context_uses_github_app_installation_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tool mints a per-org GitHub App installation token for auth."""
    monkeypatch.setattr(
        business_context_tool.settings,
        "SPEC_AGENT_BUSINESS_CONTEXT_REPO",
        "your-org/business-facts-directory",
    )
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: f"minted-for-{org}",
    )

    stream_mock = _mock_stream("# The constitution")
    monkeypatch.setattr(business_context_tool.httpx, "stream", stream_mock)

    result = business_context_tool.fetch_business_context()

    assert result == "# The constitution"
    call = stream_mock.call_args
    assert call.args[0] == "GET"
    assert call.kwargs["headers"]["Authorization"] == "token minted-for-your-org"
    assert call.kwargs["follow_redirects"] is True
    assert call.args[1].endswith("/contents/constitution.md")


def test_fetch_business_context_wraps_transport_error_without_leaking_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A connection-level failure (DNS, TLS, refused) is surfaced as a clean
    ValueError, not a raw httpx exception — and the minted installation
    token never appears in the resulting error message.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "super-secret-token",
    )

    def _raise_transport_error(*args: object, **kwargs: object) -> None:
        raise httpx.ConnectError("Connection refused")

    monkeypatch.setattr(business_context_tool.httpx, "stream", _raise_transport_error)

    with pytest.raises(ValueError, match="business-context network error") as exc_info:
        business_context_tool.fetch_business_context("constitution.md")

    assert "super-secret-token" not in str(exc_info.value)
    # `from None`, not `from exc`: the original TransportError's `.request`
    # carries the Authorization header, so preserving it as __cause__ would
    # let a future exception-chain-serializing integration (APM, error
    # tracker) surface the live token even though str() never does.
    assert exc_info.value.__cause__ is None


def test_fetch_business_context_rate_limit_error_suppresses_cause_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-2xx response's HTTPStatusError.request also carries the
    Authorization header — its __cause__ must be suppressed too.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    monkeypatch.setattr(
        business_context_tool.httpx,
        "stream",
        _mock_stream("Too Many Requests", status_code=429),
    )

    with pytest.raises(
        business_context_tool.BusinessContextRateLimitedError
    ) as exc_info:
        business_context_tool.fetch_business_context("does/not/exist.md")

    assert exc_info.value.__cause__ is None


def test_fetch_business_context_honors_github_api_base_url_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The request URL is built from settings.GITHUB_API_BASE_URL, not a
    hardcoded api.github.com — required for GitHub Enterprise Server hosts.
    """
    monkeypatch.setattr(
        business_context_tool.settings,
        "GITHUB_API_BASE_URL",
        "https://github.example-ghe.com/api/v3",
    )
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    stream_mock = _mock_stream("# The constitution")
    monkeypatch.setattr(business_context_tool.httpx, "stream", stream_mock)

    business_context_tool.fetch_business_context()

    called_url = stream_mock.call_args.args[1]
    assert called_url.startswith("https://github.example-ghe.com/api/v3/repos/")


def test_fetch_business_context_rejects_plaintext_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Belt-and-suspenders on top of GITHUB_API_BASE_URL's https-only
    settings validator: even if the attribute is mutated post-construction
    (bypassing that validator, e.g. a test/plugin monkeypatch), a live
    token must never be sent over plaintext (CWE-295).
    """
    monkeypatch.setattr(
        business_context_tool.settings,
        "GITHUB_API_BASE_URL",
        "http://github.example.com",
    )
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )

    with pytest.raises(ValueError, match="must use HTTPS"):
        business_context_tool.fetch_business_context()


def test_fetch_business_context_honors_http_timeout_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The request timeout comes from settings, not a hardcoded value."""
    monkeypatch.setattr(
        business_context_tool.settings,
        "SPEC_AGENT_BUSINESS_CONTEXT_HTTP_TIMEOUT_SECONDS",
        45,
    )
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    stream_mock = _mock_stream("# The constitution")
    monkeypatch.setattr(business_context_tool.httpx, "stream", stream_mock)

    business_context_tool.fetch_business_context()

    assert stream_mock.call_args.kwargs["timeout"] == 45


def test_fetch_business_context_returns_directory_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A directory path (Content-Type: application/json) returns a JSON
    listing instead of raw file text.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )

    body = json.dumps(
        [
            {"name": "vision.md", "type": "file", "path": "context/vision.md"},
            {"name": "brand", "type": "dir", "path": "context/brand"},
        ]
    )
    monkeypatch.setattr(
        business_context_tool.httpx,
        "stream",
        _mock_stream(body, content_type="application/json; charset=utf-8"),
    )

    result = business_context_tool.fetch_business_context("context")

    parsed = json.loads(result)
    assert parsed["path"] == "context"
    assert {"name": "vision.md", "type": "file", "path": "context/vision.md"} in (
        parsed["entries"]
    )


@pytest.mark.parametrize(
    "malicious_path",
    [
        "../../../../some-org/other-repo/contents/secret",
        "context/../../../../etc/passwd",
        "..",
        "../constitution.md",
    ],
)
def test_fetch_business_context_rejects_path_traversal(
    monkeypatch: pytest.MonkeyPatch, malicious_path: str
) -> None:
    """A path whose ``..`` segments would escape the repo root is rejected
    before any request is made — the token must never reach an unintended
    endpoint/repo.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    stream_mock = Mock()
    monkeypatch.setattr(business_context_tool.httpx, "stream", stream_mock)

    with pytest.raises(ValueError, match="path traversal"):
        business_context_tool.fetch_business_context(malicious_path)

    stream_mock.assert_not_called()


@pytest.mark.parametrize(
    "path_with_query",
    ["context/vision.md?x=1", "context/vision.md#section", "constitution.md?ref=evil"],
)
def test_fetch_business_context_rejects_query_or_fragment(
    monkeypatch: pytest.MonkeyPatch, path_with_query: str
) -> None:
    """A `?`/`#` in the path is rejected explicitly rather than silently
    percent-encoded into the request path (where it would just 404).
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    stream_mock = Mock()
    monkeypatch.setattr(business_context_tool.httpx, "stream", stream_mock)

    with pytest.raises(ValueError, match="query/fragment not allowed"):
        business_context_tool.fetch_business_context(path_with_query)

    stream_mock.assert_not_called()


def test_fetch_business_context_raises_clear_error_on_http_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-2xx GitHub response surfaces as a clear ValueError, not a raw
    httpx.HTTPStatusError.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    monkeypatch.setattr(
        business_context_tool.httpx,
        "stream",
        _mock_stream("Not Found", status_code=404),
    )

    with pytest.raises(ValueError, match="request failed"):
        business_context_tool.fetch_business_context("does/not/exist.md")


def test_fetch_business_context_raises_rate_limited_error_on_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 429 raises the distinct BusinessContextRateLimitedError (a ValueError
    subclass) so callers can tell a rate limit apart from an ordinary failure.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    monkeypatch.setattr(
        business_context_tool.httpx,
        "stream",
        _mock_stream("Too Many Requests", status_code=429),
    )

    with pytest.raises(business_context_tool.BusinessContextRateLimitedError):
        business_context_tool.fetch_business_context("does/not/exist.md")


def test_fetch_business_context_rate_limit_error_surfaces_retry_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A `Retry-After` header on a 429 is included in the raised error so an
    operator reading the sync log can see when it's safe to retry.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    monkeypatch.setattr(
        business_context_tool.httpx,
        "stream",
        _mock_stream(
            "Too Many Requests",
            status_code=429,
            extra_headers={"retry-after": "120"},
        ),
    )

    with pytest.raises(
        business_context_tool.BusinessContextRateLimitedError, match="retry-after: 120s"
    ):
        business_context_tool.fetch_business_context("does/not/exist.md")


def test_fetch_business_context_sanitizes_retry_after_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A `Retry-After` header containing CR/LF is stripped before it reaches
    the raised error (and therefore the log), so a MITM'd/misconfigured
    upstream can't forge structured-log entries (CWE-117).
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    monkeypatch.setattr(
        business_context_tool.httpx,
        "stream",
        _mock_stream(
            "Too Many Requests",
            status_code=429,
            extra_headers={"retry-after": "120\r\nfake: injected-log-line"},
        ),
    )

    with pytest.raises(
        business_context_tool.BusinessContextRateLimitedError,
        match=r"retry-after: 120fake: injected-log-line",
    ) as exc_info:
        business_context_tool.fetch_business_context("does/not/exist.md")
    assert "\r" not in str(exc_info.value)
    assert "\n" not in str(exc_info.value)


def test_trusted_github_host_allows_api_and_raw_hosts() -> None:
    """Same-host API, github.com, and githubusercontent.com are trusted;
    lookalike hosts are not.
    """
    assert business_context_tool._is_trusted_github_host(
        "api.github.com", "api.github.com"
    )
    assert business_context_tool._is_trusted_github_host(
        "github.example-ghe.com", "github.example-ghe.com"
    )
    assert business_context_tool._is_trusted_github_host(
        "raw.githubusercontent.com", "api.github.com"
    )
    assert not business_context_tool._is_trusted_github_host(
        "evil.example", "api.github.com"
    )
    assert not business_context_tool._is_trusted_github_host(
        "api.github.com.evil.example", "api.github.com"
    )


def test_fetch_business_context_residual_redirect_error_is_explicit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 3xx that still leaks through after follow_redirects=True (no Location,
    hop cap) is surfaced as a redirect failure, not a generic 404/permission
    error.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    monkeypatch.setattr(
        business_context_tool.httpx,
        "stream",
        _mock_stream("Moved Permanently", status_code=301),
    )

    with pytest.raises(ValueError, match="redirect was not followed"):
        business_context_tool.fetch_business_context("does/not/exist.md")


def test_fetch_business_context_rejects_redirect_to_untrusted_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A final URL off GitHub is rejected before the body is read (SSRF)."""
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    fake = _FakeStreamResponse(
        "stolen",
        content_type="text/plain",
        status_code=200,
    )
    fake.request = httpx.Request("GET", "https://evil.example/steal")
    fake.url = fake.request.url
    monkeypatch.setattr(business_context_tool.httpx, "stream", Mock(return_value=fake))

    with pytest.raises(ValueError, match="untrusted host"):
        business_context_tool.fetch_business_context("constitution.md")


def test_fetch_business_context_does_not_misclassify_json_array_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A file whose own content is a top-level JSON array is returned as raw
    text, not parsed as directory entries — even when its items happen to
    carry the same name/type/path keys a real directory listing would.

    Regression test for a prior bug where directory-vs-file detection
    duck-typed the parsed JSON shape instead of trusting the response's own
    Content-Type — a coincidental key match could fabricate a directory
    listing out of real file content.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )

    body = json.dumps(
        [{"name": "not-a-dir-entry", "type": "widget", "path": "irrelevant"}]
    )
    # A real file response: Content-Type is the raw media type, not JSON,
    # even though the body happens to parse as a directory-shaped JSON array.
    monkeypatch.setattr(business_context_tool.httpx, "stream", _mock_stream(body))

    result = business_context_tool.fetch_business_context("some-data.json")

    assert result == body


def test_fetch_business_context_rejects_oversized_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A response larger than the byte cap is rejected with a clear error,
    aborted mid-stream rather than being fully buffered into memory first.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    monkeypatch.setattr(business_context_tool, "_MAX_RESPONSE_BYTES", 10)
    monkeypatch.setattr(
        business_context_tool.httpx,
        "stream",
        _mock_stream("this text is longer than ten bytes"),
    )

    with pytest.raises(ValueError, match="exceeds"):
        business_context_tool.fetch_business_context("constitution.md")


def test_fetch_business_context_aborts_on_transfer_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A response that keeps satisfying each individual read but drags on
    across the whole transfer is aborted once the wall-clock deadline is
    exceeded — this is the case httpx's own per-read timeout= doesn't cover.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    monkeypatch.setattr(
        business_context_tool.settings,
        "SPEC_AGENT_BUSINESS_CONTEXT_TRANSFER_TIMEOUT_SECONDS",
        5,
    )

    class _SlowDripResponse:
        status_code = 200
        headers = httpx.Headers({"content-type": "application/vnd.github.v3.raw"})
        request = httpx.Request("GET", "https://api.github.com/fake")

        def iter_bytes(self):
            yield b"a"
            yield b"b"

        def __enter__(self) -> _SlowDripResponse:
            return self

        def __exit__(self, *exc_info: object) -> bool:
            return False

    # started_at, then one time.monotonic() call per chunk in the loop.
    times = iter([0.0, 1.0, 10.0])
    monkeypatch.setattr(business_context_tool.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(
        business_context_tool.httpx, "stream", Mock(return_value=_SlowDripResponse())
    )

    with pytest.raises(ValueError, match="transfer deadline"):
        business_context_tool.fetch_business_context("constitution.md")


def test_fetch_business_context_decodes_base64_envelope_for_oversized_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A file GitHub couldn't inline as raw content (e.g. near the 1MB Contents
    API limit) comes back as a JSON envelope with a base64 `content` field.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    encoded = base64.b64encode(b"# Large doc\n").decode()
    body = json.dumps({"content": encoded, "encoding": "base64"})
    monkeypatch.setattr(
        business_context_tool.httpx,
        "stream",
        _mock_stream(body, content_type="application/json; charset=utf-8"),
    )

    result = business_context_tool.fetch_business_context("context/products.md")

    assert result == "# Large doc"


def test_fetch_business_context_raises_clear_error_on_malformed_base64(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An invalid base64 `content` field surfaces as a clean ValueError
    instead of an unhandled binascii.Error.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    body = json.dumps({"content": "not-valid-base64!!!", "encoding": "base64"})
    monkeypatch.setattr(
        business_context_tool.httpx,
        "stream",
        _mock_stream(body, content_type="application/json; charset=utf-8"),
    )

    with pytest.raises(ValueError, match="base64 decode failed"):
        business_context_tool.fetch_business_context("context/products.md")


def test_fetch_business_context_raises_clear_error_on_non_string_base64_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-string `content` field (e.g. a malformed/proxy-mangled response)
    surfaces as a clean ValueError instead of an unhandled TypeError —
    base64.b64decode raises TypeError, not ValueError/binascii.Error, for a
    non-str/bytes-like input.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    body = json.dumps({"content": 12345, "encoding": "base64"})
    monkeypatch.setattr(
        business_context_tool.httpx,
        "stream",
        _mock_stream(body, content_type="application/json; charset=utf-8"),
    )

    with pytest.raises(ValueError, match="not a string"):
        business_context_tool.fetch_business_context("context/products.md")


def test_fetch_business_context_prefers_synced_cache_over_live_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cache hit is served directly, with no GitHub credentials/request needed."""
    (tmp_path / "constitution.md").write_text(
        "# The constitution (cached)\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        Mock(side_effect=AssertionError("should not need credentials for a cache hit")),
    )
    stream_mock = Mock()
    monkeypatch.setattr(business_context_tool.httpx, "stream", stream_mock)

    result = business_context_tool.fetch_business_context("constitution.md")

    assert result == "# The constitution (cached)"
    stream_mock.assert_not_called()


def test_fetch_business_context_falls_back_to_live_fetch_on_cache_miss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A path not present in the cache still falls through to a live request."""
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    stream_mock = _mock_stream("# Not cached")
    monkeypatch.setattr(business_context_tool.httpx, "stream", stream_mock)

    result = business_context_tool.fetch_business_context("constitution.md")

    assert result == "# Not cached"
    stream_mock.assert_called_once()


def test_fetch_business_context_falls_back_to_live_fetch_on_empty_cache_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty cached file (e.g. from an interrupted sync write) is treated
    as untrustworthy, not a cache hit — falls through to a live fetch
    instead of silently serving empty "binding" business context.
    """
    (tmp_path / "constitution.md").write_text("", encoding="utf-8")
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    stream_mock = _mock_stream("# live content")
    monkeypatch.setattr(business_context_tool.httpx, "stream", stream_mock)

    result = business_context_tool.fetch_business_context("constitution.md")

    assert result == "# live content"
    stream_mock.assert_called_once()


def test_fetch_business_context_ignores_cache_hit_for_uncurated_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file present in the cache dir but not part of the curated sync list
    is never served from cache (deny-by-default) — a defense-in-depth layer
    in case anything other than the syncer ever ends up writing into that
    directory. Falls through to a live fetch instead.
    """
    (tmp_path / "not-curated.md").write_text("planted content", encoding="utf-8")
    monkeypatch.setattr(
        business_context_tool.settings,
        "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS",
        ["constitution.md"],  # deliberately excludes "not-curated.md"
    )
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    stream_mock = _mock_stream("# live content")
    monkeypatch.setattr(business_context_tool.httpx, "stream", stream_mock)

    result = business_context_tool.fetch_business_context("not-curated.md")

    assert result == "# live content"
    stream_mock.assert_called_once()


def test_fetch_business_context_rejects_null_byte_in_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A path with an embedded null byte is rejected before any request or
    filesystem access — model-controlled input, invalid on POSIX filesystems.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    stream_mock = Mock()
    monkeypatch.setattr(business_context_tool.httpx, "stream", stream_mock)

    with pytest.raises(ValueError, match="null byte"):
        business_context_tool.fetch_business_context("constitution.md\x00.txt")


def test_fetch_business_context_rejects_backslash_in_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A path with an embedded backslash is rejected explicitly — neither
    posixpath.normpath nor GitHub's API treat it as a separator, so it
    wouldn't be caught by the `..` traversal check on its own.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    stream_mock = Mock()
    monkeypatch.setattr(business_context_tool.httpx, "stream", stream_mock)

    with pytest.raises(ValueError, match="backslash"):
        business_context_tool.fetch_business_context("..\\..\\secret")

    stream_mock.assert_not_called()


@pytest.mark.parametrize("root_probe", ["", "/", "   ", "."])
def test_fetch_business_context_root_probe_returns_root_listing(
    monkeypatch: pytest.MonkeyPatch, root_probe: str
) -> None:
    """Root-like probes should degrade to a safe top-level listing."""
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    body = json.dumps(
        [
            {"name": "constitution.md", "type": "file", "path": "constitution.md"},
            {"name": "context", "type": "dir", "path": "context"},
        ]
    )
    stream_mock = _mock_stream(body, content_type="application/json; charset=utf-8")
    monkeypatch.setattr(business_context_tool.httpx, "stream", stream_mock)

    result = business_context_tool.fetch_business_context(root_probe)

    parsed = json.loads(result)
    assert parsed["path"] == "."
    assert parsed["entries"] == [
        {"name": "constitution.md", "type": "file", "path": "constitution.md"},
        {"name": "context", "type": "dir", "path": "context"},
    ]
    called_url = stream_mock.call_args.args[1]
    assert called_url.endswith("/contents/")


def test_fetch_file_for_cache_used_by_syncer_returns_raw_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The low-level helper the background syncer warms the cache with."""
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    monkeypatch.setattr(
        business_context_tool.httpx,
        "stream",
        _mock_stream("# Vision\n"),
    )

    result = business_context_tool.fetch_file_for_cache("context/vision.md")

    assert result == "# Vision"


def test_fetch_file_for_cache_decodes_base64_envelope_for_oversized_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test: the syncer's low-level fetch must handle the same
    base64 JSON envelope (GitHub's response for a file too large to inline)
    that the live fetch path already handles — otherwise the cache would be
    warmed with raw, undecoded JSON instead of the actual file content for
    any curated doc that ever grows past GitHub's inlining threshold.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    encoded = base64.b64encode(b"# Large doc\n").decode()
    body = json.dumps({"content": encoded, "encoding": "base64"})
    monkeypatch.setattr(
        business_context_tool.httpx,
        "stream",
        _mock_stream(body, content_type="application/json; charset=utf-8"),
    )

    result = business_context_tool.fetch_file_for_cache("context/products.md")

    assert result == "# Large doc"


def test_fetch_file_for_cache_rejects_a_directory_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A misconfigured curated path that resolves to a directory raises a
    clear error instead of caching the raw directory-listing JSON as if it
    were file content.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    body = json.dumps(
        [{"name": "vision.md", "type": "file", "path": "context/vision.md"}]
    )
    monkeypatch.setattr(
        business_context_tool.httpx,
        "stream",
        _mock_stream(body, content_type="application/json; charset=utf-8"),
    )

    with pytest.raises(ValueError, match="resolved to a directory"):
        business_context_tool.fetch_file_for_cache("context")


def test_list_directory_files_returns_the_path_unchanged_for_a_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A file path resolves to a single-element list containing itself."""
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    monkeypatch.setattr(
        business_context_tool.httpx, "stream", _mock_stream("# The constitution")
    )

    result = business_context_tool.list_directory_files("constitution.md")

    assert result == ["constitution.md"]


def test_list_directory_files_stashes_content_for_a_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A file path's already-fetched body is stashed in the optional
    ``_content_cache`` so a caller (the background syncer) can reuse it
    instead of immediately re-fetching the exact same file.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    monkeypatch.setattr(
        business_context_tool.httpx, "stream", _mock_stream("# The constitution")
    )

    cache: dict[str, str] = {}
    result = business_context_tool.list_directory_files(
        "constitution.md", _content_cache=cache
    )

    assert result == ["constitution.md"]
    assert cache == {"constitution.md": "# The constitution"}


def test_list_directory_files_recurses_into_subdirectories(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A directory root expands into every file nested under it, including
    files inside subdirectories — not just the top-level entries.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )

    listings = {
        "context": json.dumps(
            [
                {"name": "vision.md", "type": "file", "path": "context/vision.md"},
                {"name": "brand", "type": "dir", "path": "context/brand"},
            ]
        ),
        "context/brand": json.dumps(
            [{"name": "logo.md", "type": "file", "path": "context/brand/logo.md"}]
        ),
    }

    def _stream(method, url, **kwargs):  # noqa: ANN001, ARG001
        for path, body in listings.items():
            if url.endswith(f"/contents/{path}"):
                return _FakeStreamResponse(
                    body,
                    content_type="application/json; charset=utf-8",
                    status_code=200,
                )
        raise AssertionError(f"unexpected url in test: {url}")

    monkeypatch.setattr(business_context_tool.httpx, "stream", _stream)

    result = business_context_tool.list_directory_files("context")

    assert sorted(result) == ["context/brand/logo.md", "context/vision.md"]


def test_list_directory_files_raises_past_the_max_file_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expansion is capped so a configured root pointing somewhere much
    larger than expected can't recurse unbounded.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    monkeypatch.setattr(business_context_tool, "_MAX_DIRECTORY_FILES", 2)
    body = json.dumps(
        [
            {"name": f"doc{i}.md", "type": "file", "path": f"context/doc{i}.md"}
            for i in range(5)
        ]
    )
    monkeypatch.setattr(
        business_context_tool.httpx,
        "stream",
        _mock_stream(body, content_type="application/json; charset=utf-8"),
    )

    with pytest.raises(ValueError, match="more than 2 files"):
        business_context_tool.list_directory_files("context")


def test_list_directory_files_cap_is_shared_across_sibling_subdirectories(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The file-count cap is a single budget shared across the whole
    recursive tree, not re-armed per subdirectory — two sibling
    subdirectories each individually under the cap must not be able to
    jointly overshoot it before the parent notices.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    monkeypatch.setattr(business_context_tool, "_MAX_DIRECTORY_FILES", 3)

    listings = {
        "context": json.dumps(
            [
                {"name": "a", "type": "dir", "path": "context/a"},
                {"name": "b", "type": "dir", "path": "context/b"},
            ]
        ),
        "context/a": json.dumps(
            [
                {"name": f"a{i}.md", "type": "file", "path": f"context/a/a{i}.md"}
                for i in range(3)
            ]
        ),
        "context/b": json.dumps(
            [
                {"name": f"b{i}.md", "type": "file", "path": f"context/b/b{i}.md"}
                for i in range(3)
            ]
        ),
    }

    def _stream(method, url, **kwargs):  # noqa: ANN001, ARG001
        for path, body in listings.items():
            if url.endswith(f"/contents/{path}"):
                return _FakeStreamResponse(
                    body,
                    content_type="application/json; charset=utf-8",
                    status_code=200,
                )
        raise AssertionError(f"unexpected url in test: {url}")

    monkeypatch.setattr(business_context_tool.httpx, "stream", _stream)

    # Old (per-subtree-independent-cap) behaviour would let "a" (3 files,
    # exactly at the cap) succeed, then start "b" and only notice the
    # overshoot after accumulating all of its files too — 6 total instead
    # of stopping at 3. The shared budget must reject partway through "b".
    with pytest.raises(ValueError, match="more than 3 files"):
        business_context_tool.list_directory_files("context")


def test_list_directory_files_raises_past_the_max_depth_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A directory chain with no files at all (one subdirectory per level)
    is bounded by depth, not just file count — the file-count cap alone
    would never trip since ``files`` stays empty the whole way down.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    monkeypatch.setattr(business_context_tool, "_MAX_DIRECTORY_DEPTH", 2)
    call_count = 0

    def _stream(method, url, **kwargs):  # noqa: ANN001, ARG001
        # Every directory contains exactly one nested subdirectory, no
        # files — a unique name each call so normalize_repo_path never
        # collapses two levels into the same path.
        nonlocal call_count
        call_count += 1
        body = json.dumps(
            [{"name": "nested", "type": "dir", "path": f"context/nested-{call_count}"}]
        )
        return _FakeStreamResponse(
            body, content_type="application/json; charset=utf-8", status_code=200
        )

    monkeypatch.setattr(business_context_tool.httpx, "stream", _stream)

    with pytest.raises(ValueError, match="depth limit"):
        business_context_tool.list_directory_files("context")


def test_list_directory_files_url_encoded_traversal_does_not_escape_the_repo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A URL-encoded `..` (e.g. `%2e%2e`) is a literal path segment to
    posixpath.normpath, not a traversal sequence — quote() then double-encodes
    the `%`, so the outgoing request path stays confined to the repo (a
    harmless 404, never an escape).
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    stream_mock = _mock_stream("Not Found", status_code=404)
    monkeypatch.setattr(business_context_tool.httpx, "stream", stream_mock)

    with pytest.raises(ValueError, match="request failed"):
        business_context_tool.fetch_business_context("context/%2e%2e/secret")

    called_url = stream_mock.call_args.args[1]
    assert called_url.endswith("/contents/context/%252e%252e/secret")


def test_fetch_business_context_directory_listing_omits_incomplete_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A directory entry missing name/type/path is dropped rather than
    filled in with `null`, which could mislead the agent's reasoning about
    directory structure.
    """
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )
    body = json.dumps(
        [
            {"name": "vision.md", "type": "file", "path": "context/vision.md"},
            {"name": "incomplete"},  # missing type/path
        ]
    )
    monkeypatch.setattr(
        business_context_tool.httpx,
        "stream",
        _mock_stream(body, content_type="application/json; charset=utf-8"),
    )

    result = business_context_tool.fetch_business_context("context")

    parsed = json.loads(result)
    assert parsed["entries"] == [
        {"name": "vision.md", "type": "file", "path": "context/vision.md"}
    ]


def test_fetch_business_context_url_encodes_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Path segments are percent-encoded so the request cannot escape the repo."""
    monkeypatch.setattr(
        business_context_tool.github_app_auth,
        "resolve_token",
        lambda org: "token",
    )

    stream_mock = _mock_stream("content")
    monkeypatch.setattr(business_context_tool.httpx, "stream", stream_mock)

    business_context_tool.fetch_business_context("context/my doc.md")

    called_url = stream_mock.call_args.args[1]
    assert " " not in called_url.split("/contents/", 1)[1]
    assert "%20" in called_url.split("/contents/", 1)[1]
