"""Bot logging and monitoring utility for Supabase integration."""

import asyncio
import random
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from http import HTTPStatus

import httpx

from ..config import settings
from .logger import get_logger

logger = get_logger(__name__)


@dataclass
class BotLogData:
    """Data class for bot log entries."""

    ai_bot_id: str
    user_id: str
    request_timestamp: datetime | None = None
    response_timestamp: datetime | None = None
    type_of_bot: str | None = None
    channel_id: str | None = None
    thread_id: str | None = None
    user_message: str | None = None
    input_attachments: dict | None = None
    system_prompt: str | None = None
    chat_history_length: int | None = None
    response_text: str | None = None
    duration: float | None = None
    output_attachments: dict | None = None
    environment: str | None = None
    cost: float | None = None


@dataclass
class BotRegistrationData:
    """Data class for bot registration."""

    ai_bot_id: str
    name: str
    bot_type: str
    title: str
    reporting_manager: str
    expertise: str
    responsibilities: str
    channel: str
    team_department: str
    website: str | None = None
    slack_handle: str | None = None


@dataclass
class BotUpdateData:
    """Data class for bot updates."""

    ai_bot_id: str
    name: str | None = None
    bot_type: str | None = None
    title: str | None = None
    reporting_manager: str | None = None
    expertise: str | None = None
    responsibilities: str | None = None
    channel: str | None = None
    team_department: str | None = None
    website: str | None = None
    slack_handle: str | None = None


class BotLogger:
    """Handles bot logging and monitoring to Supabase."""

    def __init__(self) -> None:
        """Initialize BotLogger with Supabase configuration."""
        self.supabase_url = settings.SUPABASE_URL
        self.supabase_api_key = settings.SUPABASE_API_KEY
        self.supabase_email = settings.SUPABASE_EMAIL
        self.supabase_password = settings.SUPABASE_PASSWORD
        self.jwt_token: str | None = None

        # Bot logging to Supabase is optional. Email/password auth is
        # deprecated in favor of SUPABASE_API_KEY (see settings.py). An empty
        # key disables logging; that is expected, so this is .info(), not .warning().
        if not self.supabase_api_key:
            logger.info(
                "bot_logger_supabase_api_key_not_set_bot_logging_disabled",
                supabase_logging_enabled=False,
            )
        if not self.supabase_email or not self.supabase_password:
            logger.info(
                "bot_logger_supabase_email_or_password_not_set_bot_logging_disabled",
                supabase_logging_enabled=False,
            )

    async def _request_with_retry(
        self,
        method: str,
        url: str,
        *,
        headers: dict,
        json: dict,
        context: str = "",
    ) -> httpx.Response | None:
        """Perform an async HTTP request, retrying on transient server/network errors.

        Returns the response on success, or None after all retries are exhausted.
        Non-retryable responses (not in _RETRYABLE_STATUS_CODES) are returned as-is.
        """
        max_retries = settings.SUPABASE_MAX_RETRIES
        backoff_base = settings.SUPABASE_BACKOFF_BASE
        retryable_codes = frozenset(settings.SUPABASE_RETRYABLE_STATUS_CODES)
        last_error: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                async with httpx.AsyncClient() as client:
                    response = await client.request(
                        method, url, headers=headers, json=json, timeout=30.0
                    )
                if response.status_code not in retryable_codes:
                    return response
                last_error = ValueError(
                    f"HTTP {response.status_code}: {response.text[:200]}"
                )
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                last_error = exc
            if attempt < max_retries:
                backoff = backoff_base * (2**attempt) + random.uniform(0, backoff_base)  # nosec B311
                logger.warning(
                    "bot_logger_transient_error_retrying",
                    context=context or None,
                    attempt=attempt + 1,
                    max_attempts=max_retries + 1,
                    backoff_seconds=backoff,
                    error=str(last_error) if last_error else None,
                )
                await asyncio.sleep(backoff)
        logger.error(
            "bot_logger_request_failed_after_retries",
            attempts=max_retries + 1,
            context=context or None,
            error=str(last_error) if last_error else None,
        )
        return None

    async def authenticate(self) -> bool:
        """Authenticate with Supabase to get JWT token.

        Returns:
            bool: True if authentication successful, False otherwise.

        """
        if not all(
            [self.supabase_api_key, self.supabase_email, self.supabase_password]
        ):
            logger.debug(
                "bot_logger_supabase_credentials_not_configured_skipping_authentication"
            )
            return False

        try:
            response = await self._request_with_retry(
                "POST",
                f"{self.supabase_url}/auth/v1/token?grant_type=password",
                headers={
                    "apikey": self.supabase_api_key or "",
                    "Content-Type": "application/json",
                },
                json={
                    "email": self.supabase_email,
                    "password": self.supabase_password,
                },
                context="authenticate",
            )
            if response is None:
                return False
            if response.status_code == HTTPStatus.OK:
                data = response.json()
                self.jwt_token = data.get("access_token")
                logger.info("bot_logger_supabase_authenticated")
                return True
            logger.error(
                "bot_logger_supabase_authentication_failed",
                status_code=response.status_code,
                response_text=response.text[:500],
            )
            return False
        except Exception as e:
            logger.error("bot_logger_supabase_authentication_exception", error=e)
            return False

    def _prepare_log_data(self, log_data: BotLogData) -> dict:
        """Prepare log data for insertion.

        Args:
            log_data: BotLogData instance

        Returns:
            dict: Prepared log data with timestamps

        """
        now = datetime.now(UTC)
        data = asdict(log_data)

        # Remove None values
        data = {k: v for k, v in data.items() if v is not None}

        # Add timestamps
        data["created_at"] = now.isoformat()
        data["request_timestamp"] = (log_data.request_timestamp or now).isoformat()
        data["response_timestamp"] = (log_data.response_timestamp or now).isoformat()

        return data

    async def insert_bot_log(self, log_data: BotLogData) -> bool:
        """Insert AI bot log entry to Supabase.

        Args:
            log_data: BotLogData instance containing all log information

        Returns:
            bool: True if log inserted successfully, False otherwise.

        """
        if not self.jwt_token and not await self.authenticate():
            logger.debug("bot_logger_cannot_insert_bot_log_authentication_failed")
            return False

        try:
            prepared_data = self._prepare_log_data(log_data)
            response = await self._request_with_retry(
                "POST",
                f"{self.supabase_url}/rest/v1/ai_bot_logs",
                headers={
                    "apikey": self.supabase_api_key or "",
                    "Authorization": f"Bearer {self.jwt_token or ''}",
                    "Content-Type": "application/json",
                    "Prefer": "return=minimal",
                },
                json=prepared_data,
                context="insert_bot_log",
            )
            if response is None:
                return False
            if response.status_code in [200, 201]:
                logger.info(
                    "bot_logger_bot_log_inserted",
                    ai_bot_id=log_data.ai_bot_id,
                )
                return True
            logger.error(
                "bot_logger_bot_log_insert_failed",
                status_code=response.status_code,
                response_text=response.text[:500],
            )
            return False
        except Exception as e:
            logger.error("bot_logger_bot_log_insert_exception", error=e)
            return False

    async def register_bot(self, bot_data: BotRegistrationData) -> bool:
        """Register new AI bot information in Supabase.

        Args:
            bot_data: BotRegistrationData instance containing bot information

        Returns:
            bool: True if bot registered successfully, False otherwise.

        """
        if not self.jwt_token and not await self.authenticate():
            logger.debug("bot_logger_cannot_register_bot_authentication_failed")
            return False

        try:
            data = asdict(bot_data)
            # Remove None values
            data = {k: v for k, v in data.items() if v is not None}
            # Rename bot_type to type for API
            if "bot_type" in data:
                data["type"] = data.pop("bot_type")

            response = await self._request_with_retry(
                "POST",
                f"{self.supabase_url}/rest/v1/ai_bot_info",
                headers={
                    "apikey": self.supabase_api_key or "",
                    "Authorization": f"Bearer {self.jwt_token or ''}",
                    "Content-Type": "application/json",
                },
                json=data,
                context="register_bot",
            )
            if response is None:
                return False
            if response.status_code in [200, 201]:
                logger.info(
                    "bot_logger_bot_registered",
                    ai_bot_id=bot_data.ai_bot_id,
                )
                return True
            logger.error(
                "bot_logger_bot_register_failed",
                status_code=response.status_code,
                response_text=response.text[:500],
            )
            return False
        except Exception as e:
            logger.error("bot_logger_bot_register_exception", error=e)
            return False

    async def update_bot(self, update_data: BotUpdateData) -> bool:
        """Update AI bot information in Supabase.

        Args:
            update_data: BotUpdateData instance containing fields to update

        Returns:
            bool: True if bot updated successfully, False otherwise.

        """
        if not self.jwt_token and not await self.authenticate():
            logger.debug("bot_logger_cannot_update_bot_authentication_failed")
            return False

        try:
            data = asdict(update_data)
            # Remove ai_bot_id from update data and None values
            ai_bot_id = data.pop("ai_bot_id")
            data = {k: v for k, v in data.items() if v is not None}

            # Rename bot_type to type for API
            if "bot_type" in data:
                data["type"] = data.pop("bot_type")

            if not data:
                logger.warning("bot_logger_no_fields_provided_for_update")
                return False

            response = await self._request_with_retry(
                "PATCH",
                f"{self.supabase_url}/rest/v1/ai_bot_info?ai_bot_id=eq.{ai_bot_id}",
                headers={
                    "apikey": self.supabase_api_key or "",
                    "Authorization": f"Bearer {self.jwt_token or ''}",
                    "Content-Type": "application/json",
                },
                json=data,
                context="update_bot",
            )
            if response is None:
                return False
            if response.status_code in [200, 204]:
                logger.info("bot_logger_bot_updated", ai_bot_id=ai_bot_id)
                return True
            logger.error(
                "bot_logger_bot_update_failed",
                status_code=response.status_code,
                response_text=response.text[:500],
            )
            return False
        except Exception as e:
            logger.error("bot_logger_bot_update_exception", error=e)
            return False


# Global bot logger instance
bot_logger = BotLogger()
