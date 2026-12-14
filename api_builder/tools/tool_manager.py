"""A module for initializing and managing agent tools."""

from src.logging import get_logger
from src.tools import file_system_tmp_only as filesystem_tools
from src.tools.async_offload import offload_sync_tool
from src.tools.bundles import (
    agent_utilities_bundle,
    combine_tool_bundles,
    documentation_bundle,
    filesystem_write_bundle,
    github_write_bundle,
)
from src.tools.command_line_tmp_only import run_command
from src.tools.rag_buildship import search_buildship_documentation

from . import github as github_tools
from .buildship_validator import (
    validate_buildship_directory,
    validate_buildship_file,
    validate_workflow_quality,
)
from .condition_builders.complex_conditions import (
    build_and_conditions,
    build_array_operation_condition,
    build_complex_condition,
    build_or_conditions,
)
from .condition_builders.simple_conditions import (
    build_comparison_condition,
    build_simple_condition,
    build_trigger_input_condition,
)
from .node_generators.api_nodes import (
    create_api_call_node,
    create_api_get_node,
    create_api_post_node,
    create_api_request_with_retry_node,
)
from .node_generators.error_nodes import (
    create_database_error_mapper_node,
    create_error_response_node,
    create_response_builder_node,
)
from .node_generators.script_nodes import create_script_node
from .node_generators.validation_nodes import (
    create_dynamic_zod_validation_node,
    create_hardcoded_zod_validation_node,
    create_validation_node,
)
from .workflow_scaffolder import create_workflow_scaffolding
from .workflow_utils.context_paths import (
    build_context_path,
    build_expression,
    build_trigger_body_path,
    build_trigger_query_path,
)
from .workflow_utils.file_updaters import (
    add_node_to_branch,
    add_node_to_parallel,
    create_branch_node,
    create_call_workflow_in_parallel,
    create_call_workflow_node,
    create_output_node,
    create_parallel_node,
    update_trigger_inputs,
)
from .workflow_utils.node_connections import (
    connect_nodes,
    connect_to_output,
    get_trigger_id,
)

logger = get_logger(__name__)


def get_agent_tools() -> list:
    """Initialize and return a list of tools for the agent.

    This function configures and aggregates all the necessary tools,
    including standard tools and MCPToolsets for GitHub and filesystem operations.

    NEW: Includes deterministic node generators and condition builders that replace
    skill-based probabilistic generation, reducing token costs by ~95%.

    Returns:
        list: A list of configured tools.

    """
    agent_tools = combine_tool_bundles(
        [
            # ========================================
            # DETERMINISTIC WORKFLOW GENERATION TOOLS
            # (Replace skill-based LLM generation)
            # ========================================
            # Workflow Scaffolding (DETERMINISTIC - NO LLM)
            create_workflow_scaffolding,
            # Node Generators - Validation
            create_validation_node,
            create_dynamic_zod_validation_node,
            create_hardcoded_zod_validation_node,
            # Node Generators - Error Handling
            create_error_response_node,
            create_database_error_mapper_node,
            create_response_builder_node,
            # Node Generators - Generic Custom Script
            create_script_node,
            # Node Generators - API Calls
            create_api_call_node,
            create_api_get_node,
            create_api_post_node,
            create_api_request_with_retry_node,
            # Condition Builders
            build_simple_condition,
            build_comparison_condition,
            build_trigger_input_condition,
            build_complex_condition,
            build_and_conditions,
            build_or_conditions,
            build_array_operation_condition,
            # Workflow Utilities
            build_context_path,
            build_expression,
            build_trigger_query_path,
            build_trigger_body_path,
            connect_nodes,
            connect_to_output,
            get_trigger_id,
            update_trigger_inputs,
            create_branch_node,
            add_node_to_branch,
            create_output_node,
            create_parallel_node,
            add_node_to_parallel,
            create_call_workflow_node,
            create_call_workflow_in_parallel,
        ],
        github_write_bundle(
            # ========================================
            # STANDARD TOOLS
            # ========================================
            tool_namespace=github_tools,
        ),
        filesystem_write_bundle(tool_namespace=filesystem_tools),
        [
            # Command Line (code-executor HTTP — keep off the event loop)
            offload_sync_tool(run_command),
            # BuildShip Validator
            validate_buildship_file,
            validate_buildship_directory,
            validate_workflow_quality,
        ],
        documentation_bundle(
            # RAG - Documentation Search (still useful for advanced patterns)
            search_buildship_documentation,
        ),
        agent_utilities_bundle(),
    )

    try:
        tool_names = [
            getattr(tool, "name", None)
            or getattr(tool, "__name__", None)
            or type(tool).__name__
            for tool in agent_tools
        ]
        logger.info("registering_tools", len=len(tool_names), tool_names=tool_names)
        logger.info(
            "includes_deterministic_generators",
            sum=sum(1 for t in tool_names if "create_" in t or "build_" in t),
        )
    except Exception as e:
        logger.warning("could_not_log_tool_names", error=e)

    return agent_tools
