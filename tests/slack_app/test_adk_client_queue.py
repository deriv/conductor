"""Tests for ADK stream slot queue position accounting."""

from __future__ import annotations

import logging
import threading
import time
from unittest.mock import patch

import httpx
import pytest

from slack_app.clients.adk_client import (
    _STREAM_RESUME_MAX_RETRIES,
    ADKClient,
    StreamSlotAcquisition,
)

BLOCKED_WAITER_COUNT = 3


def _make_client(
    stream_max_connections: int = 100,
    stream_queue_timeout: float = 600.0,
    timeout: float = 3000.0,
) -> ADKClient:
    return ADKClient(
        base_url="http://localhost:8000",
        app_name="slack_orchestrator",
        internal_service_token="test-token",
        timeout=timeout,
        stream_max_connections=stream_max_connections,
        stream_queue_timeout=stream_queue_timeout,
    )


class TestStreamSlotQueuePosition:
    """ADK stream slot queue position accounting."""

    def test_queue_ahead_excludes_active_stream_holders(self) -> None:
        """Running streams must not inflate queued_ahead for new waiters."""
        client = _make_client(stream_max_connections=1, stream_queue_timeout=10.0)
        slot_taken = threading.Event()
        release_slot = threading.Event()
        ahead_for_waiter: list[int] = []

        def hold_slot() -> None:
            with client.hold_stream_slot():
                slot_taken.set()
                release_slot.wait(timeout=5.0)

        holder = threading.Thread(target=hold_slot, daemon=True)
        holder.start()
        assert slot_taken.wait(timeout=2.0)

        waiter_ready = threading.Event()

        def wait_for_slot() -> None:
            with client.hold_stream_slot() as slot:
                ahead_for_waiter.append(slot.queued_ahead)
            waiter_ready.set()

        waiter = threading.Thread(target=wait_for_slot, daemon=True)
        waiter.start()
        time.sleep(0.2)
        release_slot.set()
        assert waiter_ready.wait(timeout=5.0)

        assert ahead_for_waiter == [0]

    def test_queue_depth_grows_one_per_blocked_waiter(self) -> None:
        """queued_requests tracks acquire() waiters, not active stream holders."""
        client = _make_client(stream_max_connections=1, stream_queue_timeout=10.0)
        slot_taken = threading.Event()
        release_slot = threading.Event()

        def hold_slot() -> None:
            with client.hold_stream_slot():
                slot_taken.set()
                release_slot.wait(timeout=5.0)

        holder = threading.Thread(target=hold_slot, daemon=True)
        holder.start()
        assert slot_taken.wait(timeout=2.0)
        assert client.queued_requests == 0

        threads: list[threading.Thread] = []

        def wait_for_slot() -> None:
            with client.hold_stream_slot():
                pass

        for _ in range(BLOCKED_WAITER_COUNT):
            thread = threading.Thread(target=wait_for_slot, daemon=True)
            thread.start()
            threads.append(thread)
            time.sleep(0.05)

        assert client.queued_requests == BLOCKED_WAITER_COUNT
        release_slot.set()
        for thread in threads:
            thread.join(timeout=5.0)

    def test_queue_notice_callback_runs_before_slot_is_released(self) -> None:
        """Users should be notified while their request is still waiting."""
        client = _make_client(stream_max_connections=1, stream_queue_timeout=10.0)
        slot_taken = threading.Event()
        release_slot = threading.Event()
        callback_seen = threading.Event()
        waiter_acquired = threading.Event()
        snapshots: list[tuple[int, int, bool]] = []

        def hold_slot() -> None:
            with client.hold_stream_slot():
                slot_taken.set()
                release_slot.wait(timeout=5.0)

        holder = threading.Thread(target=hold_slot, daemon=True)
        holder.start()
        assert slot_taken.wait(timeout=2.0)

        def wait_for_slot() -> None:
            def on_queue_wait_start(slot: StreamSlotAcquisition) -> None:
                snapshots.append(
                    (
                        slot.active_streams_at_enqueue,
                        slot.stream_max_connections,
                        slot.slots_full_at_enqueue,
                    )
                )
                callback_seen.set()

            with client.hold_stream_slot(on_queue_wait_start=on_queue_wait_start):
                waiter_acquired.set()

        waiter = threading.Thread(target=wait_for_slot, daemon=True)
        waiter.start()

        assert callback_seen.wait(timeout=2.0)
        assert not waiter_acquired.is_set()
        assert snapshots == [(1, 1, True)]

        release_slot.set()
        waiter.join(timeout=5.0)

    def test_acquire_timeout_does_not_release_semaphore(self) -> None:
        """A timed-out acquire must not release a slot that was never taken."""
        client = _make_client(stream_max_connections=1, stream_queue_timeout=0.1)
        slot_taken = threading.Event()
        release_slot = threading.Event()
        timeout_seen = threading.Event()

        def hold_slot() -> None:
            with client.hold_stream_slot():
                slot_taken.set()
                release_slot.wait(timeout=5.0)

        holder = threading.Thread(target=hold_slot, daemon=True)
        holder.start()
        assert slot_taken.wait(timeout=2.0)
        assert client.active_streams == 1

        def wait_for_slot() -> None:
            try:
                with client.hold_stream_slot():
                    pass
            except httpx.PoolTimeout:
                timeout_seen.set()

        waiter = threading.Thread(target=wait_for_slot, daemon=True)
        waiter.start()
        assert timeout_seen.wait(timeout=2.0)
        waiter.join(timeout=2.0)

        assert client.active_streams == 1
        assert not client._stream_semaphore.acquire(blocking=False)
        release_slot.set()
        holder.join(timeout=5.0)


class TestStreamRetryOnConnectionDrop:
    """Retry behaviour for connection drops mid-``run_sse`` (e.g. rolling deploys)."""

    def test_run_agent_stream_uses_retry_wrapper(self) -> None:
        """run_agent_stream must go through _iter_sse_stream_with_retry.

        Guards against silently reverting to the un-retried _iter_sse_stream
        call - a two-line change with no other test covering it directly.
        """
        client = _make_client()

        def fake_retry(payload, stop_event):  # noqa: ANN001, ARG001
            yield {"content": {"parts": [{"text": "ok"}]}}

        with patch.object(
            client, "_iter_sse_stream_with_retry", side_effect=fake_retry
        ) as mock_retry:
            events = list(
                client.run_agent_stream(
                    "hello",
                    "user-1",
                    "session-1",
                    slot_held=True,
                )
            )

        mock_retry.assert_called_once()
        assert events == [{"content": {"parts": [{"text": "ok"}]}}]

    def test_run_agent_stream_slot_held_false_uses_retry_wrapper(self) -> None:
        """The default slot_held=False path must also use the retry wrapper.

        Complements test_run_agent_stream_uses_retry_wrapper (slot_held=True)
        and test_slot_remains_held_across_retry_backoff (which exercises this
        path behaviorally but doesn't assert the wrapper was called) with a
        direct assertion on the with self.hold_stream_slot(): ... call site.
        """
        client = _make_client()

        def fake_retry(payload, stop_event):  # noqa: ANN001, ARG001
            yield {"content": {"parts": [{"text": "ok"}]}}

        with patch.object(
            client, "_iter_sse_stream_with_retry", side_effect=fake_retry
        ) as mock_retry:
            events = list(client.run_agent_stream("hello", "user-1", "session-1"))

        mock_retry.assert_called_once()
        assert events == [{"content": {"parts": [{"text": "ok"}]}}]

    def test_slot_remains_held_across_retry_backoff(self) -> None:
        """The stream semaphore slot must stay held for the whole retry loop.

        Goes through the real hold_stream_slot() (slot_held=False, the
        default) rather than mocking it, so a future refactor that
        accidentally releases and re-acquires the slot between attempts
        would show active_streams dropping to 0 during backoff.
        """
        client = _make_client(stream_max_connections=1)
        attempts: list[int] = []
        active_during_backoff: list[int] = []

        def fake_iter_sse_stream(payload, stop_event):  # noqa: ANN001, ARG001
            attempts.append(1)
            if len(attempts) == 1:
                raise httpx.RemoteProtocolError("peer closed connection")
            yield {"content": {"parts": [{"text": "ok"}]}}

        def fake_sleep(seconds: float) -> None:  # noqa: ARG001
            active_during_backoff.append(client.active_streams)

        with (
            patch.object(client, "_iter_sse_stream", side_effect=fake_iter_sse_stream),
            patch("slack_app.clients.adk_client.time.sleep", side_effect=fake_sleep),
        ):
            events = list(client.run_agent_stream("hello", "user-1", "session-1"))

        assert active_during_backoff == [1]  # slot held, not released mid-retry
        assert events == [{"content": {"parts": [{"text": "ok"}]}}]

    def test_retries_when_no_events_yielded_before_error(self) -> None:
        """A dropped connection before any event arrives should be retried."""
        client = _make_client()
        attempts: list[dict] = []

        def fake_iter_sse_stream(payload, stop_event):  # noqa: ANN001, ARG001
            attempts.append(payload)
            if len(attempts) == 1:
                raise httpx.RemoteProtocolError("peer closed connection")
            yield {"content": {"parts": [{"text": "ok"}]}}

        original = {
            "appName": "slack_orchestrator",
            "userId": "user-1",
            "sessionId": "session-1",
            "newMessage": {"role": "user", "parts": [{"text": "hello"}]},
            "streaming": False,
        }
        with (
            patch.object(client, "_iter_sse_stream", side_effect=fake_iter_sse_stream),
            patch("slack_app.clients.adk_client.time.sleep"),
        ):
            events = list(client._iter_sse_stream_with_retry(original, None))

        assert len(attempts) == 2
        assert attempts[0] is original
        assert attempts[1] is original
        assert "resumeSession" not in attempts[1]
        assert events == [{"content": {"parts": [{"text": "ok"}]}}]

    def test_mid_stream_drop_reconnects_as_resume(self) -> None:
        """After the first event, a drop must resume without replaying newMessage."""
        client = _make_client()
        payloads: list[dict] = []

        def fake_iter_sse_stream(payload, stop_event):  # noqa: ANN001, ARG001
            payloads.append(payload)
            if not payload.get("resumeSession"):
                yield {"content": {"parts": [{"text": "partial"}]}}
                raise httpx.RemoteProtocolError("peer closed connection")
            yield {"content": {"parts": [{"text": "continued"}]}}

        original = {
            "appName": "slack_orchestrator",
            "userId": "user-1",
            "sessionId": "session-1",
            "newMessage": {"role": "user", "parts": [{"text": "original query"}]},
            "streaming": False,
            "authContext": {"slack_user_id": "U1"},
        }
        with (
            patch.object(client, "_iter_sse_stream", side_effect=fake_iter_sse_stream),
            patch("slack_app.clients.adk_client.time.sleep"),
        ):
            events = list(client._iter_sse_stream_with_retry(original, None))

        assert events == [
            {"content": {"parts": [{"text": "partial"}]}},
            {"content": {"parts": [{"text": "continued"}]}},
        ]
        assert payloads[0] is original
        assert payloads[1]["resumeSession"] is True
        assert "newMessage" not in payloads[1]
        assert payloads[1]["sessionId"] == "session-1"
        assert payloads[1]["authContext"] == {"slack_user_id": "U1"}

    def test_resume_retries_exhausted_raise(self) -> None:
        """A deploy drop after events must still surface if resume never works."""
        client = _make_client()
        payloads: list[dict] = []

        def fake_iter_sse_stream(payload, stop_event):  # noqa: ANN001, ARG001
            payloads.append(payload)
            if not payload.get("resumeSession"):
                yield {"content": {"parts": [{"text": "partial"}]}}
            raise httpx.ReadError("connection reset")

        original = {
            "appName": "slack_orchestrator",
            "userId": "user-1",
            "sessionId": "session-1",
            "newMessage": {"role": "user", "parts": [{"text": "hello"}]},
            "streaming": False,
        }
        with (
            patch.object(client, "_iter_sse_stream", side_effect=fake_iter_sse_stream),
            patch("slack_app.clients.adk_client.time.sleep"),
        ):
            gen = client._iter_sse_stream_with_retry(original, None)
            assert next(gen) == {"content": {"parts": [{"text": "partial"}]}}
            with pytest.raises(httpx.ReadError):
                list(gen)

        assert len(payloads) == 1 + _STREAM_RESUME_MAX_RETRIES
        assert payloads[0] is original
        assert all(p.get("resumeSession") is True for p in payloads[1:])
        assert all("newMessage" not in p for p in payloads[1:])

    def test_http_error_after_events_does_not_resume(self) -> None:
        """4xx/5xx after partial output must not be turned into a resume."""
        client = _make_client()
        payloads: list[dict] = []
        http_err = httpx.HTTPStatusError(
            "server error",
            request=httpx.Request("POST", "http://localhost:8000/run_sse"),
            response=httpx.Response(500),
        )

        def fake_iter_sse_stream(payload, stop_event):  # noqa: ANN001, ARG001
            payloads.append(payload)
            yield {"content": {"parts": [{"text": "partial"}]}}
            raise http_err

        with patch.object(client, "_iter_sse_stream", side_effect=fake_iter_sse_stream):
            gen = client._iter_sse_stream_with_retry(
                {
                    "appName": "slack_orchestrator",
                    "userId": "user-1",
                    "sessionId": "session-1",
                    "newMessage": {"role": "user", "parts": [{"text": "hello"}]},
                },
                None,
            )
            assert next(gen) == {"content": {"parts": [{"text": "partial"}]}}
            with pytest.raises(httpx.HTTPStatusError):
                list(gen)

        assert len(payloads) == 1
        assert "resumeSession" not in payloads[0]

    def test_http_503_after_events_reconnects_as_resume(self) -> None:
        """A draining conductor-server 503 must resume, not post HTTP_ERROR_MESSAGE."""
        client = _make_client()
        payloads: list[dict] = []
        request = httpx.Request("POST", "http://localhost:8000/run_sse")
        http_err = httpx.HTTPStatusError(
            "unavailable",
            request=request,
            response=httpx.Response(503, request=request),
        )

        def fake_iter_sse_stream(payload, stop_event):  # noqa: ANN001, ARG001
            payloads.append(payload)
            if not payload.get("resumeSession"):
                yield {"content": {"parts": [{"text": "partial"}]}}
                raise http_err
            yield {"content": {"parts": [{"text": "continued"}]}}

        original = {
            "appName": "slack_orchestrator",
            "userId": "user-1",
            "sessionId": "session-1",
            "newMessage": {"role": "user", "parts": [{"text": "original query"}]},
            "streaming": False,
        }
        with (
            patch.object(client, "_iter_sse_stream", side_effect=fake_iter_sse_stream),
            patch("slack_app.clients.adk_client.time.sleep"),
        ):
            events = list(client._iter_sse_stream_with_retry(original, None))

        assert events == [
            {"content": {"parts": [{"text": "partial"}]}},
            {"content": {"parts": [{"text": "continued"}]}},
        ]
        assert payloads[1]["resumeSession"] is True
        assert "newMessage" not in payloads[1]

    def test_does_not_retry_non_transient_errors(self) -> None:
        """Application errors (e.g. HTTP 4xx/5xx) must never be retried."""
        client = _make_client()
        attempts: list[int] = []
        http_err = httpx.HTTPStatusError(
            "server error",
            request=httpx.Request("POST", "http://localhost:8000/run_sse"),
            response=httpx.Response(500),
        )

        def fake_iter_sse_stream(payload, stop_event):  # noqa: ANN001, ARG001
            attempts.append(1)
            raise http_err

        with (
            patch.object(client, "_iter_sse_stream", side_effect=fake_iter_sse_stream),
            patch("slack_app.clients.adk_client.time.sleep"),
        ):
            with pytest.raises(httpx.HTTPStatusError):
                list(client._iter_sse_stream_with_retry({}, None))

        assert len(attempts) == 1  # not in the retried tuple - surfaces immediately

    def test_gives_up_after_max_retries(self, caplog: pytest.LogCaptureFixture) -> None:
        """Persistent drops must eventually surface instead of retrying forever."""
        client = _make_client()
        attempts: list[int] = []

        def fake_iter_sse_stream(payload, stop_event):  # noqa: ANN001, ARG001
            attempts.append(1)
            raise httpx.RemoteProtocolError("peer closed connection")

        with (
            patch.object(client, "_iter_sse_stream", side_effect=fake_iter_sse_stream),
            patch("slack_app.clients.adk_client.time.sleep"),
            caplog.at_level(logging.ERROR, logger="slack_app.clients.adk_client"),
        ):
            with pytest.raises(httpx.RemoteProtocolError):
                list(client._iter_sse_stream_with_retry({}, None))

        assert len(attempts) == 3  # initial attempt + 2 retries
        assert any(
            record.levelname == "ERROR"
            and "adk_stream_retry_exhausted" in record.message
            for record in caplog.records
        )

    @pytest.mark.parametrize(
        "error",
        [
            httpx.ConnectTimeout("connect timed out"),
            httpx.ConnectError("connection refused"),
            httpx.ReadError("connection reset"),
        ],
    )
    def test_retries_on_other_transient_network_errors(
        self, error: httpx.RequestError
    ) -> None:
        """All configured transient error types must be retried identically."""
        client = _make_client()
        attempts: list[int] = []

        def fake_iter_sse_stream(payload, stop_event):  # noqa: ANN001, ARG001
            attempts.append(1)
            if len(attempts) == 1:
                raise error
            yield {"content": {"parts": [{"text": "ok"}]}}

        with (
            patch.object(client, "_iter_sse_stream", side_effect=fake_iter_sse_stream),
            patch("slack_app.clients.adk_client.time.sleep"),
        ):
            events = list(client._iter_sse_stream_with_retry({}, None))

        assert len(attempts) == 2
        assert events == [{"content": {"parts": [{"text": "ok"}]}}]

    def test_does_not_retry_read_timeout(self) -> None:
        """ReadTimeout must surface immediately, not be treated as transient.

        Unlike ConnectTimeout/RemoteProtocolError/ReadError, a ReadTimeout on
        this stream doesn't confirm the server never started or aborted the
        run - the server may have accepted the request and still be mid-run.
        Retrying it risks a second concurrent agent run for the same query.
        """
        client = _make_client()
        attempts: list[int] = []

        def fake_iter_sse_stream(payload, stop_event):  # noqa: ANN001, ARG001
            attempts.append(1)
            raise httpx.ReadTimeout("timed out")

        with (
            patch.object(client, "_iter_sse_stream", side_effect=fake_iter_sse_stream),
            patch("slack_app.clients.adk_client.time.sleep"),
        ):
            with pytest.raises(httpx.ReadTimeout):
                list(client._iter_sse_stream_with_retry({}, None))

        assert len(attempts) == 1  # not in the retried tuple - surfaces immediately

    def test_does_not_retry_when_stop_event_already_set(self) -> None:
        """A cancelled run must not open a new stream — end cleanly instead."""
        client = _make_client()
        attempts: list[int] = []
        stop_event = threading.Event()
        stop_event.set()

        def fake_iter_sse_stream(payload, stop_event):  # noqa: ANN001, ARG001
            attempts.append(1)
            raise httpx.RemoteProtocolError("peer closed connection")

        with (
            patch.object(client, "_iter_sse_stream", side_effect=fake_iter_sse_stream),
            patch("slack_app.clients.adk_client.time.sleep"),
        ):
            events = list(client._iter_sse_stream_with_retry({}, stop_event))

        assert events == []
        assert len(attempts) == 1  # no retry attempted once cancelled

    def test_stop_event_after_events_does_not_resume(self) -> None:
        """User cancel after partial output must not open a resume stream."""
        client = _make_client()
        attempts: list[int] = []
        stop_event = threading.Event()

        def fake_iter_sse_stream(payload, stop_event):  # noqa: ANN001, ARG001
            attempts.append(1)
            yield {"content": {"parts": [{"text": "partial"}]}}
            stop_event.set()
            raise httpx.RemoteProtocolError("peer closed connection")

        with (
            patch.object(client, "_iter_sse_stream", side_effect=fake_iter_sse_stream),
            patch("slack_app.clients.adk_client.time.sleep"),
        ):
            events = list(client._iter_sse_stream_with_retry({}, stop_event))

        assert events == [{"content": {"parts": [{"text": "partial"}]}}]
        assert len(attempts) == 1

    def test_aborts_retry_if_stop_event_set_during_backoff(self) -> None:
        """Cancellation mid-backoff must stop retrying without a full sleep."""
        client = _make_client()
        attempts: list[int] = []
        stop_event = threading.Event()
        wait_calls: list[bool] = []

        def fake_iter_sse_stream(payload, stop_event):  # noqa: ANN001, ARG001
            attempts.append(1)
            raise httpx.RemoteProtocolError("peer closed connection")

        def fake_wait(timeout: float) -> bool:  # noqa: ARG001
            wait_calls.append(True)
            return True

        with (
            patch.object(client, "_iter_sse_stream", side_effect=fake_iter_sse_stream),
            patch.object(stop_event, "wait", side_effect=fake_wait),
        ):
            events = list(client._iter_sse_stream_with_retry({}, stop_event))

        assert events == []
        assert len(attempts) == 1  # aborted during backoff, never retried
        assert wait_calls == [True]

    def test_retries_with_stop_event_provided_but_not_set(self) -> None:
        """A live but uncancelled stop_event must not block a normal retry."""
        client = _make_client()
        attempts: list[int] = []
        stop_event = threading.Event()  # present, but never set

        def fake_iter_sse_stream(payload, stop_event):  # noqa: ANN001, ARG001
            attempts.append(1)
            if len(attempts) == 1:
                raise httpx.RemoteProtocolError("peer closed connection")
            yield {"content": {"parts": [{"text": "ok"}]}}

        with (
            patch.object(client, "_iter_sse_stream", side_effect=fake_iter_sse_stream),
            # wait() returning False mirrors a normal backoff timeout elapsing
            # with no cancellation — the retry should proceed as usual.
            patch.object(stop_event, "wait", return_value=False),
        ):
            events = list(client._iter_sse_stream_with_retry({}, stop_event))

        assert len(attempts) == 2
        assert events == [{"content": {"parts": [{"text": "ok"}]}}]

    def test_base_exception_during_backoff_sleep_propagates_uncaught(self) -> None:
        """A BaseException raised during the backoff sleep must not be
        swallowed or retried by the narrowly-typed except clause.

        This does not simulate a real gen.close(): Python can only inject
        GeneratorExit at a suspended yield point, so a real close() during
        time.sleep() would block until the sleep returns and only take
        effect at the next yield inside _iter_sse_stream, not here. What
        this test does verify is that _STREAM_RETRY_TRANSIENT_ERRORS is
        scoped narrowly enough that a BaseException occurring mid-backoff
        (GeneratorExit is used here as a representative example) is never
        accidentally caught and retried.
        """
        client = _make_client()
        attempts: list[int] = []

        def fake_iter_sse_stream(payload, stop_event):  # noqa: ANN001, ARG001
            attempts.append(1)
            raise httpx.RemoteProtocolError("peer closed connection")

        def fake_sleep(seconds: float) -> None:  # noqa: ARG001
            raise GeneratorExit

        with (
            patch.object(client, "_iter_sse_stream", side_effect=fake_iter_sse_stream),
            patch("slack_app.clients.adk_client.time.sleep", side_effect=fake_sleep),
        ):
            gen = client._iter_sse_stream_with_retry({}, None)
            with pytest.raises(GeneratorExit):
                next(gen)

        assert len(attempts) == 1  # never reached a second attempt


class TestSseWallClockTimeout:
    """Heartbeats must not keep a hung stream occupying a slot forever."""

    def test_iter_sse_stream_closes_after_wall_clock_timeout(self) -> None:
        client = _make_client(timeout=0.05)
        closed: list[bool] = []

        class FakeResponse:
            def raise_for_status(self) -> None:
                return None

            def iter_lines(self):
                while True:
                    time.sleep(0.02)
                    yield ": heartbeat"

            def close(self) -> None:
                closed.append(True)

        class FakeStream:
            def __enter__(self) -> FakeResponse:
                return FakeResponse()

            def __exit__(self, *args: object) -> None:
                return None

        with patch.object(client._stream_client, "stream", return_value=FakeStream()):
            with pytest.raises(httpx.ReadTimeout, match="wall-clock"):
                list(client._iter_sse_stream({"appName": "x"}, None))

        assert closed == [True]
