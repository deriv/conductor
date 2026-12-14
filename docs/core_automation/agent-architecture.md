# Conductor Agent Architecture

Directed graph of the agents in the Conductor system — from the Slack Orchestrator root down to every leaf specialist.

The orchestrator plus its 16 specialists (17 agents) are registered in two places that must stay in sync:

- [`src/config/agent_registry.py`](../../src/config/agent_registry.py) — `AGENT_REGISTRY` (descriptions, routing hints, auth names, read-only flags). It also contains internal entries (the orchestrator itself and nested specialists such as the system-analysis analysts and the product analyst).
- [`slack_orchestrator/specialists.py`](../../slack_orchestrator/specialists.py) — `_SPECIALIST_LOADERS`, the lazy ADK name → `module:attr` loaders the orchestrator transfers to.

## Diagram

```mermaid
flowchart LR
  SO["Slack Orchestrator\n(Engineer Manager)"]

  %% ── L1 specialists ────────────────────────────────────────
  SO --> BR["Business Rules\n(write)"]
  SO --> BRO["Business Read-Only\n(orchestrator)"]
  SO --> ABRO["API Builder RO"]
  SO --> AB["API Builder"]
  SO --> API["API Reference Analyst\n(api_agent)"]
  SO --> CR["Code Reviewer"]
  SO --> SR["Security Reviewer"]
  SO --> DIS["Web Quality Automation\n(discovery_agent)"]
  SO --> BH["QA Manager\n(bughunt_agent)"]
  SO --> REL["Release Automation"]
  SO --> SYS["System Analysis\n(orchestrator)"]
  SO --> I2P["Issue to PR"]
  SO --> SPEC["OpenSpec Planner\n(spec_agent)"]
  SO --> SC["Spec-based Coder"]
  SO --> MPR["Modify PR"]
  SO --> GHP["GitHub Project Board"]

  %% ── Business Read-Only child ──────────────────────────────
  BRO --> BRO_B["GoRules analyst"]

  %% ── Discovery Agent children ──────────────────────────────
  DIS --> PA["Product Analyst"]

  %% ── System Analysis specialists (single-turn fan-out) ─────
  SYS -->|"single-turn"| IIO["Incident.io Analyst"]
  SYS -->|"single-turn"| TA["Traffic Analyst"]

  %% ── Node styles ────────────────────────────────────────────
  classDef root       fill:#0066cc,color:#fff,stroke:#0066cc,font-weight:bold
  classDef orch       fill:#e8f0fe,stroke:#4a7fcb,color:#1a1a1a,font-weight:600
  classDef standard   fill:#f5f5f5,stroke:#bbb,color:#1a1a1a
  classDef readonly   fill:#fafafa,stroke:#ddd,color:#555
  classDef specialist fill:#f0f4f8,stroke:#c5d3e0,color:#1a1a1a

  class SO root
  class BRO,DIS,SYS orch
  class BR,CR,SR,AB,REL,I2P,SPEC,SC,MPR,GHP,BH standard
  class ABRO,API,BRO_B readonly
  class PA,IIO,TA,AWS specialist
```

## Agent Summary

| Agent (ADK name) | Type | Package | Pattern |
|---|---|---|---|
| Slack Orchestrator (`engineer_manager`) | Root | `slack_orchestrator/` | `Agent` · lazy specialist routing · auth + cost callbacks |
| Business Rules (`business_rules_agent`) | Standard | `business_rules/` | `create_standard_agent` · GitHub write |
| Business Read-Only (`business_rules_readonly_agent`) | Orchestrator | `business_read_only/` | `Agent` · per-domain GoRules sub-agents · handback to parent |
| API Builder RO (`api_builder_readonly_agent`) | Read-only | `api_builder_read_only/` | read-only BuildShip queries |
| API Builder (`api_builder_agent`) | Standard | `api_builder/` | `create_standard_agent` · BuildShip node generators |
| API Reference Analyst (`api_agent`) | Read-only | `api_agent/` | `create_standard_agent` · API reference / service API calls |
| Code Reviewer (`code_review_agent`) | Standard | `code_reviewer/` | `create_standard_agent` · GitHub review (also CI shared workflow) |
| Security Reviewer (`security_review_agent`) | Standard | `security_reviewer/` | `create_standard_agent` · security-focused PR review |
| Web Quality Automation Engineer (`web_quality_automation_engineer`) | Orchestrator | `discovery_agent/` | `LlmAgent` · browser/Playwright · Product Analyst sub-agent |
| QA Manager (`bughunt_agent`) | Standard | `bughunt_agent/` | `create_standard_agent` · bug hunts / QA sessions |
| Release Automation (`release_automation_agent`) | Standard | `release_automation_agent/` | `create_standard_agent` · GitHub Actions |
| System Analysis (`system_analysis_agent`) | Orchestrator | `system_analysis_agent/` | `Agent` · 3 single-turn specialists (parallel fan-out); incident investigation + proactive health analysis |
| Issue to PR (`issue_to_pr_agent`) | Standard | `issue_to_pr_agent/` | `create_standard_agent` · write-access guard |
| OpenSpec Planner (`spec_agent`) | Standard | `spec_agent/` | `create_standard_agent` · issue → OpenSpec change |
| Spec-based Coder (`spec_coder_agent`) | Standard | `spec_coder_agent/` | `create_standard_agent` · OpenSpec change → PR |
| Modify PR (`modify_pr_agent`) | Standard | `modify_pr_agent/` | `create_standard_agent` · follow-up changes on an existing PR |
| GitHub Project Board (`github_project_agent`) | Standard | `github_project_agent/` | `create_standard_agent` · GitHub Projects v2 |

### Business Read-Only Sub-Agents

The read-only business-rules orchestrator routes to one GoRules analyst. Point it at your decision-table repository with `BUSINESS_RULES_GITHUB_REPOSITORY`. Add another domain through `business_read_only/agents/agent_factory.py` if you need one.

| Agent | Domain | Pattern |
|---|---|---|
| GoRules analyst | The repository named by `BUSINESS_RULES_GITHUB_REPOSITORY` | `agent_factory` read-only leaf |

### Discovery Agent Sub-Agents

| Agent | Specialty |
|---|---|
| Product Analyst | PostHog MCP — user behavior and product metrics |

The discovery agent can additionally spawn a `quality_checks_worker` (via the `spawn_quality_checks` tool) for background quality checks.

### System Analysis Specialists (single-turn fan-out)

Two specialists are attached as `mode='single_turn'` sub-agents (ADK wraps them as tools), enabling the orchestrator to call both domains in parallel within a single LLM turn. Add your own service-specific analysts via `system_analysis_agent/agents/agent_factory.py`.

| Specialist | KB Domain | Datadog Scope |
|---|---|---|
| Incident.io Analyst | — | incident.io MCP (no Datadog) |
| Traffic Analyst | — | `TRAFFIC_INCIDENT_ANALYST_DATADOG_SERVICE` |

## Shared Tool Bundles

Defined in [`src/tools/bundles.py`](../../src/tools/bundles.py).

| Bundle | Used by |
|---|---|
| `github_write_bundle` | BR, AB, I2P, SPEC, SC |
| `filesystem_write_bundle` | BR, AB, I2P, SPEC, SC |
| `github_review_bundle` | CR, SR |
| `filesystem_readonly_bundle` | CR, SR, system analysis specialists |
| `github_issue_bundle` | DIS, BH, GHP, SPEC, SC |
| `github_project_bundle` | GHP, SPEC, SC |
| `documentation_bundle` | BR (GoRules), AB (BuildShip) |
| `agent_utilities_bundle` | Most agents |
| `build_combined_skill_toolset` | DIS, BH, I2P, SPEC, SC, MPR, system analysis specialists |

## Cross-Cutting Concerns

- **Authorization** — `combined_before_model_callback` on the Slack Orchestrator dynamically filters sub-agents and rewrites the prompt based on the caller's permissions.
- **Cost tracking** — `track_llm_turn_cost_after_model` chained on every agent via `create_standard_agent`.
- **Context length** — `ContextSummarizationPlugin` (`src/plugins/context_summarization.py`) is registered on the runner and summarizes/truncates history for every agent as it approaches its token limit; the discovery agent additionally uses its own `handle_context_length` compression callback.
- **MCP error handling** — `handle_mcp_errors` `before_tool_callback` on orchestrators and most leaves.
- **Startup hooks** — `validate_adk_url_security` on write-capable agents; `check_write_access` on `issue_to_pr_agent`.
