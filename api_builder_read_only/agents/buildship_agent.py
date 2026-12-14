"""Read-only BuildShip API workflow agent."""

from ..config.settings import settings
from .agent_factory import AgentConfig, create_readonly_agent

buildship_config = AgentConfig(
    prompt_file="agent_prompt.yaml",
    agent_log_name="BuildShip API Workflows",
    branch=getattr(settings, "BUILDSHIP_BRANCH", "your-service-production"),
)

api_builder_read_only_agent = create_readonly_agent(buildship_config)
