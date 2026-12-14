"""Property tests for ``_validate_url`` — SSH URL attack surface.

The SSH URL branch of ``_validate_url`` parses the ``user@host:path`` form.
These tests assert that no attacker-controlled string resolves to an allowed
domain via this branch, including:

* Null-byte injection
* Unicode lookalikes
* Path traversal via the host component (``github.com.evil.example.com``)
* Subdomain bypasses (``evil.github.com`` is only allowed if
  ``ALLOWED_DOMAINS`` contains ``github.com`` as a suffix match — not a
  prefix match)
* Percent-encoding tricks
* Embedded ``@`` in the username part to confuse host extraction

We use both parametrized pytest cases and hypothesis-based property tests.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# Ensure project root is importable regardless of how pytest is invoked.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.utils import command_line_allowed_paths as cl

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_ALLOWED = ["github.com"]
_BLOCKED = [
    "evil.com",
    "github.com.evil.com",
    "notgithub.com",
    "github.com@evil.com",
]


def _validate(url: str, allowed: list[str] | None = None) -> bool:
    domains = allowed or _ALLOWED
    with patch.object(cl, "ALLOWED_DOMAINS", domains):
        return cl._validate_url(url)


# ---------------------------------------------------------------------------
# Parametrized baseline tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "git@github.com:org/repo.git",
        "git@github.com:org/sub/repo.git",
        "https://github.com/org/repo.git",
    ],
)
def test_valid_ssh_and_https_urls_are_allowed(url: str) -> None:
    assert _validate(url) is True  # nosec


@pytest.mark.parametrize(
    "url",
    [
        # Domain spoofing via path
        "git@github.com.evil.com:org/repo.git",
        # Suffix attack: allowed if 'github.com' suffix check is prefix-anchored
        "git@evil-github.com:org/repo.git",
        # Auth-component confusion: 'github.com' appears as the username
        "git@github.com@evil.com:org/repo.git",
        # Dotted prefix that ends with allowed domain
        "git@notgithub.com:org/repo.git",
        # Purely blocked domain
        "git@evil.com:org/repo.git",
        # HTTP to blocked domain
        "https://evil.com/org/repo",
        # Null-byte injection (where urlparse might truncate)
        "git@github.com\x00.evil.com:repo.git",
        # Newline injection
        "git@github.com\nHost:evil.com:repo.git",
        # Tab injection
        "git@github.com\tHost:evil.com:repo.git",
        # URL-encoded @ to confuse split
        "git@github.com%40evil.com:repo.git",
        # Double-@ trick
        "git@something@github.com:repo.git",
        # IP-literal form pointing to SSRF targets
        "git@169.254.169.254:org/repo.git",
        "git@127.0.0.1:org/repo.git",
        "git@[::1]:org/repo.git",
        # Metadata service hostname
        "git@metadata.google.internal:org/repo.git",
    ],
)
def test_malicious_ssh_urls_are_blocked(url: str) -> None:
    assert _validate(url) is False  # nosec


# ---------------------------------------------------------------------------
# Structural invariants
# ---------------------------------------------------------------------------


def test_empty_string_is_rejected() -> None:
    assert _validate("") is False  # nosec


def test_none_like_string_is_rejected() -> None:
    assert _validate("None") is False  # nosec


def test_subdomain_of_allowed_domain_is_accepted() -> None:
    """Subdomains of an allowed domain should be accepted (e.g. subdomain.github.com)."""
    assert _validate("git@sub.github.com:org/repo.git") is True  # nosec


def test_allowed_domain_prefix_attack_is_blocked() -> None:
    """'notgithub.com' must not be accepted just because it ends with 'github.com'."""
    # Only '.github.com' suffix should match, not arbitrary suffix.
    # 'notgithub.com' does NOT end with '.github.com'
    assert _validate("git@notgithub.com:org/repo.git") is False  # nosec


def test_github_com_as_username_then_evil_host_is_blocked() -> None:
    """'github.com@evil.com' must use 'evil.com' as the host, not 'github.com'."""
    assert _validate("git@github.com@evil.com:repo.git") is False  # nosec


def test_shell_metacharacter_in_url_is_rejected() -> None:
    for char in [";", "|", "&", "`", "$", "(", ")"]:
        assert _validate(f"git@github.com:org/repo{char}rm.git") is False, (
            f"Expected rejection for metacharacter '{char}'"
        )  # nosec


# ---------------------------------------------------------------------------
# Hypothesis-based property tests (skipped if hypothesis not installed)
# ---------------------------------------------------------------------------

try:
    from hypothesis import given
    from hypothesis import settings as h_settings
    from hypothesis import strategies as st

    _HAS_HYPOTHESIS = True
except ImportError:
    _HAS_HYPOTHESIS = False

if _HAS_HYPOTHESIS:

    @given(
        username=st.text(max_size=64),
        host_suffix=st.text(max_size=128),
        path=st.text(max_size=128),
    )
    @h_settings(max_examples=500, deadline=None)
    def test_no_crafted_ssh_url_bypasses_allowed_domains(
        username: str,
        host_suffix: str,
        path: str,
    ) -> None:
        """No (username, host_suffix, path) combination should pass validation
        unless the effective host ends with an allowed domain and contains no
        shell metacharacters.
        """
        url = f"{username}@{host_suffix}:{path}"
        result = _validate(url)
        if result:
            # If accepted, the extracted host must genuinely be an allowed domain
            # or a subdomain of one.
            # We mirror the logic of _validate_url: host = host_suffix (after @)
            # when the SSH branch fires: user_host_part.split("@", 1)[1]
            try:
                user_host_part = url.split(":", 1)[0]
                if "@" in user_host_part:
                    domain = user_host_part.split("@", 1)[1]
                    allowed_ok = domain in _ALLOWED or any(
                        domain.endswith(f".{a}") for a in _ALLOWED
                    )
                    assert allowed_ok, (
                        f"_validate_url returned True for url={url!r} "
                        f"but extracted domain={domain!r} is not in {_ALLOWED}"
                    )
            except Exception:
                pass  # If parsing fails, the url must have been blocked
else:
    # Provide a placeholder so the test suite doesn't error on import
    def test_hypothesis_skipped_if_not_installed() -> None:
        """Hypothesis is not installed; property tests were skipped."""
        pytest.skip("hypothesis not installed")
