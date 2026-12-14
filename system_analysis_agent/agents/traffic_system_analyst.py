"""Traffic System Analyst."""

from src.config.settings import settings

from .agent_factory import IncidentAnalysisAgentConfig, create_incident_analysis_agent

traffic_system_analyst = create_incident_analysis_agent(
    IncidentAnalysisAgentConfig(
        prompt_file="traffic_system_analyst_prompt.yaml",
        agent_log_name="Traffic System Analyst",
        domain_hints="IP addresses, CDN edge nodes, request paths, HTTP status codes, geographic regions",
        include_datadog=True,
        datadog_service_filter=settings.TRAFFIC_INCIDENT_ANALYST_DATADOG_SERVICE,
        include_service_dependency_graph=True,
        include_posthog=True,
        local_skill_names=(
            "traffic-incident",
            "traffic-health",
            "report-incident-skill",
            "report-health-skill",
            "datasource-skill",
        ),
    )
)
