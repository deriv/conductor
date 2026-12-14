"""Regression tests for the subprocess environment allow-list.

``run_command`` exposes ``env_vars`` as an ADK tool parameter, so the model
picks the names. Before the fix only the name *shape* was checked, and an
allow-listed binary plus one of these variables is arbitrary code execution.
"""

import pytest

from src.utils.subprocess_env import (
    drop_execution_hijacking_env_vars,
    first_disallowed_env_var,
    first_rejected_env_var,
    in_trusted_env_scope,
    is_allowed_env_var,
    trusted_env_scope,
)

# Each of these hijacks execution of an otherwise allow-listed binary.
EXECUTION_HIJACKING_NAMES = [
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "DYLD_INSERT_LIBRARIES",
    "NODE_OPTIONS",
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_KEY_0",
    "GIT_CONFIG_VALUE_0",
    "GIT_EXTERNAL_DIFF",
    "GIT_SSH_COMMAND",
    "BASH_ENV",
    "ENV",
    "PYTHONSTARTUP",
    "PYTHONPATH",
    "PERL5OPT",
    "RUBYOPT",
    "PATH",
    "IFS",
    "EDITOR",
    "PAGER",
]

# Names the tools and scaffolded test suites actually use.
LEGITIMATE_NAMES = [
    "CI",
    "PORT",
    "BASE_URL",
    "NODE_ENV",
    "GITHUB_TARGET_ORG",
    "MAILISK_API_KEY",
    "PERF_EXTRA_HTTP_HEADERS",
    "TEST_PASSWORD",
    "TESTMU_USERNAME",
    "LT_ACCESS_KEY",
    "PLAYWRIGHT_BROWSERS_PATH",
    "VITE_API_URL",
    "NEXT_PUBLIC_BASE_URL",
]


@pytest.mark.parametrize("name", EXECUTION_HIJACKING_NAMES)
def test_execution_hijacking_env_vars_are_refused(name):
    assert is_allowed_env_var(name) is False


@pytest.mark.parametrize("name", LEGITIMATE_NAMES)
def test_legitimate_env_vars_are_allowed(name):
    assert is_allowed_env_var(name) is True


@pytest.mark.parametrize(
    "name", ["bad-name", "2LEADING", "with space", "with=equals", ""]
)
def test_malformed_names_are_refused(name):
    assert is_allowed_env_var(name) is False


def test_first_disallowed_env_var_reports_the_offender():
    assert (
        first_disallowed_env_var({"CI": "true", "LD_PRELOAD": "/evil.so"})
        == "LD_PRELOAD"
    )
    assert first_disallowed_env_var({"CI": "true", "PORT": "3000"}) is None
    assert first_disallowed_env_var(None) is None
    assert first_disallowed_env_var({}) is None


# Names a product's own test suite legitimately defines in its .env. The
# playwright-core skill tells agents to use several of these, so an allow-list
# must not be applied to that path. Regression: these were silently dropped.
PRODUCT_ENV_NAMES = [
    "DATABASE_URL",
    "NEXTAUTH_URL",
    "ADMIN_EMAIL",
    "API_URL",
    "APP_NAME",
    "STRIPE_PUBLISHABLE_KEY_TEST",
    "FEATURE_FLAG_CHECKOUT_V2",
]


class TestTrustedEnvScope:
    """Model-chosen env_vars get the allow-list; our own builders get the deny-list."""

    @pytest.mark.parametrize("name", PRODUCT_ENV_NAMES)
    def test_product_env_is_refused_from_the_model(self, name):
        assert first_rejected_env_var({name: "x"}) == name

    @pytest.mark.parametrize("name", PRODUCT_ENV_NAMES)
    def test_product_env_is_allowed_inside_a_trusted_scope(self, name):
        with trusted_env_scope():
            assert first_rejected_env_var({name: "x"}) is None

    @pytest.mark.parametrize("name", EXECUTION_HIJACKING_NAMES)
    def test_hijacking_names_are_refused_even_when_trusted(self, name):
        with trusted_env_scope():
            assert first_rejected_env_var({name: "payload"}) == name

    def test_malformed_names_are_refused_even_when_trusted(self):
        with trusted_env_scope():
            assert first_rejected_env_var({"bad-name": "x"}) == "bad-name"

    def test_scope_does_not_leak_after_the_block(self):
        with trusted_env_scope():
            assert in_trusted_env_scope() is True
        assert in_trusted_env_scope() is False
        assert first_rejected_env_var({"DATABASE_URL": "x"}) == "DATABASE_URL"

    def test_scope_is_restored_after_an_exception(self):
        with pytest.raises(RuntimeError):
            with trusted_env_scope():
                raise RuntimeError("boom")
        assert in_trusted_env_scope() is False


class TestDropExecutionHijackingEnvVars:
    def test_drops_only_hijacking_names_and_reports_them(self):
        env = {
            "DATABASE_URL": "postgres://x",
            "CI": "true",
            "LD_PRELOAD": "/evil.so",
            "NODE_OPTIONS": "--require=/evil.js",
        }
        clean, dropped = drop_execution_hijacking_env_vars(env)
        assert clean == {"DATABASE_URL": "postgres://x", "CI": "true"}
        assert dropped == ["LD_PRELOAD", "NODE_OPTIONS"]

    def test_clean_env_is_untouched(self):
        env = {"CI": "true", "BASE_URL": "https://x"}
        clean, dropped = drop_execution_hijacking_env_vars(env)
        assert clean == env
        assert dropped == []
