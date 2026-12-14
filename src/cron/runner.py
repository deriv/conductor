"""CronJobRunner: executes a single cron job by running the target agent directly."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx
from google.adk.artifacts import InMemoryArtifactService
from google.adk.runners import Runner
from google.genai import types

from src.adk.runtime import default_run_config, wrap_app
from src.config.settings import settings
from src.cron import bughunt_batch
from src.cron.bughunt_batch import BATCH_METADATA_KEY as _BUGHUNT_BATCH_METADATA_KEY
from src.cron.models import (
    ActiveRunCheckpoint,
    CronJob,
    DeliveryChannel,
    DeliveryMode,
    JobState,
    RunStatus,
)
from src.logging import bind_log_context, clear_log_context, get_logger
from src.plugins.anthropic_error_handler import AnthropicErrorHandlerPlugin
from src.plugins.authorization_context import AuthorizationContextPlugin
from src.plugins.context_summarization import ContextSummarizationPlugin
from src.plugins.llm_usage_ledger import LlmUsageLedgerPlugin
from src.plugins.reflect_and_retry import ReflectAndRetryPlugin
from src.plugins.session_workspace import SessionWorkspacePlugin
from src.plugins.testmu_media import TestMuMediaPlugin
from src.plugins.tool_error_handler import ToolErrorHandlerPlugin
from src.resume import continue_content, session_is_resumable

if TYPE_CHECKING:
    from google.adk.agents import Agent
    from slack_sdk import WebClient

    from src.cron.store import CronJobStore
    from src.session.supabase import SupabaseSessionService

logger = get_logger(__name__)

_SLACK_API_URL = "https://slack.com/api/chat.postMessage"
_MAX_THOUGHT_STATUS_CHARS = 47  # Slack status limit is 50; leave room for "..."

# Session-state flag marking a run as cron-driven, read by agents that otherwise
# require human approval before posting to Slack (see bughunt_agent's prompt).
# Seeded from the runner rather than the job's prompt text so that a Slack user
# cannot talk an agent into believing an interactive turn is unattended.
UNATTENDED_STATE_KEY = "_cron_unattended"


def _cron_session_state(job: CronJob | None = None) -> dict[str, Any]:
    """Initial session state for every cron run."""
    from src.cost.attribution import cost_attribution_state
    from src.cost.domains import first_url_host

    # The job's message usually names the site it scans ("Open https://…") —
    # stamp the host so Cost can split cron spend by project automatically.
    domain = first_url_host(job.payload.message) if job is not None else None
    return {
        UNATTENDED_STATE_KEY: "true",
        # Cron is not a GitHub/CI workflow — Cost "by workflow" ignores these.
        **cost_attribution_state(cost_source="cron", entrypoint="cron", domain=domain),
    }


@dataclass
class _SlackCtx:
    """Bundles Slack delivery parameters for a single run."""

    channel: str
    headers: dict[str, str]
    web_client: WebClient | None = field(default=None)


@dataclass
class _RunResult:
    """Captures the outcome of a run to pass to the footer helper."""

    status: RunStatus
    error: str | None
    duration_ms: int


@dataclass
class _TextPart:
    """A plain-text output part from the agent."""

    text: str
    is_model: bool = True  # False for non-model (thinking) text
    thought: bool = False  # True for Anthropic extended-thinking chunks


@dataclass
class _ScreenshotPart:
    """A browser screenshot to upload to the Slack thread."""

    url_path: str
    description: str
    page_url: str


@dataclass
class _StatusPart:
    """A Slack thread status update (typing indicator)."""

    status: str  # Empty string means clear the status


_AgentOutputPart = _TextPart | _ScreenshotPart | _StatusPart

# Canonical aliases: if a job stores a legacy/alternate agent_id, resolve it to
# the registered name before the registry lookup so both names always work.
_AGENT_ID_ALIASES: dict[str, str] = {
    "discovery_agent": "web_quality_automation_engineer",
}


@dataclass
class _StreamState:
    """Mutable state carried through the streaming loop."""

    all_model_texts: list[str] = field(default_factory=list)
    plan_block_ts: str | None = None
    use_streaming: bool = False


def _format_tool_status(tool_name: str) -> str:
    """Return a human-readable status string for a tool call.

    Mirrors the logic in ``slack_app/utils.py:format_tool_status`` without
    importing from the ``slack_app`` package.
    """
    tool_mappings = {
        "browser_tool": "browsing the web",
        "navigate": "navigating to page",
        "click": "clicking element",
        "type": "typing text",
        "screenshot": "taking screenshot",
        "read_file": "reading a file",
        "write_file": "writing a file",
        "list_files": "listing files",
        "create_branch": "creating branch",
        "create_pr": "creating a pull request",
        "push_changes": "pushing changes",
        "run_command": "running command",
        "search": "searching",
        "get": "retrieving information",
    }
    tool_lower = tool_name.lower()
    for key, value in tool_mappings.items():
        if key == tool_lower or key in tool_lower:
            action = value
            break
    else:
        import re

        readable = re.sub(r"([a-z])([A-Z])", r"\1 \2", tool_name.replace("_", " "))
        action = f"working on {readable.lower()}"

    action = action[0].upper() + action[1:] if action else "Processing"
    return f"{action}..."


class CronJobRunner:
    """Runs a cron job by invoking the appropriate ADK agent and delivering results via Slack.

    On each scheduled fire it:

    1. Looks up the agent instance by ``job.agent_id``.
    2. Creates (or reuses) an ADK session.
    3. Posts a Slack header message (if delivery is configured) to open the thread.
    4. Posts a Stop button so users can interrupt the job from Slack.
    5. Streams agent output parts (text and screenshots) to Slack immediately upon receipt.
    6. Deletes the Stop button and posts a footer reply with the final status and duration.
    7. Updates the ``state`` block of the job in Supabase.
    """

    def __init__(
        self,
        job_store: CronJobStore,
        session_service: SupabaseSessionService,
        agents: dict[str, Agent],
        slack_web_client: WebClient | None = None,
    ) -> None:
        """Initialise the runner.

        Args:
            job_store: The persistent job store (Supabase-backed).
            session_service: ADK session service (Supabase-backed).
            agents: Mapping of ``agent_id`` -> ADK ``Agent`` instance.
            slack_web_client: Optional Slack WebClient used to post interactive
                Block Kit messages (Stop button) and upload screenshot files.
                When ``None`` those features are silently skipped.

        """
        self._store = job_store
        self._session_service = session_service
        self._agents = agents
        self._slack_web_client = slack_web_client
        # Tracks asyncio Tasks for currently-running jobs so they can be cancelled.
        self._running_tasks: dict[str, asyncio.Task[None]] = {}
        self._released_for_deploy: set[str] = set()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run_job(self, job: CronJob, *, resume: bool = False) -> None:
        """Execute *job*.

        This method is safe to call from the scheduler's async event loop.
        Wraps the actual execution in an asyncio.Task so it can be cancelled
        via :meth:`stop_job`.
        """
        existing = self._running_tasks.get(job.id)
        if existing is not None and not existing.done():
            logger.info("cron_runner_skip_already_running", job_id=job.id)
            return
        if (
            not resume
            and job.active_run is not None
            and job.active_run.status in {"running", "interrupted"}
        ):
            logger.info(
                "cron_runner_skip_in_flight",
                job_id=job.id,
                status=job.active_run.status,
            )
            return

        run_id = (
            job.active_run.run_id
            if resume and job.active_run is not None
            else str(uuid.uuid4())
        )

        logger.info(
            f"cron.runner.start: job_id={job.id} run_id={run_id}"
            f" name={job.name} agent_id={job.agent_id} resume={resume}"
        )

        task: asyncio.Task[None] = asyncio.create_task(
            self._run(job, run_id, resume=resume)
        )
        self._running_tasks[job.id] = task
        try:
            await task
        except asyncio.CancelledError:
            # CancelledError propagates from _run after it is re-raised there.
            pass
        finally:
            self._running_tasks.pop(job.id, None)

    async def interrupt_for_deploy(self) -> None:
        """Mark in-flight runs interrupted, then cancel them (no user-stop)."""
        for job_id, task in list(self._running_tasks.items()):
            self._released_for_deploy.add(job_id)
            job = self._store.get_job(job_id)
            checkpoint = None
            if job is not None and job.active_run is not None:
                checkpoint = job.active_run.model_dump(by_alias=True)
                checkpoint["status"] = "interrupted"
                self._store.update_active_run(job_id, checkpoint)
            if not task.done():
                task.cancel()
        logger.info(
            "cron_runner_interrupted_for_deploy",
            job_ids=list(self._released_for_deploy),
        )

    def stop_job(self, job_id: str) -> bool:
        """Request cancellation of a currently-running job execution.

        Cancels a local asyncio task when this replica owns it, and always
        persists ``stopRequested`` on the checkpoint so a replica that does
        not own the task still skips continue after adopt.

        Args:
            job_id: The ID of the job to stop.

        Returns:
            ``True`` if a local task was cancelled or a durable stop was
            written, ``False`` if there is no in-flight run.

        """
        cancelled = False
        task = self._running_tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
            cancelled = True
            logger.info("cron_runner_stop_requested_job_id", job_id=job_id)
        job = self._store.get_job(job_id)
        if job is None or job.active_run is None:
            return cancelled
        if job.active_run.status not in ("running", "interrupted"):
            return cancelled
        checkpoint = job.active_run.model_dump(by_alias=True)
        checkpoint["stopRequested"] = True
        job.active_run = ActiveRunCheckpoint.model_validate(checkpoint)
        try:
            self._store.update_active_run(job_id, checkpoint)
        except Exception:
            logger.exception("cron_runner_durable_stop_write_failed", job_id=job_id)
            return cancelled
        logger.info("cron_runner_durable_stop_requested", job_id=job_id)
        return True

    async def wait_for_running_jobs(self, timeout: float | None = None) -> int:
        """Wait for in-flight job runs to finish.

        Used during shutdown. A cron run is not an HTTP connection, so uvicorn's
        graceful-shutdown connection drain does not cover it: without this wait
        the event loop closes and every in-flight run dies mid-agent-turn.

        Awaiting a task here is safe even though :meth:`run_job` is already
        awaiting it — a :class:`asyncio.Task` supports multiple awaiters.

        Args:
            timeout: Seconds to wait. ``None`` waits with no bound. Production
                drain passes ``GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS`` so in-flight
                cron cannot outlive the HTTP SSE abort window.

        Returns:
            The number of runs still unfinished when the wait expired.

        """
        # Snapshot first: run_job mutates _running_tasks from its own callback.
        tasks = [task for task in self._running_tasks.values() if not task.done()]
        if not tasks:
            return 0

        logger.info(
            "cron_runner_drain_waiting",
            running_jobs=len(tasks),
            timeout_seconds=timeout,
        )
        _done, pending = await asyncio.wait(tasks, timeout=timeout)
        if pending:
            logger.warning(
                "cron_runner_drain_timed_out",
                pending_jobs=len(pending),
                timeout_seconds=timeout,
            )
        else:
            logger.info("cron_runner_drain_completed", drained_jobs=len(tasks))
        return len(pending)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _run(self, job: CronJob, run_id: str, *, resume: bool = False) -> None:
        """Core execution logic: stream agent output to Slack and update job state."""
        started_at_ms = int(time.time() * 1000)
        status = RunStatus.ok
        error: str | None = None

        slack_ctx = self._build_slack_ctx(job)
        thread_ts: str | None = None
        stop_button_ts: str | None = None
        user_id, session_id = self._session_identity(job, run_id)
        if resume and job.active_run is not None:
            user_id = job.active_run.user_id
            session_id = job.active_run.session_id
            thread_ts = job.active_run.thread_ts
            stop_button_ts = job.active_run.stop_button_ts

        if slack_ctx is not None and not resume:
            thread_ts = await self._post_header(job, slack_ctx)
            if thread_ts is not None:
                stop_button_ts = await self._post_stop_button(job, slack_ctx, thread_ts)

        self._write_active_run(
            job,
            run_id=run_id,
            user_id=user_id,
            session_id=session_id,
            status="running",
            thread_ts=thread_ts,
            stop_button_ts=stop_button_ts,
            plan_ts=job.active_run.plan_ts if resume and job.active_run else None,
        )

        try:
            if self._merge_stop_requested(job):
                logger.info(
                    "cron_runner_skipped_stop_requested",
                    job_id=job.id,
                    run_id=run_id,
                    resume=resume,
                )
                status = RunStatus.error
                error = "Job was stopped by user"
            elif slack_ctx is not None:
                await asyncio.wait_for(
                    self._stream_to_slack(
                        job, run_id, slack_ctx, thread_ts, resume=resume
                    ),
                    timeout=job.payload.timeout_seconds,
                )
            else:
                await asyncio.wait_for(
                    self._stream_silent(job, run_id, resume=resume),
                    timeout=job.payload.timeout_seconds,
                )

        except asyncio.CancelledError:
            logger.warning(
                "cron_runner_cancelled_job_id_run_id", id=job.id, run_id=run_id
            )
            if job.id in self._released_for_deploy:
                raise
            status = RunStatus.error
            error = "Job was stopped by user"
            raise
        except TimeoutError:
            logger.warning(
                f"cron.runner.timeout: job_id={job.id} run_id={run_id}"
                f" timeout_seconds={job.payload.timeout_seconds}"
            )
            status = RunStatus.timeout
            error = f"Job timed out after {job.payload.timeout_seconds}s"
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                f"cron.runner.error: job_id={job.id} run_id={run_id} error={exc}"
            )
            status = RunStatus.error
            error = str(exc)
        finally:
            if job.id in self._released_for_deploy:
                self._released_for_deploy.discard(job.id)
                logger.info(
                    "cron_runner_released_for_deploy",
                    job_id=job.id,
                    run_id=run_id,
                )
            else:
                finished_at_ms = int(time.time() * 1000)
                duration_ms = finished_at_ms - started_at_ms

                if slack_ctx is not None and thread_ts is not None:
                    # Clear the typing status indicator before posting the footer.
                    await self._clear_status(slack_ctx, thread_ts)

                    # Remove the stop button before posting the footer.
                    if stop_button_ts is not None:
                        await self._delete_stop_button(slack_ctx, stop_button_ts)

                    result = _RunResult(
                        status=status, error=error, duration_ms=duration_ms
                    )
                    await self._post_footer(job, result, slack_ctx, thread_ts)

                consecutive_errors = (
                    0
                    if status == RunStatus.ok
                    else (job.state.consecutive_errors or 0) + 1
                )
                job.state = JobState(
                    last_run_at_ms=started_at_ms,
                    last_status=status.value,
                    last_duration_ms=duration_ms,
                    consecutive_errors=consecutive_errors,
                )
                self._store.update_job_state(job)

                if job.metadata.get(_BUGHUNT_BATCH_METADATA_KEY):
                    await self._record_bughunt_batch_completion(job, run_id, status)

                logger.info(
                    f"cron.runner.done: job_id={job.id} run_id={run_id}"
                    f" status={status.value} duration_ms={duration_ms}"
                )
                self._store.update_active_run(job.id, None)

    # ------------------------------------------------------------------
    # Bughunt batch fan-in (see src/cron/bughunt_batch.py)
    # ------------------------------------------------------------------

    async def _record_bughunt_batch_completion(
        self, job: CronJob, run_id: str, status: RunStatus
    ) -> None:
        """Fan-in hook: record this job's completion into its shared batch row.

        No-op unless ``job.metadata`` tags the job into a batch. Best-effort
        only — any failure here is logged and swallowed so it can never affect
        the job's own reported status.
        """
        try:
            from discovery_agent.callbacks.context_compression import (  # noqa: PLC0415
                _BUG_FILING_STATE_KEY,
            )

            user_id, session_id = self._session_identity(job, run_id)
            session = await self._session_service.get_session(
                app_name=job.agent_id, user_id=user_id, session_id=session_id
            )
            ledger = (
                session.state.get(_BUG_FILING_STATE_KEY) if session else None
            ) or {}
            channel = ledger.get("bughunt_channel") or {}

            should_post, members = bughunt_batch.record_completion(
                self._store,
                job,
                channel_id=channel.get("channel_id"),
                channel_name=channel.get("name"),
                status=status.value,
            )
            if should_post:
                await self._post_bughunt_summary(job, members)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "cron_runner_bughunt_batch_record_failed", job_id=job.id, error=exc
            )

    async def _post_bughunt_summary(self, job: CronJob, members: dict) -> None:
        """Post the fan-in summary to Slack and clear the batch's scratch row.

        The RPC already marked this batch ``closed`` before we were called, so
        the scratch row MUST be reset here no matter what happens in this
        function — the ``finally`` covers formatting errors and Slack failures
        alike. Without it, an exception here would leave the row permanently
        ``closed`` (the SQL ignores all further completions for a closed
        batch), silently breaking every future cycle until someone manually
        runs ``bughunt_batch_reset``.
        """
        batch_id = job.metadata.get(_BUGHUNT_BATCH_METADATA_KEY)
        try:
            channel = settings.BUGHUNT_BATCH_SUMMARY_SLACK_CHANNEL
            text, blocks = bughunt_batch.format_summary_blocks(batch_id, members)

            if channel and settings.SLACK_BOT_TOKEN:
                if self._slack_web_client is not None:
                    await asyncio.get_event_loop().run_in_executor(
                        None,
                        lambda: self._slack_web_client.chat_postMessage(  # type: ignore[union-attr]
                            channel=channel, text=text, blocks=blocks, mrkdwn=True
                        ),
                    )
                else:
                    async with httpx.AsyncClient(timeout=10) as client:
                        await client.post(
                            _SLACK_API_URL,
                            headers={
                                "Authorization": f"Bearer {settings.SLACK_BOT_TOKEN}",
                                "Content-Type": "application/json",
                            },
                            json={"channel": channel, "text": text, "blocks": blocks},
                        )
            else:
                logger.warning(
                    "cron_runner_bughunt_summary_skipped_no_channel_configured",
                    batch_id=batch_id,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "cron_runner_bughunt_summary_post_failed",
                batch_id=batch_id,
                error=exc,
            )
        finally:
            bughunt_batch.reset_batch(batch_id)
            logger.info("cron_runner_bughunt_batch_summary_posted", batch_id=batch_id)

    async def _stream_to_slack(
        self,
        job: CronJob,
        run_id: str,
        slack_ctx: _SlackCtx,
        thread_ts: str | None,
        *,
        resume: bool = False,
    ) -> None:
        """Run the agent and post output to the Slack thread in real-time.

        Mirrors the normal Slack bot flow: a plan block tracks thinking and
        intermediary steps while the final reply is delivered via the Slack
        streaming message box (``chat.startStream`` / ``chat.stopStream``).

        Falls back to plain thread replies when the WebClient is unavailable.
        """
        if (
            thread_ts is not None
            and slack_ctx.web_client is not None
            and settings.SLACK_STATUS_ENABLED
        ):
            await self._set_status(slack_ctx, thread_ts, settings.SLACK_STATUS_MESSAGE)

        from slack_app.formatters.plan_builder import PlanBuilder

        plan = PlanBuilder()
        state = _StreamState(
            use_streaming=thread_ts is not None and slack_ctx.web_client is not None,
            plan_block_ts=(
                job.active_run.plan_ts
                if resume and job.active_run is not None
                else None
            ),
        )

        async for part in self._iter_agent_output(job, run_id, resume=resume):
            prev_plan = state.plan_block_ts
            if isinstance(part, _TextPart) and thread_ts is not None:
                await self._handle_text_part(part, plan, state, slack_ctx, thread_ts)
            elif isinstance(part, _ScreenshotPart) and thread_ts is not None:
                await self._upload_screenshot(slack_ctx, thread_ts, part, job.id)
            elif isinstance(part, _StatusPart) and thread_ts is not None:
                if part.status:
                    await self._set_status(slack_ctx, thread_ts, part.status)
                else:
                    await self._clear_status(slack_ctx, thread_ts)
            if state.plan_block_ts != prev_plan and job.active_run is not None:
                self._write_active_run(
                    job,
                    run_id=run_id,
                    user_id=job.active_run.user_id,
                    session_id=job.active_run.session_id,
                    status="running",
                    thread_ts=thread_ts,
                    stop_button_ts=job.active_run.stop_button_ts,
                    plan_ts=state.plan_block_ts,
                )

        if thread_ts is not None:
            user_id, session_id = self._session_identity(job, run_id)
            await self._finalise_stream(
                job, slack_ctx, thread_ts, plan, state, user_id, session_id
            )

    async def _handle_text_part(
        self,
        part: _TextPart,
        plan: object,
        state: _StreamState,
        slack_ctx: _SlackCtx,
        thread_ts: str,
    ) -> None:
        """Route a text part to the plan builder or model text collector."""
        if part.thought and part.text.strip():
            plan.buffer_thinking(part.text.strip())  # type: ignore[union-attr]
        elif part.is_model and part.text.strip():
            state.all_model_texts.append(part.text)
            if state.use_streaming:
                plan.add_intermediary_step(part.text.strip())  # type: ignore[union-attr]
                state.plan_block_ts = await self._post_or_update_plan(
                    slack_ctx,
                    thread_ts,
                    plan.build_blocks(),  # type: ignore[union-attr]
                    state.plan_block_ts,
                )
        elif not part.is_model and part.text.strip() and state.use_streaming:
            plan.add_intermediary_step(part.text.strip())  # type: ignore[union-attr]
            state.plan_block_ts = await self._post_or_update_plan(
                slack_ctx,
                thread_ts,
                plan.build_blocks(),  # type: ignore[union-attr]
                state.plan_block_ts,
            )

    async def _finalise_stream(
        self,
        job: CronJob,
        slack_ctx: _SlackCtx,
        thread_ts: str,
        plan: object,
        state: _StreamState,
        user_id: str,
        session_id: str,
    ) -> None:
        """Finalise the plan block and deliver the reply via Block Kit blocks."""
        # Unlike the Slack SSE path (slack_app/handlers/event_handler.py), this
        # runner drives the ADK Runner in-process — an exception here bypasses
        # this method entirely (see `_run`), so if we get here with no model
        # text at all it's a genuinely empty/thought-only run, not a failure
        # we can categorize. Keep the message neutral rather than guessing.
        final_reply = (
            state.all_model_texts[-1]
            if state.all_model_texts
            else (
                "No response from agent — the model returned no visible text. "
                "Try again, or ask for a smaller change."
            )
        )

        # Keep every model text — including the last one — as a step in the
        # plan block so the full reasoning trail stays visible after the run
        # completes, even though the final text is also reused as the
        # streamed reply below.
        plan.flush_remaining()  # type: ignore[union-attr]

        if state.plan_block_ts is not None:
            await self._update_plan_block(
                slack_ctx,
                state.plan_block_ts,
                plan.build_blocks(),  # type: ignore[union-attr]
                "Steps completed",
            )
        elif plan.has_tasks():  # type: ignore[union-attr]
            await self._send_plan_block(
                slack_ctx,
                thread_ts,
                plan.build_blocks(),  # type: ignore[union-attr]
            )

        await self._post_final_reply_blocks(slack_ctx, thread_ts, final_reply, job.id)

        # Post feedback controls below the reply so users can rate the output.
        # Only available when a Slack WebClient is configured; skip for httpx-only
        # delivery and for the "No response from agent" fallback.
        if slack_ctx.web_client is not None and state.all_model_texts:
            # Correlation key shared between the stamped storage_messages row and
            # the feedback button so a rating can target the exact reply.
            reply_key = f"{session_id}:{job.id}"
            try:
                await self._session_service.stamp_slack_reply(
                    app_name=job.agent_id,
                    user_id=user_id,
                    session_id=session_id,
                    slack_message_ts=reply_key,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "cron_runner_failed_to_stamp_reply",
                    job_id=job.id,
                    error=exc,
                )
            await self._post_feedback_buttons(
                slack_ctx,
                thread_ts,
                job.id,
                app_name=job.agent_id,
                session_user_id=user_id,
                session_id=session_id,
                reply_key=reply_key,
            )

    async def _post_feedback_buttons(
        self,
        ctx: _SlackCtx,
        thread_ts: str,
        job_id: str,
        app_name: str,
        session_user_id: str,
        session_id: str,
        reply_key: str,
    ) -> None:
        """Post a feedback controls message at the end of a cron-job reply.

        The button metadata carries the ADK session identity (app/user/session)
        and the ``reply_key`` correlation token so a click persists the rating to
        the matching ``storage_messages`` row via the shared feedback handler.
        """
        import json

        base_meta = {
            "channel": ctx.channel,
            "thread_ts": thread_ts,
            "job_id": job_id,
            "app_name": app_name,
            "session_user_id": session_user_id,
            "session_id": session_id,
            "reply_ts": reply_key,
        }
        meta_str_positive = json.dumps({"rating": "positive", **base_meta})
        meta_str_negative = json.dumps({"rating": "negative", **base_meta})
        blocks = [
            {
                "type": "context_actions",
                "elements": [
                    {
                        "type": "feedback_buttons",
                        "action_id": "feedback",
                        "positive_button": {
                            "text": {"type": "plain_text", "text": "Good Response"},
                            "value": meta_str_positive,
                            "accessibility_label": "Mark this response as good",
                        },
                        "negative_button": {
                            "text": {"type": "plain_text", "text": "Bad Response"},
                            "value": meta_str_negative,
                            "accessibility_label": "Mark this response as bad",
                        },
                    }
                ],
            }
        ]
        try:
            await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: ctx.web_client.chat_postMessage(  # type: ignore[union-attr]
                    channel=ctx.channel,
                    thread_ts=thread_ts,
                    text="Was this response helpful?",
                    blocks=blocks,
                ),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "cron_runner_failed_to_post_feedback_buttons",
                job_id=job_id,
                error=exc,
            )

    async def _post_final_reply_blocks(
        self,
        ctx: _SlackCtx,
        thread_ts: str,
        final_reply: str,
        job_id: str,
    ) -> None:
        """Post the final agent reply using Block Kit blocks.

        When a WebClient is available the text is parsed into Block Kit blocks
        (table extraction, code-block protection, mrkdwn conversion) and posted
        via ``chat.postMessage`` with automatic chunking when the reply is large.

        Falls back to a mrkdwn-formatted ``chat.postMessage`` via httpx when no
        WebClient is configured.
        """
        if ctx.web_client is not None:
            from slack_app.formatters import (  # noqa: PLC0415
                BlockFormatter,
                format_text_for_slack,
            )

            formatter = BlockFormatter()
            blocks = formatter.optimize_blocks(
                formatter.create_blocks_from_text(final_reply)
            )
            fallback_text = format_text_for_slack(final_reply)

            table_count = sum(1 for b in blocks if b.get("type") == "table")
            needs_chunking = len(blocks) > BlockFormatter.MAX_BLOCKS or table_count > 1
            chunks = formatter.chunk_blocks(blocks) if needs_chunking else [blocks]

            for i, chunk in enumerate(chunks):
                chunk_fallback = (
                    fallback_text if i == 0 else f"(continued {i + 1}/{len(chunks)})"
                )
                try:
                    await asyncio.get_event_loop().run_in_executor(
                        None,
                        lambda c=chunk, t=chunk_fallback: (
                            ctx.web_client.chat_postMessage(  # type: ignore[union-attr]
                                channel=ctx.channel,
                                thread_ts=thread_ts,
                                text=t,
                                blocks=c,
                                mrkdwn=True,
                            )
                        ),
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        f"cron.runner.reply_blocks_failed: job_id={job_id}"
                        f" chunk={i} error={exc}"
                    )
            return

        # httpx-only path — apply mrkdwn conversion so bold/headers/lists render
        from slack_app.formatters.markdown import (
            format_text_for_slack as _fmt,  # noqa: PLC0415
        )

        formatted = _fmt(final_reply)
        async with httpx.AsyncClient(timeout=10) as client:
            await self._post_slack_reply(ctx, thread_ts, formatted, client, job_id)

    async def _stream_silent(
        self, job: CronJob, run_id: str, *, resume: bool = False
    ) -> None:
        """Run the agent without posting to Slack (silent delivery mode)."""
        async for _ in self._iter_agent_output(job, run_id, resume=resume):
            pass

    async def _iter_agent_output(
        self, job: CronJob, run_id: str, *, resume: bool = False
    ) -> AsyncIterator[_AgentOutputPart]:
        """Yield each non-empty text part, screenshot, or status event from the ADK agent."""
        resolved_id = _AGENT_ID_ALIASES.get(job.agent_id, job.agent_id)
        agent = self._agents.get(resolved_id)
        if agent is None:
            raise ValueError(
                f"No agent registered for agentId '{job.agent_id}'. "
                f"Available agent IDs: {sorted(self._agents.keys())}"
            )

        user_id, session_id = self._session_identity(job, run_id)
        if resume and job.active_run is not None:
            user_id, session_id = job.active_run.user_id, job.active_run.session_id

        if resume:
            existing = await self._session_service.get_session(
                app_name=job.agent_id,
                user_id=user_id,
                session_id=session_id,
            )
            if not session_is_resumable(existing):
                raise ValueError("Cannot resume this session.")
        else:
            await self._ensure_session(
                agent_id=job.agent_id,
                user_id=user_id,
                session_id=session_id,
                state=_cron_session_state(job),
            )

        adk_runner = Runner(
            app=wrap_app(
                name=job.agent_id,
                root_agent=agent,
                plugins=[
                    AnthropicErrorHandlerPlugin(),
                    AuthorizationContextPlugin(),
                    SessionWorkspacePlugin(),
                    ReflectAndRetryPlugin(
                        max_retries=settings.REFLECT_AND_RETRY_MAX_RETRIES,
                    ),
                    ToolErrorHandlerPlugin(),
                    ContextSummarizationPlugin(),
                    LlmUsageLedgerPlugin(),
                    TestMuMediaPlugin(),
                ],
            ),
            session_service=self._session_service,
            artifact_service=InMemoryArtifactService(),
        )

        message = (
            continue_content()
            if resume
            else types.Content(
                role="user",
                parts=[types.Part(text=job.payload.message)],
            )
        )

        pending_tool_calls = 0
        last_stop_check = 0.0

        bind_log_context(
            session_id=session_id,
            user_id=user_id,
            app_name=job.agent_id,
            job_id=job.id,
            run_id=run_id,
            entrypoint="cron",
            cost_source="cron",
            actor_id=job.created_by,
            actor_label=job.created_by,
        )
        try:
            async for event in adk_runner.run_async(
                user_id=user_id,
                session_id=session_id,
                new_message=message,
                run_config=default_run_config(),
            ):
                now = time.monotonic()
                if now - last_stop_check >= 2.0:
                    last_stop_check = now
                    if self._merge_stop_requested(job):
                        raise asyncio.CancelledError
                try:
                    if hasattr(event, "content") and event.content:
                        content = event.content
                        parts = getattr(content, "parts", None) or []
                        role = getattr(content, "role", "")

                        has_function_call = any(
                            hasattr(p, "function_call") and p.function_call
                            for p in parts
                        )

                        for part in parts:
                            # Tool call starting — emit status and count it.
                            if hasattr(part, "function_call") and part.function_call:
                                pending_tool_calls += 1
                                fc = part.function_call
                                tool_name = getattr(fc, "name", "unknown")
                                if settings.SLACK_STATUS_ENABLED:
                                    yield _StatusPart(
                                        status=_format_tool_status(tool_name)
                                    )

                                # AgentTool calls use a single "request" arg
                                # (ADK's AgentTool._get_declaration() contract).
                                # Emit a delegation step so the specialist invocation
                                # appears in the Slack plan block.
                                fc_args = getattr(fc, "args", {}) or {}
                                if list(fc_args.keys()) == ["request"]:
                                    label = tool_name.replace("_", " ").title()
                                    yield _TextPart(
                                        text=f"Delegating to {label}",
                                        is_model=False,
                                        thought=False,
                                    )

                            # Tool response — emit completion status, decrement counter.
                            elif (
                                hasattr(part, "function_response")
                                and part.function_response
                            ):
                                fr = part.function_response
                                tool_name = getattr(fr, "name", "unknown")
                                if pending_tool_calls > 0:
                                    pending_tool_calls -= 1

                                if settings.SLACK_STATUS_ENABLED:
                                    readable = tool_name.replace("_", " ").title()
                                    # Keep within Slack's 50-char limit
                                    if pending_tool_calls > 0:
                                        max_len = 25
                                        suffix = ", analyzing..."
                                    else:
                                        max_len = 17
                                        suffix = ", analyzing results..."
                                    if len(readable) > max_len:
                                        readable = readable[: max_len - 3] + "..."
                                    yield _StatusPart(
                                        status=f"Completed {readable}{suffix}"
                                    )

                                # Yield screenshot parts when any tool response includes
                                # _slack_screenshot_url (browser_tool, etc.).
                                fr_response = getattr(fr, "response", None)
                                if isinstance(fr_response, dict):
                                    url = fr_response.get("_slack_screenshot_url")
                                    if url:
                                        yield _ScreenshotPart(
                                            url_path=url,
                                            description=fr_response.get(
                                                "_slack_screenshot_description", ""
                                            ),
                                            page_url=fr_response.get(
                                                "_slack_screenshot_page_url", ""
                                            ),
                                        )

                            # Plain text — yield status then the text itself.
                            elif (
                                hasattr(part, "text")
                                and part.text
                                and part.text.strip()
                            ):
                                is_model = role == "model"
                                is_thought = is_model and bool(
                                    getattr(part, "thought", False)
                                )
                                if settings.SLACK_STATUS_ENABLED:
                                    if (
                                        is_model
                                        and not is_thought
                                        and not has_function_call
                                        and pending_tool_calls == 0
                                    ):
                                        yield _StatusPart(
                                            status="Preparing response..."
                                        )
                                    elif not is_model or is_thought:
                                        thought_text = part.text.strip()
                                        if (
                                            len(thought_text)
                                            > _MAX_THOUGHT_STATUS_CHARS
                                        ):
                                            thought_text = (
                                                thought_text[:_MAX_THOUGHT_STATUS_CHARS]
                                                + "..."
                                            )
                                        yield _StatusPart(status=thought_text)
                                yield _TextPart(
                                    text=part.text,
                                    is_model=is_model,
                                    thought=is_thought,
                                )

                except Exception as exc:  # noqa: BLE001
                    logger.debug("cron_runner_event_parse_error", error=exc)
        finally:
            clear_log_context()

    @staticmethod
    def _session_identity(job: CronJob, run_id: str) -> tuple[str, str]:
        """Return the ``(user_id, session_id)`` used for this cron run's session.

        Existing-session jobs reuse ``job.session_key``; otherwise the session is
        unique per run.  Matches the identity used when appending events so
        feedback can be correlated back to the stored ``storage_messages`` rows.
        """
        user_id = f"cron:{job.id}"
        if job.session_target.value == "existing" and job.session_key:
            session_id = job.session_key
        else:
            session_id = f"cron:{job.id}:{run_id}"
        return user_id, session_id

    def _merge_stop_requested(self, job: CronJob) -> bool:
        """True if this replica or another replica persisted a Stop for the run."""
        flag = bool(job.active_run and job.active_run.stop_requested)
        try:
            latest = self._store.get_job(job.id)
        except Exception:
            logger.exception("cron_runner_stop_flag_read_failed", job_id=job.id)
            return flag
        active_run = getattr(latest, "active_run", None)
        if isinstance(active_run, ActiveRunCheckpoint):
            return flag or active_run.stop_requested
        return flag

    def _write_active_run(
        self,
        job: CronJob,
        *,
        run_id: str,
        user_id: str,
        session_id: str,
        status: str,
        thread_ts: str | None,
        stop_button_ts: str | None,
        plan_ts: str | None = None,
    ) -> None:
        checkpoint = {
            "runId": run_id,
            "sessionId": session_id,
            "userId": user_id,
            "status": status,
            "threadTs": thread_ts,
            "stopButtonTs": stop_button_ts,
            "planTs": plan_ts,
            "stopRequested": self._merge_stop_requested(job),
        }
        job.active_run = ActiveRunCheckpoint.model_validate(checkpoint)
        try:
            self._store.update_active_run(job.id, checkpoint)
        except Exception:
            logger.exception("cron_runner_active_run_write_failed", job_id=job.id)

    async def _ensure_session(
        self,
        agent_id: str,
        user_id: str,
        session_id: str,
        state: dict[str, Any] | None = None,
    ) -> None:
        """Create the ADK session if it does not already exist."""
        try:
            existing = await self._session_service.get_session(
                app_name=agent_id,
                user_id=user_id,
                session_id=session_id,
            )
            if existing is not None:
                return
        except Exception as exc:  # noqa: BLE001
            logger.debug("cron_runner_session_check_failed", error=exc)

        try:
            await self._session_service.create_session(
                app_name=agent_id,
                user_id=user_id,
                session_id=session_id,
                state=state or {},
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                f"cron.runner.session_create_failed: agent_id={agent_id}"
                f" session_id={session_id} error={exc}"
            )

    # ------------------------------------------------------------------
    # Slack helpers
    # ------------------------------------------------------------------

    def _build_slack_ctx(self, job: CronJob) -> _SlackCtx | None:
        """Return a ``_SlackCtx`` if Slack delivery is configured, else ``None``.

        Logs the reason for skipping so misconfigured jobs surface in logs.
        """
        delivery = job.delivery
        if delivery.mode == DeliveryMode.silent:
            logger.debug(
                "cron_runner_slack_notify_skipped_job_id_reason_delivery_mode",
                id=job.id,
            )
            return None
        if delivery.channel != DeliveryChannel.slack:
            logger.debug(
                f"cron.runner.slack_notify_skipped: job_id={job.id}"
                f" reason=channel_not_slack channel={delivery.channel}"
            )
            return None
        if not delivery.to:
            logger.warning(
                f"cron.runner.slack_notify_skipped: job_id={job.id}"
                " reason=missing_delivery_to (set delivery_to to a Slack channel ID)"
            )
            return None
        if not settings.SLACK_BOT_TOKEN:
            logger.warning(
                f"cron.runner.slack_notify_skipped: job_id={job.id}"
                " reason=SLACK_BOT_TOKEN_not_set"
            )
            return None
        headers = {
            "Authorization": f"Bearer {settings.SLACK_BOT_TOKEN}",
            "Content-Type": "application/json",
        }
        return _SlackCtx(
            channel=delivery.to,
            headers=headers,
            web_client=self._slack_web_client,
        )

    async def _post_slack_message(
        self,
        ctx: _SlackCtx,
        text: str,
        client: httpx.AsyncClient,
        job_id: str,
    ) -> str | None:
        """Post a top-level Slack message. Returns the message ``ts`` on success."""
        try:
            response = await client.post(
                _SLACK_API_URL,
                headers=ctx.headers,
                json={"channel": ctx.channel, "text": text},
            )
            data = response.json()
            if not data.get("ok"):
                logger.warning(
                    f"cron.runner.slack_post_failed: job_id={job_id}"
                    f" error={data.get('error')}"
                )
                return None
            return data.get("ts")
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "cron_runner_slack_post_error_job_id_error", job_id=job_id, error=exc
            )
            return None

    async def _post_slack_reply(
        self,
        ctx: _SlackCtx,
        thread_ts: str,
        text: str,
        client: httpx.AsyncClient,
        job_id: str,
    ) -> None:
        """Post the final agent reply as a thread message."""
        try:
            response = await client.post(
                _SLACK_API_URL,
                headers=ctx.headers,
                json={"channel": ctx.channel, "thread_ts": thread_ts, "text": text},
            )
            data = response.json()
            if not data.get("ok"):
                logger.warning(
                    f"cron.runner.slack_reply_failed: job_id={job_id}"
                    f" error={data.get('error')}"
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "cron_runner_slack_reply_error_job_id_error", job_id=job_id, error=exc
            )

    async def _post_header(self, job: CronJob, ctx: _SlackCtx) -> str | None:
        """Post the 'job started' header message and return its thread timestamp."""
        plain_text = (
            f":hourglass_flowing_sand: *Cron job started* \u2014 {job.name}\n"
            f"\u2022 Agent: `{job.agent_id}`"
        )

        if ctx.web_client is not None:
            context_elements: list[dict] = [
                {"type": "mrkdwn", "text": f"Agent: `{job.agent_id}`"}
            ]
            task_preview = (job.payload.message or "").strip()
            if task_preview:
                preview = task_preview[:200] + (
                    "..." if len(task_preview) > 200 else ""
                )
                context_elements.append({"type": "mrkdwn", "text": f"Task: {preview}"})

            blocks = [
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": (
                            f":hourglass_flowing_sand: *Cron job started*"
                            f" \u2014 {job.name}"
                        ),
                    },
                },
                {
                    "type": "context",
                    "elements": context_elements,
                },
            ]
            try:
                resp = await asyncio.get_event_loop().run_in_executor(
                    None,
                    lambda: ctx.web_client.chat_postMessage(  # type: ignore[union-attr]
                        channel=ctx.channel,
                        text=plain_text,
                        blocks=blocks,
                        mrkdwn=True,
                    ),
                )
                return str(resp["ts"])
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "cron_runner_header_post_failed_job_id_error", id=job.id, error=exc
                )
                return None

        # httpx fallback
        async with httpx.AsyncClient(timeout=10) as client:
            return await self._post_slack_message(ctx, plain_text, client, job.id)

    async def _set_status(self, ctx: _SlackCtx, thread_ts: str, status: str) -> None:
        """Set the native Slack typing/status indicator on the thread.

        Uses ``assistant.threads.setStatus`` via the SDK WebClient.  Silently
        skips when no WebClient is available or the API call fails.
        """
        if ctx.web_client is None:
            return
        MAX_STATUS_LENGTH = 50
        truncated = (
            status[:MAX_STATUS_LENGTH] if len(status) > MAX_STATUS_LENGTH else status
        )
        try:
            await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: ctx.web_client.api_call(  # type: ignore[union-attr]
                    api_method="assistant.threads.setStatus",
                    json={
                        "status": truncated,
                        "channel_id": ctx.channel,
                        "thread_ts": thread_ts,
                        "loading_messages": [truncated],
                    },
                ),
            )
            logger.debug(
                "cron_runner_status_set_thread_ts_status",
                thread_ts=thread_ts,
                truncated_preview=repr(truncated),
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("cron_runner_status_set_failed", error=exc)

    async def _clear_status(self, ctx: _SlackCtx, thread_ts: str) -> None:
        """Clear the Slack typing indicator on the thread."""
        if ctx.web_client is None:
            return
        try:
            await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: ctx.web_client.api_call(  # type: ignore[union-attr]
                    api_method="assistant.threads.setStatus",
                    json={
                        "status": "",
                        "channel_id": ctx.channel,
                        "thread_ts": thread_ts,
                        "loading_messages": ["finalizing response..."],
                    },
                ),
            )
            logger.debug("cron_runner_status_cleared_thread_ts", thread_ts=thread_ts)
        except Exception as exc:  # noqa: BLE001
            logger.debug("cron_runner_status_clear_failed", error=exc)

    async def _post_stop_button(
        self, job: CronJob, ctx: _SlackCtx, thread_ts: str
    ) -> str | None:
        """Post a Block Kit Stop button into the thread.

        Uses the Slack SDK WebClient so interactive Block Kit payloads are
        supported.  Falls back gracefully when no WebClient is available.

        Args:
            job: The running cron job (its ``id`` is encoded as the button value).
            ctx: Slack context containing channel and optional WebClient.
            thread_ts: Thread timestamp to post the button into.

        Returns:
            The ``ts`` of the posted button message (needed to delete it later),
            or ``None`` if posting failed or WebClient is not configured.

        """
        if ctx.web_client is None:
            logger.debug(
                "cron_runner_stop_button_skipped_job_id_reason_no_web_client", id=job.id
            )
            return None

        blocks = [
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Stop", "emoji": False},
                        "style": "danger",
                        "action_id": "stop_cron_job",
                        "value": job.id,
                    }
                ],
            }
        ]
        try:
            response = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: ctx.web_client.chat_postMessage(  # type: ignore[union-attr]
                    channel=ctx.channel,
                    thread_ts=thread_ts,
                    text="Cron job is running \u2014 click Stop to cancel.",
                    blocks=blocks,
                ),
            )
            ts = response.get("ts")
            logger.debug("cron_runner_stop_button_posted_job_id_ts", id=job.id, ts=ts)
            return ts
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "cron_runner_stop_button_failed_job_id_error", id=job.id, error=exc
            )
            return None

    async def _delete_stop_button(self, ctx: _SlackCtx, stop_button_ts: str) -> None:
        """Delete the Stop button message from the Slack thread."""
        if ctx.web_client is None:
            return
        try:
            await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: ctx.web_client.chat_delete(  # type: ignore[union-attr]
                    channel=ctx.channel,
                    ts=stop_button_ts,
                ),
            )
            logger.debug(
                "cron_runner_stop_button_deleted_ts", stop_button_ts=stop_button_ts
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "cron_runner_stop_button_delete_failed_ts_error",
                stop_button_ts=stop_button_ts,
                error=exc,
            )

    async def _upload_screenshot(
        self,
        ctx: _SlackCtx,
        thread_ts: str,
        part: _ScreenshotPart,
        job_id: str,
    ) -> None:
        """Download a screenshot from the ADK server and upload it to Slack.

        Requires a ``WebClient`` in ``ctx``; silently skips when not available.
        """
        if ctx.web_client is None:
            logger.debug(
                "cron_runner_screenshot_skipped_job_id_reason_no_web_client",
                job_id=job_id,
            )
            return

        adk_base_url = (settings.ADK_BASE_URL or "http://localhost:8000").rstrip("/")
        full_url = adk_base_url + part.url_path
        # Strip the "?exp=...&sig=..." query string appended by sign_media_url() —
        # otherwise Slack can't recognize the extension and shows the file as "Binary".
        filename = part.url_path.rsplit("/", 1)[-1].split("?", 1)[0]

        try:
            async with httpx.AsyncClient(timeout=30) as http:
                response = await http.get(full_url)
                response.raise_for_status()
                image_bytes = response.content
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                f"cron.runner.screenshot_download_failed: job_id={job_id}"
                f" url={full_url} error={exc}"
            )
            return

        comment_parts: list[str] = []
        if part.description:
            comment_parts.append(part.description)
        if part.page_url:
            comment_parts.append(f"<{part.page_url}|{part.page_url}>")
        initial_comment = "\n".join(comment_parts) if comment_parts else None

        try:
            await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: ctx.web_client.files_upload_v2(  # type: ignore[union-attr]
                    channel=ctx.channel,
                    thread_ts=thread_ts,
                    content=image_bytes,
                    filename=filename,
                    title=filename,
                    initial_comment=initial_comment,
                ),
            )
            logger.info(
                "cron_runner_screenshot_uploaded_job_id_file",
                job_id=job_id,
                filename=filename,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                f"cron.runner.screenshot_upload_failed: job_id={job_id}"
                f" file={filename} error={exc}"
            )

    async def _send_plan_block(
        self,
        ctx: _SlackCtx,
        thread_ts: str,
        plan_tasks: list[dict],
        title: str = "Steps completed",
    ) -> str | None:
        """Post a Block Kit plan block into the thread and return its ``ts``."""
        if ctx.web_client is None or not plan_tasks:
            return None
        try:
            resp = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: ctx.web_client.chat_postMessage(  # type: ignore[union-attr]
                    channel=ctx.channel,
                    thread_ts=thread_ts,
                    text=title,
                    blocks=[{"type": "plan", "title": title, "tasks": plan_tasks}],
                ),
            )
            ts = str(resp["ts"])
            logger.debug("cron_runner_plan_block_posted_ts", ts=ts)
            return ts
        except Exception as exc:  # noqa: BLE001
            logger.debug("cron_runner_plan_block_post_failed", error=exc)
            return None

    async def _update_plan_block(
        self,
        ctx: _SlackCtx,
        ts: str,
        plan_tasks: list[dict],
        title: str = "Steps completed",
    ) -> None:
        """Update an existing plan block message in place."""
        if ctx.web_client is None or not plan_tasks:
            return
        try:
            await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: ctx.web_client.chat_update(  # type: ignore[union-attr]
                    channel=ctx.channel,
                    ts=ts,
                    text=title,
                    blocks=[{"type": "plan", "title": title, "tasks": plan_tasks}],
                ),
            )
            logger.debug("cron_runner_plan_block_updated_ts", ts=ts)
        except Exception as exc:  # noqa: BLE001
            logger.debug("cron_runner_plan_block_update_failed", error=exc)

    async def _post_or_update_plan(
        self,
        ctx: _SlackCtx,
        thread_ts: str,
        plan_tasks: list[dict],
        plan_block_ts: str | None,
    ) -> str | None:
        """Post a new plan block or update an existing one. Returns the plan block ts."""
        if plan_block_ts is not None:
            await self._update_plan_block(ctx, plan_block_ts, plan_tasks, "Working...")
            return plan_block_ts
        return await self._send_plan_block(ctx, thread_ts, plan_tasks, "Working...")

    async def _post_footer(
        self,
        job: CronJob,
        result: _RunResult,
        ctx: _SlackCtx,
        thread_ts: str,
    ) -> None:
        """Post the final status/duration footer as a Block Kit thread reply."""
        status_emoji = {
            "ok": ":white_check_mark:",
            "error": ":x:",
            "timeout": ":alarm_clock:",
        }.get(result.status.value, ":grey_question:")
        duration_s = result.duration_ms / 1000

        summary_mrkdwn = (
            f"{status_emoji} *Completed* \u2014 Status: `{result.status.value}`"
            f" \u2014 Duration: {duration_s:.1f}s"
        )

        if ctx.web_client is not None:
            from slack_app.formatters.markdown import (
                format_text_for_slack as _fmt,  # noqa: PLC0415
            )

            blocks: list[dict] = [
                {
                    "type": "context",
                    "elements": [{"type": "mrkdwn", "text": summary_mrkdwn}],
                }
            ]
            if result.error:
                blocks.append(
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": f"\u2022 Error: {_fmt(result.error)}",
                        },
                    }
                )
            fallback_text = summary_mrkdwn
            if result.error:
                fallback_text += f"\n\u2022 Error: {result.error}"
            try:
                await asyncio.get_event_loop().run_in_executor(
                    None,
                    lambda: ctx.web_client.chat_postMessage(  # type: ignore[union-attr]
                        channel=ctx.channel,
                        thread_ts=thread_ts,
                        text=fallback_text,
                        blocks=blocks,
                        mrkdwn=True,
                    ),
                )
                return
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "cron_runner_footer_post_failed_job_id_error", id=job.id, error=exc
                )
                # fall through to httpx

        footer_lines = [summary_mrkdwn]
        if result.error:
            footer_lines.append(f"\u2022 Error: {result.error}")
        footer_text = "\n".join(footer_lines)
        async with httpx.AsyncClient(timeout=10) as client:
            await self._post_slack_reply(ctx, thread_ts, footer_text, client, job.id)
