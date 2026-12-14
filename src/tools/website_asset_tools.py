"""Discover and download real assets (images/icons/fonts/CSS) from a website.

Background
----------
Agents can already "crawl" a reference site with ``browser_tool`` to capture computed
style *values* and screenshots (see the ``reference-design-capture`` and
``website-builder`` skills), but there was no way to fetch the site's actual asset
*files* — logos, hero images, icons, fonts — so a generated page referencing a real
asset from a reference site had nothing to put in its ``<img>``/background slot.

These tools close that gap: ``discover_website_assets`` finds candidate asset URLs on a
page (following its linked stylesheets, so CSS background images and ``@font-face`` files
are found too), ``download_website_assets`` downloads a chosen subset to disk, and
``rewrite_asset_references`` repoints captured HTML/CSS at the downloaded copies so a
rebuild stops depending on the origin's CDN.

Security note
-------------
Asset URLs handled here are *discovered from third-party page content* — unlike, say,
``fetch_home_core_openapi``'s fixed, config-supplied URL, a malicious page could point an
``<img src>`` at an internal service or a cloud metadata endpoint. Every URL (the page
itself and every discovered asset) is checked with ``_ensure_public_http_url`` before any
request is made.
"""

from __future__ import annotations

import base64
import ipaddress
import mimetypes
import os
import re
import socket
from contextlib import contextmanager
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from src.config.settings import settings
from src.logging import get_logger
from src.tools.authz import require_access
from src.tools.executor_client import call_executor_file_op
from src.tools.file_system_common import is_path_within_allowed_dirs, is_sensitive_path
from src.utils.ephemeral_tooling_paths import resolve_executor_hosted_path

logger = get_logger(__name__)

_DEFAULT_TIMEOUT = 20.0
_ICON_RELS = {
    "icon",
    "shortcut icon",
    "apple-touch-icon",
    "apple-touch-icon-precomposed",
}
_VALID_ASSET_TYPES = {"image", "icon", "stylesheet", "font", "video"}
_FONT_EXTENSIONS = (".woff2", ".woff", ".ttf", ".otf", ".eot")
_CSS_URL_RE = re.compile(r"url\(\s*(['\"]?)([^'\")]+)\1\s*\)", re.IGNORECASE)
# @import "a.css" and @import url(a.css) — both spellings.
_CSS_IMPORT_RE = re.compile(
    r"@import\s+(?:url\(\s*(['\"]?)([^'\")]+)\1\s*\)|(['\"])([^'\"]+)\3)",
    re.IGNORECASE,
)
# image-set("a.png" 1x, "b.png" 2x) — the url()-wrapped form is already covered
# by _CSS_URL_RE, this catches the bare-string form.
_CSS_IMAGE_SET_RE = re.compile(r"image-set\(([^)]*)\)", re.IGNORECASE)
_QUOTED_STRING_RE = re.compile(r"['\"]([^'\"]+)['\"]")
# Lazy-loading attributes used in place of a real src by common loaders.
_LAZY_URL_ATTRS = ("data-src", "data-bg")
_LAZY_SRCSET_ATTRS = ("data-srcset",)
# A stylesheet larger than this is skipped rather than parsed — CSS this big is
# almost always a bundled framework dump, and parsing it yields mostly noise.
_MAX_STYLESHEET_CHARS = 2_000_000
_DEFAULT_MAX_STYLESHEETS = 10
# Contexts an asset reference can legitimately appear in, used to report which
# references ``rewrite_asset_references`` could not repoint locally. The attribute
# name is captured so bare ``href`` values can be held to a stricter test — a page
# is full of `<a href>` links and `<link rel=preconnect href>` origin hints, and
# neither is a fetchable asset.
_ASSET_REF_CONTEXT_RE = re.compile(
    r"(src|srcset|poster|href)\s*=\s*[\"']([^\"']+)[\"']"
    r"|url\(\s*['\"]?([^'\")]+)['\"]?\s*\)",
    re.IGNORECASE,
)
_ASSET_EXTENSIONS = (
    ".css",
    ".js",
    ".mjs",
    ".svg",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".avif",
    ".ico",
    ".bmp",
    ".mp4",
    ".webm",
    ".ogv",
    *_FONT_EXTENSIONS,
)
_UNSAFE_SEGMENT_CHARS_RE = re.compile(r"[^A-Za-z0-9._-]")


def _ensure_public_http_url(url: str) -> None:
    """Raise ValueError unless *url* is http(s) and resolves to a public address.

    Blocks loopback/private/link-local/reserved/multicast targets (e.g.
    ``169.254.169.254``, ``localhost``, RFC1918 ranges) to prevent SSRF via asset URLs
    discovered from third-party page content.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme in {url!r}: only http/https allowed.")
    host = parsed.hostname
    if not host:
        raise ValueError(f"URL has no hostname: {url!r}")

    try:
        addr_infos = socket.getaddrinfo(host, None)
    except OSError as exc:
        raise ValueError(f"Could not resolve host {host!r}: {exc}") from exc

    for family, _, _, _, sockaddr in addr_infos:
        ip_str = sockaddr[0]
        ip = ipaddress.ip_address(ip_str)
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise ValueError(
                f"Refusing to fetch {url!r}: host {host!r} resolves to a "
                f"non-public address ({ip_str})."
            )


_MAX_REDIRECT_HOPS = 5


_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})


def _is_redirect(response) -> bool:
    """True when *response* is a redirect.

    Keyed on the status code rather than ``response.is_redirect`` so a stubbed
    response object in a test is not mistaken for a redirect.
    """
    return getattr(response, "status_code", None) in _REDIRECT_STATUS_CODES


def _next_redirect_target(response, current: str) -> str:
    """Return the absolute URL a redirect *response* points at."""
    location = response.headers.get("location", "")
    if not location:
        raise ValueError(f"Redirect from {current!r} carried no Location.")
    return str(httpx.URL(current).join(location))


def _get_checked(url: str, *, headers: dict[str, str], timeout: float):
    """GET *url*, re-running the SSRF guard on every redirect hop.

    ``follow_redirects=True`` checks only the first hop: a public host can
    answer 302 with ``http://169.254.169.254/...`` and httpx follows it without
    consulting ``_ensure_public_http_url``. Redirects are walked by hand so
    each ``Location`` is validated before it is fetched.
    """
    current = url
    for _ in range(_MAX_REDIRECT_HOPS + 1):
        _ensure_public_http_url(current)
        response = httpx.get(
            current, headers=headers, timeout=timeout, follow_redirects=False
        )
        if not _is_redirect(response):
            return response
        current = _next_redirect_target(response, current)
    raise ValueError(f"Too many redirects starting at {url!r}.")


@contextmanager
def _stream_checked(url: str, *, headers: dict[str, str], timeout: float):
    """Streaming form of :func:`_get_checked`, with the same redirect guard."""
    current = url
    for _ in range(_MAX_REDIRECT_HOPS + 1):
        _ensure_public_http_url(current)
        with httpx.stream(
            "GET", current, headers=headers, timeout=timeout, follow_redirects=False
        ) as response:
            if not _is_redirect(response):
                yield response
                return
            current = _next_redirect_target(response, current)
    raise ValueError(f"Too many redirects starting at {url!r}.")


def _is_dest_dir_allowed(path: str) -> bool:
    if is_sensitive_path(path):
        return False
    return is_path_within_allowed_dirs(
        path,
        list(settings.allowed_paths_list),
        allow_system_temp=True,
    )


def _executor_location(path: str) -> tuple[str | None, str]:
    if not settings.CODE_EXECUTOR_URL:
        return None, path
    return resolve_executor_hosted_path(path)


def _path_exists(path: str) -> bool:
    session_name, executor_path = _executor_location(path)
    if session_name is not None:
        result = call_executor_file_op(
            "stat", {"session_name": session_name, "path": executor_path}
        )
        if result.get("error"):
            raise OSError(result["error"])
        return bool(result.get("exists"))
    return os.path.exists(path)


def _make_directory(path: str) -> None:
    session_name, executor_path = _executor_location(path)
    if session_name is not None:
        result = call_executor_file_op(
            "mkdir", {"session_name": session_name, "path": executor_path}
        )
        if result.get("error"):
            raise OSError(result["error"])
        return
    os.makedirs(path, exist_ok=True)


def _read_file_bytes(path: str) -> bytes:
    session_name, executor_path = _executor_location(path)
    if session_name is not None:
        result = call_executor_file_op(
            "read_binary", {"session_name": session_name, "path": executor_path}
        )
        if result.get("error"):
            raise OSError(result["error"])
        try:
            return base64.b64decode(result["content_base64"], validate=True)
        except (KeyError, TypeError, ValueError) as exc:
            raise OSError("Executor returned invalid binary file data.") from exc
    with open(path, "rb") as file:
        return file.read()


def _write_file_bytes(path: str, content: bytes) -> None:
    session_name, executor_path = _executor_location(path)
    if session_name is not None:
        result = call_executor_file_op(
            "write_binary",
            {
                "session_name": session_name,
                "path": executor_path,
                "content_base64": base64.b64encode(content).decode("ascii"),
            },
        )
        if result.get("error"):
            raise OSError(result["error"])
        return
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "wb") as file:
        file.write(content)


def _classify_asset(*, tag: str, rel: str | None, url: str) -> str:
    ext = os.path.splitext(urlparse(url).path)[1].lower()
    if tag == "link" and rel in _ICON_RELS:
        return "icon"
    if tag == "link" and rel == "stylesheet":
        return "stylesheet"
    if ext in _FONT_EXTENSIONS:
        return "font"
    if ext == ".css":
        return "stylesheet"
    if tag == "video" or ext in (".mp4", ".webm", ".ogv"):
        return "video"
    return "image"


def _add_asset(
    assets: list[dict],
    seen: set[str],
    *,
    base_url: str,
    raw_url: str | None,
    tag: str,
    rel: str | None = None,
    context: str | None = None,
) -> None:
    if not raw_url:
        return
    raw_url = raw_url.strip()
    if not raw_url or raw_url.startswith("data:"):
        return
    resolved = urljoin(base_url, raw_url)
    if resolved in seen:
        return
    seen.add(resolved)
    assets.append(
        {
            "url": resolved,
            "type": _classify_asset(tag=tag, rel=rel, url=resolved),
            "tag": tag,
            "context": context,
        }
    )


def _all_srcset_urls(srcset: str) -> list[str]:
    """Every candidate in a ``srcset``, not just the first.

    A retina-only asset (``… 2x``) is often the one a design actually shows, so
    dropping the tail meant the wanted file was never discoverable.
    """
    urls: list[str] = []
    for entry in srcset.split(","):
        candidate = entry.strip().split(" ")[0].strip()
        if candidate:
            urls.append(candidate)
    return urls


def _extract_css_urls(css_text: str) -> list[str]:
    """Every ``url()`` target in *css_text*, including ``@font-face`` ``src``.

    Fragment-only references (``url(#gradient)``) are skipped — they point at an
    element in the same document, not a fetchable file.
    """
    urls = [match.group(2) for match in _CSS_URL_RE.finditer(css_text)]
    for match in _CSS_IMAGE_SET_RE.finditer(css_text):
        urls.extend(_QUOTED_STRING_RE.findall(match.group(1)))
    return [url for url in urls if not url.strip().startswith("#")]


def _extract_css_imports(css_text: str) -> list[str]:
    """Every ``@import`` target in *css_text* (both ``url()`` and bare-string forms)."""
    return [
        (match.group(2) or match.group(4)).strip()
        for match in _CSS_IMPORT_RE.finditer(css_text)
        if (match.group(2) or match.group(4))
    ]


def _fetch_css(url: str) -> tuple[str, str] | None:
    """Fetch a stylesheet, returning ``(css_text, final_url)`` or None on failure.

    Returns None — never raises — for any per-stylesheet problem (SSRF guard,
    HTTP error, oversized body), matching ``download_website_assets``' policy
    that one bad URL must not abort the whole discovery pass.
    """
    try:
        response = _get_checked(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; asset-discovery-tool/1.0)"
            },
            timeout=_DEFAULT_TIMEOUT,
        )
        response.raise_for_status()
        css_text = response.text or ""
        if len(css_text) > _MAX_STYLESHEET_CHARS:
            logger.warning("stylesheet_too_large_skipped", url=url, chars=len(css_text))
            return None
        return css_text, str(getattr(response, "url", url) or url)
    except Exception as exc:  # noqa: BLE001 - one bad stylesheet must not abort discovery
        logger.warning("stylesheet_fetch_failed", url=url, error=str(exc))
        return None


def _collect_stylesheet_assets(
    assets: list[dict],
    seen: set[str],
    stylesheet_urls: list[str],
    max_stylesheets: int,
) -> dict:
    """Fetch each stylesheet and add the assets it references to *assets*.

    Relative URLs inside a stylesheet resolve against the *stylesheet's* URL,
    not the page's — a rule that matters as soon as the CSS lives on a CDN or in
    a ``/styles/`` subdirectory. ``@import`` is followed one extra hop.
    """
    queue: list[tuple[str, int]] = [(url, 0) for url in stylesheet_urls]
    fetched = 0
    skipped = 0
    visited: set[str] = set()

    while queue:
        css_url, depth = queue.pop(0)
        if css_url in visited:
            continue
        visited.add(css_url)
        if fetched >= max_stylesheets:
            skipped += 1
            continue

        fetch_result = _fetch_css(css_url)
        if fetch_result is None:
            continue
        fetched += 1
        css_text, css_base = fetch_result

        for raw_url in _extract_css_urls(css_text):
            _add_asset(
                assets,
                seen,
                base_url=css_base,
                raw_url=raw_url,
                tag="stylesheet-url",
                context=css_url,
            )

        if depth == 0:
            for raw_import in _extract_css_imports(css_text):
                _add_asset(
                    assets,
                    seen,
                    base_url=css_base,
                    raw_url=raw_import,
                    tag="stylesheet-import",
                    context=css_url,
                )
                queue.append((urljoin(css_base, raw_import), 1))

    return {"fetched": fetched, "skipped": skipped}


def discover_website_assets(
    page_url: str,
    asset_types: list[str] | str | None = None,
    max_assets: int = 100,
    follow_stylesheets: bool = True,
    max_stylesheets: int = _DEFAULT_MAX_STYLESHEETS,
) -> dict:
    """Find candidate asset URLs (images/icons/fonts/CSS/video) on a web page.

    Call this before ``download_website_assets`` to see what real assets a reference
    page actually offers (logo, hero image, favicon, stylesheet, fonts) instead of
    guessing a URL. Only inspects static HTML/CSS — assets injected purely by
    client-side JS after load won't appear; use ``browser_tool`` + ``evaluate`` for
    those instead.

    By default the page's linked stylesheets are fetched and parsed too, so CSS
    background images, sprite sheets, and ``@font-face`` files are discovered. Without
    that, a font or hero background defined in an external stylesheet is invisible here
    and a rebuild silently falls back to a system font or a blank panel.

    Args:
        page_url: The page to scan, e.g. ``"https://your-app.com"``.
        asset_types: Optional filter — one or more of ``"image"``, ``"icon"``,
                     ``"stylesheet"``, ``"font"``, ``"video"`` (list or comma-separated
                     string). Omit to return every type. Applied after stylesheets are
                     parsed, so ``asset_types=["font"]`` still finds fonts declared in
                     external CSS.
        max_assets: Maximum number of assets to return (default 100).
        follow_stylesheets: Fetch each ``<link rel=stylesheet>`` and extract the
                            ``url()`` / ``@font-face`` / ``@import`` targets inside it
                            (default True). Set False for a static-HTML-only pass.
        max_stylesheets: Cap on stylesheets fetched per call (default 10). ``@import``
                         is followed one extra hop and counts against this cap.

    Returns:
        Dict with ``page_url``, ``assets`` (list of ``{url, type, tag, context}`` —
        stylesheet-derived entries carry ``tag="stylesheet-url"`` and the stylesheet's
        URL as ``context``), ``total_found``, ``truncated`` (True if more assets existed
        than ``max_assets``), and ``stylesheets`` (``{fetched, skipped}``, absent when
        ``follow_stylesheets`` is False).

    """
    if isinstance(asset_types, str):
        type_filter = {t.strip() for t in asset_types.split(",") if t.strip()}
    elif asset_types:
        type_filter = set(asset_types)
    else:
        type_filter = None
    if type_filter and not type_filter.issubset(_VALID_ASSET_TYPES):
        raise ValueError(
            f"asset_types must be a subset of {sorted(_VALID_ASSET_TYPES)}, "
            f"got {sorted(type_filter)}."
        )

    response = _get_checked(
        page_url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; asset-discovery-tool/1.0)"},
        timeout=_DEFAULT_TIMEOUT,
    )
    response.raise_for_status()
    final_url = str(response.url)

    soup = BeautifulSoup(response.text, "html.parser")
    assets: list[dict] = []
    seen: set[str] = set()

    for img in soup.find_all("img"):
        for attr in ("src", *_LAZY_URL_ATTRS):
            _add_asset(
                assets,
                seen,
                base_url=final_url,
                raw_url=img.get(attr),
                tag="img",
                context=img.get("alt"),
            )
        for attr in ("srcset", *_LAZY_SRCSET_ATTRS):
            for candidate in _all_srcset_urls(img.get(attr) or ""):
                _add_asset(
                    assets,
                    seen,
                    base_url=final_url,
                    raw_url=candidate,
                    tag="img",
                    context=img.get("alt"),
                )

    for source in soup.find_all("source"):
        for attr in ("src", *_LAZY_URL_ATTRS):
            _add_asset(
                assets, seen, base_url=final_url, raw_url=source.get(attr), tag="source"
            )
        for attr in ("srcset", *_LAZY_SRCSET_ATTRS):
            for candidate in _all_srcset_urls(source.get(attr) or ""):
                _add_asset(
                    assets, seen, base_url=final_url, raw_url=candidate, tag="source"
                )

    for video in soup.find_all("video"):
        _add_asset(
            assets, seen, base_url=final_url, raw_url=video.get("poster"), tag="video"
        )

    for link in soup.find_all("link"):
        rel = " ".join(link.get("rel") or []).lower() or None
        if rel in _ICON_RELS or rel == "stylesheet":
            _add_asset(
                assets,
                seen,
                base_url=final_url,
                raw_url=link.get("href"),
                tag="link",
                rel=rel,
            )

    for use in soup.find_all("use"):
        raw = use.get("href") or use.get("xlink:href")
        _add_asset(assets, seen, base_url=final_url, raw_url=raw, tag="svg-use")

    for el in soup.find_all(style=True):
        for raw in _extract_css_urls(el["style"]):
            _add_asset(
                assets, seen, base_url=final_url, raw_url=raw, tag="inline-style"
            )

    for style_tag in soup.find_all("style"):
        for raw in _extract_css_urls(style_tag.get_text() or ""):
            _add_asset(assets, seen, base_url=final_url, raw_url=raw, tag="style-block")

    # Lazy-loader attributes on any element (e.g. a <div data-bg> hero panel).
    # Already-seen URLs are deduped by _add_asset, so overlap with the img/source
    # passes above is harmless.
    for attr in _LAZY_URL_ATTRS:
        for el in soup.find_all(attrs={attr: True}):
            _add_asset(assets, seen, base_url=final_url, raw_url=el.get(attr), tag=attr)
    for attr in _LAZY_SRCSET_ATTRS:
        for el in soup.find_all(attrs={attr: True}):
            for candidate in _all_srcset_urls(el.get(attr) or ""):
                _add_asset(
                    assets, seen, base_url=final_url, raw_url=candidate, tag=attr
                )

    stylesheet_stats: dict | None = None
    if follow_stylesheets:
        stylesheet_urls = [
            asset["url"] for asset in assets if asset["type"] == "stylesheet"
        ]
        stylesheet_stats = _collect_stylesheet_assets(
            assets, seen, stylesheet_urls, max_stylesheets
        )

    if type_filter:
        assets = [a for a in assets if a["type"] in type_filter]

    total_found = len(assets)
    truncated = total_found > max_assets
    assets = assets[:max_assets]

    result = {
        "page_url": final_url,
        "assets": assets,
        "total_found": total_found,
        "truncated": truncated,
    }
    if stylesheet_stats is not None:
        result["stylesheets"] = stylesheet_stats
    return result


def _dedupe_filename(dest_dir: str, filename: str) -> str:
    candidate = filename
    stem, ext = os.path.splitext(filename)
    counter = 1
    while _path_exists(os.path.join(dest_dir, candidate)):
        candidate = f"{stem}-{counter}{ext}"
        counter += 1
    return candidate


def _filename_for_url(url: str, content_type: str | None) -> str:
    path_name = os.path.basename(urlparse(url).path)
    name = path_name or "asset"
    if not os.path.splitext(name)[1] and content_type:
        guessed = mimetypes.guess_extension(content_type.split(";")[0].strip())
        if guessed:
            name += guessed
    return name or "asset"


def _safe_segment(segment: str) -> str:
    """Reduce one URL path segment to a safe filename component."""
    cleaned = _UNSAFE_SEGMENT_CHARS_RE.sub("_", segment).lstrip(".")
    return cleaned or "_"


def _mirrored_relpath(url: str, content_type: str | None) -> str:
    """Return ``<host>/<url path>`` as a safe relative path for *url*.

    Mirroring the origin's own layout keeps sibling assets apart (two different
    ``logo.svg`` files no longer collapse into ``logo.svg`` and ``logo-1.svg``,
    which is what made a flat download impossible to map back to its source).
    """
    parsed = urlparse(url)
    segments = [
        _safe_segment(part)
        for part in (parsed.path or "").split("/")
        if part and part not in (".", "..")
    ]
    if not segments or (parsed.path or "").endswith("/"):
        segments.append("index")
    segments[-1] = _filename_for_url(f"/{segments[-1]}", content_type)
    host = _safe_segment(parsed.hostname or "host")
    return os.path.join(host, *segments)


def _resolve_within(dest_dir: str, relpath: str) -> str:
    """Join *relpath* onto *dest_dir*, refusing anything that escapes it."""
    candidate = os.path.realpath(os.path.join(dest_dir, relpath))
    root = os.path.realpath(dest_dir)
    if candidate != root and not candidate.startswith(root + os.sep):
        raise ValueError(
            f"Refusing to write outside dest_dir: {relpath!r} escapes {dest_dir!r}."
        )
    return candidate


@require_access(level="write")
def download_website_assets(
    urls: list[str] | str,
    dest_dir: str,
    max_bytes_per_asset: int = 10_000_000,
    max_total_assets: int = 50,
    preserve_path: bool = False,
) -> dict:
    """Download website assets into a local or executor-hosted repository.

    Use this once you know which asset(s) to keep (e.g. a specific logo/hero image URL
    a design.md or mockup references) — it saves real files instead of leaving an
    ``<img>``/background slot empty. Failures for individual URLs are reported, not
    raised, so one bad asset doesn't block the rest of the batch.

    Args:
        urls: One or more absolute asset URLs, as a list or comma-separated string.
        dest_dir: Directory to save into (must be under an allowed path, e.g. the
                  OpenSpec change folder or the target repo's asset directory). Created
                  if it doesn't exist.
        max_bytes_per_asset: Per-asset size cap; assets exceeding this are recorded as
                             failures instead of being downloaded (default 10 MB).
        max_total_assets: Maximum number of URLs to process per call (default 50).
        preserve_path: Mirror each asset under ``<dest_dir>/<host>/<url path>`` instead
                       of flattening every file into ``dest_dir``. Use this when
                       downloading a whole page's assets — a flat directory renames
                       collisions to ``name-1.ext`` and loses which source each file
                       came from. Default False (unchanged flat behaviour).

    Returns:
        Dict with ``dest_dir``, ``downloaded`` (list of
        ``{url, path, content_type, size}``), ``failed`` (list of ``{url, error}``),
        ``skipped_truncated`` (count of URLs dropped for exceeding
        ``max_total_assets``), and ``mapping`` — ``{original_url: path relative to
        dest_dir}`` for every successful download, in both modes. Pass ``mapping``
        straight to ``rewrite_asset_references`` to repoint captured HTML/CSS at
        these local copies.

    """
    if not _is_dest_dir_allowed(dest_dir):
        raise ValueError(
            f"Access denied: dest_dir {dest_dir!r} is outside the allowed directories "
            f"({', '.join(settings.allowed_paths_list)})."
        )

    url_list = (
        [u.strip() for u in urls.split(",") if u.strip()]
        if isinstance(urls, str)
        else list(urls)
    )
    if not url_list:
        raise ValueError("urls is required (list or comma-separated string).")

    skipped_truncated = max(0, len(url_list) - max_total_assets)
    url_list = url_list[:max_total_assets]

    _make_directory(dest_dir)

    downloaded: list[dict] = []
    failed: list[dict] = []
    mapping: dict[str, str] = {}

    for url in url_list:
        try:
            with _stream_checked(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (compatible; asset-fetch-tool/1.0)"
                },
                timeout=_DEFAULT_TIMEOUT,
            ) as response:
                response.raise_for_status()
                content_type = response.headers.get("Content-Type")
                chunks: list[bytes] = []
                total_bytes = 0
                for chunk in response.iter_bytes():
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes_per_asset:
                        raise ValueError(
                            f"Asset exceeds max_bytes_per_asset ({max_bytes_per_asset})."
                        )
                    chunks.append(chunk)

            if preserve_path:
                relpath = _mirrored_relpath(url, content_type)
                file_path = _resolve_within(dest_dir, relpath)
            else:
                relpath = _dedupe_filename(
                    dest_dir, _filename_for_url(url, content_type)
                )
                file_path = os.path.join(dest_dir, relpath)
            _write_file_bytes(file_path, b"".join(chunks))

            mapping[url] = relpath
            downloaded.append(
                {
                    "url": url,
                    "path": file_path,
                    "relpath": relpath,
                    "content_type": content_type,
                    "size": total_bytes,
                }
            )
        except Exception as exc:  # noqa: BLE001 - per-asset failure must not abort the batch
            logger.warning("website_asset_download_failed", url=url, error=str(exc))
            failed.append({"url": url, "error": str(exc)})

    return {
        "dest_dir": dest_dir,
        "downloaded": downloaded,
        "failed": failed,
        "skipped_truncated": skipped_truncated,
        "mapping": mapping,
    }


def _reference_spellings(url: str) -> list[str]:
    """Every way *url* can be written in HTML/CSS, longest first.

    A page that loads ``https://cdn.example.com/logo.svg`` may reference it as the
    absolute URL, protocol-relative (``//cdn.example.com/logo.svg``), or — on its own
    origin — root-relative (``/logo.svg``). All three have to be rewritten or the
    rebuild silently keeps fetching from the origin.
    """
    parsed = urlparse(url)
    spellings = [url]
    if parsed.netloc:
        spellings.append(f"//{parsed.netloc}{parsed.path}")
    if parsed.path:
        spellings.append(parsed.path)
    # Longest first so the absolute form is consumed before its own suffixes.
    unique = sorted({s for s in spellings if s}, key=len, reverse=True)
    return unique


def _delimited_pattern(literal: str) -> re.Pattern[str]:
    """Match *literal* only when it stands alone as an attribute/CSS value.

    Without the delimiter guards, rewriting ``/logo.svg`` would also corrupt
    ``/logo.svg.map`` or ``/logo.svgz``.
    """
    return re.compile(
        r"(?<=[\"'(=,\s])" + re.escape(literal) + r"(?=[\"')>,\s]|$)",
    )


def _is_remaining_asset_ref(candidate: str, attr: str) -> bool:
    """True when *candidate* is an external **asset** still fetched remotely.

    Filters out the two things that otherwise dominate this list and are not
    downloadable assets: bare origins from ``<link rel=preconnect|dns-prefetch>``
    hints (no path at all), and ordinary ``<a href>`` page links. A bare ``href``
    therefore has to look like an asset file; ``src``/``srcset``/``poster``/CSS
    ``url()`` are asset contexts by construction.
    """
    if not candidate.startswith(("http://", "https://")):
        return False
    path = urlparse(candidate).path
    if path in ("", "/"):
        return False
    if attr == "href":
        return path.lower().endswith(_ASSET_EXTENSIONS)
    return True


@require_access(level="write")
def rewrite_asset_references(
    file_paths: list[str] | str,
    mapping: dict[str, str],
    local_url_prefix: str = "",
) -> dict:
    """Repoint asset references in captured HTML/CSS at locally downloaded copies.

    Run this after ``download_website_assets`` on a captured page: without it the
    saved HTML/CSS still points at the origin's CDN, so the rebuild only *looks*
    self-contained while every image, font, and stylesheet is still fetched remotely.

    Rewrites ``src``, ``href``, ``srcset``, ``poster``, and CSS ``url()`` values,
    matching each mapped URL in all three spellings it can appear in (absolute,
    protocol-relative, root-relative).

    Args:
        file_paths: HTML/CSS files to rewrite in place, as a list or comma-separated
                    string. Each must be under an allowed path.
        mapping: ``{original_url: relative local path}`` — pass the ``mapping`` returned
                 by ``download_website_assets`` verbatim.
        local_url_prefix: Prefix to build the replacement reference from, i.e. the URL
                          path the download directory is served at. For a Next/Vite app
                          that downloaded into ``public/assets``, pass ``"/assets"`` so
                          ``logo.svg`` becomes ``/assets/<host>/logo.svg``. Empty (the
                          default) writes the bare relative path.

    Returns:
        Dict with ``files`` (list of ``{path, replacements}``), ``total_replacements``,
        and ``remaining_external_refs`` — asset references still pointing at an
        ``http(s)`` origin after the rewrite. A non-empty list means the clone is still
        leaning on the reference site: download those URLs and run this again.

    """
    path_list = (
        [p.strip() for p in file_paths.split(",") if p.strip()]
        if isinstance(file_paths, str)
        else list(file_paths)
    )
    if not path_list:
        raise ValueError("file_paths is required (list or comma-separated string).")
    if not isinstance(mapping, dict) or not mapping:
        raise ValueError("mapping is required (use download_website_assets' mapping).")

    prefix = local_url_prefix.rstrip("/")
    # Longest URL first so a CDN absolute form is never shadowed by a shorter
    # root-relative spelling of a different asset.
    replacements: list[tuple[re.Pattern[str], str]] = []
    for url in sorted(mapping, key=len, reverse=True):
        local_ref = f"{prefix}/{mapping[url]}" if prefix else mapping[url]
        for spelling in _reference_spellings(url):
            replacements.append((_delimited_pattern(spelling), local_ref))

    files: list[dict] = []
    total = 0
    remaining: set[str] = set()

    for path in path_list:
        if not _is_dest_dir_allowed(path):
            raise ValueError(
                f"Access denied: {path!r} is outside the allowed directories "
                f"({', '.join(settings.allowed_paths_list)})."
            )
        text = _read_file_bytes(path).decode("utf-8")

        file_count = 0
        for pattern, local_ref in replacements:
            text, count = pattern.subn(local_ref, text)
            file_count += count

        if file_count:
            _write_file_bytes(path, text.encode("utf-8"))
        total += file_count
        files.append({"path": path, "replacements": file_count})

        for match in _ASSET_REF_CONTEXT_RE.finditer(text):
            attr = (match.group(1) or "").lower()
            value = match.group(2) or match.group(3) or ""
            for entry in value.split(","):
                candidate = entry.strip().split(" ")[0].strip()
                if _is_remaining_asset_ref(candidate, attr):
                    remaining.add(candidate)

    logger.info(
        "asset_references_rewritten",
        files=len(files),
        replacements=total,
        remaining_external=len(remaining),
    )
    return {
        "files": files,
        "total_replacements": total,
        "remaining_external_refs": sorted(remaining),
    }
