"""Simple branch condition builders for BuildShip workflows."""

from typing import Any, Literal


def build_simple_condition(
    source_node_id: str,
    source_output_key: str,
    operator: Literal["===", "!==", ">", "<", ">=", "<="],
    target_value: Any,
) -> dict[str, Any]:
    """Build a simple comparison condition for branch nodes.

    Uses the Inline Object Array Format required by BuildShip.

    Args:
        source_node_id: Node UUID to read from
        source_output_key: Output key from the source node
        operator: Comparison operator
        target_value: Value to compare against

    Returns:
        Dict with condition object for schema.json

    Example:
        >>> build_simple_condition("validate-uuid", "valid", "===", "true")
        {
            "condition": {
                "_$conditions_": [{
                    "comparisonOperator": "===",
                    "firstOperand": {"_$keys_": ["validate-uuid", "valid"]},
                    "secondOperand": "true"
                }],
                "_$expression_": " ",
                "hasErrors": False,
                "type": "condition"
            }
        }

    """
    # Validate operator
    valid_operators = ["===", "!==", ">", "<", ">=", "<="]
    if operator not in valid_operators:
        raise ValueError(
            f"Invalid operator: {operator}. Must be one of {valid_operators}"
        )

    # Convert target_value to string for secondOperand
    if isinstance(target_value, bool):
        target_str = "true" if target_value else "false"
    elif isinstance(target_value, int | float):
        target_str = str(target_value)
    else:
        target_str = str(target_value)

    return {
        "condition": {
            "_$conditions_": [
                {
                    "comparisonOperator": operator,
                    "firstOperand": {"_$keys_": [source_node_id, source_output_key]},
                    "secondOperand": target_str,
                }
            ],
            "_$expression_": " ",
            "hasErrors": False,
            "type": "condition",
        }
    }


def build_comparison_condition(
    first_node_id: str,
    first_output_key: str,
    operator: str,
    second_node_id: str,
    second_output_key: str,
) -> dict[str, Any]:
    """Build a comparison condition between two node outputs.

    Args:
        first_node_id: First node UUID
        first_output_key: Output key from first node
        operator: Comparison operator
        second_node_id: Second node UUID
        second_output_key: Output key from second node

    Returns:
        Dict with JavaScript expression condition

    Example:
        >>> build_comparison_condition(
        ...     "node1-uuid", "count", ">", "node2-uuid", "limit"
        ... )

    """
    js_expression = (
        'ctx?.["root"]?.["' + first_node_id + '"]?.["' + first_output_key + '"] '
        f"{operator} "
        f'ctx?.["root"]?.["' + second_node_id + '"]?.["' + second_output_key + '"]'
    )

    return {
        "condition": {
            "_$expression_": js_expression,
            "hasErrors": False,
            "type": "javascript",
        }
    }


def build_trigger_input_condition(
    input_type: Literal["query", "body", "headers", "params"],
    field_name: str,
    operator: str,
    target_value: Any,
) -> dict[str, Any]:
    """Build a condition that checks a trigger input value.

    CRITICAL: Uses direct access pattern - NO "request" wrapper level

    Args:
        input_type: Type of input ("query", "body", "headers", "params")
        field_name: Field name in the input
        operator: Comparison operator
        target_value: Value to compare against

    Returns:
        Dict with JavaScript expression condition

    Example:
        >>> build_trigger_input_condition("query", "user_id", "!==", "")
        {
            "condition": {
                "_$expression_": 'ctx?.["root"]?.["inputs"]?.["query"]?.["user_id"] !== ""',
                "hasErrors": False,
                "type": "javascript"
            }
        }

    """
    # Format target value for JavaScript
    if isinstance(target_value, bool):
        target_str = "true" if target_value else "false"
    elif isinstance(target_value, str):
        target_str = f'"{target_value}"'
    elif target_value is None:
        target_str = "null"
    else:
        target_str = str(target_value)

    js_expression = (
        'ctx?.["root"]?.["inputs"]?.["' + input_type + '"]?.["' + field_name + '"] '
        f"{operator} {target_str}"
    )

    return {
        "condition": {
            "_$expression_": js_expression,
            "hasErrors": False,
            "type": "javascript",
        }
    }


def build_null_check_condition(
    node_id: str, output_key: str, check_not_null: bool = True
) -> dict[str, Any]:
    """Build a condition that checks if a value is null or not null.

    Args:
        node_id: Node UUID
        output_key: Output key
        check_not_null: If True, check !== null; if False, check === null

    Returns:
        Dict with JavaScript expression condition

    """
    operator = "!==" if check_not_null else "==="
    js_expression = f'ctx?.["root"]?.["{node_id}"]?.["{output_key}"] {operator} null'

    return {
        "condition": {
            "_$expression_": js_expression,
            "hasErrors": False,
            "type": "javascript",
        }
    }


def build_exists_condition(node_id: str, output_key: str) -> dict[str, Any]:
    """Build a condition that checks if a value exists (not undefined and not null).

    Args:
        node_id: Node UUID
        output_key: Output key

    Returns:
        Dict with JavaScript expression condition

    """
    js_expression = (
        'ctx?.["root"]?.["' + node_id + '"]?.["' + output_key + '"] !== undefined && '
        'ctx?.["root"]?.["' + node_id + '"]?.["' + output_key + '"] !== null'
    )

    return {
        "condition": {
            "_$expression_": js_expression,
            "hasErrors": False,
            "type": "javascript",
        }
    }


def build_type_check_condition(
    node_id: str,
    output_key: str,
    expected_type: Literal["string", "number", "boolean", "object", "array"],
) -> dict[str, Any]:
    """Build a condition that checks the type of a value.

    Args:
        node_id: Node UUID
        output_key: Output key
        expected_type: Expected type

    Returns:
        Dict with JavaScript expression condition

    """
    if expected_type == "array":
        js_expression = (
            'Array.isArray(ctx?.["root"]?.["' + node_id + '"]?.["' + output_key + '"])'
        )
    else:
        js_expression = f'typeof ctx?.["root"]?.["{node_id}"]?.["{output_key}"] === "{expected_type}"'

    return {
        "condition": {
            "_$expression_": js_expression,
            "hasErrors": False,
            "type": "javascript",
        }
    }


def build_string_match_condition(
    node_id: str,
    output_key: str,
    pattern: str,
    match_type: Literal["contains", "startsWith", "endsWith", "regex"] = "contains",
) -> dict[str, Any]:
    """Build a condition that matches a string value.

    Args:
        node_id: Node UUID
        output_key: Output key
        pattern: Pattern to match
        match_type: Type of match

    Returns:
        Dict with JavaScript expression condition

    Example:
        >>> build_string_match_condition("node-uuid", "email", "@gmail.com", "contains")

    """
    base = 'ctx?.["root"]?.["' + node_id + '"]?.["' + output_key + '"]'

    if match_type == "contains":
        js_expression = f'{base}?.includes("{pattern}")'
    elif match_type == "startsWith":
        js_expression = f'{base}?.startsWith("{pattern}")'
    elif match_type == "endsWith":
        js_expression = f'{base}?.endsWith("{pattern}")'
    elif match_type == "regex":
        js_expression = f"/{pattern}/.test({base})"
    else:
        raise ValueError(f"Invalid match_type: {match_type}")

    return {
        "condition": {
            "_$expression_": js_expression,
            "hasErrors": False,
            "type": "javascript",
        }
    }
