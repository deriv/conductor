"""Best practice validators for Zen Engine rules."""

import json
import os
import re

from src.logging import get_logger

from .utils import add_issue, find_rule_files

logger = get_logger(__name__)


def validate_naming_conventions(node: dict, issues: list[dict], file_path: str) -> None:
    """Validate naming conventions for table outputs.

    Checks output field names and display names for camelCase usage, "List"
    suffix, and common abbreviations, appending warnings to ``issues`` for
    each violation found.

    Args:
        node: The decision-table node dict from the GoRules JSON graph.
        issues: Mutable list to append validation issue dicts to.
        file_path: Path to the source file (used when creating issue records).

    Returns:
        None. Results are appended to the ``issues`` list in place.

    """
    display_name = node.get("name") or node.get("id")
    content = node.get("content", {})
    outputs = content.get("outputs", [])

    camel_case_regex = re.compile(r"[A-Z]")
    list_suffix_regex = re.compile(r"List$", re.IGNORECASE)
    abbreviations = ["lbl", "btn", "txt", "num", "str", "obj", "arr"]

    for output in outputs:
        field = output.get("field") or ""
        name = output.get("name") or ""
        output_type = output.get("type") or ""

        if field and camel_case_regex.search(field) and "." not in field:
            add_issue(
                issues,
                file_path,
                "warning",
                f'Field "{field}" uses camelCase. Consider using snake_case or dot notation for consistency.',
                context={"node_name": display_name, "field_name": field},
            )

        if field and list_suffix_regex.search(field):
            base_name = list_suffix_regex.sub("", field)
            add_issue(
                issues,
                file_path,
                "warning",
                f'Field "{field}" uses "List" suffix. Use plural form instead (e.g., "{base_name}s" or "{base_name.lower()}s").',
                context={"node_name": display_name, "field_name": field},
            )

        if name and list_suffix_regex.search(name):
            base_name = list_suffix_regex.sub("", name)
            add_issue(
                issues,
                file_path,
                "warning",
                f'Output name "{name}" uses "List" suffix. Use plural form instead (e.g., "{base_name}s").',
                context={"node_name": display_name, "field_name": field or name},
            )

        field_lower = field.lower()
        if any(abbr in field_lower for abbr in abbreviations):
            add_issue(
                issues,
                file_path,
                "warning",
                f'Field "{field}" may contain abbreviations. Use descriptive names for clarity.',
                context={"node_name": display_name, "field_name": field},
            )

        if output_type and any(abbr in output_type.lower() for abbr in abbreviations):
            add_issue(
                issues,
                file_path,
                "warning",
                f'Output type "{output_type}" may contain abbreviations. Use descriptive names for clarity.',
                context={"node_name": display_name, "field_name": name or field},
            )


def validate_function_node(node: dict, issues: list[dict], file_path: str) -> None:
    """Validate best practices for a function node.

    Checks for the presence of error handling (try/catch), JSDoc documentation,
    and correct filter-function patterns. Appends warnings or info messages to
    ``issues`` for each finding.

    Args:
        node: The function node dict from the GoRules JSON graph.
        issues: Mutable list to append validation issue dicts to.
        file_path: Path to the source file (used when creating issue records).

    Returns:
        None. Results are appended to the ``issues`` list in place.

    """
    display_name = node.get("name") or node.get("id")
    content = node.get("content", {})
    original_source = content.get("source") or ""
    source_lower = original_source.lower()
    node_name_lower = (node.get("name") or "").lower()

    is_filter_function = (
        "filtercollection" in source_lower or "filter" in node_name_lower
    )

    if is_filter_function:
        add_issue(
            issues,
            file_path,
            "info",
            "✅ Using reusable filter function",
            context={"node_name": display_name},
        )

        if "export" in original_source:
            has_collection_param = "collection" in original_source
            has_id_param = "id" in original_source
            has_key_field_param = "keyField" in original_source
            has_reduce = "reduce" in original_source

            if not (has_collection_param and has_id_param and has_key_field_param):
                add_issue(
                    issues,
                    file_path,
                    "warning",
                    "Filter function should accept standard parameters: collection, id, keyField, and fields for consistency with best practices.",
                    context={"node_name": display_name},
                )

            if not has_reduce:
                add_issue(
                    issues,
                    file_path,
                    "warning",
                    "Filter function should use reduce() to transform array to object with IDs as keys.",
                    context={"node_name": display_name},
                )

    if (
        "export" in original_source
        and "try" not in original_source
        and "catch" not in original_source
    ):
        add_issue(
            issues,
            file_path,
            "warning",
            "Function node lacks error handling. Consider adding try-catch blocks.",
            context={"node_name": display_name},
        )

    if "export" in original_source and "/**" not in original_source:
        add_issue(
            issues,
            file_path,
            "warning",
            "Function node lacks JSDoc documentation. Consider adding documentation for reusable functions.",
            context={"node_name": display_name},
        )


def validate_collection_pattern(node: dict, issues: list[dict], file_path: str) -> None:
    """Validate best practices for a 'collect' hit policy table.

    Checks that the table uses the standard collection pattern (empty input
    field, ``passThrough`` enabled, correct ``outputPath`` / ``executionMode``,
    and non-empty output definitions).

    Args:
        node: The decision-table node dict from the GoRules JSON graph.
        issues: Mutable list to append validation issue dicts to.
        file_path: Path to the source file (used when creating issue records).

    Returns:
        None. Results are appended to the ``issues`` list in place.

    """
    display_name = node.get("name") or node.get("id")
    content = node.get("content", {})
    inputs = content.get("inputs", [])
    outputs = content.get("outputs", [])
    pass_through = content.get("passThrough")
    output_path = content.get("outputPath")
    execution_mode = content.get("executionMode")

    has_empty_input = any(
        not inp.get("field") or inp.get("field").strip() == "" for inp in inputs
    )

    if has_empty_input:
        add_issue(
            issues,
            file_path,
            "info",
            "✅ Using collection pattern with empty input field",
            context={"node_name": display_name},
        )

        if not pass_through:
            add_issue(
                issues,
                file_path,
                "warning",
                "Collection pattern detected but passThrough is false. Consider enabling passThrough for collection pattern.",
                context={"node_name": display_name},
            )

        if not output_path:
            add_issue(
                issues,
                file_path,
                "warning",
                'Collection pattern detected but no outputPath specified. Consider setting outputPath to "collection".',
                context={"node_name": display_name},
            )
        elif output_path != "collection":
            add_issue(
                issues,
                file_path,
                "info",
                f'Collection pattern uses outputPath "{output_path}". Standard convention is "collection".',
                context={"node_name": display_name},
            )

        if execution_mode and execution_mode != "single":
            add_issue(
                issues,
                file_path,
                "warning",
                f'Collection pattern uses executionMode "{execution_mode}". Standard convention is "single".',
                context={"node_name": display_name},
            )

        outputs_without_fields = [
            o for o in outputs if not o.get("field") or o.get("field").strip() == ""
        ]
        if len(outputs_without_fields) > 0:
            add_issue(
                issues,
                file_path,
                "warning",
                f"Collection pattern has {len(outputs_without_fields)} output(s) without field mappings. All outputs should have field names.",
                context={"node_name": display_name},
            )

        if not outputs:
            add_issue(
                issues,
                file_path,
                "error",
                "Collection pattern has no outputs defined. At least one output field is required.",
                context={"node_name": display_name},
            )
    else:
        add_issue(
            issues,
            file_path,
            "warning",
            'Table uses "collect" hit policy but has no empty input field. Consider using collection pattern with empty input for flexible querying.',
            context={"node_name": display_name},
        )


def validate_decision_table(node: dict, issues: list[dict], file_path: str) -> None:
    """Validate an individual decision table node.

    Checks naming conventions, hit policy, passThrough/outputPath consistency,
    and collection pattern usage.

    Args:
        node: The decision-table node dict from the GoRules JSON graph.
        issues: Mutable list to append validation issue dicts to.
        file_path: Path to the source file (used when creating issue records).

    Returns:
        None. Results are appended to the ``issues`` list in place.

    """
    node_name = node.get("name")
    display_name = node_name or node.get("id")
    content = node.get("content", {})
    hit_policy = content.get("hitPolicy")
    inputs = content.get("inputs", [])
    pass_through = content.get("passThrough")
    output_path = content.get("outputPath")

    if node_name and re.search(r"List$", node_name, re.IGNORECASE):
        base_name = re.sub(r"List$", "", node_name, flags=re.IGNORECASE)
        add_issue(
            issues,
            file_path,
            "warning",
            f'Node name "{node_name}" uses "List" suffix. Use plural form instead (e.g., "{base_name.lower()}s" or "{base_name}s").',
            context={"node_name": display_name},
        )

    if hit_policy == "collect":
        validate_collection_pattern(node, issues, file_path)
    else:
        validate_naming_conventions(node, issues, file_path)

    if pass_through and not output_path:
        add_issue(
            issues,
            file_path,
            "warning",
            "Table has passThrough enabled but no outputPath specified. Consider setting an outputPath for clarity.",
            context={"node_name": display_name},
        )

    has_empty_input = any(
        not inp.get("field") or inp.get("field").strip() == "" for inp in inputs
    )
    if has_empty_input and hit_policy != "collect":
        add_issue(
            issues,
            file_path,
            "warning",
            f'Table has empty input field but hit policy is "{hit_policy}". Empty inputs are typically used with "collect" policy.',
            context={"node_name": display_name},
        )


def validate_collection_pattern_flow(
    nodes: list, edges: list, issues: list[dict], file_path: str
) -> None:
    """Validate that collection tables are properly connected to filter functions.

    Identifies all 'collect' hit-policy tables with an empty input field, then
    checks that each one has at least one outgoing edge that connects to a
    ``functionNode`` containing a filter/filterCollection implementation.

    Args:
        nodes: List of all node dicts in the GoRules decision graph.
        edges: List of all edge dicts in the GoRules decision graph.
        issues: Mutable list to append validation issue dicts to.
        file_path: Path to the source file (used when creating issue records).

    Returns:
        None. Results are appended to the ``issues`` list in place.

    """
    node_map = {n["id"]: n for n in nodes}
    collection_tables = []
    for node in nodes:
        if node.get("type") != "decisionTableNode":
            continue
        content = node.get("content", {})
        inputs = content.get("inputs", [])
        has_empty_input = any(
            not inp.get("field") or inp.get("field").strip() == "" for inp in inputs
        )
        if content.get("hitPolicy") == "collect" and has_empty_input:
            collection_tables.append(node)

    for table in collection_tables:
        table_name = table.get("name") or table.get("id")
        outgoing_edges = [e for e in edges if e.get("sourceId") == table.get("id")]

        if not outgoing_edges:
            add_issue(
                issues,
                file_path,
                "warning",
                "Collection pattern table has no outgoing connections. Consider connecting to a filterCollection function for flexible querying.",
                context={"node_name": table_name},
            )
            continue

        connected_to_filter = False
        for edge in outgoing_edges:
            target_node = node_map.get(edge.get("targetId"))
            if not target_node or target_node.get("type") != "functionNode":
                continue

            node_name = (target_node.get("name") or "").lower()
            source = (target_node.get("content", {}).get("source") or "").lower()

            if "filter" in node_name or "filtercollection" in source:
                connected_to_filter = True
                break

        if not connected_to_filter:
            add_issue(
                issues,
                file_path,
                "info",
                "Collection pattern table is not connected to a filter function. Consider using filterCollection for ID-based filtering and field selection.",
                context={"node_name": table_name},
            )


def run_best_practice_validator(
    rule_data: dict, issues: list[dict], file_path: str
) -> None:
    """Entry point for best practice validation.

    Iterates over all nodes in the GoRules decision graph and dispatches each
    node to the appropriate validator (decision table, function node). Also
    runs the collection-pattern flow validation across all nodes and edges.

    Args:
        rule_data: Parsed JSON dict of a GoRules decision file.
        issues: Mutable list to append validation issue dicts to.
        file_path: Path to the source file (used when creating issue records).

    Returns:
        None. Results are appended to the ``issues`` list in place.

    """
    logger.debug("running_best_practice_validators_for", file_path=file_path)
    try:
        if rule_data.get("contentType") == "application/vnd.gorules.decision":
            nodes = rule_data.get("nodes", [])
            edges = rule_data.get("edges", [])

            table_nodes = [n for n in nodes if n.get("type") == "decisionTableNode"]
            logger.debug("found_decision_table_nodes", len=len(table_nodes))
            for node in table_nodes:
                validate_decision_table(node, issues, file_path)

            function_nodes = [n for n in nodes if n.get("type") == "functionNode"]
            logger.debug("found_function_nodes", len=len(function_nodes))
            for node in function_nodes:
                validate_function_node(node, issues, file_path)

            validate_collection_pattern_flow(nodes, edges, issues, file_path)

    except Exception as e:
        add_issue(
            issues,
            file_path,
            "error",
            f"Best practice validation engine failed: {e}",
        )


def validate_test_coverage(base_dir: str, issues: list[dict]) -> None:
    """Validate that all decision graphs have corresponding test suites.

    Reads ``test-data/test-config.json`` and compares the listed decision
    graphs against discovered rule files.  Also verifies that every referenced
    test-suite file actually exists on disk.

    Args:
        base_dir: The project root directory containing the rules and
            ``test-data/`` sub-directories.
        issues: Mutable list to append validation issue dicts to.

    Returns:
        None. Results are appended to the ``issues`` list in place.

    """
    logger.info("validating_test_coverage")
    rule_files = find_rule_files(base_dir)
    if not rule_files:
        add_issue(
            issues,
            "",
            "info",
            "No rule files found, skipping test coverage validation.",
        )
        logger.info("no_rule_files_found_skipping_test_coverage_validation")
        return

    config_path = os.path.join(base_dir, "test-data", "test-config.json")
    if not os.path.exists(config_path):
        add_issue(
            issues,
            config_path,
            "error",
            "Test configuration not found.",
        )
        return

    try:
        with open(config_path) as f:
            test_config = json.load(f)
    except json.JSONDecodeError as e:
        add_issue(
            issues,
            config_path,
            "error",
            f"Failed to parse test configuration: {e}",
        )
        return

    decision_graphs = test_config.get("decision_graphs", [])
    if not isinstance(decision_graphs, list):
        add_issue(
            issues,
            config_path,
            "error",
            "Invalid test configuration: `decision_graphs` must be a list.",
        )
        return

    tested_rules = {graph.get("path") for graph in decision_graphs}
    for rule in rule_files:
        # Use the relative path from the project root
        relative_path = rule["path"]
        if relative_path not in tested_rules:
            add_issue(
                issues,
                relative_path,
                "warning",
                "Missing test coverage.",
                context={"node_name": rule["name"]},
            )

    for graph in decision_graphs:
        test_suites = graph.get("test_suites", {})
        for suite_name, suite_path in test_suites.items():
            full_path = os.path.join(base_dir, suite_path)
            if not os.path.exists(full_path):
                add_issue(
                    issues,
                    graph.get("path"),
                    "error",
                    f'Test suite file not found: "{suite_path}" for suite "{suite_name}".',
                    context={"node_name": graph.get("name")},
                )


def _load_test_cases(test_suite_path: str) -> list:
    """Load test cases from a test suite file.

    Supports both a bare JSON array of test-case dicts and a JSON object with
    a ``"test_cases"`` key.  Silently returns an empty list when the file
    cannot be read or parsed.

    Args:
        test_suite_path: Absolute path to the test-suite JSON file.

    Returns:
        List of test-case dicts, or an empty list on any read / parse error.

    """
    try:
        with open(test_suite_path) as f:
            test_data = json.load(f)
        if isinstance(test_data, list):
            return test_data
        if isinstance(test_data, dict) and "test_cases" in test_data:
            return test_data["test_cases"]
    except (OSError, json.JSONDecodeError):
        # This will be handled by a different validator, so we can ignore it here.
        pass
    return []


def _extract_decision_table_entries(graph_data: dict) -> list:
    """Extract all rule entries from decision tables in a graph.

    Iterates over every ``decisionTableNode`` in the graph and builds a list
    of identifier/ruleId/description dicts for each non-empty rule row.

    Args:
        graph_data: Parsed JSON dict of a GoRules decision graph file.

    Returns:
        List of dicts, each with keys:
            identifier (dict): Mapping of input field names to their rule values.
            ruleId (str | None): The internal ``_id`` of the rule row.
            description (str): The ``_description`` of the rule row, or
                ``"No description"`` if absent.

    """
    entries = []
    for node in graph_data.get("nodes", []):
        if node.get("type") == "decisionTableNode" and "content" in node:
            table = node["content"]
            inputs = table.get("inputs", [])
            for rule in table.get("rules", []):
                identifier = {}
                for inp in inputs:
                    field = inp.get("field") or inp.get("name")
                    rule_value = rule.get(inp.get("id"))
                    if field and rule_value:
                        # Handle values that are quoted strings like '"value"'
                        if (
                            isinstance(rule_value, str)
                            and rule_value.startswith('"')
                            and rule_value.endswith('"')
                        ):
                            rule_value = rule_value[1:-1]
                        identifier[field] = rule_value

                if identifier:
                    entries.append(
                        {
                            "identifier": identifier,
                            "ruleId": rule.get("_id"),
                            "description": rule.get("_description", "No description"),
                        }
                    )
    return entries


def _test_covers_rule(test_case: dict, rule_identifier: dict) -> bool:
    """Check if a test case's input covers a specific rule.

    Args:
        test_case: A single test-case dict containing at least an ``"input"``
            key whose value is a dict of field-name → value mappings.
        rule_identifier: Dict of field-name → expected-value pairs that fully
            identify the rule row being checked.

    Returns:
        True if every field in ``rule_identifier`` matches the corresponding
        value in ``test_case["input"]``, False otherwise.

    """
    test_input = test_case.get("input", {})
    return all(
        test_input.get(field) == value for field, value in rule_identifier.items()
    )


def validate_rule_level_coverage(base_dir: str, issues: list[dict]) -> None:
    """Validate that every rule in a decision table is covered by a test case.

    Reads ``test-data/test-config.json``, then for each configured decision
    graph loads all associated test suites and checks that every non-empty rule
    row has at least one test case whose inputs match.

    Args:
        base_dir: The project root directory containing the rules and
            ``test-data/`` sub-directories.
        issues: Mutable list to append validation issue dicts to.

    Returns:
        None. Results are appended to the ``issues`` list in place.

    """
    logger.info("validating_rule_level_test_coverage")
    config_path = os.path.join(base_dir, "test-data", "test-config.json")
    if not os.path.exists(config_path):
        logger.warning("test_config_not_found_skipping_rule_level_coverage")
        return  # Handled by graph coverage validator

    try:
        with open(config_path) as f:
            test_config = json.load(f)
    except (OSError, json.JSONDecodeError):
        return  # Handled by graph coverage validator

    for graph_config in test_config.get("decision_graphs", []):
        graph_path = os.path.join(base_dir, graph_config["path"])
        try:
            with open(graph_path) as f:
                graph_data = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue  # Handled by file-level validator

        rule_entries = _extract_decision_table_entries(graph_data)
        if not rule_entries:
            continue

        all_test_cases = []
        for suite_path in (graph_config.get("test_suites") or {}).values():
            all_test_cases.extend(_load_test_cases(os.path.join(base_dir, suite_path)))

        for entry in rule_entries:
            is_covered = any(
                _test_covers_rule(tc, entry["identifier"]) for tc in all_test_cases
            )
            if not is_covered:
                add_issue(
                    issues,
                    graph_config["path"],
                    "warning",
                    f"Rule not covered by any test case: {json.dumps(entry['identifier'])}",
                    context={"node_name": graph_config.get("name")},
                )
