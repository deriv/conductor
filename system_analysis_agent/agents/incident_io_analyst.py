"""Incident.io Analyst sub-agent."""

from .agent_factory import IncidentAnalysisAgentConfig, create_incident_analysis_agent

incident_io_analyst = create_incident_analysis_agent(
    IncidentAnalysisAgentConfig(
        prompt_file="agent_prompt.yaml",
        agent_log_name="Incident.io Analyst",
        domain_hints=(
            "incident IDs, incident references, severity levels, "
            "timeline entries, follow-up actions"
        ),
        include_incident_io=True,
        include_service_dependency_graph=True,
        include_posthog=True,
        local_skill_names=("incident-io",),
    )
)
