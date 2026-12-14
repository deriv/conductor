"""Read-only API Builder agent for BuildShip workflows."""

# Import telemetry first to ensure instrumentation happens before other imports
from . import telemetry  # noqa: F401 # isort: skip

from src.logging import get_logger

from .agents.buildship_agent import api_builder_read_only_agent

logger = get_logger(__name__)
logger.info("initializing_read_only_api_builder_agent")

# Export the agent created by the factory
root_agent = api_builder_read_only_agent

logger.info("read_only_api_builder_agent_initialized_successfully")
