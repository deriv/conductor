"""Tests for the API Builder tool manager."""

import sys
from unittest.mock import MagicMock, patch

# These submodules are stubbed only long enough to import ``tool_manager`` in
# isolation. We restore only the exact keys we touch afterwards (rather than
# using ``patch.dict``, which clears and restores the *entire* dict on
# unpatch - wiping out every module imported in between, including things
# like numpy/scipy that other test modules rely on already being cached).
_STUBBED_MODULE_NAMES = [
    "api_builder.tools.buildship_validator",
    "api_builder.tools.workflow_scaffolder",
    "api_builder.tools.github",
    "api_builder.tools.node_generators.validation_nodes",
    "api_builder.tools.node_generators.error_nodes",
    "api_builder.tools.node_generators.script_nodes",
    "api_builder.tools.node_generators.api_nodes",
    "api_builder.tools.condition_builders.simple_conditions",
    "api_builder.tools.condition_builders.complex_conditions",
    "api_builder.tools.workflow_utils.context_paths",
    "api_builder.tools.workflow_utils.node_connections",
    "api_builder.tools.workflow_utils.file_updaters",
]
_original_modules = {name: sys.modules.get(name) for name in _STUBBED_MODULE_NAMES}
for _name in _STUBBED_MODULE_NAMES:
    sys.modules[_name] = MagicMock()

from api_builder.tools import tool_manager as target_module  # noqa: E402

for _name, _original in _original_modules.items():
    if _original is None:
        sys.modules.pop(_name, None)
    else:
        sys.modules[_name] = _original
# tool_manager itself was imported while its dependencies were stubbed, so
# drop it from the cache too - nothing else should reuse this stubbed build.
sys.modules.pop("api_builder.tools.tool_manager", None)


def _tool_name(tool: object) -> str:
    """Comparable name for offloaded FunctionTools, AgentTools, and MagicMocks."""
    name = getattr(tool, "name", None)
    if isinstance(name, str):
        return name
    raw = getattr(tool, "__name__", None)
    if isinstance(raw, str):
        return raw
    mock_name = getattr(tool, "_mock_name", None)
    if isinstance(mock_name, str) and mock_name:
        return mock_name.rsplit(".", 1)[-1]
    return type(tool).__name__


def test_get_agent_tools_returns_expected_bundle_order() -> None:
    """API Builder manager should preserve local tools around shared bundles."""
    tools = target_module.get_agent_tools()

    assert [_tool_name(tool) for tool in tools] == [  # nosec
        "create_workflow_scaffolding",
        "create_validation_node",
        "create_dynamic_zod_validation_node",
        "create_hardcoded_zod_validation_node",
        "create_error_response_node",
        "create_database_error_mapper_node",
        "create_response_builder_node",
        "create_script_node",
        "create_api_call_node",
        "create_api_get_node",
        "create_api_post_node",
        "create_api_request_with_retry_node",
        "build_simple_condition",
        "build_comparison_condition",
        "build_trigger_input_condition",
        "build_complex_condition",
        "build_and_conditions",
        "build_or_conditions",
        "build_array_operation_condition",
        "build_context_path",
        "build_expression",
        "build_trigger_query_path",
        "build_trigger_body_path",
        "connect_nodes",
        "connect_to_output",
        "get_trigger_id",
        "update_trigger_inputs",
        "create_branch_node",
        "add_node_to_branch",
        "create_output_node",
        "create_parallel_node",
        "add_node_to_parallel",
        "create_call_workflow_node",
        "create_call_workflow_in_parallel",
        "clone_repository",
        "switch_branch",
        "create_branch",
        "push_files",
        "create_pull_request",
        "update_pull_request_description",
        "read_text_file",
        "search_files",
        "write_file",
        "edit_file",
        "create_directory",
        "move_file",
        "delete_file",
        "directory_tree",
        "run_command",
        "validate_buildship_file",
        "validate_buildship_directory",
        "validate_workflow_quality",
        "search_buildship_documentation",
        "fetch_clickup_task_description",
        "fetch_slack_thread",
        "get_current_date",
        "generate_and_send_chart",
        "generate_and_send_card",
        "generate_pdf_report",
        "slack_research_agent",
    ]


def test_get_agent_tools_handles_logging_gracefully() -> None:
    """Tool manager should not fail if tool-name logging cannot run cleanly."""
    with patch.object(target_module, "logger") as mock_logger:
        tools = target_module.get_agent_tools()

        assert len(tools) == 60  # nosec
    assert mock_logger.info.called or mock_logger.warning.called  # nosec
