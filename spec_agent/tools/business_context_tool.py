"""Tool for fetching The org's business-context store (constitution, figure
register, generated specs) — the common plane every org product reads.

A curated set of "always read" docs (see ``settings.SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS``)
is kept warm in a local cache by ``src.agents.business_context_sync`` on a
background interval (mirrors ``src.agents.org_skills_sync``). ``fetch_business_context``
prefers that cache — so the constitution and register docs are available even
without live GitHub credentials at call time — and falls back to a live
GitHub Contents API request for anything not cached (directory listings, or a
specific capability spec not in the curated set).

``get_cache_dir()``, ``normalize_repo_path()``, ``list_directory_files()``, and
``fetch_file_for_cache()`` are the module's intentional cross-module surface
for ``business_context_sync`` (no leading underscore — unlike this module's
other, genuinely internal helpers).
"""

from __future__ import annotations

import atexit
import base64
import binascii
import json
import posixpath
import shutil
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx

from src.config.settings import settings
from src.utils import github_app_auth

# Generous ceiling for a text/markdown context doc — guards against an
# unexpectedly large (or malicious) response being fully buffered and handed
# into agent context as a giant string.
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_JSON_CONTENT_TYPE_PREFIX = "application/json"
_RATE_LIMIT_STATUS_CODE = 429
# Safety caps on recursive directory expansion (list_directory_files) — a
# generous ceiling for this store's shape today, guarding against unbounded
# expansion/recursion if a configured sync root ever points somewhere much
# larger or deeper than expected. Depth is capped separately from file count
# because a directory chain with no files at all (one subdirectory per
# level) would never trip the file-count cap before hitting Python's
# recursion limit.
_MAX_DIRECTORY_FILES = 200
_MAX_DIRECTORY_DEPTH = 10
# GitHub 301s ``/repos/{owner}/{repo}`` to ``/repositories/{id}`` (same host).
# Contents-API raw fetches can also 302 to ``*.githubusercontent.com``. Follow
# those, but never a redirect that leaves GitHub (SSRF / token-adjacent).
_TRUSTED_GITHUB_REDIRECT_HOSTS = frozenset({"github.com", "githubusercontent.com"})
_TRUSTED_GITHUB_REDIRECT_HOST_SUFFIXES = (".github.com", ".githubusercontent.com")


class BusinessContextRateLimitedError(ValueError):
    """Raised when the GitHub Contents API responds 429 (rate limited).

    A distinct type (rather than the plain ``ValueError`` every other
    failure raises) so ``business_context_sync``'s per-path loop can tell a
    rate limit apart from an ordinary per-path failure and stop hammering
    GitHub for the rest of that sync cycle instead of retrying all remaining
    curated paths into the same 429.
    """


_cache_dir_lock = threading.Lock()
_cache_dir: Path | None = None
_cache_dir_cleanup_registered = False


def get_cache_dir() -> Path:
    """Return this process's business-context cache dir, creating it on first use.

    Uses ``tempfile.mkdtemp()`` (owner-only 0700 permissions, an unpredictable
    suffix) rather than a fixed, well-known path under the shared system temp
    directory. A fixed path there would let another local user/process on a
    shared or multi-tenant host pre-plant or race-replace cached content
    before the legitimate syncer does — and that content is served to the
    Planner/Coder as binding business context (CWE-377/CWE-367).

    Registers a one-time ``atexit`` cleanup so the directory doesn't linger
    under ``/tmp`` past this process's lifetime — ``mkdtemp()`` itself never
    removes what it creates.
    """
    global _cache_dir, _cache_dir_cleanup_registered  # noqa: PLW0603
    with _cache_dir_lock:
        if _cache_dir is None:
            _cache_dir = Path(tempfile.mkdtemp(prefix="conductor-business-context-"))
        if not _cache_dir_cleanup_registered:
            atexit.register(_cleanup_cache_dir)
            _cache_dir_cleanup_registered = True
        return _cache_dir


def _cleanup_cache_dir() -> None:
    """Remove this process's cache dir, if one was ever created.

    Captures the path and clears both ``_cache_dir`` and the cleanup-registered
    flag under the lock, but runs the actual filesystem I/O (``shutil.rmtree``)
    outside it, so a concurrent ``get_cache_dir()`` call isn't blocked for the
    duration of the removal. Clearing both globals (rather than just the path)
    means a subsequent ``get_cache_dir()`` call correctly creates *and*
    registers cleanup for a fresh directory, instead of silently pointing at
    a since-removed path with no cleanup registered for its replacement.
    """
    global _cache_dir, _cache_dir_cleanup_registered  # noqa: PLW0603
    with _cache_dir_lock:
        dir_to_remove = _cache_dir
        _cache_dir = None
        _cache_dir_cleanup_registered = False
    if dir_to_remove is not None and dir_to_remove.exists():
        shutil.rmtree(dir_to_remove, ignore_errors=True)


def normalize_repo_path(path: str) -> str:
    r"""Return *path* normalized and confined to the repo root.

    Rejects any path whose ``..`` segments would resolve above the repo
    root — the tool argument is model-controlled (and can be indirectly
    influenced by content the agent reads), so it must not be able to walk
    the outgoing authenticated request out of the intended repo/contents
    scope. Also rejects embedded null bytes, which are invalid in a
    filesystem path and would otherwise surface as a raw ``ValueError``
    from ``pathlib``/``open()`` echoing the attacker-controlled input back.
    Also rejects ``?``/``#``: ``posixpath.normpath`` treats them as literal
    filename characters rather than a query/fragment delimiter, so they'd
    otherwise pass validation intact only to be percent-encoded into the
    request path and 404 — confusing rather than a clear validation error.
    Also rejects backslashes: ``posixpath.normpath`` (and GitHub's own API)
    treat ``\\`` as a literal character, not a path separator, so a value
    like ``"..\\..\\secret"`` wouldn't be caught by the ``..`` check above —
    not practically exploitable (GitHub splits on ``/``, not ``\\``), but
    rejecting it explicitly is cheap and matches the null-byte precedent.
    """
    if "\x00" in path:
        raise ValueError(f"invalid business-context path (null byte): {path!r}")
    if "\\" in path:
        raise ValueError(f"invalid business-context path (backslash): {path!r}")
    if "?" in path or "#" in path:
        raise ValueError(
            f"invalid business-context path (query/fragment not allowed): {path!r}"
        )
    cleaned = path.strip().strip("/")
    if not cleaned:
        return ""
    normalized = posixpath.normpath(cleaned)
    if normalized in {".", ""}:
        return ""
    if normalized == ".." or normalized.startswith("../"):
        raise ValueError(f"invalid business-context path (path traversal): {path!r}")
    return normalized


def _is_trusted_github_host(host: str, api_host: str) -> bool:
    """True when *host* is the configured API host or a GitHub content host."""
    host = host.lower()
    api_host = api_host.lower()
    if host == api_host:
        return True
    if host in _TRUSTED_GITHUB_REDIRECT_HOSTS:
        return True
    return any(
        host.endswith(suffix) for suffix in _TRUSTED_GITHUB_REDIRECT_HOST_SUFFIXES
    )


def _assert_trusted_response_url(
    response_url: httpx.URL | str, api_base_url: str
) -> None:
    """Reject a redirect (or final URL) that left HTTPS GitHub.

    httpx follows redirects before we read the body; checking the final URL
    here is what stops a malicious/misbehaving Location from turning this
    authenticated fetch into an SSRF (CWE-918).
    """
    if not isinstance(response_url, httpx.URL):
        response_url = httpx.URL(str(response_url))
    if response_url.scheme != "https":
        raise ValueError(
            f"business-context request URL must use HTTPS, got {response_url.scheme!r}"
        )
    host = response_url.host or ""
    api_host = urlparse(api_base_url).hostname or ""
    if not _is_trusted_github_host(host, api_host):
        raise ValueError(
            f"business-context request redirected to untrusted host {host!r}"
        )


def _curated_sync_roots() -> set[str]:
    """Return the normalized set of top-level paths configured for sync.

    Each entry is either a specific file (``"constitution.md"``) or a
    directory root the syncer expands recursively — see
    ``list_directory_files``. Invalid entries in the (operator-controlled)
    settings list are skipped rather than raised, so a single bad config
    entry can't break every cache read.
    """
    curated: set[str] = set()
    for raw_path in settings.SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS:
        try:
            normalized = normalize_repo_path(raw_path)
        except ValueError:
            continue
        if normalized:
            curated.add(normalized)
    return curated


def _is_under_curated_root(normalized_path: str, roots: set[str]) -> bool:
    """Return True when *normalized_path* is (or is nested under) one of *roots*."""
    return any(
        normalized_path == root or normalized_path.startswith(f"{root}/")
        for root in roots
    )


def _read_cached(normalized_path: str) -> str | None:
    """Return the synced cache's content for *normalized_path*, if present.

    Deny-by-default: only ever serves a path the background syncer itself
    populates — either an exact match on a configured file, or nested under
    a configured directory root (``settings.SPEC_AGENT_BUSINESS_CONTEXT_SYNC_PATHS``)
    — never an arbitrary agent-supplied path. A defense-in-depth layer on top
    of ``get_cache_dir()``'s unpredictable path, in case anything else ever
    ends up writing into that directory.
    """
    if not normalized_path or not _is_under_curated_root(
        normalized_path, _curated_sync_roots()
    ):
        return None
    cached = get_cache_dir() / normalized_path
    if not cached.is_file():
        return None
    try:
        return cached.read_text(encoding="utf-8").rstrip()
    except (OSError, UnicodeDecodeError):
        # A corrupted/non-UTF-8 cache file (e.g. from an interrupted or
        # unusual sync write) falls through to a live fetch instead of
        # breaking the tool call.
        return None


def _github_request(normalized_path: str) -> httpx.Response:
    """Issue the authenticated GitHub Contents API GET for *normalized_path*.

    Streams the response and aborts as soon as the body exceeds
    ``_MAX_RESPONSE_BYTES``, rather than fully buffering an unbounded body in
    memory before checking its size — GitHub's Contents API can return
    substantially larger payloads (up to its own ceiling) for large
    files/directory listings (CWE-400). Also enforces a wall-clock deadline
    across the whole transfer: httpx's scalar ``timeout=`` applies per read
    operation, not to the total transfer, so a connection that keeps
    satisfying each individual read just under the limit (e.g. one byte
    every few seconds) would otherwise hold the thread open indefinitely.

    Raises ValueError when no GitHub App credentials are configured, token
    mint fails (timeout/HTTP), the response exceeds the size cap or transfer
    deadline, or the network request itself fails (connection/timeout/
    protocol error) — callers of this tool (the agent runtime) should never
    see a raw httpx exception. Mint failures are worded as mint failures,
    not "not configured".
    Does not raise on a non-2xx status — callers decide how to handle that
    via ``_raise_for_status``. Follows GitHub's documented redirects
    (``/repos/{owner}/{repo}`` → ``/repositories/{id}``) and then checks
    the final URL still points at GitHub over HTTPS.
    """
    repo = settings.SPEC_AGENT_BUSINESS_CONTEXT_REPO
    ref = settings.SPEC_AGENT_BUSINESS_CONTEXT_REF
    # SPEC_AGENT_BUSINESS_CONTEXT_REPO's field_validator already guarantees an
    # `owner/repo` shape, so this split is exhaustive — no silent fallback to
    # the full string that would hide a misconfiguration.
    org, _, _ = repo.partition("/")

    try:
        token = github_app_auth.resolve_token(org)
    except (
        github_app_auth.GitHubAppAuthError,
        httpx.HTTPError,
        ValueError,
        TypeError,
        KeyError,
    ) as exc:
        # `from None`: mint HTTP errors can carry Authorization on .request.
        raise ValueError(
            f"GitHub App token mint failed for org {org!r}: {exc}"
        ) from None
    if not token:
        raise ValueError(
            "No GitHub credentials available: configure the GitHub App "
            "(GITHUB_APP_ID/GITHUB_APP_PRIVATE_KEY) to fetch the private "
            "business-context repository."
        )

    api_base_url = settings.GITHUB_API_BASE_URL.rstrip("/")
    # Belt-and-suspenders on top of GITHUB_API_BASE_URL's https-only
    # field_validator: that validator only runs when Settings is constructed,
    # so this catches the value ever being mutated post-construction (e.g. a
    # test/plugin monkeypatch) before a live token is sent over plaintext.
    if not api_base_url.startswith("https://"):
        raise ValueError(
            f"business-context request URL must use HTTPS, got base URL {api_base_url!r}"
        )
    url = f"{api_base_url}/repos/{repo}/contents/{quote(normalized_path, safe='/')}"
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3.raw",
    }
    started_at = time.monotonic()
    try:
        # GitHub 301s /repos/{owner}/{repo} → /repositories/{id}; treating
        # that as an error left every curated path failing on startup sync.
        with httpx.stream(
            "GET",
            url,
            headers=headers,
            params={"ref": ref},
            timeout=settings.SPEC_AGENT_BUSINESS_CONTEXT_HTTP_TIMEOUT_SECONDS,
            follow_redirects=True,
        ) as stream_response:
            response_url = (
                getattr(stream_response, "url", None) or stream_response.request.url
            )
            _assert_trusted_response_url(response_url, api_base_url)
            chunks: list[bytes] = []
            total = 0
            for chunk in stream_response.iter_bytes():
                total += len(chunk)
                if total > _MAX_RESPONSE_BYTES:
                    raise ValueError(
                        f"business-context response for path {normalized_path!r} "
                        f"exceeds the {_MAX_RESPONSE_BYTES}-byte limit"
                    )
                transfer_deadline = (
                    settings.SPEC_AGENT_BUSINESS_CONTEXT_TRANSFER_TIMEOUT_SECONDS
                )
                if time.monotonic() - started_at > transfer_deadline:
                    raise ValueError(
                        f"business-context response for path {normalized_path!r} "
                        f"exceeded the {transfer_deadline}s transfer deadline"
                    )
                chunks.append(chunk)
            return httpx.Response(
                status_code=stream_response.status_code,
                headers=stream_response.headers,
                content=b"".join(chunks),
                request=stream_response.request,
            )
    except httpx.TransportError as exc:
        # `from None` (not `from exc`): the original exception's `.request`
        # carries the `Authorization` header, and preserving it as
        # `__cause__` would let any future exception-chain-serializing
        # integration (APM, error tracker) surface the live token even
        # though str(exc) itself never does (see the dedicated test).
        raise ValueError(
            f"business-context network error for path {normalized_path!r}: {exc}"
        ) from None


_MAX_HEADER_LOG_LENGTH = 64  # fits an HTTP-date Retry-After (29 chars) with headroom


def _sanitize_header_value(value: str | None) -> str:
    """Strip CR/LF and cap length before a response header reaches a log
    message, so a malicious/misbehaving HTTP peer can't forge structured-log
    entries (CWE-117) via ``Retry-After`` or the status reason phrase.
    """
    if not value:
        return ""
    return value.replace("\r", "").replace("\n", "")[:_MAX_HEADER_LOG_LENGTH]


def _raise_for_status(normalized_path: str, response: httpx.Response) -> None:
    """Re-raise a non-2xx response as a clear ValueError instead of a raw
    httpx.HTTPStatusError. A 429 raises ``BusinessContextRateLimitedError``
    specifically, so callers can distinguish it from an ordinary failure.
    """
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        reason_phrase = _sanitize_header_value(exc.response.reason_phrase)
        message = (
            f"business-context request failed for path {normalized_path!r}: "
            f"{exc.response.status_code} {reason_phrase}"
        )
        # `from None` (not `from exc`): exc.response.request carries the
        # Authorization header, and preserving it as __cause__ would let any
        # future exception-chain-serializing integration surface the live
        # token even though the message above never does.
        if exc.response.status_code == _RATE_LIMIT_STATUS_CODE:
            retry_after = _sanitize_header_value(
                exc.response.headers.get("retry-after")
            )
            if retry_after:
                message += f" (retry-after: {retry_after}s)"
            raise BusinessContextRateLimitedError(message) from None
        if exc.response.status_code in (301, 302, 303, 307, 308):
            message += (
                " (redirect was not followed to a successful response — "
                "check whether the repo has been renamed or moved)"
            )
        raise ValueError(message) from None


def _decode_contents_response(
    normalized_path: str, response: httpx.Response
) -> tuple[bool, str | list[object]]:
    """Parse a successful Contents API response for *normalized_path*.

    Returns ``(is_directory, value)``: for a directory listing, ``value`` is
    the raw parsed JSON list of entries; for a file, ``value`` is its fully
    decoded text — handling the base64 JSON envelope GitHub returns when raw
    content doesn't fit inline (e.g. an oversized file), not just the common
    raw-text case. Shared by ``fetch_file_for_cache`` and
    ``fetch_business_context`` so both take the same base64-envelope path
    rather than only the live-fetch caller handling it.

    Disambiguates a directory listing from raw file content using the
    response's own Content-Type — GitHub always answers a directory request
    with `application/json` (even under `Accept: application/vnd.github.v3.raw`)
    and answers a file request with that raw media type (or plain JSON only
    when the raw content didn't fit inline). This is more reliable than
    guessing from the parsed shape: a file whose own content happens to be a
    JSON array of objects with name/type/path keys must never be mistaken
    for a directory listing.
    """
    content_type = response.headers.get("content-type", "")
    if not content_type.startswith(_JSON_CONTENT_TYPE_PREFIX):
        return False, response.text.rstrip()

    try:
        parsed = json.loads(response.text)
    except json.JSONDecodeError:
        return False, response.text.rstrip()

    if isinstance(parsed, list):
        return True, parsed

    # Single file whose raw content GitHub didn't inline (e.g. oversized) —
    # fall back to the JSON payload's own base64 `content` field, when present.
    # Strict UTF-8 decoding: this store is Markdown/text-only (constitution,
    # specs, context docs), so a decode failure means transport/encoding
    # corruption, not a legitimate binary file — silently substituting
    # replacement characters into what the prompts treat as *binding* content
    # (e.g. the constitution) is worse than failing loudly here.
    if isinstance(parsed, dict):
        content = parsed.get("content")
        if content is not None and parsed.get("encoding") == "base64":
            if not isinstance(content, str):
                # base64.b64decode raises TypeError (not ValueError/binascii.Error)
                # for a non-str/bytes-like input — an unusual/malformed response
                # (proxy interference, API change) should still surface as this
                # module's usual clean ValueError, not an uncaught TypeError.
                raise ValueError(
                    f"business-context base64 content field is not a string "
                    f"for path {normalized_path!r}: got {type(content).__name__!r}"
                )
            try:
                decoded = base64.b64decode(content)
            except (binascii.Error, ValueError) as exc:
                raise ValueError(
                    f"business-context base64 decode failed for path "
                    f"{normalized_path!r}: {exc}"
                ) from exc
            # Currently unreachable: base64 encodes 3 bytes as 4, so a
            # _MAX_RESPONSE_BYTES-sized envelope can never decode to more
            # than _MAX_RESPONSE_BYTES itself (let alone exceed it). Kept so
            # raising that cap later doesn't silently remove this guard along
            # with it.
            if len(decoded) > _MAX_RESPONSE_BYTES:
                raise ValueError(
                    f"business-context base64-decoded content for path "
                    f"{normalized_path!r} exceeds the {_MAX_RESPONSE_BYTES}-byte "
                    "limit"
                )
            try:
                return False, decoded.decode("utf-8").rstrip()
            except UnicodeDecodeError as exc:
                raise ValueError(
                    f"business-context base64 decode failed for path "
                    f"{normalized_path!r}: {exc}"
                ) from exc
    return False, response.text.rstrip()


def list_directory_files(
    normalized_path: str,
    _depth: int = 0,
    _budget: list[int] | None = None,
    _content_cache: dict[str, str] | None = None,
) -> list[str]:
    """Recursively resolve *normalized_path* into concrete file paths.

    If *normalized_path* is already a file, returns ``[normalized_path]``
    unchanged. If it's a directory, lists it and recurses into any nested
    subdirectories, returning every file path found — this is what lets a
    single configured sync root like ``"context"`` cover every doc under it
    (including nested subdirectories) without the settings list having to
    name each file individually.

    When *normalized_path* itself is a file, its full content was already
    fetched (and would otherwise be discarded) just to learn that it's not a
    directory. If the caller passes ``_content_cache``, that content is
    stashed there under *normalized_path* so ``business_context_sync`` can
    reuse it instead of immediately re-fetching the exact same file.

    Raises ValueError on missing credentials, a non-2xx response, an
    oversized response, a malformed entry, expansion exceeding
    ``_MAX_DIRECTORY_FILES``, or recursion exceeding ``_MAX_DIRECTORY_DEPTH``.
    Both caps guard against unbounded recursion if a configured root ever
    points somewhere much larger/deeper than expected — the file-count cap
    alone doesn't bound a directory chain with no files at all (e.g. one
    subdirectory per level, nested past Python's recursion limit). The file
    count itself is tracked via a single mutable ``_budget`` shared across
    the whole recursive call tree (not reset per subdirectory) and
    decremented per file the moment it's found, so a directory with several
    siblings each individually near the cap can't overshoot it by
    accumulating each subtree's results before the parent's own check fires.
    """
    if _depth > _MAX_DIRECTORY_DEPTH:
        raise ValueError(
            f"business-context directory {normalized_path!r} exceeds the "
            f"{_MAX_DIRECTORY_DEPTH}-level depth limit"
        )
    if _budget is None:
        _budget = [_MAX_DIRECTORY_FILES]

    response = _github_request(normalized_path)
    _raise_for_status(normalized_path, response)
    is_directory, value = _decode_contents_response(normalized_path, response)
    if not is_directory:
        if _content_cache is not None and isinstance(value, str):
            _content_cache[normalized_path] = value
        return [normalized_path]

    files: list[str] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        item_path = item.get("path")
        item_type = item.get("type")
        if not isinstance(item_path, str):
            continue
        try:
            normalized_item = normalize_repo_path(item_path)
        except ValueError:
            continue
        if not normalized_item:
            continue
        if item_type == "dir":
            files.extend(
                list_directory_files(
                    normalized_item, _depth + 1, _budget, _content_cache
                )
            )
        elif item_type == "file":
            # Check-then-spend (not spend-then-check): unambiguous that the
            # cap is inclusive of exactly _MAX_DIRECTORY_FILES files, unlike
            # a pre-decrement `-= 1` followed by `< 0` — easy to mutate into
            # an off-by-one when refactored.
            if _budget[0] <= 0:
                raise ValueError(
                    f"business-context directory {normalized_path!r} expands "
                    f"to more than {_MAX_DIRECTORY_FILES} files"
                )
            _budget[0] -= 1
            files.append(normalized_item)
    return files


def fetch_file_for_cache(normalized_path: str) -> str:
    """Fetch one file's raw text live — used by the background syncer to warm
    the cache. Raises ValueError on missing credentials, a non-2xx response,
    an oversized response, or if *normalized_path* resolves to a directory.
    """
    response = _github_request(normalized_path)
    _raise_for_status(normalized_path, response)
    is_directory, value = _decode_contents_response(normalized_path, response)
    if is_directory:
        raise ValueError(
            f"business-context sync path {normalized_path!r} resolved to a "
            "directory, not a file"
        )
    if not isinstance(value, str):
        raise ValueError(
            f"_decode_contents_response returned non-str for file path "
            f"{normalized_path!r}"
        )
    return value


def fetch_business_context(path: str = "constitution.md") -> str:
    """Fetch a file or directory listing from the org business-context repo.

    ALWAYS call this with the default path (the constitution — binding
    principles) before proposing/authoring a product spec or implementing a
    product change, so the work stays aligned with the org cross-product
    business rules. Call again with other paths to pull deeper context, e.g.
    ``"AGENTS.md"`` (repo map), ``"facts/README.md"`` (figure register),
    ``"facts/openspec/specs/README.md"`` (register rendered as specs), or a
    specific generated spec such as
    ``"facts/openspec/specs/orders/<capability>/spec.md"``.
    ``context/`` and root ``openspec/`` were removed from this store; do not
    fetch them.

    Args:
        path: Repo-relative path to fetch. Defaults to ``"constitution.md"``.
            Pass a directory path (e.g. ``"facts/openspec/specs"``)
            to list its entries instead of fetching a file.

    Returns:
        The raw Markdown/text content of the file, or a JSON directory listing
        (``[{"name", "type", "path"}, ...]``) when *path* is a directory.

    """
    normalized_path = normalize_repo_path(path)
    requested_root = not normalized_path
    if requested_root:
        # Some agents probe "." or "/" while exploring the context store. Treat
        # that as a request for the repo root listing instead of failing the
        # entire run on a harmless discovery step.
        logical_path = "."
    else:
        logical_path = normalized_path

    cached = _read_cached(normalized_path)
    if cached:
        # A falsy (empty-string) cache read is treated as untrustworthy, not
        # a hit — an interrupted/corrupted sync write could otherwise leave a
        # zero-byte file that silently serves empty "binding" business
        # context instead of falling through to a live fetch.
        return cached

    response = _github_request(normalized_path)
    _raise_for_status(logical_path, response)

    is_directory, value = _decode_contents_response(logical_path, response)
    if not is_directory:
        if not isinstance(value, str):
            raise ValueError(
                f"_decode_contents_response returned non-str for file path "
                f"{logical_path!r}"
            )
        return value

    entries: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict) or not all(
            key in item for key in ("name", "type", "path")
        ):
            continue
        item_path = item["path"]
        if not isinstance(item_path, str):
            continue
        try:
            # An unusual/malicious GitHub response could otherwise surface a
            # `..`-escaping or null-byte `path` value straight into the
            # listing the agent reads — normalize the same way
            # list_directory_files already does for the paths it recurses
            # into, so a bad entry is dropped rather than shown as real.
            normalized_item_path = normalize_repo_path(item_path)
        except ValueError:
            continue
        if not normalized_item_path:
            continue
        entries.append(
            {"name": item["name"], "type": item["type"], "path": normalized_item_path}
        )
    return json.dumps({"path": logical_path, "entries": entries}, indent=2)
