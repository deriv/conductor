"""GitHub Actions-side client for the CI browser job queue.

See ``src/ci_browser_jobs/__init__.py`` and
``supabase/migrations/20260807130000_ci_browser_jobs.sql`` for why this
exists: discovery_agent/spec_agent/spec_coder_agent's browser_tool only
reaches openclaw-browser from inside the conductor Kubernetes namespace, not
from a GitHub Actions runner. This module submits a job row; GitHub Actions
does not poll for completion. ``src/ci_browser_jobs/poller.py`` (running
inside conductor-server) executes the agent and syncs Builder status from the
job row.
"""
