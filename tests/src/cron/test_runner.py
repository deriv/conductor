"""Unit tests for CronJobRunner Slack formatting (Block Kit pipeline)."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

# Stub apscheduler before importing src.cron — the scheduler is not needed for
# these unit tests and apscheduler is not installed in the local environment.
# Each dotted submodule must be registered as a separate MagicMock so Python's
# import machinery does not raise "not a package" for dotted lookups.
for _apscheduler_mod in [
    "apscheduler",
    "apscheduler.schedulers",
    "apscheduler.schedulers.asyncio",
    "apscheduler.triggers",
    "apscheduler.triggers.cron",
]:
    sys.modules.setdefault(_apscheduler_mod, MagicMock())

# Import directly from submodules to avoid src.cron.__init__ pulling in
# apscheduler (which is not installed in the test environment).
from src.cron.models import (  # noqa: E402
    AgentTurnPayload,
    CronJob,
    CronSchedule,
    DeliveryChannel,
    DeliveryConfig,
    DeliveryMode,
    RunStatus,
)
from src.cron.runner import (  # noqa: E402
    CronJobRunner,
    _RunResult,
    _SlackCtx,
    _StreamState,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_runner(web_client: object = None) -> CronJobRunner:
    runner = CronJobRunner(
        job_store=MagicMock(),
        session_service=MagicMock(),
        agents={},
        slack_web_client=web_client,  # type: ignore[arg-type]
    )
    # _finalise_stream awaits the reply stamp before posting feedback controls.
    runner._session_service.stamp_slack_reply = AsyncMock(return_value=True)
    return runner


def _make_job(message: str = "Generate release status report") -> CronJob:
    return CronJob(
        id="test-job-id",
        agentId="release_automation_agent",
        name="Daily Release Report",
        createdAtMs=1_700_000_000_000,
        updatedAtMs=1_700_000_000_000,
        schedule=CronSchedule(expr="0 9 * * *"),
        payload=AgentTurnPayload(message=message),
        delivery=DeliveryConfig(
            mode=DeliveryMode.announce,
            channel=DeliveryChannel.slack,
            to="C12345678",
        ),
    )


def _make_ctx(web_client: object = None) -> _SlackCtx:
    return _SlackCtx(
        channel="C12345678",
        headers={"Authorization": "Bearer xoxb-test"},
        web_client=web_client,  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------------------
# _post_final_reply_blocks — Block Kit path (WebClient present)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_post_final_reply_blocks_produces_table_block_for_markdown_table() -> (
    None
):
    """A markdown table in the final reply must produce a Slack ``table`` block."""
    markdown_reply = (
        "Here is the current release queue status:\n\n"
        "| account_id | status  | error_message     |\n"
        "|-----------|---------|-------------------|\n"
        "| acc-001    | failed  | timeout exceeded  |\n"
        "| acc-002    | pending | None              |\n"
        "| acc-003    | done    | None              |\n"
    )

    web_client = MagicMock()
    web_client.chat_postMessage = MagicMock(
        return_value={"ts": "1111.2222", "ok": True}
    )
    ctx = _make_ctx(web_client=web_client)
    runner = _make_runner(web_client=web_client)

    await runner._post_final_reply_blocks(ctx, "1111.0000", markdown_reply, "job-1")

    assert web_client.chat_postMessage.called, (
        "chat_postMessage should have been called"
    )

    # Collect all blocks across all calls
    all_blocks: list[dict] = []
    for call_args in web_client.chat_postMessage.call_args_list:
        blocks = call_args.kwargs.get("blocks") or (
            call_args.args[0] if call_args.args else []
        )
        all_blocks.extend(blocks or [])

    block_types = [b.get("type") for b in all_blocks]
    assert "table" in block_types, (
        f"Expected at least one 'table' block, got types: {block_types}"
    )


@pytest.mark.asyncio
async def test_post_final_reply_blocks_fallback_text_has_no_raw_markdown_bold() -> None:
    """The ``text`` fallback field must not contain raw ``**bold**`` markdown."""
    markdown_reply = (
        "**Summary:** release is *complete*.\n\n**Details:** all 50 services deployed."
    )

    web_client = MagicMock()
    web_client.chat_postMessage = MagicMock(
        return_value={"ts": "1111.2222", "ok": True}
    )
    ctx = _make_ctx(web_client=web_client)
    runner = _make_runner(web_client=web_client)

    await runner._post_final_reply_blocks(ctx, "1111.0000", markdown_reply, "job-1")

    assert web_client.chat_postMessage.called
    # Grab the ``text`` kwarg from the first call
    call_kwargs = web_client.chat_postMessage.call_args_list[0].kwargs
    fallback_text: str = call_kwargs.get("text", "")
    assert "**" not in fallback_text, (
        f"Expected no raw '**' in fallback text, got: {fallback_text!r}"
    )


@pytest.mark.asyncio
async def test_post_final_reply_blocks_uses_mrkdwn_true() -> None:
    """The chat_postMessage call must set ``mrkdwn=True``."""
    web_client = MagicMock()
    web_client.chat_postMessage = MagicMock(
        return_value={"ts": "1111.2222", "ok": True}
    )
    ctx = _make_ctx(web_client=web_client)
    runner = _make_runner(web_client=web_client)

    await runner._post_final_reply_blocks(ctx, "1111.0000", "Hello world", "job-1")

    call_kwargs = web_client.chat_postMessage.call_args_list[0].kwargs
    assert call_kwargs.get("mrkdwn") is True


@pytest.mark.asyncio
async def test_post_final_reply_blocks_chunking_for_multiple_tables() -> None:
    """Multiple markdown tables must be sent as separate ``chat_postMessage`` calls."""
    table_block = "| col1 | col2 |\n|------|------|\n| a    | b    |\n"
    markdown_reply = (
        "First table:\n\n" + table_block + "\n\nSecond table:\n\n" + table_block
    )

    web_client = MagicMock()
    web_client.chat_postMessage = MagicMock(
        return_value={"ts": "1111.2222", "ok": True}
    )
    ctx = _make_ctx(web_client=web_client)
    runner = _make_runner(web_client=web_client)

    await runner._post_final_reply_blocks(ctx, "1111.0000", markdown_reply, "job-1")

    # With two tables the chunker must produce at least two separate messages.
    assert web_client.chat_postMessage.call_count >= 2, (
        "Expected multiple chat_postMessage calls for multiple tables, got "
        f"{web_client.chat_postMessage.call_count}"
    )


# ---------------------------------------------------------------------------
# _post_final_reply_blocks — httpx-only path (no WebClient)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_post_final_reply_blocks_httpx_applies_mrkdwn_formatting() -> None:
    """When WebClient is absent the httpx path must convert markdown to mrkdwn."""
    runner = _make_runner(web_client=None)
    ctx = _make_ctx(web_client=None)

    posted_texts: list[str] = []

    async def fake_post_slack_reply(c, thread_ts, text, client, job_id) -> None:
        posted_texts.append(text)

    runner._post_slack_reply = fake_post_slack_reply  # type: ignore[method-assign]

    raw = "**Bold title**\n\n## Heading\n\n- item one\n- item two"
    await runner._post_final_reply_blocks(ctx, "1111.0000", raw, "job-httpx")

    assert posted_texts, "Expected _post_slack_reply to be called"
    result = posted_texts[0]
    assert "**" not in result, f"Raw '**' should have been converted, got: {result!r}"
    assert "##" not in result, f"Raw '##' should have been converted, got: {result!r}"


# ---------------------------------------------------------------------------
# _finalise_stream — no streaming API calls
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_finalise_stream_does_not_call_chat_start_stop_stream() -> None:
    """_finalise_stream must never call chat_startStream or chat_stopStream."""
    from slack_app.formatters.plan_builder import PlanBuilder

    web_client = MagicMock()
    web_client.chat_startStream = MagicMock()
    web_client.chat_stopStream = MagicMock()
    web_client.chat_postMessage = MagicMock(
        return_value={"ts": "9999.0000", "ok": True}
    )

    ctx = _make_ctx(web_client=web_client)
    runner = _make_runner(web_client=web_client)
    job = _make_job()
    plan = PlanBuilder()
    state = _StreamState(all_model_texts=["Agent response text."], use_streaming=True)

    await runner._finalise_stream(
        job, ctx, "1234.5678", plan, state, "cron:test-job-id", "cron:test-job-id:run1"
    )

    web_client.chat_startStream.assert_not_called()
    web_client.chat_stopStream.assert_not_called()


@pytest.mark.asyncio
async def test_finalise_stream_posts_final_reply_via_chat_post_message() -> None:
    """_finalise_stream must deliver the final reply via chat_postMessage."""
    from slack_app.formatters.plan_builder import PlanBuilder

    web_client = MagicMock()
    web_client.chat_postMessage = MagicMock(
        return_value={"ts": "9999.0000", "ok": True}
    )

    ctx = _make_ctx(web_client=web_client)
    runner = _make_runner(web_client=web_client)
    job = _make_job()
    plan = PlanBuilder()
    state = _StreamState(all_model_texts=["Final answer here."], use_streaming=True)

    await runner._finalise_stream(
        job, ctx, "1234.5678", plan, state, "cron:test-job-id", "cron:test-job-id:run1"
    )

    assert web_client.chat_postMessage.called, (
        "chat_postMessage should have been called with the final reply"
    )


# ---------------------------------------------------------------------------
# _post_header — Block Kit shape
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_post_header_block_kit_shape() -> None:
    """Header must include a section and a context block with agent name."""
    web_client = MagicMock()
    web_client.chat_postMessage = MagicMock(
        return_value={"ts": "2222.0000", "ok": True}
    )

    ctx = _make_ctx(web_client=web_client)
    runner = _make_runner(web_client=web_client)
    job = _make_job(message="Daily run")

    ts = await runner._post_header(job, ctx)

    assert ts == "2222.0000"
    call_kwargs = web_client.chat_postMessage.call_args.kwargs
    blocks = call_kwargs.get("blocks", [])
    block_types = [b.get("type") for b in blocks]
    assert "section" in block_types, f"Header blocks missing 'section': {block_types}"
    assert "context" in block_types, f"Header blocks missing 'context': {block_types}"

    # Context block must mention the agent name
    context_block = next(b for b in blocks if b.get("type") == "context")
    all_context_text = " ".join(
        e.get("text", "") for e in context_block.get("elements", [])
    )
    assert "release_automation_agent" in all_context_text, (
        f"Agent name not found in context block: {all_context_text!r}"
    )


@pytest.mark.asyncio
async def test_post_header_context_includes_task_preview_when_message_present() -> None:
    """Context block must include a task preview when payload.message is non-empty."""
    web_client = MagicMock()
    web_client.chat_postMessage = MagicMock(
        return_value={"ts": "2222.0000", "ok": True}
    )

    ctx = _make_ctx(web_client=web_client)
    runner = _make_runner(web_client=web_client)
    job = _make_job(message="Generate weekly release summary")

    await runner._post_header(job, ctx)

    call_kwargs = web_client.chat_postMessage.call_args.kwargs
    blocks = call_kwargs.get("blocks", [])
    context_block = next(b for b in blocks if b.get("type") == "context")
    all_context_text = " ".join(
        e.get("text", "") for e in context_block.get("elements", [])
    )
    assert "Generate weekly release summary" in all_context_text, (
        f"Task preview not found in context: {all_context_text!r}"
    )


@pytest.mark.asyncio
async def test_post_header_httpx_fallback_when_no_web_client() -> None:
    """_post_header must fall back to httpx when WebClient is not available."""
    runner = _make_runner(web_client=None)
    ctx = _make_ctx(web_client=None)
    job = _make_job()

    httpx_responses: list[dict] = []

    async def fake_post_slack_message(c, text, client, job_id) -> str:
        httpx_responses.append({"text": text})
        return "3333.0000"

    runner._post_slack_message = fake_post_slack_message  # type: ignore[method-assign]

    ts = await runner._post_header(job, ctx)

    assert ts == "3333.0000"
    assert httpx_responses, "httpx fallback should have been called"


# ---------------------------------------------------------------------------
# _post_footer — Block Kit shape
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_post_footer_block_kit_ok_status() -> None:
    """Footer for a successful run must use a context block with the ok emoji."""
    web_client = MagicMock()
    web_client.chat_postMessage = MagicMock(
        return_value={"ts": "3333.0000", "ok": True}
    )

    ctx = _make_ctx(web_client=web_client)
    runner = _make_runner(web_client=web_client)
    job = _make_job()
    result = _RunResult(status=RunStatus.ok, error=None, duration_ms=5_000)

    await runner._post_footer(job, result, ctx, "1234.5678")

    call_kwargs = web_client.chat_postMessage.call_args.kwargs
    blocks = call_kwargs.get("blocks", [])
    assert any(b.get("type") == "context" for b in blocks), (
        f"Footer blocks missing 'context' block: {blocks}"
    )
    # The context text must mention status and duration
    context_block = next(b for b in blocks if b.get("type") == "context")
    all_context_text = " ".join(
        e.get("text", "") for e in context_block.get("elements", [])
    )
    assert "ok" in all_context_text, f"Status 'ok' not in context: {all_context_text!r}"
    assert "5.0s" in all_context_text, f"Duration not in context: {all_context_text!r}"


@pytest.mark.asyncio
async def test_post_footer_error_adds_section_block() -> None:
    """Footer for an error run must include a section block with error details."""
    web_client = MagicMock()
    web_client.chat_postMessage = MagicMock(
        return_value={"ts": "3333.0000", "ok": True}
    )

    ctx = _make_ctx(web_client=web_client)
    runner = _make_runner(web_client=web_client)
    job = _make_job()
    result = _RunResult(
        status=RunStatus.error,
        error="Connection timeout after 30s",
        duration_ms=30_000,
    )

    await runner._post_footer(job, result, ctx, "1234.5678")

    call_kwargs = web_client.chat_postMessage.call_args.kwargs
    blocks = call_kwargs.get("blocks", [])
    section_blocks = [b for b in blocks if b.get("type") == "section"]
    assert section_blocks, "Expected a section block containing error details"
    error_text = section_blocks[0]["text"]["text"]
    assert "Connection timeout" in error_text, (
        f"Error message not found in section block: {error_text!r}"
    )


@pytest.mark.asyncio
async def test_post_footer_httpx_fallback_when_no_web_client() -> None:
    """_post_footer must fall back to httpx when WebClient is not available."""
    runner = _make_runner(web_client=None)
    ctx = _make_ctx(web_client=None)
    job = _make_job()
    result = _RunResult(status=RunStatus.ok, error=None, duration_ms=2_000)

    replied: list[str] = []

    async def fake_post_slack_reply(c, thread_ts, text, client, job_id) -> None:
        replied.append(text)

    runner._post_slack_reply = fake_post_slack_reply  # type: ignore[method-assign]

    await runner._post_footer(job, result, ctx, "1234.5678")

    assert replied, "httpx fallback _post_slack_reply should have been called"
    assert "ok" in replied[0], (
        f"Status not found in httpx fallback text: {replied[0]!r}"
    )


# ---------------------------------------------------------------------------
# _upload_screenshot — signed URL filenames
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_upload_screenshot_strips_signed_url_query_from_filename(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Signed screenshot URLs carry ``?exp=...&sig=...``; that query string must not
    leak into the Slack filename/title, or Slack can't detect the image extension
    and renders the upload as a generic "Binary" file instead of an image preview.
    """
    from src.cron.runner import _ScreenshotPart

    class _FakeResponse:
        content = b"fake-image-bytes"

        def raise_for_status(self) -> None:
            return None

    class _FakeAsyncClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> _FakeAsyncClient:
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def get(self, url: str) -> _FakeResponse:
            return _FakeResponse()

    monkeypatch.setattr("src.cron.runner.httpx.AsyncClient", _FakeAsyncClient)

    web_client = MagicMock()
    ctx = _make_ctx(web_client=web_client)
    runner = _make_runner(web_client=web_client)
    part = _ScreenshotPart(
        url_path=(
            "/browser-media/testmu/1785226995254_9bc41d02.jpg?exp=1785230598&sig=abc123"
        ),
        description="",
        page_url="",
    )

    await runner._upload_screenshot(ctx, "1234.5678", part, job_id="job-1")

    call_kwargs = web_client.files_upload_v2.call_args.kwargs
    assert call_kwargs["filename"] == "1785226995254_9bc41d02.jpg"
    assert call_kwargs["title"] == "1785226995254_9bc41d02.jpg"


# ---------------------------------------------------------------------------
# _post_bughunt_summary — reset_batch must fire even when posting fails
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_post_bughunt_summary_resets_batch_even_if_formatting_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A crash while building/posting the summary must not skip reset_batch.

    Regression test: the RPC already marked the batch `closed` before this
    method runs, so skipping the reset here would wedge the batch shut
    forever (every future completion is a no-op once `closed = true`).
    """
    reset_mock = MagicMock()
    monkeypatch.setattr("src.cron.runner.bughunt_batch.reset_batch", reset_mock)
    monkeypatch.setattr(
        "src.cron.runner.bughunt_batch.format_summary_blocks",
        MagicMock(side_effect=RuntimeError("boom")),
    )

    runner = _make_runner()
    job = _make_job()
    job.metadata = {"bughuntBatch": "bughunt-nightly"}

    await runner._post_bughunt_summary(job, {"some-job": {"status": "ok"}})

    reset_mock.assert_called_once_with("bughunt-nightly")
