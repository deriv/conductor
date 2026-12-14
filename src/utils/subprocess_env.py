"""Allow-list for environment variables an agent may inject into a subprocess.

Why this exists
---------------
``run_command`` exposes ``env_vars`` as an ADK tool parameter, so the *model*
chooses both the names and the values.  Validating only the name *shape*
(``[A-Za-z_][A-Za-z0-9_]*``) is not enough: a long tail of standard variables
hijack execution of an otherwise allow-listed binary.  ``GIT_CONFIG_COUNT`` +
``GIT_CONFIG_KEY_0=core.pager`` turns ``git status`` into a shell;
``NODE_OPTIONS=--require=…`` turns any ``npm`` invocation into arbitrary
JavaScript; ``LD_PRELOAD`` does the same for every ELF binary on the box.

The command allow-list is therefore only as strong as the environment the
command runs in, and the environment needs an allow-list of its own.

Policy
------
Names are matched case-sensitively against :data:`ALLOWED_ENV_VARS` (exact) and
:data:`ALLOWED_ENV_VAR_PREFIXES`.  Anything else is refused.  Keep this list
small and justified: every entry is a name the model can set inside the
code-executor container.

The code-executor applies its own independent denial pass
(``code_executor.main._sanitize_request_env``) so the container stays safe even
if a caller forgets to validate.  The two layers are deliberately different
shapes — allow-list here, deny-list there — so a gap in one is unlikely to line
up with a gap in the other.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from contextvars import ContextVar

# Shape check applied before the allow-list (rejects whitespace, `=`, NUL, …).
ENV_VAR_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# Exact names an agent may set.  Additions need a security reason in the PR.
ALLOWED_ENV_VARS: frozenset[str] = frozenset(
    {
        # Routing hint set by src/tools/gh_project.py
        "GITHUB_TARGET_ORG",
        # Ordinary build/test knobs for scaffolded projects
        "BASE_URL",
        "CI",
        "DEBUG",
        "FORCE_COLOR",
        "HOST",
        "NO_COLOR",
        "NODE_ENV",
        "PORT",
        "TZ",
        # Test credentials product repos hand to their Playwright suites, and the
        # resolved CF Access headers discovery_agent injects for perf runs
        # (see discovery_agent/tools/playwright.py:_build_ci_env).
        "MAILISK_API_KEY",
        "PERF_EXTRA_HTTP_HEADERS",
    }
)

# Prefixes an agent may set.  Each covers one integration's own namespace; none
# of them is interpreted by an interpreter, linker or VCS before `main()` runs.
ALLOWED_ENV_VAR_PREFIXES: tuple[str, ...] = (
    "E2E_",
    "LAMBDATEST_",
    "LT_",
    "NEXT_PUBLIC_",
    "PLAYWRIGHT_",
    "REACT_APP_",
    "TEST_",
    "TESTMU_",
    "VITE_",
)


def is_allowed_env_var(name: str) -> bool:
    """Return True when *name* is an environment variable an agent may set."""
    if not ENV_VAR_NAME_RE.fullmatch(name):
        return False
    if name in ALLOWED_ENV_VARS:
        return True
    return name.startswith(ALLOWED_ENV_VAR_PREFIXES)


def env_var_rejection_message(name: str) -> str:
    """Return the error text returned to the agent for a refused *name*."""
    if not ENV_VAR_NAME_RE.fullmatch(name):
        return (
            f"Error: Invalid environment variable name '{name}'. "
            "Only alphanumeric characters and underscores are allowed."
        )
    allowed = ", ".join(sorted(ALLOWED_ENV_VARS))
    prefixes = ", ".join(f"{p}*" for p in ALLOWED_ENV_VAR_PREFIXES)
    return (
        f"Error: Environment variable '{name}' is not allowed. Variables that can "
        "redirect program execution (LD_PRELOAD, NODE_OPTIONS, GIT_CONFIG_*, "
        "BASH_ENV, PYTHONPATH, PATH, …) are refused because they would bypass the "
        f"command allow-list. Permitted names: {allowed}. Permitted prefixes: {prefixes}."
    )


def first_disallowed_env_var(env_vars: dict[str, str] | None) -> str | None:
    """Return the first refused variable name, or None when every name is allowed."""
    if not env_vars:
        return None
    for name in env_vars:
        if not is_allowed_env_var(name):
            return name
    return None


# ── Execution-hijacking deny-list ────────────────────────────────────────────
# Used for environments *built by our own code* from open-ended sources — most
# importantly the cloned repository's own `.env`, which a Playwright suite
# legitimately fills with DATABASE_URL, NEXTAUTH_URL, ADMIN_EMAIL and whatever
# else that product needs. An allow-list cannot enumerate those and would break
# ordinary test runs, so that path blocks the names that hijack execution
# instead of permitting only names we guessed in advance.
#
# The repo's `.env` is still attacker-controlled on a hostile clone; this list
# is what stops it turning an allow-listed `npx playwright test` into arbitrary
# code. code_executor.main keeps its own copy so the container does not depend
# on this one.
EXEC_HIJACK_ENV: frozenset[str] = frozenset(
    {
        "BASH_ENV",
        "CDPATH",
        "EDITOR",
        "ENV",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_DIR",
        "GIT_EDITOR",
        "GIT_EXEC_PATH",
        "GIT_EXTERNAL_DIFF",
        "GIT_INDEX_FILE",
        "GIT_PAGER",
        "GIT_PROXY_COMMAND",
        "GIT_SEQUENCE_EDITOR",
        "GIT_ASKPASS",
        "GIT_SSH",
        "GIT_SSH_COMMAND",
        "SSH_ASKPASS",
        "GIT_TEMPLATE_DIR",
        "GIT_WORK_TREE",
        "IFS",
        "NODE_OPTIONS",
        "NODE_REPL_EXTERNAL_MODULE",
        "PAGER",
        "PATH",
        "PERL5OPT",
        "PYTHONHOME",
        "PYTHONPATH",
        "PYTHONSTARTUP",
        "RUBYOPT",
        "SHELL",
        "VISUAL",
        "ZDOTDIR",
    }
)

EXEC_HIJACK_ENV_PREFIXES: tuple[str, ...] = (
    "BASH_FUNC_",
    "DYLD_",
    "GIT_CONFIG",
    "LD_",
    "NPM_CONFIG_",
)


def is_execution_hijacking_env_var(name: str) -> bool:
    """Return True when *name* redirects execution of an allow-listed binary."""
    upper = name.upper()
    return upper in EXEC_HIJACK_ENV or upper.startswith(EXEC_HIJACK_ENV_PREFIXES)


def drop_execution_hijacking_env_vars(
    env: dict[str, str],
) -> tuple[dict[str, str], list[str]]:
    """Return *env* without hijacking names, plus the list of names dropped."""
    clean = {k: v for k, v in env.items() if not is_execution_hijacking_env_var(k)}
    dropped = sorted(set(env) - set(clean))
    return clean, dropped


# ── Trusted-environment scope ────────────────────────────────────────────────
# Marks a call whose environment our own code assembled and already filtered
# with the deny-list above, so the allow-list does not also apply. It is a
# ContextVar rather than a parameter on ``run_command`` because ``run_command``
# is an ADK tool: a new parameter would appear in the tool schema and the model
# could set it itself.
_trusted_env: ContextVar[bool] = ContextVar("conductor_trusted_env", default=False)


@contextmanager
def trusted_env_scope():
    """Mark the enclosing block as supplying an already-filtered environment."""
    token = _trusted_env.set(True)
    try:
        yield
    finally:
        _trusted_env.reset(token)


def in_trusted_env_scope() -> bool:
    """True inside :func:`trusted_env_scope`."""
    return _trusted_env.get()


def first_rejected_env_var(env_vars: dict[str, str] | None) -> str | None:
    """Return the first variable name this call may not set, or None.

    Hijacking names are refused always. Other names are refused unless the
    caller is inside :func:`trusted_env_scope`, where the environment was built
    and filtered by our own code rather than chosen by the model.
    """
    if not env_vars:
        return None
    trusted = in_trusted_env_scope()
    for name in env_vars:
        if not ENV_VAR_NAME_RE.fullmatch(name):
            return name
        if is_execution_hijacking_env_var(name):
            return name
        if not trusted and not is_allowed_env_var(name):
            return name
    return None
