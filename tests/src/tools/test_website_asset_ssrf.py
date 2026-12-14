"""The SSRF guard must survive redirects (security review 2026-11-19).

_ensure_public_http_url validated only the first hop; the request then ran with
follow_redirects=True, so a public host could 302 to the cloud metadata service
and httpx would follow it unchecked.
"""

import httpx
import pytest

from src.tools import website_asset_tools as wat

HEADERS = {"User-Agent": "test"}
_PUBLIC_ADDRINFO = [(2, 1, 6, "", ("93.184.216.34", 0))]


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    """Resolve the test hostname without real DNS.

    Literal addresses (169.254.169.254, 127.0.0.1) are parsed directly by the
    guard, so they are classified on their own merits.
    """
    real = wat.socket.getaddrinfo

    def fake(host, *args, **kwargs):
        if host == "public.example.com":
            return _PUBLIC_ADDRINFO
        return real(host, *args, **kwargs)

    monkeypatch.setattr(wat.socket, "getaddrinfo", fake)


def _redirect_to(target):
    """An httpx.get stub that always 302s to *target*."""

    def _get(url, **kwargs):
        assert kwargs.get("follow_redirects") is False, (
            "redirects must not be followed by httpx: the guard would be skipped"
        )
        return httpx.Response(
            302,
            headers={"location": target},
            request=httpx.Request("GET", url),
        )

    return _get


def test_redirect_to_metadata_endpoint_is_refused(monkeypatch):
    monkeypatch.setattr(
        wat.httpx, "get", _redirect_to("http://169.254.169.254/latest/meta-data/")
    )
    with pytest.raises(ValueError, match="non-public address"):
        wat._get_checked(
            "https://public.example.com/a.png", headers=HEADERS, timeout=1.0
        )


def test_redirect_to_loopback_is_refused(monkeypatch):
    monkeypatch.setattr(wat.httpx, "get", _redirect_to("http://127.0.0.1:8000/"))
    with pytest.raises(ValueError, match="non-public address"):
        wat._get_checked(
            "https://public.example.com/a.png", headers=HEADERS, timeout=1.0
        )


def test_relative_redirect_is_resolved_and_checked(monkeypatch):
    seen = []

    def _get(url, **kwargs):
        seen.append(url)
        if url.endswith("/start"):
            return httpx.Response(
                302,
                headers={"location": "/final"},
                request=httpx.Request("GET", url),
            )
        return httpx.Response(200, text="done", request=httpx.Request("GET", url))

    monkeypatch.setattr(wat.httpx, "get", _get)
    response = wat._get_checked(
        "https://public.example.com/start", headers=HEADERS, timeout=1.0
    )
    assert response.status_code == 200
    assert seen == [
        "https://public.example.com/start",
        "https://public.example.com/final",
    ]


def test_direct_request_to_private_address_is_refused(monkeypatch):
    def _get(url, **kwargs):
        raise AssertionError("guard should have refused before any request")

    monkeypatch.setattr(wat.httpx, "get", _get)
    with pytest.raises(ValueError, match="non-public address"):
        wat._get_checked(
            "http://169.254.169.254/latest/meta-data/", headers=HEADERS, timeout=1.0
        )


def test_non_http_scheme_is_refused():
    with pytest.raises(ValueError, match="Unsupported URL scheme"):
        wat._get_checked("file:///etc/passwd", headers=HEADERS, timeout=1.0)


def test_redirect_chain_is_capped(monkeypatch):
    monkeypatch.setattr(
        wat.httpx, "get", _redirect_to("https://public.example.com/next")
    )
    with pytest.raises(ValueError, match="Too many redirects"):
        wat._get_checked(
            "https://public.example.com/start", headers=HEADERS, timeout=1.0
        )


def test_redirect_without_location_is_refused(monkeypatch):
    def _get(url, **kwargs):
        return httpx.Response(302, request=httpx.Request("GET", url))

    monkeypatch.setattr(wat.httpx, "get", _get)
    with pytest.raises(ValueError, match="no Location"):
        wat._get_checked("https://public.example.com/a", headers=HEADERS, timeout=1.0)


class TestStreamingDownloads:
    """download_website_assets streams; it needs the same guard."""

    def test_stream_redirect_to_metadata_is_refused(self, monkeypatch):
        class _Ctx:
            def __init__(self, url):
                self.url = url

            def __enter__(self):
                return httpx.Response(
                    302,
                    headers={"location": "http://169.254.169.254/"},
                    request=httpx.Request("GET", self.url),
                )

            def __exit__(self, *exc):
                return False

        monkeypatch.setattr(
            wat.httpx, "stream", lambda method, url, **kwargs: _Ctx(url)
        )
        with pytest.raises(ValueError, match="non-public address"):
            with wat._stream_checked(
                "https://public.example.com/a.png", headers=HEADERS, timeout=1.0
            ):
                pass

    def test_stream_reaches_a_public_target(self, monkeypatch):
        class _Ctx:
            def __init__(self, url):
                self.url = url

            def __enter__(self):
                return httpx.Response(
                    200, text="payload", request=httpx.Request("GET", self.url)
                )

            def __exit__(self, *exc):
                return False

        monkeypatch.setattr(
            wat.httpx, "stream", lambda method, url, **kwargs: _Ctx(url)
        )
        with wat._stream_checked(
            "https://public.example.com/a.png", headers=HEADERS, timeout=1.0
        ) as response:
            assert response.status_code == 200
