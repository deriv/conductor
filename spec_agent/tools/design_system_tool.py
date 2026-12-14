"""Tool for fetching the org's design system documentation."""

from urllib.parse import urlparse

import httpx

from src.config.settings import settings
from src.utils import github_app_auth


def _resolve_org(readme_url: str) -> str | None:
    """Extract the GitHub org from a raw.githubusercontent.com URL."""
    parts = urlparse(readme_url).path.strip("/").split("/")
    return parts[0] if parts and parts[0] else None


def fetch_design_system_guide() -> str:
    """Fetch the README of the org's design system (``SPEC_AGENT_DESIGN_SYSTEM_README_URL``).

    ALWAYS call this tool before drafting or reviewing a `design.md` artifact, or
    any spec/proposal section that touches UI, front-end, or component design, so
    recommendations stay aligned with the org's design system.

    Returns:
        The raw Markdown content of the configured design system README.

    """
    readme_url = settings.SPEC_AGENT_DESIGN_SYSTEM_README_URL
    if not readme_url:
        raise ValueError(
            "No design system README configured: set SPEC_AGENT_DESIGN_SYSTEM_README_URL "
            "to the raw URL of your design system README."
        )
    org = _resolve_org(readme_url) or ""

    token = github_app_auth.resolve_token(org)
    if not token:
        raise ValueError(
            "No GitHub credentials available: configure the GitHub App "
            "(GITHUB_APP_ID/GITHUB_APP_PRIVATE_KEY) to fetch "
            "the design system README repository."
        )

    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3.raw",
    }
    response = httpx.get(readme_url, headers=headers, timeout=10)
    response.raise_for_status()
    return response.text.rstrip()
