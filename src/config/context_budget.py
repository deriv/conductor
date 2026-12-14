"""Input-token budget arithmetic for the context-overflow guard.

Separates two numbers that were previously conflated into one setting:

* **The model's context window** — a hard provider limit.  Exceeding it earns a
  ``400`` that no retry can fix.
* **The summarization trigger** — the point at which we compress history.  This
  must sit *below* the window with room for the tool-declaration block and the
  reserved output tokens, or overflow is guaranteed regardless of how well
  summarization works.

The failure this module exists to prevent: ``spec_coder_agent`` ran with
``max_context_tokens=1_000_000`` (the trigger) against a model whose window is
also 1,000,000, while reserving ``max_tokens=128_000`` for output.  Prompt
tokens climbed 992,341 → 995,670 → 996,805 → 998,149 across four calls and the
fifth was rejected.  No value of the trigger could have avoided that, because
``trigger + tools + output_reservation`` exceeded the window by construction.
"""

from __future__ import annotations

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)

# Provider context windows, keyed by the bare model id (no ``openai/`` prefix).
# These are hard limits: input + reserved output must fit inside them.
#
# Keep this table conservative.  A window listed too large silently reintroduces
# the exact 400 this module prevents; a window listed too small only costs some
# extra summarization.  Overridable per-deployment via the
# ``MODEL_CONTEXT_WINDOWS`` setting for models added after this release.
_MODEL_CONTEXT_WINDOWS: dict[str, int] = {
    # LiteLLM's internal coding alias routes to a 1M-context model. Without an
    # explicit entry, the conservative 200k fallback plus reviewers' 128k
    # output reservation leaves only a 36k effective input budget and causes
    # context summarization on nearly every tool call.
    "code-junkie": 1_000_000,
    "claude-sonnet-5": 1_000_000,
    "claude-opus-5": 200_000,
    # Spec and Bughunt reserve Opus 4.8's 128k maximum response and are
    # configured for long-running 600k-token investigations. Treating this
    # 1M-window model as an unknown 200k model leaves only 40k prompt tokens
    # after output reservation and safety margin, causing a summarize/trim
    # loop on every model call.
    "claude-opus-4-8": 1_000_000,
    "claude-haiku-4-5": 200_000,
    # xAI Grok — 500k context. Keep both gateway aliases: deployments may
    # resolve the configured 4.6 alias to 4.5 before this guard runs.
    "grok-4.5": 500_000,
    "grok-4.6": 500_000,
    "gemini-3.1-flash-lite": 1_000_000,
    "gemini-2.5-pro": 1_000_000,
}

# Applied when a model is not in the table and no override is configured.
# Deliberately the smallest window any model we route to has, so an unknown
# model degrades to extra summarization rather than a hard rejection.
_FALLBACK_CONTEXT_WINDOW = 200_000


def normalize_model_id(model: str | None) -> str:
    """Strip LiteLLM/provider routing prefixes from *model*.

    ``"openai/claude-sonnet-5"`` → ``"claude-sonnet-5"``.  Requests reach the
    proxy prefixed, but the window table is keyed by bare id.
    """
    if not model:
        return ""
    return model.rsplit("/", 1)[-1].strip()


def _grok_short_context_prompt_cap(model: str | None) -> int | None:
    """Exclusive prompt cap so Grok stays off xAI's whole-request 2x band.

    Grok 4.5/4.6 (and current Grok long-context SKUs) double input, cache, and
    output for the *entire* request once prompt tokens reach 200k.  That is a
    billing cliff, not a window: the 500k window still accepts the call.

    ``GROK_SHORT_CONTEXT_MAX_PROMPT_TOKENS=0`` disables the cap.  Otherwise the
    hard wall is ``threshold - 1`` so a last-resort send at the wall is still
    billed at the cheap card.
    """
    if not normalize_model_id(model).lower().startswith("grok-"):
        return None
    threshold = max(0, int(settings.GROK_SHORT_CONTEXT_MAX_PROMPT_TOKENS))
    if threshold <= 0:
        return None
    return threshold - 1


def resolve_model_context_window(model: str | None) -> int:
    """Return the hard context window for *model* in tokens.

    Deployment overrides in ``settings.MODEL_CONTEXT_WINDOWS`` win over the
    built-in table so a newly released model does not require a code change.
    """
    model_id = normalize_model_id(model)
    overrides = settings.MODEL_CONTEXT_WINDOWS or {}
    if model_id in overrides:
        return int(overrides[model_id])
    if model_id in _MODEL_CONTEXT_WINDOWS:
        return _MODEL_CONTEXT_WINDOWS[model_id]
    logger.warning(
        "context_budget_unknown_model_window",
        model=model_id or "<unset>",
        fallback_window=_FALLBACK_CONTEXT_WINDOW,
        hint=(
            "Add the model to _MODEL_CONTEXT_WINDOWS or the MODEL_CONTEXT_WINDOWS "
            "setting; until then the smallest known window is assumed."
        ),
    )
    return _FALLBACK_CONTEXT_WINDOW


def resolve_input_token_ceiling(
    model: str | None,
    max_output_tokens: int,
) -> int:
    """Return the largest prompt we may send to *model* and still be accepted.

    ``window - reserved_output - safety_margin``, then Grok's short-context
    price cap when the model is Grok.  The output reservation is subtracted
    because providers bill the *sum* against the window: a 1M-window model
    asked to reserve 128k of output accepts at most ~872k of prompt.

    The safety margin absorbs the residual gap between our tokenizer estimate
    (tiktoken + a 1.2x factor) and the provider's true count, plus request
    framing we never see (cache-control blocks, tool-choice, system wrappers).
    """
    window = resolve_model_context_window(model)
    margin = max(0, settings.CONTEXT_BUDGET_SAFETY_MARGIN_TOKENS)
    ceiling = window - max(0, max_output_tokens) - margin
    if ceiling <= 0:
        # Pathological config (reservation alone exceeds the window).  Fall back
        # to half the window so the guard still bounds something rather than
        # letting every request through on a non-positive limit.
        logger.error(
            "context_budget_output_reservation_exceeds_window",
            model=normalize_model_id(model),
            window=window,
            max_output_tokens=max_output_tokens,
            safety_margin=margin,
        )
        ceiling = window // 2
    grok_cap = _grok_short_context_prompt_cap(model)
    if grok_cap is not None:
        ceiling = min(ceiling, grok_cap)
    return ceiling


def resolve_hard_input_ceiling(
    max_context_tokens: int,
    model: str | None,
    max_output_tokens: int,
) -> int:
    """Return the absolute maximum prompt for this agent/model pairing.

    The stricter of the agent's configured ``max_context_tokens`` and what the
    provider will actually accept.  Taking the minimum is what makes overflow
    unreachable by configuration: an agent can no longer be pointed at a limit
    above its model's window.

    This is the wall.  ``context_manager`` compares against it when deciding
    whether to short-circuit rather than send a request it knows will 400.
    """
    ceiling = resolve_input_token_ceiling(model, max_output_tokens)
    configured = max(0, max_context_tokens)
    if configured == 0:
        return ceiling
    return min(configured, ceiling)


def resolve_effective_limit(
    max_context_tokens: int,
    model: str | None,
    max_output_tokens: int,
) -> int:
    """Return the prompt-token limit that triggers summarization.

    90% of the hard ceiling, preserving ``context_manager``'s existing 10%
    headroom convention — but measured against the *real* wall from
    ``resolve_hard_input_ceiling`` rather than against a configured number that
    may exceed what the model accepts.
    """
    return int(
        resolve_hard_input_ceiling(max_context_tokens, model, max_output_tokens) * 0.9
    )
