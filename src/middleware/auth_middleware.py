"""Authentication middleware for user authorization validation."""

import hmac
from dataclasses import dataclass
from enum import Enum

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from ..auth import get_cloudflare_validator
from ..config import settings
from ..logging import setup_logger
from ..logging.sanitizer import hash_pii

logger = setup_logger()


class AuthLevel(Enum):
    """Authentication level requirements for paths."""

    NONE = "none"
    AUTH_ONLY = "auth_only"
    AUTH_WITH_GROUP = "auth_with_group"


@dataclass
class PathAuthConfig:
    """Configuration for path-based authentication requirements."""

    path_prefix: str
    auth_level: AuthLevel
    required_groups: list[str] | None = None

    def matches(self, path: str) -> bool:
        """Check if this configuration matches the given path.

        Matching is on whole path segments. A bare ``startswith`` would let a
        public prefix such as ``/health`` also cover ``/healthcheck-admin`` or
        ``/health-export``, so a future route would silently inherit the
        shorter entry's auth level instead of the deny-by-default catch-all.
        """
        if self.path_prefix == path:
            return True
        boundary = self.path_prefix.rstrip("/") + "/"
        return path.startswith(boundary)


class AuthorizationMiddleware(BaseHTTPMiddleware):
    """Middleware to validate user authorization based on Cloudflare Access JWT tokens with path-based group requirements."""

    def __init__(self, app: ASGIApp) -> None:
        """Initialize AuthorizationMiddleware."""
        super().__init__(app)

        logger.info(
            "auth_middleware_initialized",
            cf_access_team_domain=settings.CF_ACCESS_TEAM_DOMAIN,
            cf_access_audience_tag=settings.CF_ACCESS_AUDIENCE_TAG,
        )

        self.auth_validator = get_cloudflare_validator()
        self.path_auth_configs = self._load_path_configs_from_settings()

        logger.info(
            "auth_middleware_path_configs_loaded",
            config_count=len(self.path_auth_configs),
        )
        for i, config in enumerate(self.path_auth_configs):
            logger.debug(
                "auth_middleware_path_config_loaded",
                index=i,
                path_prefix=config.path_prefix,
                auth_level=config.auth_level.value,
                required_groups=config.required_groups,
            )

    def _load_path_configs_from_settings(self) -> list[PathAuthConfig]:
        """Load path authentication configurations from settings."""
        configs = []
        for config_dict in settings.PATH_AUTH_CONFIGS:
            path = config_dict.get("path", "")
            auth_level_str = config_dict.get("auth_level", "none")
            groups = config_dict.get("groups")
            auth_level = AuthLevel(auth_level_str)
            configs.append(
                PathAuthConfig(
                    path_prefix=path, auth_level=auth_level, required_groups=groups
                )
            )
        return configs

    def _get_required_groups_for_path(self, path: str) -> list[str] | None:
        """Determine required groups based on the request path.

        Returns:
            List of acceptable groups, empty list for auth-only, or None to skip auth.

        """
        for config in self.path_auth_configs:
            if config.matches(path):
                if config.auth_level == AuthLevel.NONE:
                    return None
                elif config.auth_level == AuthLevel.AUTH_ONLY:
                    return []
                elif config.auth_level == AuthLevel.AUTH_WITH_GROUP:
                    if config.required_groups:
                        return config.required_groups
                    return []

        # Deny-by-default: any unlisted path requires authentication
        logger.warning(
            "auth_middleware_no_path_config",
            path=path,
            fallback_auth_level=AuthLevel.AUTH_ONLY.value,
        )
        return []

    async def dispatch(self, request: Request, call_next) -> Response:  # noqa: PLR0911
        """Process each request and validate user authorization."""
        path = request.url.path
        required_groups = self._get_required_groups_for_path(path)

        logger.debug(
            "auth_middleware_processing_request",
            path=path,
            required_groups=required_groups,
        )

        if required_groups is None:
            logger.debug("auth_middleware_auth_skipped", path=path)
            return await call_next(request)

        # /browser-media supports two auth modes (see adk_server.serve_browser_media):
        # a signed ?exp=&sig= URL (used by the cron screenshot downloader and the
        # Slack app, neither of which carry a CF Access JWT) or a CF Access JWT.
        # The actual HMAC/expiry check happens in the route handler — this only
        # lets requests bearing both query params reach it instead of being
        # rejected here for lacking cf_authorization.
        if (
            path.startswith("/browser-media")
            and request.query_params.get("sig")
            and request.query_params.get("exp")
        ):
            return await call_next(request)

        # Allow internal service-to-service calls (e.g. Slack bot → /run_sse) to
        # bypass Cloudflare JWT validation when a valid shared secret is presented.
        internal_token = request.headers.get("X-Internal-Service-Token", "")
        expected_token = settings.ADK_INTERNAL_SERVICE_TOKEN
        if (
            internal_token
            and expected_token
            and hmac.compare_digest(internal_token, expected_token)
        ):
            logger.debug("auth_middleware_internal_service_token_accepted", path=path)
            return await call_next(request)

        cf_authorization = (
            request.headers.get("cf_authorization")
            or request.headers.get("CF_Authorization")
            or request.headers.get("cf-authorization")
        )

        if not cf_authorization and request.cookies:
            cf_authorization = request.cookies.get("CF_Authorization")

        if not cf_authorization:
            logger.warning(
                "auth_middleware_authorization_denied",
                path=path,
                reason="missing_cf_authorization",
            )
            error_message = "Access denied - authentication required."
            if required_groups:
                error_message += (
                    f" Please contact administrator to be added to one of these groups: "
                    f"{', '.join(required_groups)}"
                )
            return JSONResponse(
                status_code=403,
                content={"error": "Forbidden", "message": error_message},
            )

        try:
            payload = self.auth_validator.decode_token_payload(cf_authorization)
        except Exception as e:
            logger.warning(
                "auth_middleware_token_decode_failed",
                path=path,
                error_type=type(e).__name__,
            )
            return JSONResponse(
                status_code=403,
                content={
                    "error": "Forbidden",
                    "message": "Access denied - invalid or expired authentication token.",
                },
            )

        user_email = payload.get("email", "unknown")
        request.state.user_email = user_email

        logger.debug(
            "auth_middleware_token_validated",
            path=path,
            user_hash=hash_pii(user_email),
        )

        if not required_groups:
            return await call_next(request)

        for required_group in required_groups:
            is_authorized, _reason, group_payload = (
                self.auth_validator.validate_user_authorization(
                    cf_authorization, required_group
                )
            )

            if is_authorized:
                if group_payload:
                    request.state.user_email = group_payload.get("email", user_email)
                logger.debug(
                    "auth_middleware_authorized",
                    path=path,
                    user_hash=hash_pii(request.state.user_email),
                    group=required_group,
                )
                return await call_next(request)

        logger.warning(
            "auth_middleware_authorization_denied",
            path=path,
            user_hash=hash_pii(user_email),
            reason="missing_required_group",
            required_groups=required_groups,
        )
        return JSONResponse(
            status_code=403,
            content={
                "error": "Forbidden",
                "message": (
                    f"Access denied - you are not a member of the required groups: "
                    f"{', '.join(required_groups)}. Please contact administrator for access."
                ),
            },
        )
