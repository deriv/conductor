"""Build Slack-native card blocks for deferred post after the text reply."""

from __future__ import annotations

import json
import uuid as _uuid
from typing import Any
from urllib.parse import urlparse

from src.logging import get_logger

logger = get_logger(__name__)

# Slack card-block field caps
# (docs.slack.dev/reference/block-kit/blocks/card-block).
_TITLE_MAX = 150
_SUBTITLE_MAX = 150
_BODY_MAX = 200
_SUBTEXT_MAX = 200
_BUTTON_TEXT_MAX = 75
_BUTTON_VALUE_MAX = 2000
_MAX_BUTTONS = 3
_IMAGE_URL_MAX = 3000
_ALT_TEXT_MAX = 2000

# Existing ``app.action(...)`` ids. Unknown ids are refused so a card cannot
# invent a handler that does not exist.
ALLOWED_CARD_ACTION_IDS: frozenset[str] = frozenset(
    {
        "stop_cron_job",
        "orchestrator_confirm",
        "orchestrator_cancel",
        "access_request_approve",
        "access_request_deny",
        "access_request_grant",
    }
)

_DANGER_ACTION_IDS = frozenset(
    {
        "stop_cron_job",
        "orchestrator_cancel",
        "access_request_deny",
    }
)
_PRIMARY_ACTION_IDS = frozenset(
    {
        "orchestrator_confirm",
        "access_request_approve",
        "access_request_grant",
    }
)
_SESSION_ACTION_IDS = frozenset({"orchestrator_confirm", "orchestrator_cancel"})

_ALLOWED_STYLES = frozenset({"primary", "danger"})


def _clip(text: str, max_len: int) -> str:
    return (text or "").strip()[:max_len]


def _is_public_http_url(url: str) -> bool:
    """Reject non-http(s) and obviously private hosts. No network call."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
        return False
    labels = host.split(".")
    if len(labels) == 4 and all(part.isdigit() for part in labels):
        a, b = int(labels[0]), int(labels[1])
        if a in {10, 127} or (a == 192 and b == 168) or (a == 169 and b == 254):
            return False
        if a == 172 and 16 <= b <= 31:
            return False
    return True


def _mrkdwn(text: str, max_len: int) -> dict[str, Any] | None:
    clipped = _clip(text, max_len)
    if not clipped:
        return None
    return {"type": "mrkdwn", "text": clipped, "verbatim": False}


def _image_element(url: str, alt_text: str) -> dict[str, Any] | None:
    cleaned = (url or "").strip()
    if not cleaned or len(cleaned) > _IMAGE_URL_MAX or not _is_public_http_url(cleaned):
        return None
    return {
        "type": "image",
        "image_url": cleaned,
        "alt_text": _clip(alt_text, _ALT_TEXT_MAX) or "Image",
    }


def _confirm_dialog(title: str, body: str) -> dict[str, Any]:
    return {
        "title": {
            "type": "plain_text",
            "text": _clip(title, 100) or "Are you sure?",
        },
        "text": {
            "type": "plain_text",
            "text": _clip(body, 300) or "This cannot be undone.",
        },
        "confirm": {"type": "plain_text", "text": "Yes"},
        "deny": {"type": "plain_text", "text": "No"},
    }


def _button_value(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, dict | list):
        serialised = json.dumps(raw, separators=(",", ":"))
    else:
        serialised = str(raw)
    return serialised[:_BUTTON_VALUE_MAX]


def _build_button(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    text = _clip(str(raw.get("text") or ""), _BUTTON_TEXT_MAX)
    if not text:
        return None

    url = str(raw.get("url") or "").strip()
    action_id = str(raw.get("action") or raw.get("action_id") or "").strip()
    style = str(raw.get("style") or "").strip()
    confirm_flag = raw.get("confirm")

    button: dict[str, Any] = {
        "type": "button",
        "text": {"type": "plain_text", "text": text, "emoji": False},
    }

    if url:
        if not _is_public_http_url(url) or len(url) > _IMAGE_URL_MAX:
            logger.warning("card.button.invalid_url", url=url[:80])
            return None
        button["url"] = url
        if style in _ALLOWED_STYLES:
            button["style"] = style
        return button

    if action_id not in ALLOWED_CARD_ACTION_IDS:
        logger.warning("card.button.unknown_action", action_id=action_id)
        return None
    button["action_id"] = action_id
    raw_value = raw.get("value")
    if action_id.startswith("access_request_"):
        if (
            isinstance(raw_value, str)
            and raw_value.strip()
            and not raw_value.strip().startswith("{")
        ):
            raw_value = {"request_id": raw_value.strip()}
        elif isinstance(raw_value, dict) and "request_id" not in raw_value:
            logger.warning("card.button.missing_request_id", action_id=action_id)
            return None
    if action_id == "stop_cron_job" and isinstance(raw_value, dict):
        raw_value = raw_value.get("job_id") or raw_value.get("value") or ""
    value = _button_value(raw_value)
    if action_id == "stop_cron_job" and not value:
        logger.warning("card.button.missing_job_id")
        return None
    if action_id.startswith("access_request_") and not value:
        logger.warning("card.button.missing_request_id", action_id=action_id)
        return None
    if value:
        button["value"] = value

    if style in _ALLOWED_STYLES:
        button["style"] = style
    elif action_id in _DANGER_ACTION_IDS:
        button["style"] = "danger"
    elif action_id in _PRIMARY_ACTION_IDS:
        button["style"] = "primary"

    use_confirm = confirm_flag is True or (
        confirm_flag is not False and action_id in _DANGER_ACTION_IDS
    )
    if use_confirm:
        button["confirm"] = _confirm_dialog(
            "Are you sure?",
            f'Clicking "{text}" cannot be undone.',
        )
    return button


def hydrate_card_actions(
    block: dict[str, Any],
    *,
    channel_id: str = "",
    thread_ts: str = "",
) -> dict[str, Any]:
    """Fill session-scoped button values that the agent cannot know at call time."""
    actions = block.get("actions")
    if not isinstance(actions, list):
        return block
    hydrated: list[dict[str, Any]] = []
    for button in actions:
        if not isinstance(button, dict):
            continue
        btn = dict(button)
        action_id = str(btn.get("action_id") or "")
        if action_id in _SESSION_ACTION_IDS and (channel_id or thread_ts):
            raw = btn.get("value") or "{}"
            try:
                meta = json.loads(raw) if isinstance(raw, str) else {}
            except (json.JSONDecodeError, TypeError):
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            if channel_id:
                meta.setdefault("channel_id", channel_id)
            if thread_ts:
                meta.setdefault("thread_ts", thread_ts)
            if action_id == "orchestrator_confirm":
                meta.setdefault("decision", "confirm")
            else:
                meta.setdefault("decision", "cancel")
            btn["value"] = json.dumps(meta, separators=(",", ":"))[:_BUTTON_VALUE_MAX]
        hydrated.append(btn)
    block["actions"] = hydrated
    return block


def is_valid_card_block(block: Any) -> bool:
    """True when *block* is a card Slack will accept and we are willing to post."""
    if not isinstance(block, dict) or block.get("type") != "card":
        return False
    has_required = any(
        block.get(field) for field in ("hero_image", "title", "actions", "body")
    )
    if not has_required:
        return False
    actions = block.get("actions")
    if actions is None:
        return True
    if not isinstance(actions, list) or len(actions) > _MAX_BUTTONS:
        return False
    for button in actions:
        if not isinstance(button, dict) or button.get("type") != "button":
            return False
        if button.get("url"):
            if not _is_public_http_url(str(button["url"])):
                return False
            continue
        action_id = str(button.get("action_id") or "")
        if action_id not in ALLOWED_CARD_ACTION_IDS:
            return False
    return True


def build_slack_card_block(
    *,
    title: str = "",
    body: str = "",
    subtitle: str = "",
    subtext: str = "",
    hero_image_url: str = "",
    icon_image_url: str = "",
    buttons: list[Any] | None = None,
    channel_id: str = "",
    thread_ts: str = "",
) -> dict[str, Any] | None:
    """Build a Slack ``card`` block, or ``None`` if it cannot be posted."""
    block: dict[str, Any] = {"type": "card"}
    title_obj = _mrkdwn(title, _TITLE_MAX)
    if title_obj:
        block["title"] = title_obj
    subtitle_obj = _mrkdwn(subtitle, _SUBTITLE_MAX)
    if subtitle_obj:
        block["subtitle"] = subtitle_obj
    body_obj = _mrkdwn(body, _BODY_MAX)
    if body_obj:
        block["body"] = body_obj
    subtext_obj = _mrkdwn(subtext, _SUBTEXT_MAX)
    if subtext_obj:
        block["subtext"] = subtext_obj

    hero = _image_element(hero_image_url, title or "Hero image")
    if hero:
        block["hero_image"] = hero
    icon = _image_element(icon_image_url, title or "Icon")
    if icon:
        block["icon"] = icon

    built_buttons: list[dict[str, Any]] = []
    for raw in (buttons or [])[:_MAX_BUTTONS]:
        button = _build_button(raw)
        if button:
            built_buttons.append(button)
    if built_buttons:
        block["actions"] = built_buttons

    if not is_valid_card_block(block):
        return None
    return hydrate_card_actions(block, channel_id=channel_id, thread_ts=thread_ts)


def generate_and_send_card(
    title: str = "",
    body: str = "",
    subtitle: str = "",
    subtext: str = "",
    hero_image_url: str = "",
    icon_image_url: str = "",
    buttons: list[dict[str, Any]] | None = None,
    channel_id: str = "",
    thread_ts: str | None = None,
) -> dict[str, Any]:
    """Post a native Slack card after the text reply.

    **DEFAULT IS TEXT — NOT a card.** Call this only when there is a compact
    summary or call-to-action that belongs on a card (title + short body +
    up to 3 buttons). Do not wrap every reply in a card.

    Use a card when you have a destination or a decision:
    - Result summary with links (Open PR, View report, Open Jira)
    - Access-request Approve / Deny / Grant (existing handlers)
    - Confirm / Cancel when you asked the user to proceed
    - Stop cron (running job)

    Do **not** use a card for:
    - Regenerating / retrying a run — the user can type in the thread
    - Feedback — Slack already posts thumbs-up/down after the reply
    - Long content — body is capped at 200 characters; keep the full answer
      in the streamed text reply

    Buttons (max 3). Each item is a dict:
    - URL button: ``{"text": "Open PR", "url": "https://...", "style": "primary"}``
    - Action button: ``{"text": "Approve", "action": "access_request_approve",
      "value": "<request_id>"}``. ``action`` must be one of:
      ``stop_cron_job``, ``orchestrator_confirm``,
      ``orchestrator_cancel``, ``access_request_approve``,
      ``access_request_deny``, ``access_request_grant``.
      ``stop_cron_job`` requires ``value`` = job id.
      Access-request actions require ``value`` = request id.

    ``channel_id`` and ``thread_ts`` are resolved from the Slack session —
    leave them empty.

    Args:
        title: Card title (150 chars max, mrkdwn).
        body: Card body (200 chars max).
        subtitle: Subtitle next to the title (150 chars max).
        subtext: Small text below the body (200 chars max).
        hero_image_url: Public http(s) image URL for the hero.
        icon_image_url: Public http(s) image URL for the small icon.
        buttons: Up to 3 URL or existing-action buttons.
        channel_id: Leave empty to auto-resolve.
        thread_ts: Leave empty to auto-resolve.

    Returns:
        A dict with ``result`` text for the model and ``_pending_card_block``
        for the Slack event handler to post after the text reply.

    """
    resolved_channel = channel_id
    resolved_thread_ts = thread_ts or ""
    if not resolved_channel or not resolved_thread_ts:
        try:
            from slack_orchestrator.callbacks import (  # noqa: PLC0415
                get_channel_id_from_context,
                get_thread_id_from_context,
            )

            if not resolved_channel:
                resolved_channel = get_channel_id_from_context() or ""
            if not resolved_thread_ts:
                resolved_thread_ts = get_thread_id_from_context() or ""
        except ImportError:
            pass

    block = build_slack_card_block(
        title=title,
        body=body,
        subtitle=subtitle,
        subtext=subtext,
        hero_image_url=hero_image_url,
        icon_image_url=icon_image_url,
        buttons=buttons,
        channel_id=resolved_channel,
        thread_ts=resolved_thread_ts,
    )
    if block is None:
        logger.warning("card.validate.error", reason="invalid_or_empty_card")
        return {
            "result": (
                "Error: card was empty or invalid. Provide at least a title, "
                "body, hero image, or button, and use only URL buttons or "
                "known action ids."
            )
        }

    card_id = str(_uuid.uuid4())
    display_title = _clip(title, _TITLE_MAX) or "Card"
    logger.info("card.native.block", card_id=card_id, title=display_title)
    return {
        "result": (
            f"Card '{display_title}' generated (card_id={card_id}). "
            "It will be posted to Slack as a native card after this turn "
            "completes."
        ),
        "_pending_card_id": card_id,
        "_pending_card_title": display_title,
        "_pending_card_block": block,
    }
