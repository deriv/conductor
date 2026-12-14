"""Tests for website asset discovery/download tools."""

from __future__ import annotations

import base64
import socket
from pathlib import Path
from unittest.mock import Mock

import pytest

from src.config.settings import settings
from src.tools import website_asset_tools as wat
from src.utils import session_workspace as sw

_PUBLIC_ADDRINFO = [
    (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0)),
]
_LOOPBACK_ADDRINFO = [
    (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 0)),
]
_METADATA_ADDRINFO = [
    (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("169.254.169.254", 0)),
]

_SAMPLE_HTML = """
<html>
<head>
  <link rel="icon" href="/favicon.ico">
  <link rel="stylesheet" href="/styles/main.css">
  <style>
    @font-face { font-family: 'Brand'; src: url('/fonts/brand.woff2'); }
    .hero { background-image: url("/img/hero.png"); }
  </style>
</head>
<body>
  <img src="/logo.svg" alt="Company logo">
  <img src="/logo.svg" alt="duplicate logo">
  <img srcset="/hero-1x.jpg 1x, /hero-2x.jpg 2x" alt="hero">
  <picture><source srcset="/banner.webp"></picture>
  <video poster="/poster.jpg"></video>
  <svg><use href="#icon-check"></use></svg>
  <svg><use href="/sprite.svg#icon-star"></use></svg>
  <div style="background-image:url('/img/bg.jpg')"></div>
  <img src="data:image/png;base64,AAAA" alt="inline data uri">
</body>
</html>
"""


@pytest.fixture(autouse=True)
def _patch_public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default all SSRF-guard DNS lookups to a public address unless overridden."""
    monkeypatch.setattr(wat.socket, "getaddrinfo", lambda *a, **k: _PUBLIC_ADDRINFO)


def _fake_get_response(text: str, url: str = "https://example.com/") -> Mock:
    response = Mock()
    response.text = text
    response.url = url
    response.raise_for_status = Mock()
    return response


# ---------------------------------------------------------------------------
# discover_website_assets
# ---------------------------------------------------------------------------


def test_discover_website_assets_extracts_and_dedupes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        wat.httpx, "get", lambda *a, **k: _fake_get_response(_SAMPLE_HTML)
    )

    result = wat.discover_website_assets("https://example.com/")

    urls = [a["url"] for a in result["assets"]]
    assert "https://example.com/logo.svg" in urls
    assert urls.count("https://example.com/logo.svg") == 1  # deduped
    assert "https://example.com/hero-1x.jpg" in urls
    # Every srcset candidate, not just the first — the 2x asset is often the one
    # a design actually shows.
    assert "https://example.com/hero-2x.jpg" in urls
    assert "https://example.com/banner.webp" in urls
    assert "https://example.com/poster.jpg" in urls
    assert "https://example.com/sprite.svg#icon-star" in urls
    assert "https://example.com/img/bg.jpg" in urls
    assert "https://example.com/favicon.ico" in urls
    assert "https://example.com/styles/main.css" in urls
    assert "https://example.com/fonts/brand.woff2" in urls
    assert "https://example.com/img/hero.png" in urls
    assert not any(u.startswith("data:") for u in urls)
    assert not any(u == "#icon-check" for u in urls)

    by_url = {a["url"]: a for a in result["assets"]}
    assert by_url["https://example.com/logo.svg"]["type"] == "image"
    assert by_url["https://example.com/logo.svg"]["context"] == "Company logo"
    assert by_url["https://example.com/favicon.ico"]["type"] == "icon"
    assert by_url["https://example.com/styles/main.css"]["type"] == "stylesheet"
    assert by_url["https://example.com/fonts/brand.woff2"]["type"] == "font"

    assert result["truncated"] is False
    assert result["page_url"] == "https://example.com/"


def test_discover_website_assets_filters_by_asset_types(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        wat.httpx, "get", lambda *a, **k: _fake_get_response(_SAMPLE_HTML)
    )

    result = wat.discover_website_assets("https://example.com/", asset_types=["font"])

    assert result["assets"]
    assert all(a["type"] == "font" for a in result["assets"])


def test_discover_website_assets_rejects_invalid_asset_type() -> None:
    with pytest.raises(ValueError, match="asset_types"):
        wat.discover_website_assets("https://example.com/", asset_types=["bogus"])


def test_discover_website_assets_truncates_and_reports_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        wat.httpx, "get", lambda *a, **k: _fake_get_response(_SAMPLE_HTML)
    )

    result = wat.discover_website_assets("https://example.com/", max_assets=2)

    assert len(result["assets"]) == 2
    assert result["total_found"] > 2
    assert result["truncated"] is True


def test_discover_website_assets_rejects_non_http_scheme() -> None:
    with pytest.raises(ValueError, match="Unsupported URL scheme"):
        wat.discover_website_assets("ftp://example.com/")


# ---------------------------------------------------------------------------
# discover_website_assets — stylesheet following
# ---------------------------------------------------------------------------

_STYLESHEET_HTML = """
<html><head><link rel="stylesheet" href="/styles/main.css"></head>
<body>
  <img src="/logo.svg" alt="logo">
  <img data-src="/lazy.png" alt="lazy">
  <div data-bg="/panel.jpg"></div>
</body></html>
"""
_MAIN_CSS = """
@import "base.css";
@font-face { font-family: Brand; src: url('../fonts/brand.woff2') format('woff2'); }
.hero { background-image: url(img/deep.png); }
.icon { background: image-set("icon.png" 1x, "icon@2x.png" 2x); }
.grad { fill: url(#gradient); }
"""
_BASE_CSS = ".base { background: url(base-bg.png); }"


def _stylesheet_site_get(url: str, **_kwargs: object) -> Mock:
    """Serve the HTML page, main.css, and the @import-ed base.css."""
    if "main.css" in url:
        return _fake_get_response(_MAIN_CSS, url)
    if "base.css" in url:
        return _fake_get_response(_BASE_CSS, url)
    return _fake_get_response(_STYLESHEET_HTML, url)


def test_discover_website_assets_follows_stylesheets_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wat.httpx, "get", _stylesheet_site_get)

    result = wat.discover_website_assets("https://example.com/")

    by_url = {a["url"]: a for a in result["assets"]}
    # Relative URLs inside the stylesheet resolve against the *stylesheet's* URL
    # (/styles/main.css), not the page's.
    assert by_url["https://example.com/fonts/brand.woff2"]["type"] == "font"
    assert "https://example.com/styles/img/deep.png" in by_url
    # image-set bare-string form.
    assert "https://example.com/styles/icon@2x.png" in by_url
    # @import followed one hop, and assets inside the imported sheet found.
    assert "https://example.com/styles/base.css" in by_url
    assert "https://example.com/styles/base-bg.png" in by_url
    # Fragment-only url(#gradient) is not a fetchable file.
    assert not any(u.endswith("#gradient") for u in by_url)

    assert by_url["https://example.com/fonts/brand.woff2"]["tag"] == "stylesheet-url"
    assert (
        by_url["https://example.com/fonts/brand.woff2"]["context"]
        == "https://example.com/styles/main.css"
    )
    assert result["stylesheets"] == {"fetched": 2, "skipped": 0}


def test_discover_website_assets_can_skip_stylesheets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wat.httpx, "get", _stylesheet_site_get)

    result = wat.discover_website_assets(
        "https://example.com/", follow_stylesheets=False
    )

    urls = [a["url"] for a in result["assets"]]
    assert "https://example.com/styles/main.css" in urls  # the link itself
    assert "https://example.com/fonts/brand.woff2" not in urls  # its contents
    assert "stylesheets" not in result


def test_discover_website_assets_finds_lazy_attributes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wat.httpx, "get", _stylesheet_site_get)

    urls = [
        a["url"] for a in wat.discover_website_assets("https://example.com/")["assets"]
    ]

    assert "https://example.com/lazy.png" in urls
    assert "https://example.com/panel.jpg" in urls


def test_discover_website_assets_finds_fonts_despite_type_filter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """asset_types must filter *after* stylesheets are parsed, not before."""
    monkeypatch.setattr(wat.httpx, "get", _stylesheet_site_get)

    result = wat.discover_website_assets("https://example.com/", asset_types=["font"])

    assert [a["url"] for a in result["assets"]] == [
        "https://example.com/fonts/brand.woff2"
    ]


def test_discover_website_assets_survives_unfetchable_stylesheet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _get(url: str, **_kwargs: object) -> Mock:
        if "main.css" in url:
            raise wat.httpx.ConnectError("boom")
        return _fake_get_response(_STYLESHEET_HTML, url)

    monkeypatch.setattr(wat.httpx, "get", _get)

    result = wat.discover_website_assets("https://example.com/")

    assert result["stylesheets"] == {"fetched": 0, "skipped": 0}
    assert "https://example.com/logo.svg" in [a["url"] for a in result["assets"]]


def test_discover_website_assets_stylesheet_ssrf_guarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stylesheet pointing at an internal address is never fetched."""
    html = (
        '<html><head><link rel="stylesheet" href="http://169.254.169.254/x.css">'
        "</head><body></body></html>"
    )
    fetched: list[str] = []

    def _get(url: str, **_kwargs: object) -> Mock:
        fetched.append(url)
        return _fake_get_response(html, url)

    monkeypatch.setattr(wat.httpx, "get", _get)
    monkeypatch.setattr(
        wat.socket,
        "getaddrinfo",
        lambda host, *a, **k: (
            _PUBLIC_ADDRINFO if host == "example.com" else _METADATA_ADDRINFO
        ),
    )

    result = wat.discover_website_assets("https://example.com/")

    assert result["stylesheets"] == {"fetched": 0, "skipped": 0}
    # The page itself was fetched; the metadata-endpoint stylesheet was not.
    assert fetched == ["https://example.com/"]


def test_discover_website_assets_caps_stylesheet_fetches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    html = (
        "<html><head>"
        + "".join(f'<link rel="stylesheet" href="/s{i}.css">' for i in range(5))
        + "</head></html>"
    )

    def _get(url: str, **_kwargs: object) -> Mock:
        return _fake_get_response(
            html if url.endswith("/") else ".a { background: url(x.png); }", url
        )

    monkeypatch.setattr(wat.httpx, "get", _get)

    result = wat.discover_website_assets("https://example.com/", max_stylesheets=2)

    assert result["stylesheets"] == {"fetched": 2, "skipped": 3}


# ---------------------------------------------------------------------------
# SSRF guard
# ---------------------------------------------------------------------------


def test_ensure_public_http_url_rejects_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wat.socket, "getaddrinfo", lambda *a, **k: _LOOPBACK_ADDRINFO)
    with pytest.raises(ValueError, match="non-public address"):
        wat._ensure_public_http_url("http://localhost/secret")


def test_ensure_public_http_url_rejects_cloud_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wat.socket, "getaddrinfo", lambda *a, **k: _METADATA_ADDRINFO)
    with pytest.raises(ValueError, match="non-public address"):
        wat._ensure_public_http_url("http://169.254.169.254/latest/meta-data/")


def test_ensure_public_http_url_accepts_public_host() -> None:
    wat._ensure_public_http_url("https://example.com/asset.png")


# ---------------------------------------------------------------------------
# download_website_assets
# ---------------------------------------------------------------------------


class _FakeStreamResponse:
    def __init__(self, chunks: list[bytes], content_type: str, status_ok: bool = True):
        self._chunks = chunks
        self.headers = {"Content-Type": content_type}
        self._status_ok = status_ok

    def raise_for_status(self) -> None:
        if not self._status_ok:
            raise wat.httpx.HTTPStatusError(
                "404 Not Found", request=Mock(), response=Mock(status_code=404)
            )

    def iter_bytes(self):
        yield from self._chunks


class _FakeStreamContext:
    def __init__(self, response: _FakeStreamResponse):
        self._response = response

    def __enter__(self) -> _FakeStreamResponse:
        return self._response

    def __exit__(self, *exc: object) -> None:
        return None


def _fake_executor_file_op(files: dict[str, bytes]):
    def call(endpoint: str, payload: dict) -> dict:
        path = payload["path"]
        if endpoint == "mkdir":
            return {"success": True, "path": path}
        if endpoint == "stat":
            is_file = path in files
            is_dir = any(
                candidate.startswith(path.rstrip("/") + "/") for candidate in files
            )
            return {
                "exists": is_file or is_dir,
                "is_file": is_file,
                "is_dir": is_dir,
                "size": len(files[path]) if is_file else 0,
            }
        if endpoint == "read_binary":
            if path not in files:
                return {"error": f"File not found: {path}"}
            return {
                "content_base64": base64.b64encode(files[path]).decode("ascii"),
                "size": len(files[path]),
            }
        if endpoint == "write_binary":
            content = base64.b64decode(payload["content_base64"])
            files[path] = content
            return {"success": True, "path": path, "size": len(content)}
        raise AssertionError(f"unexpected executor endpoint: {endpoint}")

    return call


def test_download_website_assets_writes_files_and_reports_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path))
    dest_dir = str(tmp_path / "assets")

    fake_response = _FakeStreamResponse([b"PNG-BYTES"], "image/png")
    monkeypatch.setattr(
        wat.httpx, "stream", lambda *a, **k: _FakeStreamContext(fake_response)
    )

    result = wat.download_website_assets(
        ["https://example.com/logo.png"], dest_dir=dest_dir
    )

    assert result["failed"] == []
    assert len(result["downloaded"]) == 1
    entry = result["downloaded"][0]
    assert entry["url"] == "https://example.com/logo.png"
    assert entry["size"] == len(b"PNG-BYTES")
    assert Path(entry["path"]).read_bytes() == b"PNG-BYTES"
    assert result["skipped_truncated"] == 0


def test_download_and_rewrite_use_executor_hosted_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_path = "/workspace/exec/sessA/github_tools_abc/home-app"
    dest_dir = f"{project_path}/public/assets"
    html_path = f"{project_path}/index.html"
    files = {html_path: b'<img src="https://example.com/logo.png">'}
    fake_response = _FakeStreamResponse([b"PNG-BYTES"], "image/png")
    monkeypatch.setattr(
        wat.httpx, "stream", lambda *a, **k: _FakeStreamContext(fake_response)
    )
    monkeypatch.setattr(wat.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001")
    monkeypatch.setattr(wat, "call_executor_file_op", _fake_executor_file_op(files))
    token = sw._session_ctx.set(("sessA", "/workspace/exec/sessA"))
    try:
        download_result = wat.download_website_assets(
            ["https://example.com/logo.png"], dest_dir=dest_dir
        )
        rewrite_result = wat.rewrite_asset_references(
            html_path,
            download_result["mapping"],
            local_url_prefix="/assets",
        )
    finally:
        sw._session_ctx.reset(token)

    assert download_result["failed"] == []  # nosec
    assert files[f"{dest_dir}/logo.png"] == b"PNG-BYTES"  # nosec
    assert files[html_path] == b'<img src="/assets/logo.png">'  # nosec
    assert rewrite_result["total_replacements"] == 1  # nosec


def test_download_tmp_path_maps_to_bound_executor_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files: dict[str, bytes] = {}
    fake_response = _FakeStreamResponse([b"PNG-BYTES"], "image/png")
    monkeypatch.setattr(
        wat.httpx, "stream", lambda *a, **k: _FakeStreamContext(fake_response)
    )
    monkeypatch.setattr(wat.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001")
    monkeypatch.setattr(wat, "call_executor_file_op", _fake_executor_file_op(files))
    token = sw._session_ctx.set(("sessA", "/workspace/exec/sessA"))
    try:
        result = wat.download_website_assets(
            ["https://example.com/logo.png"],
            dest_dir="/tmp/pds_baselines",
        )
    finally:
        sw._session_ctx.reset(token)

    assert result["failed"] == []  # nosec
    assert files["/workspace/exec/sessA/pds_baselines/logo.png"] == b"PNG-BYTES"  # nosec


def test_download_website_assets_accepts_comma_separated_urls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path))
    fake_response = _FakeStreamResponse([b"X"], "image/png")
    monkeypatch.setattr(
        wat.httpx, "stream", lambda *a, **k: _FakeStreamContext(fake_response)
    )

    result = wat.download_website_assets(
        "https://example.com/a.png, https://example.com/b.png",
        dest_dir=str(tmp_path),
    )

    assert len(result["downloaded"]) == 2
    assert {d["path"] for d in result["downloaded"]} == {
        str(tmp_path / "a.png"),
        str(tmp_path / "b.png"),
    }


def test_download_website_assets_records_failure_for_bad_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path))
    fake_response = _FakeStreamResponse([], "image/png", status_ok=False)
    monkeypatch.setattr(
        wat.httpx, "stream", lambda *a, **k: _FakeStreamContext(fake_response)
    )

    result = wat.download_website_assets(
        ["https://example.com/missing.png"], dest_dir=str(tmp_path)
    )

    assert result["downloaded"] == []
    assert len(result["failed"]) == 1
    assert result["failed"][0]["url"] == "https://example.com/missing.png"


def test_download_website_assets_records_failure_when_oversized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path))
    fake_response = _FakeStreamResponse([b"x" * 10], "image/png")
    monkeypatch.setattr(
        wat.httpx, "stream", lambda *a, **k: _FakeStreamContext(fake_response)
    )

    result = wat.download_website_assets(
        ["https://example.com/big.png"],
        dest_dir=str(tmp_path),
        max_bytes_per_asset=5,
    )

    assert result["downloaded"] == []
    assert "max_bytes_per_asset" in result["failed"][0]["error"]


def test_download_website_assets_truncates_over_max_total_assets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path))
    fake_response = _FakeStreamResponse([b"x"], "image/png")
    monkeypatch.setattr(
        wat.httpx, "stream", lambda *a, **k: _FakeStreamContext(fake_response)
    )

    urls = [f"https://example.com/{i}.png" for i in range(5)]
    result = wat.download_website_assets(
        urls, dest_dir=str(tmp_path), max_total_assets=2
    )

    assert len(result["downloaded"]) == 2
    assert result["skipped_truncated"] == 3


def test_download_website_assets_rejects_dest_dir_outside_allowed_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A path outside both the allowlist and the system temp dir (which is always
    # implicitly allowed) — pytest's tmp_path lives under the system temp dir, so
    # it can't be used here to exercise the "outside allowed dirs" branch.
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path / "allowed-only"))

    with pytest.raises(ValueError, match="Access denied"):
        wat.download_website_assets(
            ["https://example.com/logo.png"],
            dest_dir="/opt/not-an-allowed-directory/assets",
        )


def test_download_website_assets_requires_urls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path))

    with pytest.raises(ValueError, match="urls is required"):
        wat.download_website_assets([], dest_dir=str(tmp_path))


def test_download_website_assets_returns_mapping_in_flat_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path))
    fake_response = _FakeStreamResponse([b"X"], "image/png")
    monkeypatch.setattr(
        wat.httpx, "stream", lambda *a, **k: _FakeStreamContext(fake_response)
    )

    result = wat.download_website_assets(
        ["https://example.com/img/logo.png"], dest_dir=str(tmp_path)
    )

    assert result["mapping"] == {"https://example.com/img/logo.png": "logo.png"}


def test_download_website_assets_preserve_path_mirrors_host_and_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path))
    fake_response = _FakeStreamResponse([b"X"], "image/png")
    monkeypatch.setattr(
        wat.httpx, "stream", lambda *a, **k: _FakeStreamContext(fake_response)
    )

    result = wat.download_website_assets(
        [
            "https://cdn.example.com/img/logo.svg",
            "https://example.com/logo.svg",
            "https://example.com/hero/",
        ],
        dest_dir=str(tmp_path),
        preserve_path=True,
    )

    assert result["mapping"] == {
        "https://cdn.example.com/img/logo.svg": "cdn.example.com/img/logo.svg",
        "https://example.com/logo.svg": "example.com/logo.svg",
        # A directory URL still needs a filename; the extension comes from
        # Content-Type.
        "https://example.com/hero/": "example.com/hero/index.png",
    }
    # Same basename from two hosts stays distinct instead of becoming logo-1.svg.
    assert (tmp_path / "cdn.example.com/img/logo.svg").read_bytes() == b"X"
    assert (tmp_path / "example.com/logo.svg").read_bytes() == b"X"


def test_download_website_assets_preserve_path_refuses_traversal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path))
    fake_response = _FakeStreamResponse([b"X"], "image/png")
    monkeypatch.setattr(
        wat.httpx, "stream", lambda *a, **k: _FakeStreamContext(fake_response)
    )
    dest_dir = str(tmp_path / "assets")

    result = wat.download_website_assets(
        ["https://example.com/../../etc/passwd"],
        dest_dir=dest_dir,
        preserve_path=True,
    )

    # '..' segments are dropped rather than escaping dest_dir.
    assert result["failed"] == []
    written = [Path(d["path"]) for d in result["downloaded"]]
    assert all(str(p).startswith(dest_dir) for p in written)
    assert not (tmp_path.parent / "etc" / "passwd").exists()


# ---------------------------------------------------------------------------
# rewrite_asset_references
# ---------------------------------------------------------------------------

_MAPPING = {
    "https://cdn.example.com/img/logo.svg": "cdn.example.com/img/logo.svg",
    "https://example.com/logo.svg": "example.com/logo.svg",
}


def _write_page(tmp_path: Path) -> str:
    page = tmp_path / "page.html"
    page.write_text(
        "\n".join(
            [
                '<img src="https://cdn.example.com/img/logo.svg">',
                '<img src="//cdn.example.com/img/logo.svg">',
                '<img src="/logo.svg">',
                '<img srcset="/logo.svg 1x, https://cdn.example.com/img/logo.svg 2x">',
                '<img src="/logo.svgz">',
                "<div style=\"background:url('/logo.svg')\"></div>",
                '<script src="https://analytics.example.net/t.js"></script>',
            ]
        ),
        encoding="utf-8",
    )
    return str(page)


def test_rewrite_asset_references_rewrites_every_spelling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path))
    page_path = _write_page(tmp_path)

    result = wat.rewrite_asset_references(
        [page_path], _MAPPING, local_url_prefix="/assets"
    )

    text = Path(page_path).read_text(encoding="utf-8")
    # Absolute, protocol-relative, root-relative, srcset entries, and CSS url().
    assert "https://cdn.example.com/img/logo.svg" not in text
    assert "//cdn.example.com/img/logo.svg" not in text
    assert text.count("/assets/cdn.example.com/img/logo.svg") == 3
    assert text.count("/assets/example.com/logo.svg") == 3
    assert result["total_replacements"] == 6
    assert result["files"] == [{"path": page_path, "replacements": 6}]


def test_rewrite_asset_references_does_not_corrupt_similar_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path))
    page_path = _write_page(tmp_path)

    wat.rewrite_asset_references([page_path], _MAPPING, local_url_prefix="/assets")

    # /logo.svgz shares a prefix with /logo.svg but is a different file.
    assert '<img src="/logo.svgz">' in Path(page_path).read_text(encoding="utf-8")


def test_rewrite_asset_references_reports_remaining_external_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path))
    page_path = _write_page(tmp_path)

    result = wat.rewrite_asset_references([page_path], _MAPPING)

    assert result["remaining_external_refs"] == ["https://analytics.example.net/t.js"]


def test_rewrite_asset_references_ignores_non_asset_hrefs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preconnect origins and page links are not downloadable assets.

    A real page is full of both; listing them as "still external" would tell the
    agent to download things that cannot be downloaded.
    """
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path))
    page = tmp_path / "hints.html"
    page.write_text(
        "\n".join(
            [
                '<link rel="preconnect" href="https://api.example.com">',
                '<link rel="dns-prefetch" href="https://intake.example.net/">',
                '<a href="https://example.com/plans">Plans</a>',
                '<link rel="stylesheet" href="https://cdn.example.com/app.css">',
                '<img src="https://cdn.example.com/hero.png">',
            ]
        ),
        encoding="utf-8",
    )

    result = wat.rewrite_asset_references([str(page)], _MAPPING)

    assert result["remaining_external_refs"] == [
        "https://cdn.example.com/app.css",
        "https://cdn.example.com/hero.png",
    ]


def test_rewrite_asset_references_without_prefix_writes_bare_relpath(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path))
    page_path = _write_page(tmp_path)

    wat.rewrite_asset_references([page_path], _MAPPING)

    assert '<img src="example.com/logo.svg">' in Path(page_path).read_text(
        encoding="utf-8"
    )


def test_rewrite_asset_references_rejects_file_outside_allowed_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path / "allowed-only"))

    with pytest.raises(ValueError, match="Access denied"):
        wat.rewrite_asset_references(
            ["/opt/not-an-allowed-directory/page.html"], _MAPPING
        )


def test_rewrite_asset_references_requires_mapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ALLOWED_PATHS", str(tmp_path))

    with pytest.raises(ValueError, match="mapping is required"):
        wat.rewrite_asset_references([_write_page(tmp_path)], {})
