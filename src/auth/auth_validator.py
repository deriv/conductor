"""Service for handling Cloudflare Access JWT validation."""

import asyncio
import threading
from typing import TYPE_CHECKING

import jwt
import requests
from fastapi import HTTPException, status
from jwt.exceptions import ExpiredSignatureError, InvalidTokenError

from ..config import settings
from ..logging import setup_logger
from ..logging.sanitizer import hash_pii

if TYPE_CHECKING:
    pass

logger = setup_logger()

_JWKS_REFRESH_INTERVAL_SECONDS = 15 * 60  # 15 minutes
_JWKS_BACKOFF_BASE = 30  # seconds
_JWKS_BACKOFF_MAX = 10 * 60  # 10 minutes cap


class CloudflareAccessValidator:
    """Service to verify Cloudflare Access JWTs."""

    def __init__(
        self,
        cf_access_team_domain: str | None = None,
        cf_access_audience_tag: str | None = None,
    ) -> None:
        """Initialize CloudflareAccessValidator with settings and fetch public keys.

        Args:
            cf_access_team_domain: Cloudflare Access team domain (e.g., https://yourteam.cloudflareaccess.com)
            cf_access_audience_tag: Cloudflare Access application audience tag

        """
        self.cf_access_team_domain = cf_access_team_domain
        self.cf_access_audience_tag = cf_access_audience_tag
        self._keys_lock = threading.Lock()
        self.public_keys = self._get_public_keys()
        self._refresh_task: asyncio.Task | None = None

    def _get_public_keys(self) -> dict:
        """Fetch Cloudflare's public keys (JWKS) synchronously.

        Replaces the in-memory cache only when a valid non-empty key set is
        returned; the previous value is retained on failure so existing sessions
        continue to validate.
        """
        if not self.cf_access_team_domain:
            logger.error("`cf_access_team_domain` not configured.")
            return {}
        try:
            cf_certs_url = f"{self.cf_access_team_domain}/cdn-cgi/access/certs"
            jwks_response = requests.get(cf_certs_url, timeout=20)
            jwks_response.raise_for_status()
            jwks = jwks_response.json()
            keys = {
                key["kid"]: jwt.algorithms.RSAAlgorithm.from_jwk(key)
                for key in jwks.get("keys", [])
            }
            if not keys:
                logger.error("No public keys found in Cloudflare JWKS response.")
            return keys
        except requests.exceptions.RequestException as e:
            logger.error("Failed to fetch Cloudflare JWKS.", error=str(e))
            return {}

    async def _refresh_loop(self) -> None:
        """Background loop: refresh JWKS every 15 min with exponential backoff."""
        consecutive_failures = 0
        await asyncio.sleep(_JWKS_REFRESH_INTERVAL_SECONDS)
        while True:
            try:
                loop = asyncio.get_running_loop()
                new_keys = await loop.run_in_executor(None, self._get_public_keys)
                if new_keys:
                    with self._keys_lock:
                        self.public_keys = new_keys
                    consecutive_failures = 0
                    logger.info(
                        f"[JWKS] Refreshed {len(new_keys)} public key(s) from Cloudflare."
                    )
                else:
                    raise ValueError("Empty key set returned from JWKS endpoint")
            except Exception as exc:
                consecutive_failures += 1
                backoff = min(
                    _JWKS_BACKOFF_BASE * (2 ** (consecutive_failures - 1)),
                    _JWKS_BACKOFF_MAX,
                )
                logger.warning(
                    f"[JWKS] Refresh failed (attempt {consecutive_failures}): {exc}. "
                    f"Retrying in {backoff}s. Existing keys remain active."
                )
                await asyncio.sleep(backoff)
                continue

            await asyncio.sleep(_JWKS_REFRESH_INTERVAL_SECONDS)

    def start_background_refresh(self) -> None:
        """Schedule the JWKS background refresh loop as an asyncio task.

        Must be called from within a running event loop (e.g., inside FastAPI
        lifespan). Safe to call multiple times; subsequent calls are no-ops if
        the task is already running.
        """
        if self._refresh_task is not None and not self._refresh_task.done():
            return
        self._refresh_task = asyncio.create_task(
            self._refresh_loop(), name="jwks_background_refresh"
        )
        logger.info("[JWKS] Background refresh task started.")

    def stop_background_refresh(self) -> None:
        """Cancel the background refresh task on shutdown."""
        if self._refresh_task is not None and not self._refresh_task.done():
            self._refresh_task.cancel()
            logger.info("[JWKS] Background refresh task stopped.")

    def decode_token_payload(
        self,
        token: str,
    ) -> dict:
        """Verify a token's signature and claims, then return its payload.

        Args:
            token: The Cloudflare Access JWT to decode.

        Returns:
            The decoded payload of the JWT as a dictionary.

        Raises:
            HTTPException: If authentication keys are unavailable, the token is
                           malformed, its signature is invalid, claims are incorrect,
                           or it has expired.

        """
        with self._keys_lock:
            current_keys = dict(self.public_keys)

        if not self.cf_access_audience_tag:
            # PyJWT skips audience verification when `audience` is falsy, which
            # would accept any token from this Cloudflare Access account.
            # Settings refuse this combination at startup; this is the second
            # gate for a validator built directly.
            logger.critical(
                "Cloudflare audience tag is not configured. Refusing to validate tokens."
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Authentication service is temporarily unavailable.",
            )

        if not current_keys:
            logger.critical(
                "Authentication keys are not available. Cannot decode token."
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Authentication service is temporarily unavailable.",
            )

        try:
            unverified_header = jwt.get_unverified_header(token)
            kid = unverified_header.get("kid")

            if not kid or kid not in current_keys:
                raise InvalidTokenError(
                    "Invalid token: signing key ID ('kid') not found or invalid."
                )

            public_key = current_keys[kid]

            payload = jwt.decode(
                token,
                public_key,
                algorithms=["RS256"],
                audience=self.cf_access_audience_tag,
                issuer=self.cf_access_team_domain,
            )
            return payload

        except ExpiredSignatureError as e:
            logger.warning("User attempted to use an expired token for decoding.")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Token has expired"
            ) from e
        except InvalidTokenError as e:
            logger.warning("JWT decoding failed", error=str(e))
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Could not decode token",
            ) from e

    def validate_user_authorization(  # noqa: PLR0911
        self, token: str, required_group: str | None = None
    ) -> tuple[bool, str, dict]:
        """Validate user authorization based on Cloudflare Access JWT token.

        Args:
            token: The CF_Authorization JWT token
            required_group: The required group name that user must be a member of

        Returns:
            Tuple of (is_authorized, reason, payload):
                - is_authorized: True if user is authorized
                - reason: Explanation of authorization decision
                - payload: Decoded JWT payload

        """
        if not required_group:
            logger.info(
                "No required group configured - authorization check disabled (all authenticated users allowed)"
            )
            try:
                payload = self.decode_token_payload(token)
                return (
                    True,
                    "Authorization check disabled - no required group configured",
                    payload,
                )
            except HTTPException as e:
                return False, f"Authentication failed: {e.detail}", {}

        try:
            payload = self.decode_token_payload(token)

            email = payload.get("email", "unknown")

            custom_claims = payload.get("custom", {})
            user_groups = custom_claims.get("group", [])

            if not isinstance(user_groups, list):
                logger.warning(
                    "User %s has invalid groups format in token: %s",
                    hash_pii(email),
                    type(user_groups),
                )
                return (
                    False,
                    "Access denied - invalid group data format in authentication token",
                    payload,
                )

            if required_group in user_groups:
                logger.info(
                    "User %s authorized - member of required group '%s'",
                    hash_pii(email),
                    required_group,
                )
                return (
                    True,
                    f"Authorized - user is member of required group '{required_group}'",
                    payload,
                )

            logger.warning(
                "User %s denied - not a member of required group '%s'",
                hash_pii(email),
                required_group,
            )
            return (
                False,
                f"Access denied - you are not a member of the required group '{required_group}'. Please contact administrator for access.",
                payload,
            )

        except HTTPException as e:
            logger.warning(f"JWT validation failed: {e.detail}")
            return False, f"Access denied - {e.detail}", {}
        except Exception as e:
            logger.error(f"Error validating user authorization: {e}", exc_info=True)
            return (
                False,
                "Access denied - error validating authorization. Please contact administrator.",
                {},
            )


_validator_instance: CloudflareAccessValidator | None = None


def get_cloudflare_validator() -> CloudflareAccessValidator:
    """Get or create the global CloudflareAccessValidator instance."""
    global _validator_instance  # noqa: PLW0603
    if _validator_instance is None:
        cf_team_domain = getattr(settings, "CF_ACCESS_TEAM_DOMAIN", None)
        cf_audience = getattr(settings, "CF_ACCESS_AUDIENCE_TAG", None)
        _validator_instance = CloudflareAccessValidator(
            cf_access_team_domain=cf_team_domain,
            cf_access_audience_tag=cf_audience,
        )
    return _validator_instance
