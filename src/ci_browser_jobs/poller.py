"""Background poller that executes CI browser jobs inside conductor-server.

Runs discovery_agent/spec_agent/spec_coder_agent turns in-process here, where
openclaw-browser is actually reachable, on behalf of GitHub Actions dispatch
workflows that submitted a job via the ci_browser_jobs table (see
supabase/migrations/20260807130000_ci_browser_jobs.sql). Mirrors the Runner
construction in src/cron/runner.py's CronJobRunner._iter_agent_output — same
plugin set, same shared session service. Builder Stop writes ``cancelled`` on
the row; the heartbeat notices and aborts the in-process turn.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from contextlib import aclosing
from typing import Any

from google.adk.agents import Agent
from google.adk.artifacts import InMemoryArtifactService
from google.adk.runners import Runner
from google.adk.sessions import BaseSessionService
from google.genai import types

from src.adk.runtime import default_run_config, wrap_app
from src.callbacks.context_evidence import REINJECT_FILE_CACHE_STATE_KEY
from src.ci_browser_jobs.complete import finalize_job
from src.ci_browser_jobs.lifecycle import job_dashboard, job_is_superseded
from src.ci_browser_jobs.progress import JobProgress, ingest_event
from src.ci_browser_jobs.prompt_envelope import decode_verification_prompt
from src.ci_browser_jobs.store import CiBrowserJobStore
from src.config.settings import settings
from src.cost.attribution import cost_attribution_state, workflow_for_agent
from src.cost.domains import first_url_host, is_ephemeral_host, normalize_host
from src.cron.runner import UNATTENDED_STATE_KEY
from src.logging import bind_log_context, clear_log_context, get_logger
from src.plugins.authorization_context import AuthorizationContextPlugin
from src.plugins.context_summarization import ContextSummarizationPlugin
from src.plugins.llm_usage_ledger import LlmUsageLedgerPlugin
from src.plugins.reflect_and_retry import ReflectAndRetryPlugin
from src.plugins.session_workspace import SessionWorkspacePlugin
from src.plugins.testmu_media import TestMuMediaPlugin
from src.plugins.tool_error_handler import ToolErrorHandlerPlugin
from src.resume import continue_content, session_is_resumable
from src.utils.session_workspace import (
    bind_session_workspace,
    release_session_workspace,
)

logger = get_logger(__name__)

_POLL_INTERVAL_S = 10
_HEARTBEAT_INTERVAL_S = 15
_CANCEL_POLL_S = 1
_MAX_CONCURRENT_JOBS = 3


def _ci_browser_workflow(force_agent: str) -> str:
    """Workflow label for Cost; never blank for ci-browser pipeline jobs."""
    return workflow_for_agent(force_agent) or "ci-browser"


def _ci_browser_domain(job: dict[str, Any] | None, prompt: str) -> str | None:
    """Target host for Cost project attribution (None when not derivable).

    Prefers the dispatch URL the workflow supplied; falls back to the first
    usable URL in the prompt. Throwaway preview hosts are not identities —
    verify runs carry ``repository`` for those instead.
    """
    if job is None:
        return None
    dash = job_dashboard(job)
    inputs = dash.get("dispatch_inputs")
    url = str(inputs.get("url") or "") if isinstance(inputs, dict) else ""
    host = normalize_host(url) if url else None
    if host and not is_ephemeral_host(host):
        return host
    return first_url_host(prompt)


class CiBrowserJobPoller:
    """Polls ci_browser_jobs and runs each claimed job's agent turn in-process."""

    def __init__(
        self,
        *,
        store: CiBrowserJobStore,
        session_service: BaseSessionService,
        agents: dict[str, Agent],
    ) -> None:
        self._store = store
        self._session_service = session_service
        self._agents = agents
        self._semaphore = asyncio.Semaphore(_MAX_CONCURRENT_JOBS)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._poll_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._stopping = False
        # job_id -> running agent task; drained on stop() so redeploy fails
        # every claimed job instead of leaving rows stuck as running.
        self._active_jobs: dict[str, asyncio.Task[None]] = {}

    def start(self) -> None:
        if self._poll_thread is not None:
            return
        self._stopping = False
        self._stop_event.clear()
        self._loop = asyncio.get_running_loop()
        # Claim on a side thread: synchronous ADK tools/callbacks can block the
        # server event loop for >60s (same reason heartbeats are threaded). An
        # asyncio poll loop would miss pending jobs for that whole window and
        # the client stale-RPC would fail them as "poller unavailable".
        self._poll_thread = threading.Thread(
            target=self._poll_loop_sync,
            daemon=True,
            name="ci-browser-job-poller",
        )
        self._poll_thread.start()
        logger.info("ci_browser_job_poller_started")

    async def stop(self) -> None:
        """Halt new claims, release in-flight jobs for resume, then cancel them."""
        self._stopping = True
        self._stop_event.set()
        if self._poll_thread is not None:
            await asyncio.to_thread(self._poll_thread.join, 5.0)
            self._poll_thread = None

        active = list(self._active_jobs.items())
        # Heartbeats still run until _run_job's finally. Write interrupted first
        # so the stale-fail window is not crossed before the new poller claims.
        for job_id, _task in active:
            try:
                await self._store.mark_interrupted(job_id)
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "ci_browser_job_mark_interrupted_failed",
                    job_id=job_id,
                    error=str(exc),
                )
        for _job_id, task in active:
            task.cancel()
        if active:
            await asyncio.gather(*(task for _, task in active), return_exceptions=True)
        self._active_jobs.clear()

    def _poll_loop_sync(self) -> None:
        """Claim pending jobs even when the ADK event loop is blocked."""
        while not self._stop_event.is_set():
            job = None
            try:
                job = self._store.claim_next_sync()
                if job is not None:
                    loop = self._loop
                    if loop is None or loop.is_closed():
                        break
                    heartbeat, heartbeat_stop = self._start_heartbeat(job["id"], job)
                    asyncio.run_coroutine_threadsafe(
                        self._adopt_job(job, heartbeat, heartbeat_stop), loop
                    )
                reaped = self._store.reap_stale_sync()
                if reaped:
                    loop = self._loop
                    if loop is not None and not loop.is_closed():
                        for row in reaped:
                            asyncio.run_coroutine_threadsafe(
                                self._notify(
                                    row,
                                    agent_status=str(row.get("status") or "failed"),
                                    result_text=str(row.get("result_text") or ""),
                                ),
                                loop,
                            )
            except Exception as exc:  # noqa: BLE001
                # Keep claiming: an adopt/heartbeat error must not kill the
                # thread or pending rows sit until poll_status false-fails them.
                logger.error("ci_browser_job_poller_claim_failed", error=str(exc))
            if job is not None:
                continue
            if self._stop_event.wait(_POLL_INTERVAL_S):
                break

    def _start_heartbeat(
        self, job_id: str, job: dict[str, Any] | None = None
    ) -> tuple[threading.Thread, threading.Event]:
        """Start liveness pings immediately after claim, before the event loop runs."""
        heartbeat_stop = threading.Event()
        heartbeat = threading.Thread(
            target=self._heartbeat_loop,
            args=(job_id, heartbeat_stop, job),
            daemon=True,
            name=f"ci-browser-heartbeat-{job_id}",
        )
        heartbeat.start()
        return heartbeat, heartbeat_stop

    async def _adopt_job(
        self,
        job: dict[str, Any],
        heartbeat: threading.Thread,
        heartbeat_stop: threading.Event,
    ) -> None:
        job_id = job["id"]
        task = asyncio.create_task(
            self._run_job(job, heartbeat=heartbeat, heartbeat_stop=heartbeat_stop)
        )
        self._active_jobs[job_id] = task
        task.add_done_callback(lambda _t, jid=job_id: self._active_jobs.pop(jid, None))
        await self._notify(job, agent_status="running")

    async def _cancel_active_job(self, job_id: str) -> None:
        """Abort a turn whose row is no longer running (Builder Stop)."""
        task = self._active_jobs.get(job_id)
        if task is not None and not task.done():
            task.cancel()

    async def _notify(
        self,
        job: dict[str, Any],
        *,
        agent_status: str,
        result_text: str = "",
    ) -> None:
        await asyncio.to_thread(
            finalize_job, job, agent_status=agent_status, result_text=result_text
        )

    async def _run_job(
        self,
        job: dict[str, Any],
        heartbeat: threading.Thread | None = None,
        heartbeat_stop: threading.Event | None = None,
    ) -> None:
        job_id = job["id"]
        force_agent = job["force_agent"]
        prompt = job["prompt"]
        # A dedicated thread keeps liveness independent of the agent event
        # loop, which synchronous tools or callbacks can block for >60s.
        if heartbeat is None or heartbeat_stop is None:
            heartbeat, heartbeat_stop = self._start_heartbeat(job_id, job)
        try:
            async with self._semaphore:
                try:
                    result_text = await self._run_agent_turn(
                        force_agent, prompt, job=job
                    )
                    await self._store.mark_done(
                        job_id, status="completed", result_text=result_text
                    )
                    await self._notify(
                        job, agent_status="completed", result_text=result_text
                    )
                except asyncio.CancelledError:
                    # Builder Stop already wrote cancelled; notify so GitHub
                    # check runs close. Deploy interrupt with a session is
                    # continued by the new replica (it finalizes). No session
                    # means stop() already failed the row — finalize here.
                    if not self._stopping:
                        await self._notify(
                            job,
                            agent_status="cancelled",
                            result_text="Stopped from Builder",
                        )
                    elif not (job.get("user_id") and job.get("session_id")):
                        await self._notify(
                            job,
                            agent_status="failed",
                            result_text="Interrupted before a session was saved.",
                        )
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.error("ci_browser_job_failed", job_id=job_id, error=str(exc))
                    await self._store.mark_done(
                        job_id, status="failed", result_text=str(exc)
                    )
                    await self._notify(job, agent_status="failed", result_text=str(exc))
        finally:
            heartbeat_stop.set()
            await asyncio.to_thread(heartbeat.join)

    def _heartbeat_loop(
        self,
        job_id: str,
        stop: threading.Event,
        job: dict[str, Any] | None = None,
    ) -> None:
        """Keep updated_at fresh independently of the agent event loop.

        Heartbeats stay sparse (liveness). Status is polled every second so
        Builder Stop is not stuck behind the heartbeat interval.
        """
        last_beat = 0.0
        while not stop.is_set():
            try:
                now = time.monotonic()
                due = last_beat == 0.0 or (now - last_beat) >= _HEARTBEAT_INTERVAL_S
                still_running = (
                    self._store.heartbeat(job_id)
                    if due
                    else self._store.is_running(job_id)
                )
                if due:
                    last_beat = now
                    if still_running and job is not None and job_is_superseded(job):
                        self._store.cancel_running_sync(
                            job_id,
                            result_text="Stopped: stage already completed",
                        )
                        still_running = False
                if not still_running:
                    loop = self._loop
                    if loop is not None and not loop.is_closed():
                        asyncio.run_coroutine_threadsafe(
                            self._cancel_active_job(job_id), loop
                        )
                    break
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "ci_browser_job_heartbeat_failed",
                    job_id=job_id,
                    error=str(exc),
                )
            stop.wait(_CANCEL_POLL_S)

    async def _run_agent_turn(
        self,
        force_agent: str,
        prompt: str,
        *,
        job: dict[str, Any] | None = None,
    ) -> str:
        agent = self._agents.get(force_agent)
        if agent is None:
            raise ValueError(
                f"No agent registered for force_agent {force_agent!r}. "
                f"Available: {sorted(self._agents.keys())}"
            )

        saved_user = str((job or {}).get("user_id") or "")
        saved_session = str((job or {}).get("session_id") or "")
        job_status = str((job or {}).get("status") or "")
        app_name = force_agent
        workflow = _ci_browser_workflow(force_agent)
        prompt_state: dict[str, Any] = {}
        resume = False
        existing = None

        if saved_user and saved_session:
            user_id = saved_user
            session_id = saved_session
            existing = await self._session_service.get_session(
                app_name=app_name,
                user_id=user_id,
                session_id=session_id,
            )
            resume = session_is_resumable(existing)
        elif job_status == "interrupted":
            # claim_next rewrites interrupted → running before we see the row.
            # stop()/SQL must fail interrupted-without-ids so they are never
            # claimed; this branch is the leftover in-process path.
            raise ValueError("Cannot resume this session.")
        else:
            user_id = f"ci-browser-job-{uuid.uuid4().hex[:8]}"
            session_id = str(uuid.uuid4())
            if job is not None:
                saved = await self._store.save_session(
                    job["id"], user_id=user_id, session_id=session_id
                )
                if not saved:
                    raise ValueError("Interrupted before a session was saved.")
                job["user_id"] = user_id
                job["session_id"] = session_id

        if force_agent == "discovery_agent_verify" and not resume:
            prompt, prompt_state = decode_verification_prompt(prompt)
        if force_agent in {
            "spec_agent",
            "spec_coder_agent",
            "spec_coder_agent_non_ui",
            "discovery_agent_explore",
            "discovery_agent_verify",
            "issue_to_pr_agent",
            "code_reviewer_agent",
            "security_reviewer_agent",
        }:
            prompt_state[REINJECT_FILE_CACHE_STATE_KEY] = False

        if not resume and existing is None:
            await self._session_service.create_session(
                app_name=app_name,
                user_id=user_id,
                session_id=session_id,
                # Seeded by the runner, not the job's prompt text, so nothing in
                # the prompt can talk the agent into believing it's an
                # interactive session — same convention as cron (UNATTENDED_STATE_KEY).
                state={
                    **prompt_state,
                    UNATTENDED_STATE_KEY: "true",
                    **cost_attribution_state(
                        cost_source="ci_browser",
                        entrypoint="ci_browser",
                        workflow=workflow,
                        repository=str(job_dashboard(job).get("repository") or "")
                        if job
                        else None,
                        domain=_ci_browser_domain(job, prompt),
                    ),
                },
            )
        # ponytail: never delete_session here — FK CASCADE wipes storage_messages
        # (usage_metadata), which dropped CI browser LiteLLM spend from Cost.
        # Ephemeral user ids (ci-browser-job-*) stay out of Slack UX; ledger also
        # records usage independently of session lifetime.
        runner = Runner(
            app=wrap_app(
                name=app_name,
                root_agent=agent,
                plugins=[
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
        return await _run_turn(
            runner,
            user_id,
            session_id,
            prompt,
            workflow=workflow,
            resume=resume,
            job_id=str(job["id"]) if job else None,
            store=self._store if job else None,
            progress_seed=job.get("progress") if job else None,
        )


async def _run_turn(
    runner: Runner,
    user_id: str,
    session_id: str,
    prompt: str,
    *,
    workflow: str,
    resume: bool = False,
    job_id: str | None = None,
    store: CiBrowserJobStore | None = None,
    progress_seed: object | None = None,
) -> str:
    """Run one agent turn and return its final response text.

    Same shape as the ``_run_turn`` helper the pre-queue dispatch scripts
    used (e.g. scripts/discovery/run_discovery_agent.py) — kept as a
    standalone function so tests can patch it instead of reaching into
    Runner/event internals.
    """
    content = (
        continue_content()
        if resume
        else types.Content(role="user", parts=[types.Part(text=prompt)])
    )
    final_response_text = "Agent did not produce a final response."
    progress = JobProgress.from_snapshot(progress_seed)
    bind_log_context(
        session_id=session_id,
        user_id=user_id,
        entrypoint="ci_browser",
        cost_source="ci_browser",
        workflow=workflow,
    )
    try:
        bind_session_workspace(session_id)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "failed_to_bind_session_workspace",
            session_id=session_id,
            error=str(exc),
        )
    try:
        async with aclosing(
            runner.run_async(
                user_id=user_id,
                session_id=session_id,
                new_message=content,
                run_config=default_run_config(),
            )
        ) as events:
            async for event in events:
                ingest_event(progress, event)
                await _flush_progress(store, job_id, progress)
                if event.is_final_response():
                    if event.content and event.content.parts:
                        text = "".join(
                            part.text
                            for part in event.content.parts
                            if part.text and not part.thought
                        )
                        final_response_text = text or final_response_text
                    elif event.actions and event.actions.escalate:
                        final_response_text = (
                            f"Agent escalated: "
                            f"{event.error_message or 'No specific message.'}"
                        )
                # Drain the invocation: specialist answers and after-agent
                # cleanup can precede the root agent's actual final report.
            await _flush_progress(store, job_id, progress, force=True)
    finally:
        release_session_workspace()
        clear_log_context()
    return final_response_text


async def _flush_progress(
    store: CiBrowserJobStore | None,
    job_id: str | None,
    progress: JobProgress,
    *,
    force: bool = False,
) -> None:
    if store is None or not job_id:
        return
    snapshot = progress.take_if_due(time.monotonic(), force=force)
    if snapshot is None:
        return
    try:
        await store.update_progress(job_id, snapshot)
    except Exception as exc:  # noqa: BLE001 — dashboard must not fail the agent
        logger.warning(
            "ci_browser_job_progress_write_failed",
            job_id=job_id,
            error_type=type(exc).__name__,
        )
