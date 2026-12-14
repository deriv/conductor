"""CI browser job queue.

Lets a GitHub Actions dispatch workflow hand a single agent turn to
conductor-server without needing network access into the conductor Kubernetes
cluster: discovery_agent/spec_agent/spec_coder_agent register browser_tool,
which only reaches openclaw-browser from inside that cluster. A GitHub
Actions job inserts a row into the ``ci_browser_jobs`` Supabase table (see
supabase/migrations/20260807130000_ci_browser_jobs.sql) and exits; conductor-server
polls it in a background loop (``poller.py``), writes the result, and syncs
Builder ``builder_workflow_runs`` from the agent row — not from the short
submit workflow.


If conductor-server is down or never claims a pending job, the client-facing
poll RPC fails that row within 60s so queue-backed workflows do not hang.
A running job whose worker stops heartbeating is released as ``interrupted``
when an ADK session is persisted (crash or deploy gap) so the next replica
can continue it; graceful SIGTERM does the same via the poller drain.
"""
