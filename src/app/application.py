"""ADK application wrapper with optional lifecycle hooks."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import re
import uuid
from collections.abc import Awaitable, Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from google.adk.apps import App
from google.adk.errors.already_exists_error import AlreadyExistsError
from google.adk.runners import InMemoryRunner
from google.genai import types

from src.adk import runtime as adk_runtime
from src.config.settings import settings
from src.plugins.anthropic_error_handler import AnthropicErrorHandlerPlugin
from src.plugins.authorization_context import AuthorizationContextPlugin
from src.plugins.context_summarization import ContextSummarizationPlugin
from src.plugins.reflect_and_retry import ReflectAndRetryPlugin
from src.plugins.session_workspace import SessionWorkspacePlugin
from src.plugins.tool_error_handler import ToolErrorHandlerPlugin

Hook = Callable[[], Awaitable[None] | None]
_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]+$")


async def _run_hooks(hooks: Sequence[Hook]) -> None:
    """Run lifecycle hooks in order, awaiting async hooks when needed."""
    for hook in hooks:
        result = hook()
        if inspect.isawaitable(result):
            await result


def _validate_message(message: str) -> str:
    """Validate and normalize the input message."""
    if not isinstance(message, str):
        raise TypeError("message must be a string")
    normalized = message.strip()
    if not normalized:
        raise ValueError("message must not be empty")
    if len(normalized) > settings.APPLICATION_MAX_MESSAGE_LENGTH:
        raise ValueError(
            f"message must be <= {settings.APPLICATION_MAX_MESSAGE_LENGTH} characters"
        )
    return normalized


def _validate_identifier(value: str, field_name: str) -> str:
    """Validate agent, user, and session identifiers."""
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string")
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} must not be empty")
    if len(normalized) > settings.APPLICATION_MAX_IDENTIFIER_LENGTH:
        raise ValueError(
            f"{field_name} must be <= "
            f"{settings.APPLICATION_MAX_IDENTIFIER_LENGTH} characters"
        )
    if not _IDENTIFIER_PATTERN.fullmatch(normalized):
        raise ValueError(
            f"{field_name} contains invalid characters; "
            "allowed: letters, numbers, '_', '.', ':', '-'."
        )
    return normalized


def _run_coro_sync(coro: Awaitable[str]) -> str:
    """Run an async API from synchronous code, including inside active event loops."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(lambda: asyncio.run(coro)).result()


@dataclass(frozen=True, slots=True)
class LifecycleHooks:
    """Optional startup and shutdown hooks for an ADK application."""

    on_startup: tuple[Hook, ...] = ()
    on_shutdown: tuple[Hook, ...] = ()

    async def startup(self) -> None:
        """Run startup hooks in registration order."""
        await _run_hooks(self.on_startup)

    async def shutdown(self) -> None:
        """Run shutdown hooks in registration order."""
        await _run_hooks(self.on_shutdown)


class Application:
    """Thin wrapper around `google.adk.apps.App` with lifecycle support."""

    def __init__(
        self,
        *,
        name: str,
        root_agent: Any,
        plugins: list[Any] | None = None,
        events_compaction_config: Any | None = None,
        context_cache_config: Any | None = None,
        resumability_config: Any | None = None,
        lifecycle_hooks: LifecycleHooks | None = None,
    ) -> None:
        self._app = App(
            name=name,
            root_agent=root_agent,
            plugins=list(plugins or []),
            events_compaction_config=events_compaction_config,
            context_cache_config=(
                context_cache_config
                if context_cache_config is not None
                else adk_runtime.context_cache_config()
            ),
            resumability_config=resumability_config,
        )
        self._lifecycle_hooks = lifecycle_hooks or LifecycleHooks()
        self._runner = InMemoryRunner(app=self._app)

    async def __aenter__(self) -> Application:
        """Run startup hooks before using the application as a context manager."""
        await self.startup()
        return self

    async def __aexit__(self, *_: object) -> None:
        """Run shutdown hooks when leaving the application context manager."""
        await self.shutdown()

    @property
    def app(self) -> App:
        """Return the underlying ADK `App` instance."""
        return self._app

    @property
    def lifecycle_hooks(self) -> LifecycleHooks:
        """Return the lifecycle hooks configured for this application."""
        return self._lifecycle_hooks

    @property
    def name(self) -> str:
        """Return the application name."""
        return self._app.name

    @property
    def root_agent(self) -> Any:
        """Return the root agent registered with the application."""
        return self._app.root_agent

    async def startup(self) -> None:
        """Run application startup hooks."""
        await self._lifecycle_hooks.startup()

    async def shutdown(self) -> None:
        """Run application shutdown hooks."""
        await self._runner.close()
        await self._lifecycle_hooks.shutdown()

    async def invoke(
        self,
        *,
        message: str,
        user_id: str,
        session_id: str | None = None,
    ) -> str:
        """Run a message against this application and return the final text."""
        safe_message = _validate_message(message)
        safe_user_id = _validate_identifier(user_id, "user_id")
        safe_session_id = (
            _validate_identifier(session_id, "session_id")
            if session_id is not None
            else f"session-{uuid.uuid4().hex}"
        )

        new_message = types.Content(
            role="user",
            parts=[types.Part(text=safe_message)],
        )

        try:
            await self._runner.session_service.create_session(
                app_name=self.name,
                user_id=safe_user_id,
                session_id=safe_session_id,
            )
        except AlreadyExistsError:
            pass

        events = []
        async for event in self._runner.run_async(
            user_id=safe_user_id,
            session_id=safe_session_id,
            new_message=new_message,
            run_config=adk_runtime.default_run_config(),
        ):
            events.append(event)

        return _extract_text(events)

    def invoke_sync(
        self,
        *,
        message: str,
        user_id: str,
        session_id: str | None = None,
    ) -> str:
        """Synchronously run a message against this application."""
        return _run_coro_sync(
            self.invoke(
                message=message,
                user_id=user_id,
                session_id=session_id,
            )
        )

    @classmethod
    async def call_agent(
        cls,
        *,
        message: str,
        agent: str,
        user_id: str,
        session_id: str | None = None,
    ) -> str:
        """Build the requested application and return its final text response."""
        safe_agent = _validate_identifier(agent, "agent")

        app_name = None if ":" in safe_agent else safe_agent
        agent_import_path = safe_agent if ":" in safe_agent else None
        application = build_application(
            app_name=app_name,
            agent_import_path=agent_import_path,
        )
        async with application:
            return await application.invoke(
                message=message,
                user_id=user_id,
                session_id=session_id,
            )

    @classmethod
    def call_agent_sync(
        cls,
        *,
        message: str,
        agent: str,
        user_id: str,
        session_id: str | None = None,
    ) -> str:
        """Synchronous wrapper around `call_agent`."""
        return _run_coro_sync(
            cls.call_agent(
                message=message,
                agent=agent,
                user_id=user_id,
                session_id=session_id,
            )
        )

    def as_adk_app(self) -> App:
        """Expose the wrapped ADK `App` for runners and CLI tooling."""
        return self._app

    def create_runner(
        self,
        *,
        session_service: Any,
        artifact_service: Any | None = None,
        memory_service: Any | None = None,
        credential_service: Any | None = None,
        plugin_close_timeout: float = 5.0,
        auto_create_session: bool = False,
    ) -> Any:
        """Create a runner configured to execute this application."""
        from google.adk.runners import Runner

        return Runner(
            app=self._app,
            session_service=session_service,
            artifact_service=artifact_service,
            memory_service=memory_service,
            credential_service=credential_service,
            plugin_close_timeout=plugin_close_timeout,
            auto_create_session=auto_create_session,
        )


def _parse_import_path(import_path: str) -> tuple[str, str]:
    """Split a `package.module:attribute` import path into its components."""
    if ":" not in import_path:
        raise ValueError(
            "Agent import path must use the format 'package.module:attribute'."
        )
    module_name, attribute_name = import_path.rsplit(":", 1)
    if not module_name or not attribute_name:
        raise ValueError(
            "Agent import path must use the format 'package.module:attribute'."
        )
    return module_name, attribute_name


def resolve_agent_import_path(
    app_name: str | None = None,
    agent_import_path: str | None = None,
) -> str:
    """Resolve the import path for the requested application root agent."""
    if agent_import_path:
        _parse_import_path(agent_import_path)
        _validate_allowed_import_path(agent_import_path)
        return agent_import_path

    selected_app_name = (app_name or settings.ADK_AGENT_APP_NAME).strip()
    if selected_app_name in settings.CRON_AGENT_MODULES:
        return settings.CRON_AGENT_MODULES[selected_app_name]

    if selected_app_name in settings.DEFAULT_AGENT_IMPORT_PATHS:
        return settings.DEFAULT_AGENT_IMPORT_PATHS[selected_app_name]

    valid_app_names = sorted(
        {
            *settings.CRON_AGENT_MODULES.keys(),
            *settings.DEFAULT_AGENT_IMPORT_PATHS.keys(),
        }
    )
    raise ValueError(
        f"Unsupported app name '{selected_app_name}'. "
        f"Known app names: {', '.join(valid_app_names)}. "
        "Set ADK_AGENT_IMPORT_PATH to use a custom root agent."
    )


def load_root_agent(import_path: str) -> Any:
    """Import and return the configured root agent."""
    _validate_allowed_import_path(import_path)
    module_name, attribute_name = _parse_import_path(import_path)
    module = importlib.import_module(module_name)
    try:
        return getattr(module, attribute_name)
    except AttributeError as exc:
        raise AttributeError(
            f"Module '{module_name}' does not export '{attribute_name}'."
        ) from exc


def _allowed_import_paths() -> frozenset[str]:
    """Return the import paths this application is allowed to load."""
    return frozenset(
        {
            *settings.DEFAULT_AGENT_IMPORT_PATHS.values(),
            *settings.CRON_AGENT_MODULES.values(),
            *settings.DYNAMIC_WORKFLOWS_AGENT_MODULES.values(),
        }
    )


def _validate_allowed_import_path(import_path: str) -> None:
    """Reject import paths outside the configured agent allowlist."""
    if import_path not in _allowed_import_paths():
        raise ValueError(f"Import path '{import_path}' is not in the allowlist.")


def build_application(
    *,
    app_name: str | None = None,
    agent_import_path: str | None = None,
) -> Application:
    """Build an ADK application around a real repo root agent."""
    selected_app_name = (app_name or settings.ADK_AGENT_APP_NAME).strip()
    resolved_import_path = resolve_agent_import_path(
        app_name=selected_app_name,
        agent_import_path=agent_import_path,
    )
    root_agent = load_root_agent(resolved_import_path)
    return Application(
        name=selected_app_name,
        root_agent=root_agent,
        plugins=[
            AnthropicErrorHandlerPlugin(),
            AuthorizationContextPlugin(),
            SessionWorkspacePlugin(),
            ReflectAndRetryPlugin(
                max_retries=settings.REFLECT_AND_RETRY_MAX_RETRIES,
            ),
            ToolErrorHandlerPlugin(),
            ContextSummarizationPlugin(),
        ],
    )


def _extract_text(events: Iterable[Any]) -> str:
    """Extract the last text response from a list of ADK events."""
    collected_events = list(events)
    for event in reversed(collected_events):
        content = getattr(event, "content", None)
        parts = getattr(content, "parts", None)
        if not parts:
            continue
        texts = [part.text for part in parts if getattr(part, "text", None)]
        if texts:
            return "\n".join(texts)
    return ""
