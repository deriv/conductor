"""Root-level pytest configuration.

This conftest is loaded by pytest before any test module is collected.
It ensures that ``google.genai`` is fully imported (and its ``__spec__``
attribute set) *before* the ``instructor`` library is imported anywhere in
the test suite.

Background
----------
``instructor`` calls ``importlib.util.find_spec("google.genai")`` at import
time to decide whether to expose its Google provider.  ``find_spec`` raises
``ValueError: google.genai.__spec__ is not set`` when the ``google``
namespace package has been partially initialised but ``google.genai`` has not
yet been imported.  Importing ``google.genai`` here — before any test module
triggers an ``import instructor`` — guarantees that ``__spec__`` is populated
and the ``find_spec`` call succeeds.
"""

import os
import tempfile

# Agent modules call ``configure_git_user`` (``git config --global``) at import
# time. With mocked settings this wrote MagicMock values into the developer's
# real ~/.gitconfig. Redirect git's global config to a throwaway file before
# any project module is imported; subprocesses inherit the variable.
_GIT_CONFIG_DIR = tempfile.mkdtemp(prefix="pytest-gitconfig-")
os.environ["GIT_CONFIG_GLOBAL"] = os.path.join(_GIT_CONFIG_DIR, ".gitconfig")

import asyncio  # noqa: E402
import inspect  # noqa: E402
from unittest.mock import patch

import pytest

# Some agent packages build real API clients (Supabase, GitHub) as an
# *import-time* side effect (e.g. business_read_only's storage layer,
# system_analysis_agent's incident-KB agent). Those clients raise eagerly if
# their credentials are unset, which makes collection itself fail whenever a
# developer's local ``.env`` is missing -- unit tests should never depend on
# real secrets. ``setdefault`` only fills gaps: a real ``.env``/shell env var
# always wins, this just keeps the suite deterministic without one.
#
# MUST run before any ``src.*`` import: ``ci_shell_routing`` → ``src.logging``
# → ``settings = Settings()``, which freezes env at first import. Setting these
# after that import is a no-op for the Settings singleton (CI regression).
os.environ.setdefault("AUTHZ_STRICT_MODE", "false")
os.environ.setdefault("CONDUCTOR_GITHUB_APP_ID", "123456")
if "CONDUCTOR_GITHUB_APP_PRIVATE_KEY" not in os.environ:
    # Throwaway key generated per test run so no private-key literal lives in
    # the repo (secret scanners flag those). Only generated when unset, and
    # still before any ``src.*`` import (see ordering note above).
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    os.environ["CONDUCTOR_GITHUB_APP_PRIVATE_KEY"] = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
        .decode()
    )
os.environ.setdefault("CORE_AUTOMATION_SUPABASE_API_KEY", "test-supabase-api-key")
os.environ.setdefault("CORE_AUTOMATION_SUPABASE_URL", "https://example.supabase.co")

import google.genai  # noqa: F401  # must be imported before `instructor`

from src.utils.ci_shell_routing import (  # noqa: SLF001
    _HUB_CI_MODE_VARS,
    reset_ci_shell_routing,
)
from src.utils.session_workspace import release_session_workspace

# Several agent packages (``orders_investigation_agent``, ``business_read_only``,
# ``api_builder_read_only``) start a real ``BackgroundSyncListener`` poll thread
# as a *package import* side effect (in their ``__init__.py`` -> ``agent.py``).
# That thread shells out to ``git fetch`` against the real network on a timer.
#
# Because this fires at *import* time, it happens during pytest's collection
# phase — before any pytest fixture (even a session-scoped autouse one) can
# run. A fixture-based patch is therefore too late: by the time it applies,
# the thread has already started. Patching the class method here, as a plain
# module-level statement in this conftest, runs the moment conftest.py itself
# is imported (which pytest always does before collecting any test file), so
# it is guaranteed to be in place first.
#
# The patch is intentionally never stopped — it should stay active for the
# whole test process lifetime, and there is no clean "end of session" hook
# that runs earlier than collection to pair it with.
patch(
    "src.callbacks.background_sync.BackgroundSyncListener.start",
    lambda self: None,
).start()


def drive_async(fn):
    """Call an async tool from a sync test; still awaitable from async callers."""
    if not inspect.iscoroutinefunction(fn):
        return fn

    def _wrapped(*args, **kwargs):
        coro = fn(*args, **kwargs)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)
        return coro

    return _wrapped


def wrap_async_attrs(mod, *names: str) -> dict[str, object]:
    originals = {name: getattr(mod, name) for name in names}
    for name, value in originals.items():
        setattr(mod, name, drive_async(value))
    return originals


def restore_attrs(mod, originals: dict[str, object]) -> None:
    for name, value in originals.items():
        setattr(mod, name, value)


@pytest.fixture(autouse=True)
def _isolate_hub_ci_shell_routing() -> None:
    """Hub CI tests isolate CI_MODE env vars between cases."""
    for name in _HUB_CI_MODE_VARS:
        os.environ.pop(name, None)
    reset_ci_shell_routing()
    release_session_workspace()
    yield
    for name in _HUB_CI_MODE_VARS:
        os.environ.pop(name, None)
    reset_ci_shell_routing()
    release_session_workspace()
