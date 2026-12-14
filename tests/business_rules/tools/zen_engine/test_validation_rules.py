"""Tests for the Zen Engine validation rules."""

import json
from unittest.mock import mock_open, patch

import pytest

from business_rules.tools.zen_engine import validation_rules as vr

# -------------------------------
# Fixtures
# -------------------------------


@pytest.fixture
def empty_issues() -> list:
    """Provide an empty list to act as an issue collector."""
    return []


@pytest.fixture
def sample_decision_node() -> dict:
    """Provide a sample decision node for testing."""
    return {
        "id": "node1",
        "name": "TestNode",
        "type": "decisionTableNode",
        "content": {
            "inputs": [{"id": "input1", "field": "Field1"}],
            "outputs": [{"field": "outputField", "name": "outputName", "type": "txt"}],
            "rules": [{"_id": "r1", "input1": "value1"}],
            "hitPolicy": "unique",
        },
    }


# -------------------------------
# Naming convention tests
# -------------------------------


def test_validate_naming_conventions_triggers_warnings(empty_issues: list) -> None:
    """Test that naming convention warnings are triggered for various issues."""
    node = {
        "name": "TestNode",
        "content": {
            "outputs": [
                {"field": "camelCaseField", "name": "NameList", "type": "txt"},
                {"field": "btnAction", "type": "btn"},
            ]
        },
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_naming_conventions(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert any("camelCase" in c for c in calls)  # nosec
        assert any('"List" suffix' in c for c in calls)  # nosec
        assert any("abbreviations" in c for c in calls)  # nosec


def test_validate_naming_conventions_dot_notation_ignored(empty_issues: list) -> None:
    """Test that fields with dot notation don't trigger camelCase warning."""
    node = {
        "name": "TestNode",
        "content": {
            "outputs": [
                {"field": "user.displayName", "name": "output1", "type": "string"}
            ]
        },
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_naming_conventions(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert not any("camelCase" in c for c in calls)  # nosec


def test_validate_naming_conventions_name_with_abbreviations(
    empty_issues: list,
) -> None:
    """Test that output names with abbreviations trigger warnings."""
    node = {
        "name": "TestNode",
        "content": {
            "outputs": [{"field": "output_field", "name": "lblName", "type": "string"}]
        },
    }
    with patch("business_rules.tools.zen_engine.validation_rules.add_issue"):
        vr.validate_naming_conventions(node, empty_issues, "dummy_path")


def test_validate_naming_conventions_no_issues(empty_issues: list) -> None:
    """Test that properly named fields don't trigger warnings."""
    node = {
        "name": "TestNode",
        "content": {
            "outputs": [
                {"field": "output_field", "name": "output_name", "type": "boolean"}
            ]
        },
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_naming_conventions(node, empty_issues, "dummy_path")
        mock_add.assert_not_called()


def test_validate_naming_conventions_list_suffix_variations(empty_issues: list) -> None:
    """Test different case variations of List suffix."""
    node = {
        "name": "TestNode",
        "content": {
            "outputs": [
                {"field": "itemLIST", "name": "DataList", "type": "string"},
                {"field": "userlist", "name": "ProductLiSt", "type": "string"},
            ]
        },
    }
    expected_warning_count = 2
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_naming_conventions(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        list_warnings = [
            c for c in calls if '"List" suffix' in c or 'List" suffix' in c
        ]
        assert len(list_warnings) >= expected_warning_count  # nosec


# -------------------------------
# Function node tests
# -------------------------------


def test_validate_function_node_warnings(empty_issues: list) -> None:
    """Test that warnings are triggered for function nodes with issues."""
    node = {
        "name": "FilterNode",
        "type": "functionNode",
        "content": {"source": "export function foo() {}"},
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_function_node(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert any("lacks error handling" in c for c in calls)  # nosec
        assert any("lacks JSDoc" in c for c in calls)  # nosec


def test_validate_function_node_filter_with_best_practices(empty_issues: list) -> None:
    """Test filter function with all best practices."""
    node = {
        "name": "filterCollection",
        "type": "functionNode",
        "content": {
            "source": """
            /** JSDoc comment */
            export function filterCollection(collection, id, keyField, fields) {
                try {
                    return collection.reduce((acc, item) => {
                        acc[item[keyField]] = item;
                        return acc;
                    }, {});
                } catch (error) {
                    return {};
                }
            }
            """
        },
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_function_node(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        info_calls = [c for c in calls if "✅" in c]
        assert len(info_calls) >= 1  # nosec


def test_validate_function_node_filter_missing_params(empty_issues: list) -> None:
    """Test filter function missing standard parameters."""
    node = {
        "name": "filterCollection",
        "type": "functionNode",
        "content": {
            "source": """
            export function filterCollection(data) {
                return data;
            }
            """
        },
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_function_node(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert any("standard parameters" in c for c in calls)  # nosec


def test_validate_function_node_filter_missing_reduce(empty_issues: list) -> None:
    """Test filter function without reduce."""
    node = {
        "name": "filterCollection",
        "type": "functionNode",
        "content": {
            "source": """
            export function filterCollection(collection, id, keyField) {
                return collection.filter(item => item.id === id);
            }
            """
        },
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_function_node(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert any("reduce()" in c for c in calls)  # nosec


def test_validate_function_node_non_filter_with_error_handling(
    empty_issues: list,
) -> None:
    """Test non-filter function with proper error handling."""
    node = {
        "name": "calculateTotal",
        "type": "functionNode",
        "content": {
            "source": """
            /** Calculate total */
            export function calculateTotal(items) {
                try {
                    return items.reduce((sum, item) => sum + item.quantity, 0);
                } catch (error) {
                    return 0;
                }
            }
            """
        },
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_function_node(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert not any("lacks error handling" in c for c in calls)  # nosec
        assert not any("lacks JSDoc" in c for c in calls)  # nosec


def test_validate_function_node_no_export(empty_issues: list) -> None:
    """Test function without export keyword."""
    node = {
        "name": "helperFunction",
        "type": "functionNode",
        "content": {"source": "function helper() { return 42; }"},
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_function_node(node, empty_issues, "dummy_path")
        mock_add.assert_not_called()


# -------------------------------
# Collection pattern tests
# -------------------------------


def test_validate_collection_pattern_detects_issues(empty_issues: list) -> None:
    """Test that issues are detected in a collection pattern node."""
    node = {
        "name": "CollectNode",
        "type": "decisionTableNode",
        "content": {"inputs": [{"field": ""}], "outputs": [], "hitPolicy": "collect"},
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_collection_pattern(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert any("no outputs defined" in c for c in calls)  # nosec
        assert any("passThrough" in c or "outputPath" in c for c in calls)  # nosec


def test_validate_collection_pattern_with_best_practices(empty_issues: list) -> None:
    """Test collection pattern with all best practices."""
    node = {
        "name": "CollectNode",
        "type": "decisionTableNode",
        "content": {
            "inputs": [{"field": ""}],
            "outputs": [{"field": "result", "name": "result"}],
            "hitPolicy": "collect",
            "passThrough": True,
            "outputPath": "collection",
            "executionMode": "single",
        },
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_collection_pattern(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        info_calls = [c for c in calls if "✅" in c]
        assert len(info_calls) >= 1  # nosec


def test_validate_collection_pattern_custom_output_path(empty_issues: list) -> None:
    """Test collection pattern with non-standard outputPath."""
    node = {
        "name": "CollectNode",
        "type": "decisionTableNode",
        "content": {
            "inputs": [{"field": ""}],
            "outputs": [{"field": "result"}],
            "hitPolicy": "collect",
            "passThrough": True,
            "outputPath": "customPath",
            "executionMode": "single",
        },
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_collection_pattern(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert any("outputPath" in c and "customPath" in c for c in calls)  # nosec


def test_validate_collection_pattern_wrong_execution_mode(empty_issues: list) -> None:
    """Test collection pattern with non-standard executionMode."""
    node = {
        "name": "CollectNode",
        "type": "decisionTableNode",
        "content": {
            "inputs": [{"field": ""}],
            "outputs": [{"field": "result"}],
            "hitPolicy": "collect",
            "passThrough": True,
            "outputPath": "collection",
            "executionMode": "multiple",
        },
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_collection_pattern(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert any("executionMode" in c and "multiple" in c for c in calls)  # nosec


def test_validate_collection_pattern_outputs_without_fields(empty_issues: list) -> None:
    """Test collection pattern with outputs missing field mappings."""
    node = {
        "name": "CollectNode",
        "type": "decisionTableNode",
        "content": {
            "inputs": [{"field": ""}],
            "outputs": [{"field": "result"}, {"field": ""}, {"name": "nofield"}],
            "hitPolicy": "collect",
            "passThrough": True,
            "outputPath": "collection",
        },
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_collection_pattern(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert any("without field mappings" in c for c in calls)  # nosec


def test_validate_collection_pattern_no_empty_input(empty_issues: list) -> None:
    """Test collect policy without empty input field."""
    node = {
        "name": "CollectNode",
        "type": "decisionTableNode",
        "content": {
            "inputs": [{"field": "normalField"}],
            "outputs": [{"field": "result"}],
            "hitPolicy": "collect",
        },
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_collection_pattern(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert any("no empty input field" in c for c in calls)  # nosec


# -------------------------------
# Decision table tests
# -------------------------------


def test_validate_decision_table_calls_correct_validators(
    empty_issues: list, sample_decision_node: dict
) -> None:
    """Test that the correct validators are called for a decision table."""
    with (
        patch(
            "business_rules.tools.zen_engine.validation_rules.validate_collection_pattern"
        ) as mock_collect,
        patch(
            "business_rules.tools.zen_engine.validation_rules.validate_naming_conventions"
        ) as mock_naming,
    ):
        vr.validate_decision_table(sample_decision_node, empty_issues, "dummy_path")
        mock_naming.assert_called_once()
        mock_collect.assert_not_called()


def test_validate_decision_table_node_name_with_list_suffix(empty_issues: list) -> None:
    """Test decision table with List suffix in name."""
    node = {
        "id": "node1",
        "name": "ProductList",
        "type": "decisionTableNode",
        "content": {
            "hitPolicy": "unique",
            "inputs": [{"field": "id"}],
            "outputs": [{"field": "result"}],
        },
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_decision_table(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert any('"List" suffix' in c and "ProductList" in c for c in calls)  # nosec


def test_validate_decision_table_collect_policy(empty_issues: list) -> None:
    """Test decision table with collect hit policy."""
    node = {
        "id": "node1",
        "name": "CollectTable",
        "type": "decisionTableNode",
        "content": {
            "hitPolicy": "collect",
            "inputs": [{"field": ""}],
            "outputs": [{"field": "result"}],
        },
    }
    with (
        patch(
            "business_rules.tools.zen_engine.validation_rules.validate_collection_pattern"
        ) as mock_collect,
        patch(
            "business_rules.tools.zen_engine.validation_rules.validate_naming_conventions"
        ) as mock_naming,
    ):
        vr.validate_decision_table(node, empty_issues, "dummy_path")
        mock_collect.assert_called_once()
        mock_naming.assert_not_called()


def test_validate_decision_table_passthrough_no_output_path(empty_issues: list) -> None:
    """Test decision table with passThrough but no outputPath."""
    node = {
        "id": "node1",
        "name": "TestTable",
        "type": "decisionTableNode",
        "content": {
            "hitPolicy": "unique",
            "inputs": [{"field": "id"}],
            "outputs": [{"field": "result"}],
            "passThrough": True,
        },
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_decision_table(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert any("passThrough" in c and "outputPath" in c for c in calls)  # nosec


def test_validate_decision_table_empty_input_non_collect(empty_issues: list) -> None:
    """Test decision table with empty input but non-collect policy."""
    node = {
        "id": "node1",
        "name": "TestTable",
        "type": "decisionTableNode",
        "content": {
            "hitPolicy": "unique",
            "inputs": [{"field": ""}],
            "outputs": [{"field": "result"}],
        },
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_decision_table(node, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert any("empty input field" in c and "unique" in c for c in calls)  # nosec


# -------------------------------
# Collection flow tests
# -------------------------------


def test_validate_collection_pattern_flow_detects_missing_connections(
    empty_issues: list,
) -> None:
    """Test that missing connections in a collection flow are detected."""
    nodes = [
        {
            "id": "n1",
            "name": "CollectTable",
            "type": "decisionTableNode",
            "content": {"hitPolicy": "collect", "inputs": [{"field": ""}]},
        },
        {
            "id": "n2",
            "name": "SomeFunction",
            "type": "functionNode",
            "content": {"source": ""},
        },
    ]
    edges = []
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_collection_pattern_flow(nodes, edges, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert any("no outgoing connections" in c for c in calls)  # nosec


def test_validate_collection_pattern_flow_connected_to_filter(
    empty_issues: list,
) -> None:
    """Test collection table properly connected to filter function."""
    nodes = [
        {
            "id": "n1",
            "name": "CollectTable",
            "type": "decisionTableNode",
            "content": {"hitPolicy": "collect", "inputs": [{"field": ""}]},
        },
        {
            "id": "n2",
            "name": "filterCollection",
            "type": "functionNode",
            "content": {"source": "export function filterCollection() {}"},
        },
    ]
    edges = [{"sourceId": "n1", "targetId": "n2"}]
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_collection_pattern_flow(nodes, edges, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert not any("not connected to a filter" in c for c in calls)  # nosec


def test_validate_collection_pattern_flow_connected_to_non_filter(
    empty_issues: list,
) -> None:
    """Test collection table connected to non-filter function."""
    nodes = [
        {
            "id": "n1",
            "name": "CollectTable",
            "type": "decisionTableNode",
            "content": {"hitPolicy": "collect", "inputs": [{"field": ""}]},
        },
        {
            "id": "n2",
            "name": "calculateTotal",
            "type": "functionNode",
            "content": {"source": "export function calculateTotal() {}"},
        },
    ]
    edges = [{"sourceId": "n1", "targetId": "n2"}]
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_collection_pattern_flow(nodes, edges, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert any("not connected to a filter" in c for c in calls)  # nosec


def test_validate_collection_pattern_flow_connected_to_non_function_node(
    empty_issues: list,
) -> None:
    """Test collection table connected to non-function node."""
    nodes = [
        {
            "id": "n1",
            "name": "CollectTable",
            "type": "decisionTableNode",
            "content": {"hitPolicy": "collect", "inputs": [{"field": ""}]},
        },
        {
            "id": "n2",
            "name": "AnotherTable",
            "type": "decisionTableNode",
            "content": {},
        },
    ]
    edges = [{"sourceId": "n1", "targetId": "n2"}]
    with patch(
        "business_rules.tools.zen_engine.validation_rules.add_issue"
    ) as mock_add:
        vr.validate_collection_pattern_flow(nodes, edges, empty_issues, "dummy_path")
        calls = [call.args[3] for call in mock_add.call_args_list]
        assert any("not connected to a filter" in c for c in calls)  # nosec


# -------------------------------
# Best practice validator entry
# -------------------------------


def test_run_best_practice_validator_calls_all_validators(empty_issues: list) -> None:
    """Test that the main validator function calls all individual validators."""
    rule_data = {
        "contentType": "application/vnd.gorules.decision",
        "nodes": [{"id": "t1", "type": "decisionTableNode", "content": {}}],
        "edges": [],
    }
    with (
        patch(
            "business_rules.tools.zen_engine.validation_rules.validate_decision_table"
        ) as mock_table,
        patch(
            "business_rules.tools.zen_engine.validation_rules.validate_collection_pattern_flow"
        ) as mock_flow,
    ):
        vr.run_best_practice_validator(rule_data, empty_issues, "dummy_path")
        mock_table.assert_called()
        mock_flow.assert_called()


def test_run_best_practice_validator_with_function_nodes(empty_issues: list) -> None:
    """Test validator with function nodes."""
    rule_data = {
        "contentType": "application/vnd.gorules.decision",
        "nodes": [
            {"id": "f1", "type": "functionNode", "content": {"source": ""}},
            {"id": "t1", "type": "decisionTableNode", "content": {}},
        ],
        "edges": [],
    }
    with (
        patch(
            "business_rules.tools.zen_engine.validation_rules.validate_decision_table"
        ) as mock_table,
        patch(
            "business_rules.tools.zen_engine.validation_rules.validate_function_node"
        ) as mock_fn,
    ):
        vr.run_best_practice_validator(rule_data, empty_issues, "dummy_path")
        assert mock_fn.call_count == 1  # nosec
        assert mock_table.call_count == 1  # nosec


def test_run_best_practice_validator_wrong_content_type(empty_issues: list) -> None:
    """Test validator with wrong content type."""
    rule_data = {"contentType": "application/json", "nodes": [], "edges": []}
    with patch(
        "business_rules.tools.zen_engine.validation_rules.validate_decision_table"
    ) as mock_table:
        vr.run_best_practice_validator(rule_data, empty_issues, "dummy_path")
        mock_table.assert_not_called()


def test_run_best_practice_validator_exception(empty_issues: list) -> None:
    """Test validator handles exceptions gracefully."""
    rule_data = {
        "contentType": "application/vnd.gorules.decision",
        "nodes": [{"id": "t1", "type": "decisionTableNode", "content": {}}],
        "edges": [],
    }
    with patch(
        "business_rules.tools.zen_engine.validation_rules.validate_decision_table",
        side_effect=Exception("Test error"),
    ):
        vr.run_best_practice_validator(rule_data, empty_issues, "dummy_path")
        assert any(
            "Best practice validation engine failed" in i.get("message", "")
            for i in empty_issues
        )  # nosec


# -------------------------------
# Test coverage validation
# -------------------------------


def test_validate_test_coverage_handles_missing_files(empty_issues: list) -> None:
    """Test that missing rule files are handled."""
    with patch(
        "business_rules.tools.zen_engine.validation_rules.find_rule_files",
        return_value=[],
    ):
        vr.validate_test_coverage("dummy_dir", empty_issues)
        assert any("No rule files found" in i.get("message", "") for i in empty_issues)  # nosec


def test_validate_test_coverage_missing_config(empty_issues: list) -> None:
    """Test with missing test config file."""
    with (
        patch(
            "business_rules.tools.zen_engine.validation_rules.find_rule_files",
            return_value=[{"path": "rules/test.json", "name": "test"}],
        ),
        patch("os.path.exists", return_value=False),
    ):
        vr.validate_test_coverage("dummy_dir", empty_issues)
        assert any(
            "Test configuration not found" in i.get("message", "") for i in empty_issues
        )  # nosec


def test_validate_test_coverage_invalid_json(empty_issues: list) -> None:
    """Test with invalid JSON in config."""
    with (
        patch(
            "business_rules.tools.zen_engine.validation_rules.find_rule_files",
            return_value=[{"path": "rules/test.json", "name": "test"}],
        ),
        patch("os.path.exists", return_value=True),
        patch("builtins.open", mock_open(read_data="invalid json")),
    ):
        vr.validate_test_coverage("dummy_dir", empty_issues)
        assert any(
            "Failed to parse test configuration" in i.get("message", "")
            for i in empty_issues
        )  # nosec


def test_validate_test_coverage_invalid_decision_graphs_type(
    empty_issues: list,
) -> None:
    """Test with invalid decision_graphs type."""
    config_data = {"decision_graphs": "not a list"}
    with (
        patch(
            "business_rules.tools.zen_engine.validation_rules.find_rule_files",
            return_value=[{"path": "rules/test.json", "name": "test"}],
        ),
        patch("os.path.exists", return_value=True),
        patch("builtins.open", mock_open(read_data=json.dumps(config_data))),
    ):
        vr.validate_test_coverage("dummy_dir", empty_issues)
        assert any("must be a list" in i.get("message", "") for i in empty_issues)  # nosec


def test_validate_test_coverage_missing_test_for_rule(empty_issues: list) -> None:
    """Test detection of rules without test coverage."""
