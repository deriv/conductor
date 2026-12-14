"""Regression test: ``uv run`` must forward SIGTERM to the Python child.

Production starts the server as ``uv run --frozen python adk_server.py``, so
every graceful-shutdown guarantee in ``src/shutdown.py`` rests on ``uv``
relaying SIGTERM to the interpreter it spawned. If a future ``uv`` bump broke
that relaying the failure would be near-silent: uvicorn would never begin its
connection drain and the background-singleton drain would never start.

The child is run with ``--no-project`` so the test stays fast and hermetic: what
is under test is ``uv``'s signal handling, not this project's environment.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

_CHILD_SCRIPT = """
import signal
import sys
import time
from pathlib import Path

result_path = Path(sys.argv[1])
ready_path = Path(sys.argv[2])


def _on_sigterm(signum, _frame):
    result_path.write_text(f"sigterm:{signum}")
    sys.exit(0)


signal.signal(signal.SIGTERM, _on_sigterm)
ready_path.write_text("ready")

# Long enough to be killed by the test, short enough to never hang the suite.
time.sleep(10)
result_path.write_text("no-signal-received")
"""

_READY_TIMEOUT_SECONDS = 10.0
_EXIT_TIMEOUT_SECONDS = 10.0


def _wait_for_file(path: Path, timeout: float) -> bool:
    """Poll until *path* is non-empty, or *timeout* elapses."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists() and path.read_text():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signal semantics only")
@pytest.mark.skipif(shutil.which("uv") is None, reason="uv not on PATH")
def test_uv_run_forwards_sigterm_to_child(tmp_path: Path) -> None:
    """SIGTERM to the ``uv run`` process must reach the Python process it spawned."""
    script = tmp_path / "sigterm_child.py"
    script.write_text(_CHILD_SCRIPT)
    result_path = tmp_path / "result.txt"
    ready_path = tmp_path / "ready.txt"

    process = subprocess.Popen(  # noqa: S603
        [
            "uv",
            "--no-config",
            "run",
            "--no-project",
            "python",
            str(script),
            str(result_path),
            str(ready_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        if not _wait_for_file(ready_path, _READY_TIMEOUT_SECONDS):
            process.kill()
            stdout, stderr = process.communicate(timeout=_EXIT_TIMEOUT_SECONDS)
            pytest.fail(
                f"child never signalled readiness.\nstdout: {stdout}\nstderr: {stderr}"
            )

        os.kill(process.pid, signal.SIGTERM)
        process.wait(timeout=_EXIT_TIMEOUT_SECONDS)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=_EXIT_TIMEOUT_SECONDS)

    assert result_path.exists(), "child wrote no result — SIGTERM was not forwarded"
    assert result_path.read_text() == f"sigterm:{int(signal.SIGTERM)}", (
        "uv did not forward SIGTERM to the Python child; adk_server would never "
        "shut down gracefully in Kubernetes"
    )
