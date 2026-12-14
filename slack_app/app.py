"""Slack bot entrypoint — initialises all components and starts Socket Mode."""

import signal
import threading

import httpx
from slack_bolt import App

from src.logging import get_logger

from .clients import ADKClient, OktaClient, StaticUserGroups, build_web_client
from .deps import SlackDeps, set_deps
from .failed_turns import default_failed_turn_store
from .formatters import BlockFormatter
from .handlers.event_handler import SlackEventHandler
from .health import mark_ready, start_health_server
from .in_flight import default_in_flight_store
from .listeners import register_listeners
from .services import SlackAuthorizationService, SlackMessageService, SlackStatusService
from .settings import settings

logger = get_logger(__name__)

_OKTA_SETTINGS = (
    "OKTA_DOMAIN",
    "OKTA_API_TOKEN",
    "OKTA_READ_GROUP",
    "OKTA_WRITE_GROUP",
)
# Group names ship with defaults in the example env file, so only these two
# signal that an operator is trying to turn Okta on.
_OKTA_ENABLING_SETTINGS = ("OKTA_DOMAIN", "OKTA_API_TOKEN")
_PLACEHOLDER_SIGNING_KEYS = frozenset({"your-secret-key-uuid"})


def okta_authorization_configured() -> bool:
    """Return True when every setting needed for Okta authorization is set."""
    return all(getattr(settings, name) for name in _OKTA_SETTINGS)


def user_lists_configured() -> bool:
    """Return True when the built-in CONDUCTOR_*_USERS lists name anyone."""
    return bool(settings.conductor_write_users_set or settings.conductor_read_users_set)


def validate_authorization_settings() -> None:
    """Fail fast on authorization misconfiguration instead of failing per request.

    - Setting ``OKTA_DOMAIN`` or ``OKTA_API_TOKEN`` without the full Okta
      configuration is rejected: it would otherwise silently leave
      authorization disabled.
    - ``SLACK_AUTH_SECRET_KEY`` must be a real secret whenever an authorization
      path is enabled (built-in user lists, Okta or whitelisted Slack bots),
      because each signs the authorization data handed to worker threads.
    """
    okta_requested = any(getattr(settings, name) for name in _OKTA_ENABLING_SETTINGS)
    if okta_requested and not okta_authorization_configured():
        missing = [name for name in _OKTA_SETTINGS if not getattr(settings, name)]
        raise ValueError(
            "Okta authorization is partially configured; missing: "
            f"{', '.join(missing)}. Set all of {', '.join(_OKTA_SETTINGS)} "
            "or leave OKTA_DOMAIN and OKTA_API_TOKEN empty."
        )

    bots_whitelisted = bool((settings.SLACK_BOTS_USER_ID or "").strip())
    key = (settings.SLACK_AUTH_SECRET_KEY or "").strip()
    if (okta_requested or user_lists_configured() or bots_whitelisted) and (
        not key or key in _PLACEHOLDER_SIGNING_KEYS
    ):
        raise ValueError(
            "SLACK_AUTH_SECRET_KEY must be set to a random secret "
            "(openssl rand -hex 32) when CONDUCTOR_WRITE_USERS / "
            "CONDUCTOR_READ_USERS, Okta or SLACK_BOTS_USER_ID is configured; "
            "it signs authorization data."
        )


def build_authorization_service() -> SlackAuthorizationService | None:
    """Pick the Slack user authorization source.

    Okta when fully configured, otherwise the built-in email lists, otherwise
    ``None`` — the bot then refuses every user request (fail closed).
    """
    read_only_agents = settings.okta_read_only_agents_list

    if okta_authorization_configured():
        if user_lists_configured():
            logger.warning(
                "authorization_okta_overrides_user_lists",
                detail="CONDUCTOR_WRITE_USERS / CONDUCTOR_READ_USERS are ignored "
                "because Okta is configured.",
            )
        okta_client = OktaClient(
            okta_domain=settings.OKTA_DOMAIN,
            okta_api_token=settings.OKTA_API_TOKEN,
            rate_limit_max_requests=settings.OKTA_RATE_LIMIT_MAX_REQUESTS,
            rate_limit_window=settings.OKTA_RATE_LIMIT_WINDOW,
        )
        logger.info(
            "authorization_source_okta",
            read_group=settings.OKTA_READ_GROUP,
            write_group=settings.OKTA_WRITE_GROUP,
            read_only_agents=read_only_agents,
        )
        return SlackAuthorizationService(
            group_lookup=okta_client,
            read_group_name=settings.OKTA_READ_GROUP,
            write_group_name=settings.OKTA_WRITE_GROUP,
            read_only_agents=read_only_agents,
        )

    if user_lists_configured():
        groups = StaticUserGroups(
            write_emails=settings.conductor_write_users_set,
            read_emails=settings.conductor_read_users_set,
        )
        logger.info(
            "authorization_source_user_lists",
            write_users=len(settings.conductor_write_users_set),
            read_users=len(settings.conductor_read_users_set),
            read_only_agents=read_only_agents,
        )
        return SlackAuthorizationService(
            group_lookup=groups,
            read_group_name=groups.read_group,
            write_group_name=groups.write_group,
            read_only_agents=read_only_agents,
        )

    logger.warning(
        "authorization_not_configured_user_requests_refused",
        detail="Set CONDUCTOR_WRITE_USERS (comma-separated emails) to let people "
        "use the bot, or configure Okta. Only SLACK_BOTS_USER_ID senders are served.",
    )
    return None


def _build_deps(app: App) -> SlackDeps:
    """Construct all shared components in the same order as the original SlackBot.__init__."""
    formatter = BlockFormatter()
    message_service = SlackMessageService(
        client=app.client,
        formatter=formatter,
        internal_service_token=settings.ADK_INTERNAL_SERVICE_TOKEN,
    )
    status_service = SlackStatusService(client=app.client)

    adk_base_url: str = settings.ADK_BASE_URL  # type: ignore[assignment]
    adk_client = ADKClient(
        base_url=adk_base_url,
        app_name=settings.ADK_AGENT_APP_NAME,
        timeout=settings.SLACKBOT_TIMEOUT,
        stream_max_connections=settings.ADK_STREAM_MAX_CONNECTIONS,
        stream_queue_timeout=settings.ADK_STREAM_QUEUE_TIMEOUT,
        session_read_timeout=settings.ADK_SESSION_READ_TIMEOUT,
        internal_service_token=settings.ADK_INTERNAL_SERVICE_TOKEN,
    )

    # Shared HTTP client for stop-cron-job and other one-off HTTP calls
    http_client = httpx.Client(timeout=10.0)

    authorization_service = build_authorization_service()

    # Resolve bot user ID
    bot_user_id: str
    try:
        auth_test = app.client.auth_test()
        bot_user_id = auth_test["user_id"]
        logger.info("bot_user_id", bot_user_id=bot_user_id)
    except Exception as e:
        logger.error(
            "error_getting_bot_user_id_bot_may_not_filter_messages_correc",
            error=e,
            exc_info=True,
        )
        raise

    handler = SlackEventHandler(
        message_service=message_service,
        status_service=status_service,
        adk_client=adk_client,
        authorization_service=authorization_service,
        bot_user_id=bot_user_id,
        authorization_timeout=None,  # Uses OKTA_AUTHORIZATION_TIMEOUT from settings
        in_flight_store=default_in_flight_store(),
        failed_turn_store=default_failed_turn_store(),
    )

    return SlackDeps(
        handler=handler,
        adk_base_url=adk_base_url,
        http_client=http_client,
    )


if __name__ == "__main__":
    # Validate required settings
    if not settings.SLACK_BOT_TOKEN:
        raise ValueError("SLACK_BOT_TOKEN setting is required")
    if not settings.SLACK_APP_TOKEN:
        raise ValueError("SLACK_APP_TOKEN setting is required")
    if not settings.ADK_BASE_URL:
        raise ValueError("ADK_BASE_URL setting is required")

    adk_base_url: str = settings.ADK_BASE_URL  # type: ignore[assignment]

    logger.info(
        "starting_slack_bot_with_adk_agent",
        adk_agent_app_name=settings.ADK_AGENT_APP_NAME,
    )
    logger.info("adk_base_url", adk_base_url=adk_base_url)
    logger.info("slackbot_timeout_s", slackbot_timeout=settings.SLACKBOT_TIMEOUT)

    validate_authorization_settings()

    logger.info(
        "authorization_timeout_s",
        okta_authorization_timeout=settings.OKTA_AUTHORIZATION_TIMEOUT,
    )

    # Listen before Slack/Supabase I/O so kubelet gets 503 instead of
    # connection-refused while deps are still building.
    start_health_server()

    app = App(client=build_web_client(settings.SLACK_BOT_TOKEN))
    deps = _build_deps(app)
    set_deps(deps)
    register_listeners(app)

    from slack_bolt.adapter.socket_mode import SocketModeHandler

    logger.info("starting_slack_bot_in_socket_mode")
    logger.info(
        "will_connect_to_adk_agent_at",
        adk_agent_app_name=settings.ADK_AGENT_APP_NAME,
        adk_base_url=adk_base_url,
    )
    socket_handler = SocketModeHandler(
        app,
        settings.SLACK_APP_TOKEN,
        concurrency=settings.SLACK_SOCKET_MODE_CONCURRENCY,
    )
    logger.info(
        "slack_socket_mode_concurrency",
        concurrency=settings.SLACK_SOCKET_MODE_CONCURRENCY,
        dispatch_workers=settings.SLACK_DISPATCH_MAX_WORKERS,
    )
    shutdown = threading.Event()

    def _on_term(_signum: int, _frame: object) -> None:
        logger.info("slack_bot_deploy_shutdown")
        # Supabase/Slack I/O in the signal handler can hang the process until
        # SIGKILL. Bound it so we still close Socket Mode and exit.
        release = threading.Thread(
            target=deps.handler.release_for_deploy,
            daemon=True,
            name="slack-bot-release",
        )
        release.start()
        release.join(15.0)
        try:
            socket_handler.close()
        except Exception:
            logger.exception("slack_bot_socket_close_failed")
        shutdown.set()

    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)
    # Do not use start(): it blocks on an Event we cannot signal, so SIGTERM
    # would leave the process hung until kube SIGKILL.
    socket_handler.connect()
    mark_ready()
    logger.info("slack_bot_socket_mode_connected")
    # After Ready: old replica is still up until kube SIGTERM. Claim in the
    # background so a slow Supabase read cannot delay Socket Mode.
    deps.handler.start_adopt_loop()
    shutdown.wait()
