"""Tests for the caller-specific dynamic workflow planning catalog."""

from __future__ import annotations

from src.config.agent_registry import AgentInfo
from src.dynamic_workflows.catalog import build_planner_catalog


def _agent(**overrides: object) -> AgentInfo:
    values: dict[str, object] = {
        "agent_id": "sample_agent",
        "display_name": "Sample Agent",
        "description": "Does sample work.",
        "capabilities": ("Do sample work",),
        "routing_hint": "When the user needs sample work.",
        "keywords": ("sample",),
        "auth_name": "sample",
    }
    values.update(overrides)
    return AgentInfo(**values)  # type: ignore[arg-type]


_CATALOG = (
    _agent(
        agent_id="system_analysis_agent",
        display_name="System Analyst",
        description="Investigates incidents with Datadog.",
        capabilities=("Investigate production incidents",),
        routing_hint="When latency or errors spike.",
        keywords=("incident", "datadog"),
        auth_name="system_analyst",
        read_only=True,
    ),
    _agent(
        agent_id="orders_investigation_agent",
        display_name="Orders Investigator",
        description="Traces order status.",
        capabilities=("Trace order status",),
        routing_hint="When the user asks about an order.",
        keywords=("order",),
        auth_name="orders_investigation",
        read_only=True,
    ),
    _agent(
        agent_id="business_rules_agent",
        display_name="Business Rules Engineer",
        description="Changes business rules.",
        capabilities=("Update decision tables",),
        routing_hint="When the user needs a rule change.",
        keywords=("rule",),
        auth_name="business_rules",
        read_only=False,
    ),
    _agent(
        agent_id="hidden_internal",
        display_name="Hidden Internal",
        description="Internal specialist.",
        capabilities=("Internal work",),
        routing_hint="Never expose.",
        keywords=("internal",),
        auth_name="hidden",
        read_only=True,
        internal=True,
    ),
    _agent(
        agent_id="unknown_readonly",
        display_name="Unknown Read Only",
        description="Not in the workflow allowlist.",
        capabilities=("Unused",),
        routing_hint="Do not use.",
        keywords=("unused",),
        auth_name="unknown_readonly",
        read_only=True,
    ),
)


def test_catalog_includes_authorized_read_only_allowlisted_agents() -> None:
    catalog = build_planner_catalog(
        agents=_CATALOG,
        allowed_agents=["system_analyst", "orders_investigation", "business_rules"],
        workflow_allowlist=["system_analysis_agent", "orders_investigation_agent"],
    )

    assert [entry.agent_id for entry in catalog] == [
        "system_analysis_agent",
        "orders_investigation_agent",
    ]
    first = catalog[0]
    assert first.auth_name == "system_analyst"
    assert first.read_only is True
    assert "incident" in first.routing_hint.lower() or "datadog" in " ".join(
        first.keywords
    )


def test_catalog_hides_write_internal_unauthorized_and_non_allowlisted_agents() -> None:
    catalog = build_planner_catalog(
        agents=_CATALOG,
        allowed_agents=["system_analyst", "business_rules"],
        workflow_allowlist=[
            "system_analysis_agent",
            "orders_investigation_agent",
            "business_rules_agent",
            "hidden_internal",
            "unknown_readonly",
        ],
    )

    ids = {entry.agent_id for entry in catalog}
    assert ids == {"system_analysis_agent"}
    serialized = [entry.model_dump() for entry in catalog]
    assert all("import_path" not in row for row in serialized)
    assert all("tools" not in row for row in serialized)


def test_all_access_still_requires_read_only_and_allowlist() -> None:
    catalog = build_planner_catalog(
        agents=_CATALOG,
        allowed_agents="all",
        workflow_allowlist=["business_rules_agent", "system_analysis_agent"],
    )

    assert [entry.agent_id for entry in catalog] == ["system_analysis_agent"]
