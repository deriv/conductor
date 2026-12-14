"""Shared GitHub URL and organization validation helpers."""

import re
from urllib.parse import urlparse

from src.config.settings import settings as default_settings
from src.logging import get_logger

default_logger = get_logger(__name__)

_SSH_URL_RE = re.compile(r"^git@([^:]+):(.+)$")


def extract_github_org_from_url(url: str, logger=default_logger) -> str | None:
    """Extract the GitHub organization or owner from a repository URL."""
    try:
        ssh_pattern = r"git@github\.com:([^/]+)/.*"
        ssh_match = re.match(ssh_pattern, url)
        if ssh_match:
            return ssh_match.group(1)

        parsed = urlparse(url)
        if parsed.hostname and parsed.hostname == "github.com":
            path_parts = parsed.path.strip("/").split("/")
            if len(path_parts) >= 1:
                return path_parts[0]

        logger.warning("could_not_extract_organization_from_url", url=url)
        return None
    except Exception as exc:  # pragma: no cover - defensive logging path
        logger.error("error_extracting_organization_from_url", url=url, error=exc)
        return None


def normalize_repo_slug(repository: str) -> str:
    """Return ``owner/repo`` from a GitHub URL or shorthand."""
    repo = repository.strip()
    if repo.startswith("git@") and ":" in repo:
        return repo.split(":", 1)[1].rstrip("/").removesuffix(".git")

    if repo.startswith("ssh://git@github.com/"):
        return (
            repo.removeprefix("ssh://git@github.com/").rstrip("/").removesuffix(".git")
        )

    if repo.startswith(("https://", "http://")):
        parts = repo.rstrip("/").removesuffix(".git").split("/")
        if len(parts) >= 2:
            return f"{parts[-2]}/{parts[-1]}"

    return repo.rstrip("/").removesuffix(".git")


def to_https_repo_url(repository: str, logger=default_logger) -> str:
    """Normalize a GitHub repository reference to an HTTPS clone URL."""
    slug = normalize_repo_slug(repository)
    if "/" not in slug:
        logger.warning(
            "could_not_normalize_repo_slug_to_owner_repo", repository=repository
        )
        return repository
    return f"https://github.com/{slug}.git"


def to_ssh_repo_url(repository: str, logger=default_logger) -> str:
    """Normalize a GitHub repository reference to an SSH clone/push URL."""
    slug = normalize_repo_slug(repository)
    if "/" not in slug:
        logger.warning(
            "could_not_normalize_repo_slug_to_owner_repo", repository=repository
        )
        return repository
    return f"git@github.com:{slug}.git"


def validate_github_organization(
    url: str,
    allowed_github_orgs: str | None = None,
    logger=default_logger,
) -> bool:
    """Validate that the repository URL belongs to an allowed GitHub owner.

    Repository cloning is permitted only from owners listed in ``ALLOWED_GITHUB_ORGS``
    (there is no fork workflow, so no separate fork-owner allowance is needed).
    """
    owner = extract_github_org_from_url(url, logger=logger)
    if not owner:
        logger.error(
            "security_check_failed_could_not_extract_organization_from_ur", url=url
        )
        return False

    allowed_orgs_value = allowed_github_orgs or default_settings.ALLOWED_GITHUB_ORGS
    allowed_owners = {
        allowed_org.strip()
        for allowed_org in allowed_orgs_value.split(",")
        if allowed_org.strip()
    }

    if allowed_owners and owner not in allowed_owners:
        logger.error(
            "security_check_failed_organization_is_not_in_allowed_list",
            org=owner,
            allowed_owners=sorted(allowed_owners),
        )
        return False

    logger.debug("organization_validation_passed_is_allowed", org=owner)
    return True


def _extract_owner_repo_path(url: str, logger=default_logger) -> str | None:
    """Return the ``owner/repo(.git)`` path segment from an SSH or HTTPS URL."""
    ssh_match = _SSH_URL_RE.match(url)
    if ssh_match:
        return ssh_match.group(2).strip("/")
    try:
        parsed = urlparse(url)
    except ValueError:
        logger.warning("could_not_parse_url", url=url)
        return None
    if parsed.hostname and parsed.path:
        return parsed.path.strip("/")
    return None


def to_authenticated_https_url(url: str, token: str, logger=default_logger) -> str:
    """Return an HTTPS clone/push URL for *url* with a GitHub App token embedded.

    Accepts SSH (``git@github.com:owner/repo.git``) or HTTPS input and always
    returns ``https://x-access-token:{token}@github.com/owner/repo(.git)``,
    replacing SSH deploy keys for the App-token migration (see
    ``src/github_app``). Returns the original *url* unchanged if it cannot be
    parsed, so callers can surface a clear downstream git error.
    """
    owner_repo_path = _extract_owner_repo_path(url, logger=logger)
    if owner_repo_path is None:
        logger.warning(
            "could_not_parse_owner_repo_from_url_for_authenticated_https", url=url
        )
        return url
    return f"https://x-access-token:{token}@github.com/{owner_repo_path}"


def convert_https_to_ssh(url: str, logger=default_logger) -> str:
    """Convert an HTTPS Git URL to its SSH equivalent."""
    if not url.startswith("https://"):
        return url

    try:
        parsed_url = urlparse(url)
        if not parsed_url.hostname or not parsed_url.path:
            logger.warning(
                "url_looks_like_https_but_could_not_be_parsed_using_original", url=url
            )
            return url

        hostname = parsed_url.hostname
        path = parsed_url.path.lstrip("/")
        ssh_url = f"git@{hostname}:{path}"
        logger.info("converted_https_url_to_ssh_url", url=url, ssh_url=ssh_url)
        return ssh_url
    except Exception as exc:  # pragma: no cover - defensive logging path
        logger.warning(
            f"Failed to parse HTTPS URL '{url}': {exc}. Attempting with original.",
            exc_info=True,
        )
        return url


_PR_ATTRIBUTION_RE = re.compile(
    r"(?i)(?:\*\*)?(?:requested\s+by|created\s+by)(?:\*\*)?\s*:",
)


def append_pull_request_creator_attribution(
    body: str,
    user_email: str | None,
) -> str:
    """Append creator attribution unless the PR body already names a requester/creator."""
    email = (user_email or "").strip()
    if not email:
        return body
    if _PR_ATTRIBUTION_RE.search(body or ""):
        return body
    base = body or ""
    return f"{base}\n\n---\n**Created by:** {email}"
