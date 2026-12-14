"""Process-local readiness for the Slack-bot rolling update.

The Dockerfile already probes ``GET /health`` on 8080. Kubernetes must not
mark the new replica Ready until Socket Mode is connected; without that, the
old pod can be SIGTERM'd during ``uv run`` import and nobody is listening.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_ready = threading.Event()
_HEALTH_PORT = 8080


def mark_ready() -> None:
    """Flip readiness after Socket Mode has connected."""
    _ready.set()


def is_ready() -> bool:
    return _ready.is_set()


def start_health_server(port: int = _HEALTH_PORT) -> ThreadingHTTPServer:
    """Serve ``/health`` in a daemon thread. 503 until :func:`mark_ready`."""

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path.split("?", 1)[0] != "/health":
                self.send_response(404)
                self.end_headers()
                return
            code = 200 if _ready.is_set() else 503
            body = b"ok\n" if code == 200 else b"starting\n"
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    # K8s readiness probe hits this from outside the pod network namespace.
    server = ThreadingHTTPServer(("0.0.0.0", port), _Handler)  # nosec B104
    threading.Thread(
        target=server.serve_forever,
        daemon=True,
        name="slack-bot-health",
    ).start()
    return server
