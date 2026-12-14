"""Factories for building ADK model instances.

``build_litellm_model``
    For agents that already use LiteLLM model strings (the common case).
    Injects extended-thinking parameters automatically when
    ``THINKING_MODE_ENABLED`` is ``True``.

``build_anthropic_model``
    For ADK agents configured with bare Claude model ids. Always routes through
    the LiteLLM proxy at ``OPENAI_BASE_URL`` (auto-prefixes ``openai/`` when
    needed).

Adding a new agent
------------------
    from src.config.model_factory import build_anthropic_model
    from src.config.settings import settings

    model = build_anthropic_model(
        model=settings.MY_AGENT_MODEL,          # e.g. "claude-sonnet-5"
        max_tokens=settings.MY_AGENT_MAX_TOKENS,
        extra_headers=settings.MY_AGENT_EXTRA_HEADERS,
        temperature=settings.MY_AGENT_TEMPERATURE,
        thinking_budget_tokens=(
            settings.THINKING_BUDGET_TOKENS if settings.THINKING_MODE_ENABLED else None
        ),
    )
"""

from typing import Any

from google.adk.models.lite_llm import LiteLlm

from src.config.settings import settings


def _is_anthropic_claude_model(model: str) -> bool:
    """True when *model* is a Claude id (bare or LiteLLM-prefixed)."""
    return "claude" in model.rsplit("/", 1)[-1].lower()


def _litellm_prompt_cache_extra_body(model: str) -> dict[str, Any] | None:
    """Return ``extra_body`` fragment for Anthropic prompt caching via LiteLLM.

    Anthropic ``cache_control_injection_points`` are Claude-only. Sending them
    on Grok (or any non-Claude) requests through the OpenAI-compatible proxy
    can 400 the turn.
    """
    if not settings.LITELLM_ANTHROPIC_PROMPT_CACHE_ENABLED:
        return None
    if not _is_anthropic_claude_model(model):
        return None
    return {
        "cache_control_injection_points": [
            {"location": "message", "role": "system", "index": 0},
            {"location": "message", "role": "user", "index": -1},
        ]
    }


def _apply_litellm_client_settings(
    kwargs: dict[str, Any], *, api_base: str | None = None
) -> dict[str, Any]:
    """Inject LiteLLM credentials from settings when not already in kwargs.

    Settings accepts ``LITELLM_API_KEY`` / ``LITELLM_BASE_URL`` aliases, but the
    LiteLLM library reads ``OPENAI_API_KEY`` / ``OPENAI_BASE_URL`` from the
    process environment unless ``api_key`` / ``api_base`` are passed explicitly.
    """
    out = dict(kwargs)
    if settings.OPENAI_API_KEY:
        out.setdefault("api_key", settings.OPENAI_API_KEY)
    resolved_base = (api_base or settings.OPENAI_BASE_URL).strip()
    if resolved_base:
        out.setdefault("api_base", resolved_base)
    return out


def _apply_llm_timeout_defaults(kwargs: dict[str, Any]) -> dict[str, Any]:
    """Bound the upstream completion so a stalled gateway can't hang a turn.

    Injects ``timeout`` and ``num_retries`` (forwarded by ADK's ``LiteLlm`` into
    ``litellm.acompletion``) from settings, using ``setdefault`` so an explicit
    caller-supplied value always wins.  Without a timeout a slow/stalled LiteLLM
    proxy response blocks the whole agent turn indefinitely, which surfaces
    downstream as the slack-bot ``ReadTimeout``.
    """
    out = dict(kwargs)
    if settings.LLM_REQUEST_TIMEOUT_SECONDS > 0:
        out.setdefault("timeout", settings.LLM_REQUEST_TIMEOUT_SECONDS)
    if settings.LLM_NUM_RETRIES >= 0:
        out.setdefault("num_retries", settings.LLM_NUM_RETRIES)
    return out


def _merge_extra_body(
    existing: dict[str, Any] | None, fragment: dict[str, Any] | None
) -> dict[str, Any] | None:
    if not fragment:
        return existing
    merged = dict(existing or {})
    for key, val in fragment.items():
        if key == "cache_control_injection_points" and key in merged:
            merged[key] = list(merged[key]) + list(val)  # type: ignore[operator]
        else:
            merged[key] = val
    return merged


def build_litellm_model(
    model: str,
    temperature: float,
    extra_headers: dict[str, Any],
    **kwargs: Any,
) -> LiteLlm:
    """Build a LiteLlm instance, injecting thinking params when enabled.

    Args:
        model: LiteLLM model string (e.g. "openai/claude-sonnet-5").
        temperature: Model temperature to use when thinking is disabled.
        extra_headers: Extra HTTP headers forwarded to the provider.
        **kwargs: Additional arguments passed through to LiteLlm (e.g. fallbacks).

    Returns:
        A configured LiteLlm instance.

    """
    # CF token is the baseline; agent-supplied headers take precedence.
    merged_headers: dict[str, Any] = {
        **settings.litellm_cloudflare_headers,
        **extra_headers,
    }
    kwargs = _apply_llm_timeout_defaults(kwargs)
    kwargs = _apply_litellm_client_settings(kwargs)
    cache_fragment = _litellm_prompt_cache_extra_body(model)
    if settings.THINKING_MODE_ENABLED and settings.THINKING_LITELLM_ENABLED:
        thinking_body: dict[str, Any] = {
            "thinking": {
                "type": "enabled",
                "budget_tokens": settings.THINKING_BUDGET_TOKENS,
            }
        }
        thinking_body = (
            _merge_extra_body(thinking_body, cache_fragment) or thinking_body
        )
        return LiteLlm(
            model=model,
            temperature=1,  # required by Anthropic for extended thinking
            extra_headers=merged_headers,
            extra_body=thinking_body,
            **kwargs,
        )
    merged_kwargs = dict(kwargs)
    if cache_fragment:
        merged_kwargs["extra_body"] = _merge_extra_body(
            merged_kwargs.get("extra_body")
            if isinstance(merged_kwargs.get("extra_body"), dict)
            else None,
            cache_fragment,
        )
    return LiteLlm(
        model=model,
        temperature=temperature,
        extra_headers=merged_headers,
        **merged_kwargs,
    )


def build_anthropic_model(
    model: str,
    max_tokens: int,
    extra_headers: dict[str, Any] | None,
    temperature: float = 0.0,
    max_retries: int = 5,  # noqa: ARG001 — kept for call-site compatibility
    thinking_budget_tokens: int | None = None,
) -> LiteLlm:
    """Build a LiteLlm model for Claude agents via ``OPENAI_BASE_URL``.

    Bare model ids (no ``/``) are auto-prefixed with ``openai/`` for the
    OpenAI-compatible LiteLLM proxy.

    Args:
        model: Model identifier (e.g. ``"claude-sonnet-5"`` or
            ``"openai/claude-sonnet-5"``).
        max_tokens: Maximum tokens in the model response.
        extra_headers: Additional HTTP headers forwarded to the provider.
        temperature: Sampling temperature.  Ignored when extended thinking
            is enabled (Anthropic requires ``temperature=1`` in that case).
        max_retries: Unused (LiteLLM retries are configured on the proxy);
            retained so existing call sites keep working.
        thinking_budget_tokens: Enable extended thinking with this token
            budget.  ``None`` (default) disables thinking.

    Returns:
        A configured ``LiteLlm`` instance.

    """
    litellm_model = model if "/" in model else f"openai/{model}"

    # Context-window fallback was previously only wired into
    # ``build_litellm_model``, so every agent built through this function (the
    # majority, including spec_coder_agent) had no fallback at all when a prompt
    # overflowed. It only fires when LiteLLM classifies the error as
    # ContextWindowExceededError — which the gateway's generic 400 defeats — so
    # treat it as a backstop, not the guard. The real guard is the pre-flight
    # budget in ``src.config.context_budget``.
    additional_kwargs: dict[str, Any] = {
        "max_tokens": max_tokens,
        **settings.litellm_context_fallback_extra,
    }

    if thinking_budget_tokens:
        additional_kwargs["extra_body"] = {
            "thinking": {"type": "enabled", "budget_tokens": thinking_budget_tokens}
        }

    cache_fragment = _litellm_prompt_cache_extra_body(model)
    if cache_fragment:
        additional_kwargs["extra_body"] = _merge_extra_body(
            additional_kwargs.get("extra_body")
            if isinstance(additional_kwargs.get("extra_body"), dict)
            else None,
            cache_fragment,
        )

    merged_headers: dict[str, Any] = {
        **settings.litellm_cloudflare_headers,
        **(extra_headers or {}),
    }
    additional_kwargs = _apply_llm_timeout_defaults(additional_kwargs)
    additional_kwargs = _apply_litellm_client_settings(
        additional_kwargs,
        api_base=settings.OPENAI_BASE_URL,
    )
    return LiteLlm(
        model=litellm_model,
        # Anthropic requires temperature=1 when extended thinking is enabled.
        temperature=1 if thinking_budget_tokens else temperature,
        extra_headers=merged_headers,
        **additional_kwargs,
    )
