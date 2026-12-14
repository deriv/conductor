"""Fetch an approved API contract from a confirmed service repository.

Browser API discovery is intentionally incomplete evidence.  This tool closes
that gap only when the service has an exact, confirmed entry in the shared
service-to-repository registry.  It fetches a planner-supplied OpenAPI or
GraphQL contract path through the GitHub App; it never fetches an arbitrary
URL, replays captured browser requests, or returns runtime credentials.
"""

from __future__ import annotations

import json
import re
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote

import httpx

from spec_agent.tools.service_repo_registry_tools import service_repo_registry_lookup
from src.config.settings import settings
from src.utils import github_app_auth

_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_ALLOWED_CONTRACT_SUFFIXES = frozenset({".json", ".yaml", ".yml", ".graphql", ".gql"})


def _normalise_service_name(service_name: str) -> str:
    normalised = service_name.strip().lower()
    if not normalised:
        raise ValueError("service_name is required.")
    return normalised


def _confirmed_repository(service_name: str) -> str:
    """Return the exact confirmed repository mapping for *service_name*."""
    try:
        payload: dict[str, Any] = json.loads(service_repo_registry_lookup(service_name))
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"Could not read the service registry for {service_name!r}."
        ) from exc

    normalised_name = _normalise_service_name(service_name)
    repositories = {
        str(row.get("repository", "")).strip()
        for row in payload.get("matches", [])
        if isinstance(row, dict)
        and str(row.get("service_name", "")).strip().lower() == normalised_name
        and row.get("confidence") == "confirmed"
    }
    if len(repositories) != 1:
        raise ValueError(
            "An exact, confirmed service-to-repository mapping is required before "
            f"fetching a contract for {service_name!r}. Ask the Planner to confirm it."
        )
    repository = repositories.pop()
    if not _REPOSITORY_RE.fullmatch(repository):
        raise ValueError(f"Confirmed repository has an invalid name: {repository!r}")
    return repository


def _validate_contract_path(contract_path: str) -> str:
    """Permit only a relative, contract-like path within the confirmed repo."""
    candidate = contract_path.strip()
    path = PurePosixPath(candidate)
    if (
        not candidate
        or path.is_absolute()
        or any(part in {"", ".", ".."} for part in path.parts)
        or path.suffix.lower() not in _ALLOWED_CONTRACT_SUFFIXES
    ):
        suffixes = ", ".join(sorted(_ALLOWED_CONTRACT_SUFFIXES))
        raise ValueError(
            "contract_path must be a relative OpenAPI or GraphQL contract file "
            f"({suffixes}); got {contract_path!r}."
        )
    return path.as_posix()


def _validate_ref(ref: str) -> str:
    candidate = ref.strip()
    if (
        not candidate
        or len(candidate) > 255
        or any(char in candidate for char in "\r\n")
    ):
        raise ValueError("ref must be a non-empty Git ref without line breaks.")
    return candidate


def fetch_service_api_contract(
    service_name: str,
    contract_path: str,
    ref: str = "HEAD",
) -> str:
    """Fetch a sanctioned API contract from an exact confirmed service repo.

    Use after the Planner has recorded a contract file path in the approved
    OpenSpec change. The service must have an exact ``confidence: confirmed``
    mapping in ``service_repo_registry``. The caller receives document text
    only; repository tokens and runtime credentials are never exposed.

    Args:
        service_name: Exact registered service/capability name.
        contract_path: Relative repository path to an OpenAPI or GraphQL file.
        ref: Git branch, tag, or commit to read (defaults to ``HEAD``).

    Returns:
        The raw OpenAPI/GraphQL document text.

    """
    repository = _confirmed_repository(service_name)
    path = _validate_contract_path(contract_path)
    git_ref = _validate_ref(ref)
    owner, repo = repository.split("/", 1)
    token = github_app_auth.resolve_token(owner)
    if not token:
        raise ValueError(
            "No GitHub App credentials are available to fetch the approved API "
            "contract. Configure GITHUB_APP_ID and GITHUB_APP_PRIVATE_KEY."
        )

    api_base = settings.GITHUB_API_BASE_URL.rstrip("/")
    url = f"{api_base}/repos/{owner}/{repo}/contents/{quote(path, safe='/')}"
    response = httpx.get(
        url,
        params={"ref": git_ref},
        headers={
            "Accept": "application/vnd.github.raw+json",
            "Authorization": f"token {token}",
        },
        timeout=30,
    )
    response.raise_for_status()
    return response.text
