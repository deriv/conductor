# Dynamic agent workflows

Constrained, planner-generated DAGs of authorized read-only specialists.
Enabled by default on the Slack orchestrator, with a reviewed read-only
allowlist. Ordinary transfer-based delegation remains available.

## Configuration

| Setting | Default | Purpose |
| --- | --- | --- |
| `DYNAMIC_WORKFLOWS_ENABLED` | `true` | Registers `run_dynamic_agent_workflow` on the Slack orchestrator |
| `DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS` | reviewed read-only specialists | Agent IDs the planner may select |
| `DYNAMIC_WORKFLOWS_MAX_NODES` | `8` | Hard node-count bound |
| `DYNAMIC_WORKFLOWS_MAX_DEPTH` | `4` | Hard DAG depth bound |
| `DYNAMIC_WORKFLOWS_MAX_INSTRUCTION_CHARS` | `4000` | Per-node task size |
| `DYNAMIC_WORKFLOWS_MAX_DEPENDENCY_INPUT_CHARS` | `40000` | Aggregate dependency payload size |
| `DYNAMIC_WORKFLOWS_MAX_PARALLELISM` | `4` | Concurrent ready nodes |
| `DYNAMIC_WORKFLOWS_MAX_PLANNING_ATTEMPTS` | `2` | Initial plan plus one correction |
| `DYNAMIC_WORKFLOWS_MAX_RUNTIME_SECONDS` | `900` | Workflow wall-clock limit |

## Allowlist

Only agents that are:

1. present in `DYNAMIC_WORKFLOWS_ALLOWED_AGENT_IDS`
2. marked `read_only=True` in `AGENT_REGISTRY`
3. authorized for the caller

are visible to the planner. Import paths never come from the model.
Agents that can trigger GitHub Actions or write are intentionally excluded.

## Observability

Workflow and node events include `workflow_id`, `node_id`, `agent_id`,
`status`, `latency_ms`, `token_usage`, `cost_usd`, and `error_category`.
Prompts and full node outputs are excluded. Existing LLM cost callbacks
remain the source of monetary cost.

## Verification

```bash
uv run python -m pytest tests/src/dynamic_workflows tests/src/config/test_dynamic_workflow_settings.py tests/slack_orchestrator/test_dynamic_workflow_registration.py -q
uv run python -m compileall -q src/dynamic_workflows slack_orchestrator/agent.py src/config/settings.py
```

## Staging enablement

1. Keep the flag disabled and confirm normal `transfer_to_agent` delegation.
2. Set a small reviewed allowlist, for example `system_analysis_agent`.
3. Enable `DYNAMIC_WORKFLOWS_ENABLED=true` in staging only.
4. Invoke a decomposable read-only request through Slack.
5. Confirm planning rejection for write requests and unauthorized agents.
6. Disable the flag to roll back; no other runtime path changes.

## Failure handling

- Invalid or unsafe plans never execute.
- One corrective planning attempt is allowed; a second rejection is terminal.
- Failed nodes block dependents; independent branches continue.
- If no node succeeds, synthesis is skipped and a deterministic failure is returned.
