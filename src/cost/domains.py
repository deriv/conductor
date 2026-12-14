"""URL → domain attribution helpers for the Cost project split.

A project owns zero or more domains. Runs that carry a URL stamp the raw host
onto session cost attribution; the Supabase registry (cost_projects) resolves
host → project at query time, so no Python-side project lookup ever happens.
Throwaway preview hosts (vercel.app, …) are not identities — callers fall back
to the repository the run already knows.
"""

from __future__ import annotations

import re

from src.cost.attribution import canonical_repository_slug

# Preview platforms mint a new host per deploy; attributing cost to them would
# flood the registry with junk projects. Keep this list short and shared.
EPHEMERAL_HOST_SUFFIXES: tuple[str, ...] = (
    "vercel.app",
    "netlify.app",
    "pages.dev",
)

# Links that are never a site identity when found in prompts/messages.
_SKIPPED_HOSTS = frozenset({"github.com", "slack.com", "app.slack.com"})

_URL_RE = re.compile(r"https?://[^\s<>()\"'\]}]+", re.IGNORECASE)
_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$")
_GITHUB_LINK_RE = re.compile(
    r"github\.com[:/]+([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)", re.IGNORECASE
)


def normalize_host(url: str | None) -> str | None:
    """Reduce a URL or host to a canonical lowercase host, or None."""
    if not url:
        return None
    v = str(url).strip().lower()
    if not v:
        return None
    v = re.sub(r"^[a-z][a-z0-9+.-]*://", "", v)  # scheme
    v = re.sub(r"^[^@/]*@", "", v)  # userinfo
    for sep in ("/", "?", "#", ",", ":"):
        v = v.split(sep, 1)[0]
    if v.startswith("www."):
        v = v[4:]
    v = v.rstrip(".")
    if not v or "." not in v or not _HOST_RE.fullmatch(v):
        return None
    return v


def is_ephemeral_host(host: str | None) -> bool:
    """True for throwaway preview hosts that must not become projects."""
    if not host:
        return False
    h = host.strip().lower()
    return any(
        h == suffix or h.endswith(f".{suffix}") for suffix in EPHEMERAL_HOST_SUFFIXES
    )


def first_url_host(text: str | None) -> str | None:
    """First usable site host in free text.

    Skips GitHub/Slack links (not site identity) and ephemeral preview hosts.
    """
    if not text:
        return None
    for match in _URL_RE.finditer(text):
        host = normalize_host(match.group(0))
        if not host or host in _SKIPPED_HOSTS or is_ephemeral_host(host):
            continue
        return host
    return None


def github_repo_from_text(text: str | None) -> str | None:
    """Canonical owner/repo from the first GitHub link in free text."""
    if not text:
        return None
    match = _GITHUB_LINK_RE.search(text)
    if not match:
        return None
    return canonical_repository_slug(f"{match.group(1)}/{match.group(2)}")
