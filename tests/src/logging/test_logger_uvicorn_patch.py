"""Unit tests for configure_logging()'s uvicorn LOGGING_CONFIG patch.

Regression coverage requested in review: verify the mutation actually
happens, so a future uvicorn version restructuring its config dict (which
would silently reintroduce the false severity=ERROR noise this patch fixes)
shows up as a test failure instead of only a runtime warning log.
"""

from __future__ import annotations

import uvicorn.config
from pytest import MonkeyPatch

import src.logging.logger as logger_module
from src.logging.logger import configure_logging


def test_configure_logging_redirects_uvicorn_default_handler_to_stdout(
    monkeypatch: MonkeyPatch,
) -> None:
    """configure_logging() must repoint uvicorn's "default" handler at
    stdout — uvicorn's own packaged default sends it to stderr, which GCP's
    logging agent tags severity=ERROR regardless of content.

    configure_logging() is guarded to run only once per process
    (``_configured``), so this resets that guard to force a real re-run
    independent of whichever other test happened to call it first in this
    pytest session, and resets uvicorn's own dict to its real default first
    so the assertion can't pass merely because an earlier test already
    patched it. Uses monkeypatch.setitem (not a plain assignment) for that
    reset so it's undone after this test too — otherwise a later test that
    checks uvicorn's default stream would see whatever this test left
    behind rather than uvicorn's actual packaged default.
    """
    monkeypatch.setitem(
        uvicorn.config.LOGGING_CONFIG["handlers"]["default"],
        "stream",
        "ext://sys.stderr",
    )
    monkeypatch.setattr(logger_module, "_configured", False)

    configure_logging()

    assert (
        uvicorn.config.LOGGING_CONFIG["handlers"]["default"]["stream"]
        == "ext://sys.stdout"
    )


def test_telemetry_sdk_loggers_pinned_to_warning() -> None:
    import logging

    from src.logging.logger import configure_logging

    configure_logging()
    assert logging.getLogger("opentelemetry").level == logging.WARNING
    assert logging.getLogger("langfuse").level == logging.WARNING
