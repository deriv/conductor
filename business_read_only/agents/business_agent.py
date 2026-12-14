"""Read-only business rules agent for GoRules."""

from ..config.settings import settings
from .agent_factory import AgentConfig, create_readonly_agent

gorules_config = AgentConfig(
    prompt_file="agent_prompt.yaml",
    agent_log_name="GoRules Business Rules",
    storage_scope=settings.GORULES_STORAGE_SCOPE,
    allowed_file_prefix=settings.GORULES_ALLOWED_FILE_PREFIX,
    project_id=settings.GORULES_PROJECT_ID,
)

business_read_only_agent = create_readonly_agent(gorules_config)
