"""Configuration validation for the Buildship agent."""

from src.config.settings import settings
from src.logging import get_logger


def validate_adk_url_security() -> None:
    """Validate that ADK_BASE_URL uses HTTPS in non-local deployments.

    This function checks if ADK_BASE_URL is using HTTP protocol in production
    or non-local environments and logs a security warning.
    """
    logger = get_logger(__name__)
    adk_url = settings.ADK_BASE_URL or ""
    environment = settings.ENVIRONMENT.lower()

    if not adk_url:
        return

    # Check if using HTTP (not HTTPS)
    if adk_url.startswith("http://"):
        # Check if it's a local/internal URL
        local_patterns = [
            "localhost",
            "127.0.0.1",
            "0.0.0.0",  # nosec
            "adk-server",  # Docker internal
            ".local",
            ".internal",
            "10.",  # Private network
            "172.16.",  # Private network
            "192.168.",  # Private network
        ]

        is_local = any(pattern in adk_url for pattern in local_patterns)

        if not is_local:
            logger.error(
                "SECURITY WARNING: ADK_BASE_URL is using HTTP for non-local deployment! "
                f"URL: {adk_url}. This is a security risk. Please use HTTPS."
            )

            if environment in ["production", "prod", "staging"]:
                logger.critical(
                    f"CRITICAL: HTTP is being used in {environment} environment! "
                    "This exposes sensitive data. HTTPS is required for production deployments."
                )
        else:
            logger.debug(
                "adk_base_url_is_using_http_for_local_deployment", adk_url=adk_url
            )
    elif adk_url.startswith("https://"):
        logger.info("adk_base_url_is_using_https", adk_url=adk_url)
    else:
        logger.warning("adk_base_url_has_unexpected_protocol", adk_url=adk_url)
