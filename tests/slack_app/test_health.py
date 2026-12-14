"""Readiness server stays 503 until Socket Mode is connected."""

from __future__ import annotations

import urllib.error
import urllib.request

from slack_app import health


def test_health_is_unready_until_mark_ready() -> None:
    health._ready.clear()
    server = health.start_health_server(port=0)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/health"
    try:
        with urllib.request.urlopen(url, timeout=2) as resp:  # noqa: S310
            raise AssertionError(f"expected 503, got {resp.status}")
    except urllib.error.HTTPError as err:
        assert err.code == 503
    health.mark_ready()
    with urllib.request.urlopen(url, timeout=2) as resp:  # noqa: S310
        assert resp.status == 200
        assert resp.read() == b"ok\n"
    server.shutdown()
    health._ready.clear()
