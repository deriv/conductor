"""Tool registration for the API agent.

The tool surface is deliberately small and read-only:

* ``fetch_home_core_openapi`` — synced core OpenAPI catalog (endpoints,
  request/response schemas, examples) from Supabase.
* M2M auth KB tools — source of truth for M2M scopes, resource servers, and
  client credential configuration (the configured M2M auth repository).
* Xano files KB tools — unified ``xano_files`` catalog in Supabase covering
  the configured Xano-backed service APIs. Services without an OpenAPI
  catalog are answered from here.
* ``get_current_date`` — date grounding for "is this endpoint current" answers.
"""

from src.logging import get_logger
from src.tools.current_date import get_current_date
from src.tools.home_openapi_tool import fetch_home_core_openapi
from src.tools.m2m_auth_kb_tools import TOOLS as M2M_AUTH_KB_TOOLS
from src.tools.xano_files_kb import PARAMETERIZED_TOOLS as XANO_KB_TOOLS

logger = get_logger(__name__)


def get_agent_tools() -> list:
    """Return the read-only API reference tools for the API agent."""
    tools = [
        get_current_date,
        fetch_home_core_openapi,
        *M2M_AUTH_KB_TOOLS,
        *XANO_KB_TOOLS,
    ]
    logger.info("api_agent_tools_registered", count=len(tools))
    return tools
