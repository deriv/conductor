"""Tests for ``/health`` reporting a draining pod as unready.

A terminating conductor-server pod may still close leftover SSE during
``timeout_graceful_shutdown``, but must not be handed new traffic. Readiness
is what tells Kubernetes that, so ``/health`` has to key off the drain state.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

import adk_server
from src.shutdown import get_drain_coordinator


@pytest.fixture
def client() -> Iterator[TestClient]:
    """A TestClient that does not run lifespan (no real Supabase/cron startup)."""
    yield TestClient(adk_server.app)


@pytest.fixture(autouse=True)
def _reset_drain_state() -> Iterator[None]:
    """Keep the process-wide coordinator from leaking between tests."""
    get_drain_coordinator().reset()
    yield
    get_drain_coordinator().reset()


def test_healthy_when_scheduler_and_poller_running_and_not_draining(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The steady state: 200 so the pod is kept in the Service's endpoints."""
    monkeypatch.setattr(adk_server, "_cron_scheduler", object())
    monkeypatch.setattr(adk_server, "_ci_browser_job_poller", object())

    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["cron_scheduler"] == "running"
    assert body["ci_browser_job_poller"] == "running"
    assert body["draining"] is False


def test_degraded_when_scheduler_failed_to_start(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pre-existing behaviour: a scheduler that never started fails readiness.

    With maxUnavailable: 0 this keeps a broken new pod out of rotation while the
    old one carries on serving.
    """
    monkeypatch.setattr(adk_server, "_cron_scheduler", None)

    response = client.get("/health")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["cron_scheduler"] == "unavailable"
    assert body["draining"] is False


def test_degraded_when_poller_failed_to_start(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A poller that never started must fail readiness the same way cron does.

    Otherwise a rolling deploy marks the new pod ready, SIGTERMs the old
    poller, and GitHub Actions jobs sit pending until the 60s stale RPC.
    """
    monkeypatch.setattr(adk_server, "_cron_scheduler", object())
    monkeypatch.setattr(adk_server, "_ci_browser_job_poller", None)

    response = client.get("/health")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["ci_browser_job_poller"] == "unavailable"
    assert body["draining"] is False


def test_draining_pod_reports_unready(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once SIGTERM has landed, a still-healthy scheduler must not read as ok."""
    monkeypatch.setattr(adk_server, "_cron_scheduler", object())
    monkeypatch.setattr(adk_server, "_ci_browser_job_poller", object())
    get_drain_coordinator().begin_from_signal()

    response = client.get("/health")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "draining"
    assert body["cron_scheduler"] == "stopped"
    assert body["ci_browser_job_poller"] == "stopped"
    assert body["draining"] is True
