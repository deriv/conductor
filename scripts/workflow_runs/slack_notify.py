"""DM the triggering user when a builder pipeline stage changes status.

Advisory: missing token, unknown Slack user, or API errors are logged and
swallowed so a notification miss cannot fail the workflow.
"""

from __future__ import annotations

import json
import os
import re
from typing import TYPE_CHECKING
from urllib import error, request

from src.logging import get_logger

if TYPE_CHECKING:
    from scripts.workflow_runs.recorder import LifecycleEvent

logger = get_logger(__name__)

_TERMINAL = frozenset({"completed", "failed", "skipped", "cancelled"})
_NOTIFY_STAGES = frozenset({"issue_to_spec", "spec_to_pr", "verifier"})
_STAGE_TITLES = {
    "issue_to_spec": "Issue to Spec",
    "spec_to_pr": "Spec to PR",
    "verifier": "Verifier",
    "quality_check": "Verifier",
}
_MACHINE_ACTORS = frozenset({"github-actions", "conductor-bot", "dependabot"})
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DASHBOARD_ORIGIN = "https://your-conductor-instance"


def is_machine_actor(actor: str | None) -> bool:
    if not actor:
        return True
    text = actor.strip()
    if not text:
        return True
    if "@" in text:
        return False
    lower = text.lower()
    return lower in _MACHINE_ACTORS or lower.endswith("[bot]") or lower.endswith("-bot")


def should_notify(event: LifecycleEvent) -> bool:
    # "unknown" means the recorder could not determine an outcome — never DM.
    if event.status == "unknown":
        return False
    if event.stage in _NOTIFY_STAGES:
        return True
    if event.stage != "quality_check":
        return False
    if event.dispatch_inputs.get("mode") == "verify":
        return True
    # An explore check only DMs when a person kicked it off (dashboard or
    # workflow dispatch); machine-run sweeps stay quiet.
    return not is_machine_actor(event.created_by)


def notify_workflow_finished(event: LifecycleEvent) -> bool:
    """Open a Slack DM to the user who started the run. Never raises."""
    try:
        if not should_notify(event):
            return False
        token = (os.getenv("SLACK_BOT_TOKEN") or "").strip()
        if not token:
            logger.info(
                "builder_workflow_slack_notify_skipped",
                reason="missing_slack_bot_token",
            )
            return False
        actor = (event.created_by or os.getenv("GITHUB_ACTOR") or "").strip()
        if is_machine_actor(actor):
            logger.info(
                "builder_workflow_slack_notify_skipped",
                reason="machine_actor",
            )
            return False
        slack_user_id = _resolve_slack_user_id(token, actor)
        if not slack_user_id:
            logger.info(
                "builder_workflow_slack_notify_skipped",
                reason="slack_user_not_found",
            )
            return False
        channel_id = _open_dm(token, slack_user_id)
        if not channel_id:
            return False
        posted = _post_message(token, channel_id, _message_text(event))
        if posted:
            logger.info(
                "builder_workflow_slack_notify_sent",
                stage=event.stage,
                status=event.status,
            )
        return posted
    except Exception as exc:  # noqa: BLE001 — advisory path must not raise
        logger.warning(
            "builder_workflow_slack_notify_failed",
            error_type=type(exc).__name__,
        )
        return False


def _resolve_slack_user_id(token: str, actor: str) -> str | None:
    email = actor if _EMAIL_RE.match(actor) else _github_public_email(actor)
    if not email:
        return None
    payload = _slack_api(token, "users.lookupByEmail", {"email": email})
    if not payload:
        return None
    user = payload.get("user") or {}
    user_id = user.get("id")
    return user_id if isinstance(user_id, str) and user_id else None


def _github_public_email(login: str) -> str | None:
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", login):
        return None
    token = (
        os.getenv("GH_TOKEN")
        or os.getenv("GITHUB_TOKEN")
        or os.getenv("CORE_GITHUB_TOKEN")
        or ""
    ).strip()
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "conductor-builder-notify",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = request.Request(
        f"https://api.github.com/users/{login}",
        headers=headers,
        method="GET",
    )
    try:
        with request.urlopen(req, timeout=10) as resp:  # nosec B310
            body = json.loads(resp.read().decode("utf-8"))
    except (error.URLError, error.HTTPError, json.JSONDecodeError, TimeoutError):
        return None
    email = body.get("email") if isinstance(body, dict) else None
    if isinstance(email, str) and _EMAIL_RE.match(email.strip()):
        return email.strip()
    return None


def _open_dm(token: str, slack_user_id: str) -> str | None:
    payload = _slack_api(token, "conversations.open", {"users": slack_user_id})
    if not payload:
        return None
    channel = payload.get("channel") or {}
    channel_id = channel.get("id")
    return channel_id if isinstance(channel_id, str) and channel_id else None


def _post_message(token: str, channel_id: str, text: str) -> bool:
    payload = _slack_api(
        token,
        "chat.postMessage",
        {"channel": channel_id, "text": text, "unfurl_links": False},
    )
    return bool(payload)


def _slack_api(token: str, method: str, body: dict[str, object]) -> dict | None:
    req = request.Request(
        f"https://slack.com/api/{method}",
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        },
    )
    try:
        with request.urlopen(req, timeout=10) as resp:  # nosec B310
            payload = json.loads(resp.read().decode("utf-8"))
    except (error.URLError, error.HTTPError, json.JSONDecodeError, TimeoutError) as exc:
        logger.warning(
            "builder_workflow_slack_api_error",
            method=method,
            error_type=type(exc).__name__,
        )
        return None
    if not isinstance(payload, dict) or not payload.get("ok"):
        logger.warning(
            "builder_workflow_slack_api_rejected",
            method=method,
            error=str(
                (payload or {}).get("error") if isinstance(payload, dict) else ""
            ),
        )
        return None
    return payload


def _stage_title(event: LifecycleEvent) -> str:
    # The quality_check row mirrors the verifier only in verify mode; an
    # explore check should not be labelled "Verifier" in the DM.
    if event.stage == "quality_check" and event.dispatch_inputs.get("mode") != "verify":
        return "Quality Check"
    return _STAGE_TITLES.get(event.stage, event.stage.replace("_", " ").title())


def _message_text(event: LifecycleEvent) -> str:
    title = _stage_title(event)
    verb = "finished" if event.status in _TERMINAL else "update"
    lines = [f"*{title}* {verb}: `{event.status}`"]
    if event.source_issue_number >= 1:
        issue_url = (
            event.source_issue_url
            or f"https://github.com/{event.repository}/issues/{event.source_issue_number}"
        )
        lines.append(f"<{issue_url}|{event.repository}#{event.source_issue_number}>")
    else:
        # Explore checks can run without a source issue; link the target instead.
        lines.append(event.repository)
        target = event.dispatch_inputs.get("url")
        if target:
            lines.append(f"Target: {target}")
    if event.spec_pr_url:
        lines.append(f"Spec PR: {event.spec_pr_url}")
    if event.implementation_pr_url:
        lines.append(f"Implementation PR: {event.implementation_pr_url}")
    if event.github_run_url:
        lines.append(f"Workflow run: {event.github_run_url}")
    if event.error_summary:
        lines.append(f"Detail: {event.error_summary}")
    owner, _, repo = event.repository.partition("/")
    if owner and repo and event.source_issue_number >= 1:
        dash = (
            f"{_DASHBOARD_ORIGIN}/builder/{owner}/{repo}/issues/"
            f"{event.source_issue_number}"
        )
        if event.pipeline_run_id:
            dash = f"{dash}?highlight={event.pipeline_run_id}"
        lines.append(f"<{dash}|Open in Builder>")
    return "\n".join(lines)
