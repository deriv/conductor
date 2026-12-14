"""Tests for db_queries module CSV parsing logic."""

from business_read_only.tools.db_queries import (
    _normalize_col,
    _parse_decision_table_rules,
)


class TestCSVParsing:
    """Test CSV parsing logic in decision table rules."""

    def test_parse_decision_table_with_triple_quotes(self) -> None:
        """Test parsing CSV with triple-quoted strings."""
        node_content = '''=== NODE: plan (decisionTableNode) ===
Inputs: Input
Outputs: Plan code, Plan name, Region

--- Rules Table (CSV Representation) ---
Plan code,Plan name,Region
"""p1""","""Starter""","""us-east"""
"""p2""","""Standard""","""eu-west"""
"""p3""","""Plus""","""ap-south"""
"""p4""","""Team""","""ap-northeast"""
'''
        result = _parse_decision_table_rules(node_content)

        assert result is not None  # nosec B101
        assert result["inputs"] == ["Input"]  # nosec B101
        assert result["outputs"] == ["Plan code", "Plan name", "Region"]  # nosec B101
        assert result["rule_count"] == 4  # nosec B101

        # Check that triple quotes are removed
        assert result["rules"][0]["Plan code"] == "p1"  # nosec B101
        assert result["rules"][0]["Plan name"] == "Starter"  # nosec B101
        assert result["rules"][0]["Region"] == "us-east"  # nosec B101

        assert result["rules"][2]["Plan code"] == "p3"  # nosec B101
        assert result["rules"][2]["Plan name"] == "Plus"  # nosec B101
        assert result["rules"][2]["Region"] == "ap-south"  # nosec B101

    def test_parse_decision_table_with_boolean_values(self) -> None:
        """Test parsing CSV with boolean values."""
        node_content = '''=== NODE: test (decisionTableNode) ===
Inputs: Input
Outputs: Status, Plan code, Enabled

--- Rules Table (CSV Representation) ---
Status,Plan code,Enabled
true,"""p1""",false
false,"""p2""",true
true,"""p3""",true
'''
        result = _parse_decision_table_rules(node_content)

        assert result is not None  # nosec B101
        assert result["rule_count"] == 3  # nosec B101

        # Check boolean parsing
        assert result["rules"][0]["Status"] == "true"  # nosec B101
        assert result["rules"][0]["Plan code"] == "p1"  # nosec B101
        assert result["rules"][0]["Enabled"] == "false"  # nosec B101

        assert result["rules"][1]["Status"] == "false"  # nosec B101
        assert result["rules"][2]["Status"] == "true"  # nosec B101

    def test_parse_decision_table_with_arrays(self) -> None:
        """Test parsing CSV with array-like values."""
        node_content = '''=== NODE: plan (decisionTableNode) ===
Inputs: Input
Outputs: Plan code, Allowed add-ons

--- Rules Table (CSV Representation) ---
Plan code,Allowed add-ons
"""p1""","[""addon-a""]"
"""p2""","[""addon-a"", ""addon-b""]"
"""p3""","[]"
'''
        result = _parse_decision_table_rules(node_content)

        assert result is not None  # nosec B101
        assert result["rule_count"] == 3  # nosec B101

        # Check array-like values are cleaned
        assert result["rules"][0]["Plan code"] == "p1"  # nosec B101
        assert "[" in result["rules"][0]["Allowed add-ons"]  # nosec B101
        assert "addon-a" in result["rules"][0]["Allowed add-ons"]  # nosec B101

    def test_parse_decision_table_with_empty_values(self) -> None:
        """Test parsing CSV with empty values."""
        node_content = '''=== NODE: test (decisionTableNode) ===
Inputs: Input
Outputs: Plan code, Optional field, Status

--- Rules Table (CSV Representation) ---
Plan code,Optional field,Status
"""p1""",,true
"""p2""","""value""",false
"""p3""",,
'''
        result = _parse_decision_table_rules(node_content)

        assert result is not None  # nosec B101
        assert result["rule_count"] == 3  # nosec B101

        # Check empty values are handled
        assert result["rules"][0]["Plan code"] == "p1"  # nosec B101
        assert result["rules"][0]["Optional field"] == ""  # nosec B101
        assert result["rules"][0]["Status"] == "true"  # nosec B101

        assert result["rules"][1]["Optional field"] == "value"  # nosec B101
        assert result["rules"][2]["Optional field"] == ""  # nosec B101
        assert result["rules"][2]["Status"] == ""  # nosec B101

    def test_parse_decision_table_with_complex_data(self) -> None:
        """Test parsing CSV with complex, many-column data (quoted strings, JSON arrays, empty cells)."""
        node_content = '''=== NODE: catalog (decisionTableNode) ===
Inputs: Input
Outputs: Enabled, Code, Provider, Plan, Mobile enabled, Name, Feature A enabled, Group, Region, Allowed add-ons, Feature B enabled, Region name

--- Rules Table (CSV Representation) ---
Enabled,Code,Provider,Plan,Mobile enabled,Notes,Name,Feature A enabled,Input,Group,Region,Allowed add-ons,Feature B enabled,Region name
true,"""p1""","""provider_a""","""basic""",false,false,"""Starter""",true,,"""group_a""","""us-east""","[""addon-a""]",true,"""US East"""
false,"""p2""","""provider_a""","""basic""",false,false,"""Standard""",false,,"""group_a""","""eu-west""","[""addon-a""]",true,"""EU West"""
true,"""p3""","""provider_a""","""basic""",false,false,"""Plus""",false,,"""group_a""","""ap-south""","[""addon-a""]",true,"""AP South"""
'''
        result = _parse_decision_table_rules(node_content)

        assert result is not None  # nosec B101
        assert result["rule_count"] == 3  # nosec B101

        # Check first row parsing
        rule1 = result["rules"][0]
        assert rule1["Enabled"] == "true"  # nosec B101
        assert rule1["Code"] == "p1"  # nosec B101
        assert rule1["Name"] == "Starter"  # nosec B101
        assert rule1["Provider"] == "provider_a"  # nosec B101
        assert rule1["Group"] == "group_a"  # nosec B101
        assert rule1["Plan"] == "basic"  # nosec B101
        assert rule1["Mobile enabled"] == "false"  # nosec B101
        assert rule1["Region"] == "us-east"  # nosec B101
        assert rule1["Region name"] == "US East"  # nosec B101

        # Check third row
        rule3 = result["rules"][2]
        assert rule3["Code"] == "p3"  # nosec B101
        assert rule3["Name"] == "Plus"  # nosec B101
        assert rule3["Region"] == "ap-south"  # nosec B101
        assert rule3["Region name"] == "AP South"  # nosec B101

    def test_parse_decision_table_csv_at_eof_no_trailing_newline(self) -> None:
        """Regression: CSV block ending directly at EOF (no trailing newline) must be parsed.

        Before the fix, the regex required \\n before \\Z, so any node whose
        CSV was the very last thing in the optimised content string would yield
        0 rules.  This test reproduces the terminal-node failure seen in
        Langfuse session 1781774495.526899 / trace dcb47c9f3877c8871fbdb52ee2c7ff32.
        """
        node_content = (
            "=== NODE: plan (decisionTableNode) ===\n"
            "Inputs: Input\n"
            "Outputs: Plan enabled, Plan code, Mobile enabled, "
            "Plan name, Feature enabled, Region\n"
            "\n"
            "--- Rules Table (CSV Representation) ---\n"
            "Plan enabled,Plan code,Mobile enabled,Plan name,Feature enabled,Region\n"
            'true,"p1",true,"Starter",false,"us-east"'
            # deliberately NO trailing newline — this is the EOF case
        )

        result = _parse_decision_table_rules(node_content)

        assert result is not None  # nosec B101
        assert result["rule_count"] == 1  # nosec B101
        rule = result["rules"][0]
        assert rule["Plan code"] == "p1"  # nosec B101
        assert rule["Plan name"] == "Starter"  # nosec B101
        assert rule["Mobile enabled"] == "true"  # nosec B101
        assert rule["Feature enabled"] == "false"  # nosec B101
        assert rule["Region"] == "us-east"  # nosec B101

    def test_parse_decision_table_csv_at_eof_last_of_multiple_nodes(self) -> None:
        """Regression: last node in multi-node content whose CSV ends at EOF.

        Verifies that the regex fix does not break parsing of earlier nodes
        and correctly handles the terminal node when there is no trailing
        newline after the final CSV row.
        """
        node_content = (
            "=== NODE: other (decisionTableNode) ===\n"
            "Inputs: Input\n"
            "Outputs: Code\n"
            "\n"
            "--- Rules Table (CSV Representation) ---\n"
            "Code\n"
            '"p1"\n'
            "\n"
            "=== NODE: plan (decisionTableNode) ===\n"
            "Inputs: Input\n"
            "Outputs: Plan code, Feature enabled\n"
            "\n"
            "--- Rules Table (CSV Representation) ---\n"
            "Plan code,Feature enabled\n"
            '"p2",false'
            # deliberately NO trailing newline
        )

        result = _parse_decision_table_rules(node_content)

        assert result is not None  # nosec B101
        assert result["rule_count"] >= 1  # nosec B101


class TestNormalizeCol:
    """Tests for _normalize_col helper used in filter column matching."""

    def test_lowercase_passthrough(self) -> None:
        assert _normalize_col("plan_code") == "plan_code"  # nosec B101

    def test_spaces_converted_to_underscores(self) -> None:
        assert _normalize_col("Plan code") == "plan_code"  # nosec B101

    def test_hyphens_converted_to_underscores(self) -> None:
        assert _normalize_col("feature-enabled") == "feature_enabled"  # nosec B101

    def test_mixed_case_and_spaces(self) -> None:
        assert _normalize_col("Feature enabled") == "feature_enabled"  # nosec B101

    def test_plan_code_variations_match(self) -> None:
        """Regression: 'plan_code' (LLM style) must match 'Plan code' (CSV header)."""
        assert _normalize_col("plan_code") == _normalize_col("Plan code")  # nosec B101

    def test_feature_enabled_variations_match(self) -> None:
        """Regression: underscore vs space vs mixed-case must all resolve identically."""
        assert _normalize_col("feature_enabled") == _normalize_col("Feature enabled")  # nosec B101


class TestParseEdgeCases:
    """Edge-case tests that don't fit neatly into other groups."""

    def test_parse_non_decision_table(self) -> None:
        """Test that non-decision table nodes return None or empty rules."""
        node_content = """=== NODE: some_function (functionNode) ===
Some function content without CSV
"""
        result = _parse_decision_table_rules(node_content)

        assert result is None  # nosec B101

    def test_parse_decision_table_without_rules(self) -> None:
        """Test parsing decision table with no CSV rules."""
        node_content = """=== NODE: empty (decisionTableNode) ===
Inputs: Input
Outputs: Region code
"""
        result = _parse_decision_table_rules(node_content)

        assert result is not None  # nosec B101
        assert result["inputs"] == ["Input"]  # nosec B101
        assert result["outputs"] == ["Region code"]  # nosec B101
        assert result["rules"] == []  # nosec B101
        assert result["rule_count"] == 0  # nosec B101
