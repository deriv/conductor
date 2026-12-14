"""Unit tests for Conductor access request workflow."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from slack_sdk.errors import SlackApiError

from src.access_request.models import PendingAccessRequest
from src.access_request.okta_access import (
    conductor_access_level_from_okta_groups,
    ensure_not_duplicate_access_request,
)
from src.access_request.service import (
    create_conductor_access_request_record,
    grant_access_request,
    infer_requestee_from_conversation,
    normalize_access_level,
    normalize_requestee,
    proxy_requestee_allowed_in_conversation,
    recover_stuck_approved_requests,
    resolve_access_request,
    resolve_access_requestee,
)
from src.access_request.slack_post import (
    ACTION_APPROVE,
    ACTION_DENY,
    ACTION_GRANT,
    build_approver_dm_blocks,
    build_channel_post_text,
)
from src.access_request.store import AccessRequestStore
from src.access_request.verification import verify_new_access_request


def _sample_request(**overrides) -> PendingAccessRequest:
    base = {
        "id": "req-1",
        "status": "pending",
        "requester_slack_id": "U_REQUESTER",
        "requestee": "<@U_TARGET>",
        "requestee_slack_id": "U_TARGET",
        "reason": "incident review",
        "access_level": "read",
        "requester_channel_id": "C_DM",
        "requester_thread_ts": "111.222",
        "approval_messages": [],
        "resolved_by_slack_id": None,
        "channel_post_channel_id": None,
        "channel_post_ts": None,
        "created_at": None,
        "resolved_at": None,
    }
    base.update(overrides)
    return PendingAccessRequest(**base)


class TestNormalizeRequestee:
    def test_slack_mention(self):
        display, uid = normalize_requestee("<@U012AB3CD>")
        assert display == "<@U012AB3CD>"
        assert uid == "U012AB3CD"

    def test_raw_user_id(self):
        display, uid = normalize_requestee("U012AB3CD")
        assert display == "<@U012AB3CD>"
        assert uid == "U012AB3CD"

    def test_lowercase_slack_mention_is_normalized_to_uppercase(self):
        """Regression: lowercased mentions (e.g. from LLM tool args) must still
        resolve to a real Slack ID instead of falling back to escaped raw text."""
        display, uid = normalize_requestee("<@u0000000062>")
        assert display == "<@U0000000062>"
        assert uid == "U0000000062"

    def test_plain_email(self):
        display, uid = normalize_requestee("sample@example.com")
        assert display == "sample@example.com"
        assert uid is None

    def test_email_normalized_to_lowercase(self):
        display, uid = normalize_requestee("Sample@Example.com")
        assert display == "sample@example.com"
        assert uid is None

    def test_rejects_word_starting_with_u(self):
        display, uid = normalize_requestee("Ureviewbot")
        assert display == "Ureviewbot"
        assert uid is None


class TestResolveAccessRequestee:
    _ALICE = "U012ALICE01"
    _CAROL = "U012CAROL01"
    _BOB = "U012BOB0001"
    _CAROL_EMAIL = "carol@example.com"

    def test_proxy_mention_overrides_self(self):
        conversation = (
            "@conductor I want to see GoRules rules\n"
            f"Requesting for your access <@{self._CAROL}>"
        )
        resolved = resolve_access_requestee(
            "me",
            requester_slack_id=self._ALICE,
            requester_email="user@your-domain.com",
            conversation_text=conversation,
            exclude_user_ids=frozenset({"UBOTCONDUCTOR"}),
        )
        assert resolved == f"<@{self._CAROL}>"

    @pytest.mark.parametrize(
        "conversation",
        [
            "please request conductor read access for <@{carol}>",
            "can you get <@{carol}> onboarded to Conductor",
            "give <@{carol}> conductor read access",
            "<@{carol}> needs read access to conductor",
            "Requesting access for <@{carol}>",
        ],
    )
    def test_varied_access_phrasings(self, conversation: str):
        text = conversation.format(carol=self._CAROL)
        resolved = resolve_access_requestee(
            "me",
            requester_slack_id=self._ALICE,
            conversation_text=text,
        )
        assert resolved == f"<@{self._CAROL}>"

    def test_email_request_for_colleague(self):
        conversation = f"please request conductor read access for {self._CAROL_EMAIL}"
        resolved = resolve_access_requestee(
            "me",
            requester_slack_id=self._ALICE,
            requester_email="user@your-domain.com",
            conversation_text=conversation,
        )
        assert resolved == self._CAROL_EMAIL

    def test_proxy_mention_overrides_requester_email(self):
        conversation = f"Requesting for your access <@{self._CAROL}>"
        resolved = resolve_access_requestee(
            "user@your-domain.com",
            requester_slack_id=self._ALICE,
            requester_email="user@your-domain.com",
            conversation_text=conversation,
        )
        assert resolved == f"<@{self._CAROL}>"

    def test_keeps_explicit_other_requestee(self):
        resolved = resolve_access_requestee(
            f"<@{self._CAROL}>",
            requester_slack_id=self._ALICE,
            conversation_text=f"Requesting for your access <@{self._CAROL}>",
        )
        assert resolved == f"<@{self._CAROL}>"

    def test_self_request_without_other_mention(self):
        resolved = resolve_access_requestee(
            "me",
            requester_slack_id=self._ALICE,
            conversation_text="request access for me",
        )
        assert resolved == f"<@{self._ALICE}>"

    def test_infer_skips_without_access_intent(self):
        text = f"Please review this with <@{self._CAROL}>"
        assert (
            infer_requestee_from_conversation(
                text,
                requester_slack_id=self._ALICE,
            )
            is None
        )

    def test_infer_skips_ambiguous_multiple_mentions(self):
        text = (
            f"conductor access needed — <@{self._CAROL}> and "
            f"<@{self._BOB}> should be provisioned"
        )
        assert (
            infer_requestee_from_conversation(
                text,
                requester_slack_id=self._ALICE,
            )
            is None
        )

    def test_infer_excludes_requester_and_bot(self):
        text = f"<@UBOTCONDUCTOR> Requesting for your access <@{self._CAROL}>"
        assert (
            infer_requestee_from_conversation(
                text,
                requester_slack_id=self._ALICE,
                exclude_user_ids=frozenset({"UBOTCONDUCTOR"}),
            )
            == f"<@{self._CAROL}>"
        )

    def test_proxy_allowed_when_inferred_matches(self):
        conversation = f"request conductor access for <@{self._CAROL}>"
        assert proxy_requestee_allowed_in_conversation(
            f"<@{self._CAROL}>",
            conversation,
            requester_slack_id=self._ALICE,
        )

    def test_proxy_denied_without_conversation_support(self):
        assert not proxy_requestee_allowed_in_conversation(
            "<@U012OTHER01>",
            "request access for me",
            requester_slack_id=self._ALICE,
        )


class TestNormalizeAccessLevel:
    def test_read_variants(self):
        assert normalize_access_level("read") == "read"
        assert normalize_access_level("read-only") == "read"

    def test_write_variants(self):
        assert normalize_access_level("write") == "write"
        assert normalize_access_level("full") == "write"

    def test_invalid(self):
        try:
            normalize_access_level("admin")
            raised = False
        except ValueError:
            raised = True
        assert raised

    def test_fuzzy_write_in_negation_rejected(self):
        """Natural-language negation must not silently map to write."""
        for phrase in ("no write access", "revoke write", "without write"):
            try:
                normalize_access_level(phrase)
                raised = False
            except ValueError:
                raised = True
            assert raised, phrase


class TestSlackPostTemplates:
    def test_approver_blocks_include_actions(self):
        blocks = build_approver_dm_blocks(_sample_request())
        actions = next(b for b in blocks if b["type"] == "actions")
        action_ids = {el["action_id"] for el in actions["elements"]}
        assert action_ids == {ACTION_APPROVE, ACTION_DENY}
        meta = json.loads(actions["elements"][0]["value"])
        assert meta["request_id"] == "req-1"

    def test_channel_post_includes_iam_subteam_mention(self):
        subteam = "<!subteam^S0000000057>"
        text, blocks = build_channel_post_text(
            _sample_request(),
            iam_mentions=subteam,
        )
        assert subteam in text
        assert blocks[1]["type"] == "section"
        assert blocks[1]["text"]["text"] == subteam
        detail = blocks[2]
        assert "<@U_TARGET>" in detail["text"]["text"]
        assert "Read-only" in detail["text"]["text"]

    def test_channel_post_write_level(self):
        _text, blocks = build_channel_post_text(
            _sample_request(access_level="write"),
            iam_mentions="<!subteam^S123>",
        )
        detail = blocks[2]
        assert "Write" in detail["text"]["text"]

    def test_channel_post_includes_grant_button(self):
        _text, blocks = build_channel_post_text(
            _sample_request(),
            iam_mentions="<!subteam^S123>",
        )
        actions = next(b for b in blocks if b["type"] == "actions")
        assert actions["elements"][0]["action_id"] == ACTION_GRANT
        meta = json.loads(actions["elements"][0]["value"])
        assert meta["request_id"] == "req-1"

    def test_reason_mrkdwn_escaped(self):
        blocks = build_approver_dm_blocks(
            _sample_request(reason="ping <!here> & <https://evil>")
        )
        section = next(b for b in blocks if b["type"] == "section")
        body = section["text"]["text"]
        assert "<!here>" not in body
        assert "&lt;!here&gt;" in body
        assert "&amp;" in body

    def test_reason_formatting_stripped(self):
        blocks = build_approver_dm_blocks(
            _sample_request(reason="*URGENT* _fake_ `code` ~strike~")
        )
        section = next(b for b in blocks if b["type"] == "section")
        body = section["text"]["text"]
        assert "*URGENT*" not in body
        assert "URGENT fake code strike" in body


class TestOktaAccess:
    def test_write_group_maps_to_write(self):
        with patch("src.access_request.okta_access.settings") as mock_settings:
            mock_settings.OKTA_WRITE_GROUP = "conductor write"
            mock_settings.OKTA_READ_GROUP = "conductor read"
            level = conductor_access_level_from_okta_groups(
                ["other", "conductor write"]
            )
        assert level == "write"

    def test_read_group_maps_to_read(self):
        with patch("src.access_request.okta_access.settings") as mock_settings:
            mock_settings.OKTA_WRITE_GROUP = "conductor write"
            mock_settings.OKTA_READ_GROUP = "conductor read"
            level = conductor_access_level_from_okta_groups(["conductor read"])
        assert level == "read"

    def test_duplicate_read_request_rejected(self):
        with patch(
            "src.access_request.okta_access._okta_configured", return_value=True
        ):
            with patch(
                "src.access_request.okta_access.get_requestee_conductor_access_level",
                return_value="read",
            ):
                with patch("src.access_request.okta_access.settings") as mock_settings:
                    mock_settings.OKTA_READ_GROUP = "conductor read"
                    mock_settings.OKTA_WRITE_GROUP = "conductor write"
                    try:
                        ensure_not_duplicate_access_request(
                            "sample@example.com", "read"
                        )
                        raised = False
                    except ValueError as exc:
                        raised = True
                        assert "already has read" in str(exc)
        assert raised

    def test_upgrade_to_write_allowed(self):
        with patch(
            "src.access_request.okta_access._okta_configured", return_value=True
        ):
            with patch(
                "src.access_request.okta_access.get_requestee_conductor_access_level",
                return_value="read",
            ):
                ensure_not_duplicate_access_request("sample@example.com", "write")


class TestCreateAccessRequestVerification:
    @pytest.mark.asyncio
    async def test_blocks_when_requestee_already_has_level(self):
        mock_client = MagicMock()
        mock_store = MagicMock()
        with patch("src.access_request.service.settings") as mock_settings:
            mock_settings.ACCESS_REQUEST_APPROVER_USER_IDS = "U_APPROVER"
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            with patch(
                "src.access_request.service._slack_client",
                return_value=mock_client,
            ):
                with patch(
                    "src.access_request.service.verify_new_access_request",
                    side_effect=ValueError("already has read"),
                ):
                    try:
                        await create_conductor_access_request_record(
                            requester_slack_id="U_REQ",
                            requestee="<@U_TARGET>",
                            access_level="read",
                            store=mock_store,
                        )
                        raised = False
                    except ValueError:
                        raised = True
        assert raised
        mock_store.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_blocks_when_pending_request_exists(self):
        mock_client = MagicMock()
        mock_store = MagicMock()
        with patch("src.access_request.service.settings") as mock_settings:
            mock_settings.ACCESS_REQUEST_APPROVER_USER_IDS = "U_APPROVER"
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            with patch(
                "src.access_request.service._slack_client",
                return_value=mock_client,
            ):
                with patch(
                    "src.access_request.service.verify_new_access_request",
                    side_effect=ValueError("pending read"),
                ):
                    try:
                        await create_conductor_access_request_record(
                            requester_slack_id="U_REQ",
                            requestee="<@U_TARGET>",
                            access_level="read",
                            store=mock_store,
                        )
                        raised = False
                    except ValueError:
                        raised = True
        assert raised
        mock_store.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_db_create_failure_after_dms_notifies_requester(self):
        mock_client = MagicMock()
        mock_client.conversations_open.return_value = {"channel": {"id": "D_APPROVER"}}
        mock_client.chat_postMessage.return_value = {"ts": "999.000"}

        mock_store = MagicMock()
        mock_store.create = AsyncMock(side_effect=RuntimeError("insert failed"))

        with patch("src.access_request.service.settings") as mock_settings:
            mock_settings.ACCESS_REQUEST_APPROVER_USER_IDS = "U_APPROVER"
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            with patch(
                "src.access_request.service._slack_client",
                return_value=mock_client,
            ):
                with patch(
                    "src.access_request.service.verify_new_access_request",
                    new_callable=AsyncMock,
                ):
                    try:
                        await create_conductor_access_request_record(
                            requester_slack_id="U_REQ",
                            requestee="<@U_TARGET>",
                            access_level="read",
                            requester_channel_id="C_REQUESTER",
                            requester_thread_ts="111.222",
                            store=mock_store,
                        )
                        raised = False
                    except RuntimeError as exc:
                        raised = True
                        assert "insert failed" in str(exc)
        assert raised
        mock_store.create.assert_called_once()
        notify_calls = [
            c
            for c in mock_client.chat_postMessage.call_args_list
            if c.kwargs.get("channel") == "C_REQUESTER"
        ]
        assert len(notify_calls) == 1
        assert "could not be saved" in notify_calls[0].kwargs["text"]
        assert notify_calls[0].kwargs.get("thread_ts") == "111.222"
        approver_updates = [
            c
            for c in mock_client.chat_update.call_args_list
            if c.kwargs.get("channel") == "D_APPROVER"
        ]
        assert len(approver_updates) == 1
        assert "ignore the buttons" in approver_updates[0].kwargs["text"]


class TestVerifyNewAccessRequest:
    @pytest.mark.asyncio
    async def test_rejects_pending_duplicate(self):
        store = MagicMock()
        store.find_pending_duplicate = AsyncMock(return_value=_sample_request())
        client = MagicMock()
        try:
            await verify_new_access_request(
                requestee_display="<@U_TARGET>",
                requestee_slack_id="U_TARGET",
                access_level="read",
                slack_client=client,
                store=store,
            )
            raised = False
        except ValueError as exc:
            raised = True
            assert "pending read" in str(exc)
            assert "req-1" in str(exc)
        assert raised

    @pytest.mark.asyncio
    async def test_allows_when_no_pending_duplicate(self):
        store = MagicMock()
        store.find_pending_duplicate = AsyncMock(return_value=None)
        with patch("src.access_request.verification.settings") as mock_settings:
            mock_settings.OKTA_DOMAIN = ""
            mock_settings.OKTA_API_TOKEN = ""
            await verify_new_access_request(
                requestee_display="<@U_TARGET>",
                requestee_slack_id="U_TARGET",
                access_level="read",
                slack_client=MagicMock(),
                store=store,
            )


class TestFindPendingDuplicate:
    @pytest.mark.asyncio
    async def test_matches_slack_user_id(self):
        store = AccessRequestStore.__new__(AccessRequestStore)
        pending = _sample_request()
        mock_client = MagicMock()
        row = {
            "id": pending.id,
            "status": pending.status,
            "requester_slack_id": pending.requester_slack_id,
            "requestee": pending.requestee,
            "requestee_slack_id": pending.requestee_slack_id,
            "reason": pending.reason,
            "access_level": pending.access_level,
            "requester_channel_id": pending.requester_channel_id,
            "requester_thread_ts": pending.requester_thread_ts,
            "approval_messages": [],
            "resolved_by_slack_id": None,
            "channel_post_channel_id": None,
            "channel_post_ts": None,
            "created_at": None,
            "resolved_at": None,
        }
        mock_client.table.return_value.select.return_value.eq.return_value.eq.return_value.eq.return_value.execute.return_value = MagicMock(
            data=[row]
        )
        store._client = mock_client

        with patch(
            "src.access_request.store._execute_with_retry",
            side_effect=lambda fn, ctx: fn(),
        ):
            found = await store.find_pending_duplicate(
                access_level="read",
                requestee_slack_id="U_TARGET",
            )
        assert found is not None
        assert found.id == "req-1"


class TestResolveAccessRequest:
    @pytest.mark.asyncio
    async def test_forbidden_when_actor_not_approver(self):
        with patch("src.access_request.service.settings") as mock_settings:
            mock_settings.ACCESS_REQUEST_APPROVER_USER_IDS = "U_APPROVER"
            result = await resolve_access_request(
                request_id="req-1",
                decision="approve",
                actor_slack_id="U_RANDOM",
                store=MagicMock(),
            )
        assert result["ok"] is False
        assert result["error"] == "forbidden"

    @pytest.mark.asyncio
    async def test_already_resolved_is_idempotent(self):
        store = MagicMock()
        store.get = AsyncMock(return_value=_sample_request(status="posted"))
        with patch("src.access_request.service.settings") as mock_settings:
            mock_settings.ACCESS_REQUEST_APPROVER_USER_IDS = "U_APPROVER"
            with patch(
                "src.access_request.service._slack_client"
            ) as mock_client_factory:
                mock_client_factory.return_value = MagicMock()
                result = await resolve_access_request(
                    request_id="req-1",
                    decision="approve",
                    actor_slack_id="U_APPROVER",
                    store=store,
                )
        assert result["ok"] is True
        assert result["already_resolved"] is True
        store.resolve_pending.assert_not_called()

    @pytest.mark.asyncio
    async def test_approve_channel_post_failure_reverts_to_pending(self):
        store = MagicMock()
        pending = _sample_request()
        approved = _sample_request(status="approved", resolved_by_slack_id="U_APPROVER")
        reverted = _sample_request()
        store.get = AsyncMock(return_value=pending)
        store.resolve_pending = AsyncMock(return_value=approved)
        store.revert_approved_pending_post = AsyncMock(return_value=reverted)
        mock_client = MagicMock()
        mock_client.chat_postMessage.side_effect = SlackApiError(
            message="channel_not_found", response={"error": "channel_not_found"}
        )
        with patch("src.access_request.service.settings") as mock_settings:
            mock_settings.ACCESS_REQUEST_APPROVER_USER_IDS = "U_APPROVER"
            mock_settings.SLACK_ANNOUNCE_ACCESS_REQUEST_CHANNEL_ID = "C_ANNOUNCE"
            mock_settings.ACCESS_REQUEST_IAM_MENTIONS = ""
            with patch(
                "src.access_request.service._slack_client",
                return_value=mock_client,
            ):
                result = await resolve_access_request(
                    request_id="req-1",
                    decision="approve",
                    actor_slack_id="U_APPROVER",
                    store=store,
                )
        assert result["ok"] is False
        assert result["error"] == "slack_post_failed"
        store.resolve_pending.assert_called_once()
        store.revert_approved_pending_post.assert_called_once_with(
            "req-1",
            resolved_by_slack_id="U_APPROVER",
        )
        store.mark_posted.assert_not_called()
        assert mock_client.chat_postMessage.call_count == 1

    @pytest.mark.asyncio
    async def test_recover_stuck_approved_posts_and_marks_posted(self):
        stuck = _sample_request(status="approved", resolved_by_slack_id="U_APPROVER")
        store = MagicMock()
        store.find_stuck_approved = AsyncMock(return_value=[stuck])
        posted = _sample_request(
            status="posted",
            resolved_by_slack_id="U_APPROVER",
            channel_post_channel_id="C_ANNOUNCE",
            channel_post_ts="555.000",
        )
        store.mark_posted = AsyncMock(return_value=posted)
        mock_client = MagicMock()
        mock_client.chat_postMessage.return_value = {"ts": "555.000"}
        with patch("src.access_request.service.settings") as mock_settings:
            mock_settings.ACCESS_REQUEST_STUCK_APPROVED_MINUTES = 5
            mock_settings.SLACK_ANNOUNCE_ACCESS_REQUEST_CHANNEL_ID = "C_ANNOUNCE"
            mock_settings.ACCESS_REQUEST_IAM_MENTIONS = ""
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"
            with patch(
                "src.access_request.service._slack_client",
                return_value=mock_client,
            ):
                result = await recover_stuck_approved_requests(store=store)
        assert result["recovered"] == 1
        assert result["failed"] == 0
        store.mark_posted.assert_called_once()
        announce_calls = [
            c
            for c in mock_client.chat_postMessage.call_args_list
            if c.kwargs.get("channel") == "C_ANNOUNCE"
        ]
        assert len(announce_calls) == 1


class TestGrantAccessRequest:
    _IAM = "U012IAM001"

    @pytest.mark.asyncio
    async def test_forbidden_when_actor_not_grantor(self):
        with patch("src.access_request.service.settings") as mock_settings:
            mock_settings.ACCESS_REQUEST_IAM_MENTIONS = f"<@{self._IAM}>"
            result = await grant_access_request(
                request_id="req-1",
                actor_slack_id="U_RANDOM",
                store=MagicMock(),
            )
        assert result["ok"] is False
        assert result["error"] == "forbidden"

    @pytest.mark.asyncio
    async def test_grants_and_notifies_requester_in_thread(self):
        posted = _sample_request(
            status="posted",
            resolved_by_slack_id="U_APPROVER",
            channel_post_channel_id="C_ANNOUNCE",
            channel_post_ts="555.000",
        )
        granted = _sample_request(
            status="granted",
            resolved_by_slack_id=self._IAM,
            channel_post_channel_id="C_ANNOUNCE",
            channel_post_ts="555.000",
        )
        store = MagicMock()
        store.get = AsyncMock(return_value=posted)
        store.mark_granted = AsyncMock(return_value=(granted, True))
        mock_client = MagicMock()
        with patch("src.access_request.service.settings") as mock_settings:
            mock_settings.ACCESS_REQUEST_IAM_MENTIONS = f"<@{self._IAM}>"
            with patch(
                "src.access_request.service._slack_client",
                return_value=mock_client,
            ):
                result = await grant_access_request(
                    request_id="req-1",
                    actor_slack_id=self._IAM,
                    store=store,
                )
        assert result["ok"] is True
        assert result["already_granted"] is False
        store.mark_granted.assert_called_once_with(
            "req-1",
            granted_by_slack_id=self._IAM,
        )
        notify_calls = [
            c
            for c in mock_client.chat_postMessage.call_args_list
            if c.kwargs.get("channel") == "C_DM"
        ]
        assert len(notify_calls) == 1
        assert "has been granted" in notify_calls[0].kwargs["text"]
        assert notify_calls[0].kwargs.get("thread_ts") == "111.222"
        assert mock_client.chat_update.call_count == 1

    @pytest.mark.asyncio
    async def test_already_granted_is_idempotent(self):
        granted = _sample_request(
            status="granted",
            resolved_by_slack_id=self._IAM,
            channel_post_channel_id="C_ANNOUNCE",
            channel_post_ts="555.000",
        )
        store = MagicMock()
        store.get = AsyncMock(return_value=granted)
        mock_client = MagicMock()
        with patch("src.access_request.service.settings") as mock_settings:
            mock_settings.ACCESS_REQUEST_IAM_MENTIONS = f"<@{self._IAM}>"
            with patch(
                "src.access_request.service._slack_client",
                return_value=mock_client,
            ):
                result = await grant_access_request(
                    request_id="req-1",
                    actor_slack_id=self._IAM,
                    store=store,
                )
        assert result["ok"] is True
        assert result["already_granted"] is True
        store.mark_granted.assert_not_called()

    @pytest.mark.asyncio
    async def test_concurrent_grant_only_winner_notifies(self):
        posted = _sample_request(
            status="posted",
            resolved_by_slack_id="U_APPROVER",
            channel_post_channel_id="C_ANNOUNCE",
            channel_post_ts="555.000",
        )
        granted_by_other = _sample_request(
            status="granted",
            resolved_by_slack_id="U012IAM002",
            channel_post_channel_id="C_ANNOUNCE",
            channel_post_ts="555.000",
        )
        store = MagicMock()
        store.get = AsyncMock(return_value=posted)
        store.mark_granted = AsyncMock(return_value=(granted_by_other, False))
        mock_client = MagicMock()
        with patch("src.access_request.service.settings") as mock_settings:
            mock_settings.ACCESS_REQUEST_IAM_MENTIONS = f"<@{self._IAM}>"
            with patch(
                "src.access_request.service._slack_client",
                return_value=mock_client,
            ):
                result = await grant_access_request(
                    request_id="req-1",
                    actor_slack_id=self._IAM,
                    store=store,
                )
        assert result["ok"] is True
        assert result["already_granted"] is True
        mock_client.chat_postMessage.assert_not_called()
        assert mock_client.chat_update.call_count == 1
