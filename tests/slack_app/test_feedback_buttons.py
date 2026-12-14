"""Tests for agent-response feedback buttons.

Covers:
- SlackMessageService.send_feedback_buttons block shape (context_actions)
- SlackStreamingSession.reply_ts property
- Feedback action handler: logging, Slack message update, rating extraction
- Feedback action handler: persistence via ADKClient.submit_feedback
- ADKClient.stamp_reply / submit_feedback HTTP calls
- SupabaseSessionService.stamp_slack_reply / update_message_feedback
- /internal/slack/reply-stamp and /internal/slack/feedback routes
- CronJobRunner._post_feedback_buttons block shape + identity metadata
- CronJobRunner._finalise_stream posts feedback after the final reply
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# ---------------------------------------------------------------------------
# SlackMessageService.send_feedback_buttons
# ---------------------------------------------------------------------------


def _make_slack_client() -> MagicMock:
    client = MagicMock()
    client.chat_postMessage = MagicMock(return_value={"ts": "1234.0000", "ok": True})
    client.chat_update = MagicMock(return_value={"ok": True})
    return client


def _make_message_service(slack_client: MagicMock):
    from slack_app.services.message_service import SlackMessageService

    svc = SlackMessageService(client=slack_client)
    # Avoid real HTTP connections
    svc._http_client = MagicMock()
    return svc


class TestSendFeedbackButtons:
    """Unit tests for SlackMessageService.send_feedback_buttons."""

    def test_returns_message_ts_on_success(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        ts = svc.send_feedback_buttons("C123", "1111.0000")
        assert ts == "1234.0000"
        client.chat_postMessage.assert_called_once()

    def test_posts_to_correct_channel_and_thread(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        svc.send_feedback_buttons("C999", "9999.0000", metadata={"user_id": "U1"})
        kwargs = client.chat_postMessage.call_args.kwargs
        assert kwargs["channel"] == "C999"
        assert kwargs["thread_ts"] == "9999.0000"

    def test_block_type_is_context_actions(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        svc.send_feedback_buttons("C123", "1111.0000")
        blocks = client.chat_postMessage.call_args.kwargs["blocks"]
        assert any(b.get("type") == "context_actions" for b in blocks), (
            f"Expected context_actions block, got: {[b.get('type') for b in blocks]}"
        )

    def test_element_is_feedback_buttons(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        svc.send_feedback_buttons("C123", "1111.0000")
        blocks = client.chat_postMessage.call_args.kwargs["blocks"]
        ctx_block = next(b for b in blocks if b.get("type") == "context_actions")
        el = ctx_block["elements"][0]
        assert el["type"] == "feedback_buttons"
        assert el["action_id"] == "feedback"

    def test_positive_button_value_contains_positive_rating(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        svc.send_feedback_buttons(
            "C123", "1111.0000", metadata={"thread_ts": "1111.0000"}
        )
        blocks = client.chat_postMessage.call_args.kwargs["blocks"]
        el = next(b for b in blocks if b.get("type") == "context_actions")["elements"][
            0
        ]
        positive_meta = json.loads(el["positive_button"]["value"])
        assert positive_meta.get("rating") == "positive"

    def test_negative_button_value_contains_negative_rating(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        svc.send_feedback_buttons(
            "C123", "1111.0000", metadata={"thread_ts": "1111.0000"}
        )
        blocks = client.chat_postMessage.call_args.kwargs["blocks"]
        el = next(b for b in blocks if b.get("type") == "context_actions")["elements"][
            0
        ]
        negative_meta = json.loads(el["negative_button"]["value"])
        assert negative_meta.get("rating") == "negative"

    def test_button_text_labels(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        svc.send_feedback_buttons("C123", "1111.0000")
        blocks = client.chat_postMessage.call_args.kwargs["blocks"]
        el = next(b for b in blocks if b.get("type") == "context_actions")["elements"][
            0
        ]
        assert el["positive_button"]["text"]["text"] == "Good Response"
        assert el["negative_button"]["text"]["text"] == "Bad Response"

    def test_returns_none_on_api_error(self) -> None:
        client = _make_slack_client()
        client.chat_postMessage.side_effect = Exception("API error")
        svc = _make_message_service(client)
        result = svc.send_feedback_buttons("C123", "1111.0000")
        assert result is None


# ---------------------------------------------------------------------------
# handle_feedback action handler
# ---------------------------------------------------------------------------


def _patched_feedback(body: dict) -> tuple[MagicMock, MagicMock, MagicMock]:
    """Call handle_feedback with patched deps.

    Returns ``(ack_mock, update_message_mock, submit_feedback_mock)``.
    """
    from slack_app.listeners.actions.feedback import handle_feedback

    ack = MagicMock()
    update_mock = MagicMock()
    submit_mock = MagicMock(return_value=True)
    with patch("slack_app.listeners.actions.feedback.get_deps") as mock_deps:
        deps = mock_deps.return_value
        deps.handler.message_service.update_message = update_mock
        deps.handler.adk_client.submit_feedback = submit_mock
        handle_feedback(ack=ack, body=body)
    return ack, update_mock, submit_mock


class TestHandleFeedbackAction:
    """Unit tests for the feedback action listener."""

    def _make_body(
        self,
        rating: str = "positive",
        channel_id: str = "C123",
        thread_ts: str = "1111.0000",
        message_ts: str = "2222.0000",
        user_id: str = "UUSER",
        reply_ts: str = "",
        app_name: str = "slack_orchestrator",
        session_user_id: str = "thread-C123",
        session_id: str = "",
    ) -> dict:
        meta: dict = {"rating": rating, "channel": channel_id, "thread_ts": thread_ts}
        # Only attach the session identity when a reply_ts is present, mirroring
        # how the bot only stamps/correlates when it has a reply ts.
        if reply_ts:
            meta["reply_ts"] = reply_ts
            meta["app_name"] = app_name
            meta["session_user_id"] = session_user_id
            meta["session_id"] = session_id or thread_ts
        return {
            "actions": [{"action_id": "feedback", "value": json.dumps(meta)}],
            "channel": {"id": channel_id},
            "user": {"id": user_id},
            "message": {"ts": message_ts},
        }

    def test_ack_is_always_called(self) -> None:
        ack, _, _ = _patched_feedback(self._make_body())
        ack.assert_called_once()

    def test_does_not_import_core_brain(self) -> None:
        """The bot handler must NOT import core_brain (not in the bot image)."""
        import slack_app.listeners.actions.feedback as fb

        assert not hasattr(fb, "get_core_brain_listener"), (
            "feedback handler must not import core_brain — it breaks bot startup"
        )

    def test_logs_rating_and_user(self, caplog) -> None:
        from slack_app.listeners.actions.feedback import handle_feedback

        ack = MagicMock()
        body = self._make_body(rating="negative", user_id="UTEST")
        with patch("slack_app.listeners.actions.feedback.get_deps") as mock_deps:
            mock_deps.return_value.handler.message_service.update_message = MagicMock()
            mock_deps.return_value.handler.adk_client.submit_feedback = MagicMock()
            with caplog.at_level("INFO"):
                handle_feedback(ack=ack, body=body)
        assert any("negative" in r.message for r in caplog.records), (
            "Expected rating to be logged"
        )

    def test_updates_message_to_recorded_notice(self) -> None:
        _, update_mock, _ = _patched_feedback(
            self._make_body(channel_id="C999", message_ts="5555.0000")
        )
        update_mock.assert_called_once()
        call_kwargs = update_mock.call_args.kwargs
        assert call_kwargs["channel"] == "C999"
        assert call_kwargs["ts"] == "5555.0000"
        replacement_blocks = call_kwargs.get("blocks", [])
        block_types = [b.get("type") for b in replacement_blocks]
        assert "context_actions" not in block_types, (
            "Replacement should not contain context_actions block"
        )

    def test_no_update_when_message_ts_missing(self) -> None:
        body = {
            "actions": [
                {"action_id": "feedback", "value": json.dumps({"rating": "positive"})}
            ],
            "channel": {"id": "C123"},
            "user": {"id": "U1"},
            "message": {},  # no ts
        }
        _, update_mock, _ = _patched_feedback(body)
        update_mock.assert_not_called()

    def test_graceful_on_empty_actions(self) -> None:
        from slack_app.listeners.actions.feedback import handle_feedback

        ack = MagicMock()
        with patch("slack_app.listeners.actions.feedback.get_deps"):
            handle_feedback(ack=ack, body={"actions": []})
        ack.assert_called_once()

    # ------------------------------------------------------------------
    # Persistence (via the ADK server HTTP endpoint)
    # ------------------------------------------------------------------

    def test_persists_good_rating_via_adk_client(self) -> None:
        """A positive click must call submit_feedback with rating='good'."""
        body = self._make_body(
            rating="positive",
            channel_id="C123",
            thread_ts="1111.0000",
            reply_ts="9999.0000",
            app_name="slack_orchestrator",
            session_user_id="thread-C123",
        )
        _, _, submit_mock = _patched_feedback(body)
        submit_mock.assert_called_once_with(
            app_name="slack_orchestrator",
            user_id="thread-C123",
            session_id="1111.0000",
            reply_ts="9999.0000",
            rating="good",
        )

    def test_persists_bad_rating_via_adk_client(self) -> None:
        """A negative click must call submit_feedback with rating='bad'."""
        body = self._make_body(
            rating="negative",
            channel_id="C123",
            thread_ts="1111.0000",
            reply_ts="8888.0000",
            app_name="slack_orchestrator",
            session_user_id="thread-C123",
        )
        _, _, submit_mock = _patched_feedback(body)
        submit_mock.assert_called_once_with(
            app_name="slack_orchestrator",
            user_id="thread-C123",
            session_id="1111.0000",
            reply_ts="8888.0000",
            rating="bad",
        )

    def test_persists_cron_identity_from_metadata(self) -> None:
        """Cron jobs carry an explicit app_name / session_id distinct from the thread."""
        body = self._make_body(
            rating="positive",
            channel_id="C123",
            thread_ts="1111.0000",
            reply_ts="cron:job1:run9",
            app_name="release_automation_agent",
            session_user_id="cron:job1",
            session_id="cron:job1:run9",
        )
        _, _, submit_mock = _patched_feedback(body)
        submit_mock.assert_called_once_with(
            app_name="release_automation_agent",
            user_id="cron:job1",
            session_id="cron:job1:run9",
            reply_ts="cron:job1:run9",
            rating="good",
        )

    def test_skips_persist_when_no_reply_ts(self) -> None:
        """submit_feedback must not be called when reply_ts/identity is absent."""
        body = self._make_body(rating="positive")  # no reply_ts → no identity
        _, _, submit_mock = _patched_feedback(body)
        submit_mock.assert_not_called()

    def _run_with_deps(self, body: dict):
        """Run handle_feedback, returning the message_service mock for assertions."""
        from slack_app.listeners.actions.feedback import handle_feedback

        ack = MagicMock()
        with patch("slack_app.listeners.actions.feedback.get_deps") as mock_deps:
            msg_svc = mock_deps.return_value.handler.message_service
            msg_svc.update_message = MagicMock()
            msg_svc.send_message = MagicMock()
            mock_deps.return_value.handler.adk_client.submit_feedback = MagicMock()
            handle_feedback(ack=ack, body=body)
        return msg_svc

    def test_negative_feedback_posts_follow_up_tagging_user(self) -> None:
        """A 'bad' rating must post an in-thread message tagging the clicker."""
        body = self._make_body(
            rating="negative",
            channel_id="C123",
            thread_ts="1111.0000",
            user_id="U777",
            reply_ts="9999.0000",
        )
        msg_svc = self._run_with_deps(body)
        msg_svc.send_message.assert_called_once()
        kwargs = msg_svc.send_message.call_args.kwargs
        assert kwargs["channel"] == "C123"
        assert kwargs["thread_ts"] == "1111.0000"
        assert "<@U777>" in kwargs["text"]

    def test_positive_feedback_posts_thank_you_tagging_user(self) -> None:
        """A 'good' rating must post an in-thread thank-you tagging the clicker."""
        body = self._make_body(
            rating="positive",
            channel_id="C123",
            thread_ts="1111.0000",
            user_id="U777",
            reply_ts="9999.0000",
        )
        msg_svc = self._run_with_deps(body)
        msg_svc.send_message.assert_called_once()
        kwargs = msg_svc.send_message.call_args.kwargs
        assert kwargs["channel"] == "C123"
        assert kwargs["thread_ts"] == "1111.0000"
        assert "<@U777>" in kwargs["text"]

    def test_negative_follow_up_skipped_without_user(self) -> None:
        """No follow-up when the clicking user id is unknown."""
        body = {
            "actions": [
                {
                    "action_id": "feedback",
                    "value": json.dumps(
                        {"rating": "negative", "channel": "C123", "thread_ts": "1111.0"}
                    ),
                }
            ],
            "channel": {"id": "C123"},
            "user": {},  # no id → "unknown"
            "message": {"ts": "2222.0"},
        }
        msg_svc = self._run_with_deps(body)
        msg_svc.send_message.assert_not_called()

    def test_persist_failure_does_not_break_handler(self) -> None:
        """A submit_feedback exception must not prevent the ack UI update."""
        from slack_app.listeners.actions.feedback import handle_feedback

        ack = MagicMock()
        update_mock = MagicMock()
        body = self._make_body(rating="positive", reply_ts="7777.0000")
        with patch("slack_app.listeners.actions.feedback.get_deps") as mock_deps:
            deps = mock_deps.return_value
            deps.handler.adk_client.submit_feedback = MagicMock(
                side_effect=Exception("network down")
            )
            deps.handler.message_service.update_message = update_mock
            handle_feedback(ack=ack, body=body)  # must not raise
        update_mock.assert_called_once()


# ---------------------------------------------------------------------------
# CronJobRunner._post_feedback_buttons — block shape
# ---------------------------------------------------------------------------


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

for _apscheduler_mod in [
    "apscheduler",
    "apscheduler.schedulers",
    "apscheduler.schedulers.asyncio",
    "apscheduler.triggers",
    "apscheduler.triggers.cron",
]:
    sys.modules.setdefault(_apscheduler_mod, MagicMock())

from src.cron.runner import CronJobRunner, _SlackCtx  # noqa: E402


def _make_cron_runner(web_client: object = None) -> CronJobRunner:
    runner = CronJobRunner(
        job_store=MagicMock(),
        session_service=MagicMock(),
        agents={},
        slack_web_client=web_client,  # type: ignore[arg-type]
    )
    # The reply stamp is awaited during _finalise_stream.
    runner._session_service.stamp_slack_reply = AsyncMock(return_value=True)
    return runner


def _make_cron_ctx(web_client: object = None) -> _SlackCtx:
    return _SlackCtx(
        channel="C12345678",
        headers={"Authorization": "Bearer xoxb-test"},
        web_client=web_client,  # type: ignore[arg-type]
    )


def _feedback_kwargs() -> dict:
    return {
        "app_name": "release_automation_agent",
        "session_user_id": "cron:job-1",
        "session_id": "cron:job-1:run-1",
        "reply_key": "cron:job-1:run-1:job-1",
    }


@pytest.mark.asyncio
async def test_post_feedback_buttons_block_shape() -> None:
    """_post_feedback_buttons must post a context_actions block with feedback_buttons."""
    web_client = MagicMock()
    web_client.chat_postMessage = MagicMock(return_value={"ts": "1111.0", "ok": True})
    ctx = _make_cron_ctx(web_client=web_client)
    runner = _make_cron_runner(web_client=web_client)

    await runner._post_feedback_buttons(ctx, "1111.0000", "job-1", **_feedback_kwargs())

    web_client.chat_postMessage.assert_called_once()
    blocks = web_client.chat_postMessage.call_args.kwargs["blocks"]
    assert any(b.get("type") == "context_actions" for b in blocks)
    el = next(b for b in blocks if b.get("type") == "context_actions")["elements"][0]
    assert el["type"] == "feedback_buttons"
    assert el["action_id"] == "feedback"


@pytest.mark.asyncio
async def test_post_feedback_buttons_values_contain_ratings() -> None:
    """Each feedback button value must encode the correct rating + identity."""
    web_client = MagicMock()
    web_client.chat_postMessage = MagicMock(return_value={"ts": "1111.0", "ok": True})
    ctx = _make_cron_ctx(web_client=web_client)
    runner = _make_cron_runner(web_client=web_client)

    await runner._post_feedback_buttons(
        ctx, "1111.0000", "job-xyz", **_feedback_kwargs()
    )

    blocks = web_client.chat_postMessage.call_args.kwargs["blocks"]
    el = next(b for b in blocks if b.get("type") == "context_actions")["elements"][0]
    pos = json.loads(el["positive_button"]["value"])
    neg = json.loads(el["negative_button"]["value"])
    assert pos["rating"] == "positive"
    assert neg["rating"] == "negative"
    # Identity needed by the feedback route is embedded in the button value.
    assert pos["app_name"] == "release_automation_agent"
    assert pos["session_user_id"] == "cron:job-1"
    assert pos["session_id"] == "cron:job-1:run-1"
    assert pos["reply_ts"] == "cron:job-1:run-1:job-1"


@pytest.mark.asyncio
async def test_post_feedback_buttons_silently_skips_on_error() -> None:
    """_post_feedback_buttons must not raise when the Slack API fails."""
    web_client = MagicMock()
    web_client.chat_postMessage = MagicMock(side_effect=Exception("slack error"))
    ctx = _make_cron_ctx(web_client=web_client)
    runner = _make_cron_runner(web_client=web_client)
    # Should not raise
    await runner._post_feedback_buttons(
        ctx, "1111.0000", "job-fail", **_feedback_kwargs()
    )


def _make_cron_job():
    from src.cron.models import (
        AgentTurnPayload,
        CronJob,
        CronSchedule,
        DeliveryChannel,
        DeliveryConfig,
        DeliveryMode,
    )

    return CronJob(
        id="test-job-id",
        agentId="release_automation_agent",
        name="Daily Report",
        createdAtMs=1_700_000_000_000,
        updatedAtMs=1_700_000_000_000,
        schedule=CronSchedule(expr="0 9 * * *"),
        payload=AgentTurnPayload(message="run"),
        delivery=DeliveryConfig(
            mode=DeliveryMode.announce,
            channel=DeliveryChannel.slack,
            to="C12345678",
        ),
    )


@pytest.mark.asyncio
async def test_finalise_stream_posts_feedback_after_reply() -> None:
    """_finalise_stream must call chat_postMessage for feedback after the final reply."""
    from slack_app.formatters.plan_builder import PlanBuilder
    from src.cron.runner import _StreamState

    web_client = MagicMock()
    web_client.chat_postMessage = MagicMock(return_value={"ts": "1111.0", "ok": True})
    ctx = _make_cron_ctx(web_client=web_client)
    runner = _make_cron_runner(web_client=web_client)

    job = _make_cron_job()
    plan = PlanBuilder()
    state = _StreamState(all_model_texts=["Final answer."], use_streaming=True)

    await runner._finalise_stream(
        job, ctx, "1234.5678", plan, state, "cron:test-job-id", "cron:test-job-id:run1"
    )

    # At minimum two chat_postMessage calls: one for reply, one for feedback.
    assert web_client.chat_postMessage.call_count >= 2, (
        f"Expected at least 2 chat_postMessage calls (reply + feedback), "
        f"got {web_client.chat_postMessage.call_count}"
    )
    all_blocks: list[dict] = []
    for call in web_client.chat_postMessage.call_args_list:
        all_blocks.extend(call.kwargs.get("blocks", []))
    assert any(b.get("type") == "context_actions" for b in all_blocks), (
        "Expected a context_actions block in one of the chat_postMessage calls"
    )
    # The reply must be stamped so feedback can target the storage_messages row.
    runner._session_service.stamp_slack_reply.assert_awaited_once()


@pytest.mark.asyncio
async def test_finalise_stream_skips_feedback_when_no_model_texts() -> None:
    """_finalise_stream must not post feedback when there are no model texts."""
    from slack_app.formatters.plan_builder import PlanBuilder
    from src.cron.runner import _StreamState

    web_client = MagicMock()
    web_client.chat_postMessage = MagicMock(return_value={"ts": "1111.0", "ok": True})
    ctx = _make_cron_ctx(web_client=web_client)
    runner = _make_cron_runner(web_client=web_client)

    job = _make_cron_job()
    plan = PlanBuilder()
    state = _StreamState(all_model_texts=[], use_streaming=True)  # no model texts

    await runner._finalise_stream(
        job, ctx, "1234.5678", plan, state, "cron:test-job-id", "cron:test-job-id:run1"
    )

    all_blocks: list[dict] = []
    for call in web_client.chat_postMessage.call_args_list:
        all_blocks.extend(call.kwargs.get("blocks", []))
    assert not any(b.get("type") == "context_actions" for b in all_blocks), (
        "Feedback block should not be posted when there are no model texts"
    )
    runner._session_service.stamp_slack_reply.assert_not_awaited()


# ---------------------------------------------------------------------------
# SlackStreamingSession.reply_ts property
# ---------------------------------------------------------------------------


def test_streaming_session_reply_ts_is_none_before_start() -> None:
    """reply_ts must be None when the stream has not yet been started."""
    from slack_app.services.message_service import SlackStreamingSession

    client = _make_slack_client()
    session = SlackStreamingSession(client=client, channel="C1", thread_ts="1111.0")
    assert session.reply_ts is None


def test_streaming_session_reply_ts_set_after_start() -> None:
    """reply_ts must equal the ts returned by chat_startStream."""
    from slack_app.services.message_service import SlackStreamingSession

    client = _make_slack_client()
    client.chat_startStream = MagicMock(return_value={"ts": "5555.0000", "ok": True})
    client.chat_stopStream = MagicMock(return_value={"ok": True})
    session = SlackStreamingSession(client=client, channel="C1", thread_ts="1111.0")
    session.stop(markdown_text="Hello")
    assert session.reply_ts == "5555.0000"


# ---------------------------------------------------------------------------
# SupabaseSessionService.stamp_slack_reply / update_message_feedback
# ---------------------------------------------------------------------------


def _make_session_service():
    from src.session.supabase import SupabaseSessionService

    return SupabaseSessionService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )


class TestSessionServiceFeedback:
    """Unit tests for the storage_messages feedback methods."""

    @pytest.mark.asyncio
    async def test_stamp_slack_reply_stamps_latest_model_row(self) -> None:
        service = _make_session_service()
        select_res = MagicMock(data=[{"timestamp": "2026-06-08T12:00:00+00:00"}])
        update_res = MagicMock(data=[{"slack_message_ts": "9999.0"}])
        with patch(
            "src.session.supabase._execute_with_retry",
            new=AsyncMock(side_effect=[select_res, update_res]),
        ):
            ok = await service.stamp_slack_reply(
                app_name="slack_orchestrator",
                user_id="thread-C1",
                session_id="1111.0",
                slack_message_ts="9999.0",
            )
        assert ok is True

    @pytest.mark.asyncio
    async def test_stamp_slack_reply_returns_false_when_no_candidate(self) -> None:
        service = _make_session_service()
        with patch(
            "src.session.supabase._execute_with_retry",
            new=AsyncMock(return_value=MagicMock(data=[])),
        ):
            ok = await service.stamp_slack_reply(
                app_name="slack_orchestrator",
                user_id="thread-C1",
                session_id="1111.0",
                slack_message_ts="9999.0",
            )
        assert ok is False

    @pytest.mark.asyncio
    async def test_stamp_slack_reply_requires_all_identifiers(self) -> None:
        service = _make_session_service()
        ok = await service.stamp_slack_reply(
            app_name="",
            user_id="thread-C1",
            session_id="1111.0",
            slack_message_ts="9999.0",
        )
        assert ok is False

    @pytest.mark.asyncio
    async def test_update_message_feedback_returns_true_on_update(self) -> None:
        service = _make_session_service()
        with patch(
            "src.session.supabase._execute_with_retry",
            new=AsyncMock(return_value=MagicMock(data=[{"feedback": "good"}])),
        ):
            ok = await service.update_message_feedback(
                app_name="slack_orchestrator",
                user_id="thread-C1",
                session_id="1111.0",
                slack_message_ts="9999.0",
                rating="good",
            )
        assert ok is True

    @pytest.mark.asyncio
    async def test_update_message_feedback_returns_false_when_no_row(self) -> None:
        service = _make_session_service()
        with patch(
            "src.session.supabase._execute_with_retry",
            new=AsyncMock(return_value=MagicMock(data=[])),
        ):
            ok = await service.update_message_feedback(
                app_name="slack_orchestrator",
                user_id="thread-C1",
                session_id="1111.0",
                slack_message_ts="9999.0",
                rating="bad",
            )
        assert ok is False

    @pytest.mark.asyncio
    async def test_update_message_feedback_rejects_invalid_rating(self) -> None:
        service = _make_session_service()
        with pytest.raises(ValueError, match="good"):
            await service.update_message_feedback(
                app_name="slack_orchestrator",
                user_id="thread-C1",
                session_id="1111.0",
                slack_message_ts="9999.0",
                rating="meh",
            )


# ---------------------------------------------------------------------------
# ADKClient.stamp_reply / submit_feedback — HTTP call to the ADK server
# ---------------------------------------------------------------------------


class TestADKClientFeedbackCalls:
    """Unit tests for ADKClient.stamp_reply and submit_feedback."""

    def _make_client(self):
        from slack_app.clients.adk_client import ADKClient

        return ADKClient(
            base_url="http://adk-server:8000",
            app_name="slack_orchestrator",
            internal_service_token="secret-token",
        )

    def test_stamp_reply_posts_payload_and_token(self) -> None:
        client = self._make_client()
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        with patch.object(client._session_client, "post", return_value=resp) as post:
            ok = client.stamp_reply(
                app_name="slack_orchestrator",
                user_id="thread-C1",
                session_id="1111.0",
                reply_ts="9999.0",
            )
        assert ok is True
        call = post.call_args
        assert call.args[0] == "http://adk-server:8000/internal/slack/reply-stamp"
        assert call.kwargs["json"] == {
            "app_name": "slack_orchestrator",
            "user_id": "thread-C1",
            "session_id": "1111.0",
            "reply_ts": "9999.0",
        }
        assert call.kwargs["headers"]["X-Internal-Service-Token"] == "secret-token"

    def test_submit_feedback_posts_payload_and_token(self) -> None:
        client = self._make_client()
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        with patch.object(client._session_client, "post", return_value=resp) as post:
            ok = client.submit_feedback(
                app_name="slack_orchestrator",
                user_id="thread-C1",
                session_id="1111.0",
                reply_ts="9999.0",
                rating="good",
            )
        assert ok is True
        call = post.call_args
        assert call.args[0] == "http://adk-server:8000/internal/slack/feedback"
        assert call.kwargs["json"] == {
            "app_name": "slack_orchestrator",
            "user_id": "thread-C1",
            "session_id": "1111.0",
            "reply_ts": "9999.0",
            "rating": "good",
        }
        assert call.kwargs["headers"]["X-Internal-Service-Token"] == "secret-token"

    def test_submit_feedback_returns_false_on_http_error(self) -> None:
        import httpx

        client = self._make_client()
        with patch.object(
            client._session_client,
            "post",
            side_effect=httpx.ConnectError("refused"),
        ):
            ok = client.submit_feedback(
                app_name="slack_orchestrator",
                user_id="thread-C1",
                session_id="1111.0",
                reply_ts="9999.0",
                rating="bad",
            )
        assert ok is False


# ---------------------------------------------------------------------------
# /internal/slack/feedback and /internal/slack/reply-stamp routes
# ---------------------------------------------------------------------------


def _fake_adk_server(session_service: object) -> MagicMock:
    """A stand-in adk_server module so the route's lazy import resolves cleanly."""
    module = MagicMock()
    module.get_session_service = MagicMock(return_value=session_service)
    return module


class TestSlackFeedbackRoutes:
    """Unit tests for the internal feedback + reply-stamp endpoint handlers."""

    def _request(self) -> MagicMock:
        req = MagicMock()
        req.headers = {"X-Internal-Service-Token": "secret"}
        return req

    @pytest.mark.asyncio
    async def test_feedback_forbidden_without_valid_token(self) -> None:
        from src.routes.slack_feedback_internal import (
            SlackFeedbackRequest,
            slack_feedback,
        )

        body = SlackFeedbackRequest(
            app_name="a", user_id="u", session_id="s", reply_ts="9.0", rating="good"
        )
        with patch(
            "src.routes.slack_feedback_internal.request_has_valid_internal_token",
            return_value=False,
        ):
            resp = await slack_feedback.__wrapped__(self._request(), body)
        assert resp.status_code == 403

    @pytest.mark.asyncio
    async def test_feedback_rejects_invalid_rating(self) -> None:
        from src.routes.slack_feedback_internal import (
            SlackFeedbackRequest,
            slack_feedback,
        )

        body = SlackFeedbackRequest(
            app_name="a", user_id="u", session_id="s", reply_ts="9.0", rating="meh"
        )
        with patch(
            "src.routes.slack_feedback_internal.request_has_valid_internal_token",
            return_value=True,
        ):
            resp = await slack_feedback.__wrapped__(self._request(), body)
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_feedback_rejects_missing_identity(self) -> None:
        from src.routes.slack_feedback_internal import (
            SlackFeedbackRequest,
            slack_feedback,
        )

        body = SlackFeedbackRequest(
            app_name="a", user_id="", session_id="s", reply_ts="9.0", rating="good"
        )
        with patch(
            "src.routes.slack_feedback_internal.request_has_valid_internal_token",
            return_value=True,
        ):
            resp = await slack_feedback.__wrapped__(self._request(), body)
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_feedback_persists_via_session_service(self) -> None:
        from src.routes.slack_feedback_internal import (
            SlackFeedbackRequest,
            slack_feedback,
        )

        session_service = MagicMock()
        session_service.update_message_feedback = AsyncMock(return_value=True)
        body = SlackFeedbackRequest(
            app_name="slack_orchestrator",
            user_id="thread-C7",
            session_id="42.0",
            reply_ts="99.0",
            rating="bad",
        )
        with (
            patch(
                "src.routes.slack_feedback_internal.request_has_valid_internal_token",
                return_value=True,
            ),
            patch.dict(
                sys.modules,
                {"adk_server": _fake_adk_server(session_service)},
            ),
        ):
            resp = await slack_feedback.__wrapped__(self._request(), body)
        assert resp.status_code == 200
        session_service.update_message_feedback.assert_awaited_once_with(
            app_name="slack_orchestrator",
            user_id="thread-C7",
            session_id="42.0",
            slack_message_ts="99.0",
            rating="bad",
        )

    @pytest.mark.asyncio
    async def test_feedback_returns_400_on_service_value_error(self) -> None:
        """A ValueError from update_message_feedback must return HTTP 400, not 500."""
        from src.routes.slack_feedback_internal import (
            SlackFeedbackRequest,
            slack_feedback,
        )

        session_service = MagicMock()
        session_service.update_message_feedback = AsyncMock(
            side_effect=ValueError("rating must be 'good' or 'bad'")
        )
        body = SlackFeedbackRequest(
            app_name="slack_orchestrator",
            user_id="thread-C7",
            session_id="42.0",
            reply_ts="99.0",
            rating="good",
        )
        with (
            patch(
                "src.routes.slack_feedback_internal.request_has_valid_internal_token",
                return_value=True,
            ),
            patch.dict(
                sys.modules,
                {"adk_server": _fake_adk_server(session_service)},
            ),
        ):
            resp = await slack_feedback.__wrapped__(self._request(), body)
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_feedback_returns_500_on_unexpected_exception(self) -> None:
        """An unexpected exception from update_message_feedback must return HTTP 500."""
        from src.routes.slack_feedback_internal import (
            SlackFeedbackRequest,
            slack_feedback,
        )

        session_service = MagicMock()
        session_service.update_message_feedback = AsyncMock(
            side_effect=RuntimeError("supabase connection lost")
        )
        body = SlackFeedbackRequest(
            app_name="slack_orchestrator",
            user_id="thread-C7",
            session_id="42.0",
            reply_ts="99.0",
            rating="bad",
        )
        with (
            patch(
                "src.routes.slack_feedback_internal.request_has_valid_internal_token",
                return_value=True,
            ),
            patch.dict(
                sys.modules,
                {"adk_server": _fake_adk_server(session_service)},
            ),
        ):
            resp = await slack_feedback.__wrapped__(self._request(), body)
        assert resp.status_code == 500

    @pytest.mark.asyncio
    async def test_reply_stamp_forbidden_without_valid_token(self) -> None:
        from src.routes.slack_feedback_internal import (
            SlackReplyStampRequest,
            slack_reply_stamp,
        )

        body = SlackReplyStampRequest(
            app_name="a", user_id="u", session_id="s", reply_ts="9.0"
        )
        with patch(
            "src.routes.slack_feedback_internal.request_has_valid_internal_token",
            return_value=False,
        ):
            resp = await slack_reply_stamp.__wrapped__(self._request(), body)
        assert resp.status_code == 403

    @pytest.mark.asyncio
    async def test_reply_stamp_persists_via_session_service(self) -> None:
        from src.routes.slack_feedback_internal import (
            SlackReplyStampRequest,
            slack_reply_stamp,
        )

        session_service = MagicMock()
        session_service.stamp_slack_reply = AsyncMock(return_value=True)
        body = SlackReplyStampRequest(
            app_name="slack_orchestrator",
            user_id="thread-C7",
            session_id="42.0",
            reply_ts="99.0",
        )
        with (
            patch(
                "src.routes.slack_feedback_internal.request_has_valid_internal_token",
                return_value=True,
            ),
            patch.dict(
                sys.modules,
                {"adk_server": _fake_adk_server(session_service)},
            ),
        ):
            resp = await slack_reply_stamp.__wrapped__(self._request(), body)
        assert resp.status_code == 200
        session_service.stamp_slack_reply.assert_awaited_once_with(
            app_name="slack_orchestrator",
            user_id="thread-C7",
            session_id="42.0",
            slack_message_ts="99.0",
        )
