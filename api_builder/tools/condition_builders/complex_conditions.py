"""Complex branch condition builders for BuildShip workflows."""

from typing import Any, Literal


def build_complex_condition(
    conditions: list[dict[str, Any]], logic_operator: Literal["AND", "OR"] = "AND"
) -> dict[str, Any]:
    """Build a complex condition with multiple sub-conditions.

    Args:
        conditions: List of condition objects (from build_simple_condition, etc.)
        logic_operator: "AND" or "OR"

    Returns:
        Dict with complex condition object

    Example:
        >>> cond1 = build_simple_condition("node1", "valid", "===", "true")
        >>> cond2 = build_simple_condition("node2", "status", "===", "active")
        >>> build_complex_condition([cond1, cond2], "AND")

    """
    if logic_operator == "AND":
        return build_and_conditions(conditions)
    elif logic_operator == "OR":
        return build_or_conditions(conditions)
    else:
        raise ValueError(
            f"Invalid logic_operator: {logic_operator}. Must be 'AND' or 'OR'"
        )


def build_and_conditions(conditions: list[dict[str, Any]]) -> dict[str, Any]:
    """Build an AND condition (all conditions must be true).

    For BuildShip's Inline Object Array Format, multiple conditions in the array
    are implicitly ANDed together.

    Args:
        conditions: List of condition dicts (each with "_$conditions_" array)

    Returns:
        Dict with combined AND condition

    Example:
        >>> build_and_conditions([
        ...     {"condition": {"_$conditions_": [{"comparisonOperator": "===", ...}]}},
        ...     {"condition": {"_$conditions_": [{"comparisonOperator": ">", ...}]}}
        ... ])

    """
    # Extract all condition objects
    all_condition_objects = []
    for cond in conditions:
        if "condition" in cond and "_$conditions_" in cond["condition"]:
            all_condition_objects.extend(cond["condition"]["_$conditions_"])

    if not all_condition_objects:
        # Fallback to JavaScript expression
        js_expressions = []
        for cond in conditions:
            if "condition" in cond and "_$expression_" in cond["condition"]:
                js_expressions.append(f"({cond['condition']['_$expression_']})")

        if js_expressions:
            return {
                "condition": {
                    "_$expression_": " && ".join(js_expressions),
                    "hasErrors": False,
                    "type": "javascript",
                }
            }

    return {
        "condition": {
            "_$conditions_": all_condition_objects,
            "_$expression_": " ",
            "hasErrors": False,
            "type": "condition",
        }
    }


def build_or_conditions(conditions: list[dict[str, Any]]) -> dict[str, Any]:
    """Build an OR condition (at least one condition must be true).

    BuildShip's structured format doesn't support OR directly, so we use
    JavaScript expressions for OR logic.

    Args:
        conditions: List of condition dicts

    Returns:
        Dict with OR condition as JavaScript expression

    """
    js_expressions = []

    for cond in conditions:
        if "condition" in cond:
            cond_obj = cond["condition"]

            # If it's already a JavaScript expression, use it
            if "_$expression_" in cond_obj and cond_obj.get("type") == "javascript":
                js_expressions.append(f"({cond_obj['_$expression_']})")

            # If it's a structured condition, convert to JavaScript
            elif "_$conditions_" in cond_obj:
                for condition_item in cond_obj["_$conditions_"]:
                    operator = condition_item.get("comparisonOperator", "===")
                    first_op = condition_item.get("firstOperand", {})
                    second_op = condition_item.get("secondOperand", "")

                    if "_$keys_" in first_op:
                        keys = first_op["_$keys_"]
                        first_path = 'ctx?.["root"]?.["' + '"]?.["'.join(keys) + '"]'
                    else:
                        first_path = str(first_op)

                    # Format second operand
                    if isinstance(second_op, str):
                        second_val = (
                            f'"{second_op}"'
                            if second_op not in ["true", "false", "null"]
                            else second_op
                        )
                    else:
                        second_val = str(second_op)

                    js_expressions.append(f"({first_path} {operator} {second_val})")

    if not js_expressions:
        raise ValueError("No valid conditions provided for OR operation")

    return {
        "condition": {
            "_$expression_": " || ".join(js_expressions),
            "hasErrors": False,
            "type": "javascript",
        }
    }


def build_array_operation_condition(
    source_node_id: str,
    source_array_key: str,
    array_operation: Literal["some", "every", "find", "filter"],
    condition_logic: str,
) -> dict[str, Any]:
    """Build a condition that operates on an array.

    Args:
        source_node_id: Node UUID that outputs the array
        source_array_key: Output key for the array
        array_operation: Array method ("some", "every", "find", "filter")
        condition_logic: JavaScript condition for array elements (use "item" as variable)

    Returns:
        Dict with JavaScript expression condition

    Example:
        >>> build_array_operation_condition(
        ...     "items-node", "items", "some", "item.status === 'pending'"
        ... )
        {
            "condition": {
                "_$expression_": 'ctx?.["root"]?.["items-node"]?.["items"]?.some((item: any) => item.status === "pending")',
                "hasErrors": False,
                "type": "javascript"
            }
        }

    """
    valid_operations = ["some", "every", "find", "filter"]
    if array_operation not in valid_operations:
        raise ValueError(
            f"Invalid array_operation: {array_operation}. Must be one of {valid_operations}"
        )

    array_path = (
        'ctx?.["root"]?.["' + source_node_id + '"]?.["' + source_array_key + '"]'
    )

    if array_operation in ["find", "filter"]:
        # For find and filter, we check if result exists/has length
        if array_operation == "find":
            js_expression = (
                f"{array_path}?.find((item: any) => {condition_logic}) !== undefined"
            )
        else:  # filter
            js_expression = (
                f"{array_path}?.filter((item: any) => {condition_logic}).length > 0"
            )
    else:
        # For some and every, they return boolean directly
        js_expression = (
            f"{array_path}?.{array_operation}((item: any) => {condition_logic})"
        )

    return {
        "condition": {
            "_$expression_": js_expression,
            "hasErrors": False,
            "type": "javascript",
        }
    }


def build_nested_property_condition(
    node_id: str, property_path: list[str], operator: str, target_value: Any
) -> dict[str, Any]:
    """Build a condition that accesses a nested property.

    Uses optional chaining (?.) for safe access.

    Args:
        node_id: Node UUID
        property_path: List of property names to traverse
                      e.g., ["user", "profile", "address", "country"]
        operator: Comparison operator
        target_value: Value to compare against

    Returns:
        Dict with JavaScript expression condition

    Example:
        >>> build_nested_property_condition(
        ...     "user-node", ["profile", "address", "region"], "===", "us-east"
        ... )

    """
    # Build nested property access with optional chaining
    property_access = 'ctx?.["root"]?.["' + node_id + '"]'
    for prop in property_path:
        property_access += '?.["' + prop + '"]'

    # Format target value
    if isinstance(target_value, bool):
        target_str = "true" if target_value else "false"
    elif isinstance(target_value, str):
        target_str = f'"{target_value}"'
    elif target_value is None:
        target_str = "null"
    else:
        target_str = str(target_value)

    js_expression = f"{property_access} {operator} {target_str}"

    return {
        "condition": {
            "_$expression_": js_expression,
            "hasErrors": False,
            "type": "javascript",
        }
    }


def build_range_condition(
    node_id: str,
    output_key: str,
    min_value: float,
    max_value: float,
    inclusive: bool = True,
) -> dict[str, Any]:
    """Build a condition that checks if a value is within a range.

    Args:
        node_id: Node UUID
        output_key: Output key
        min_value: Minimum value
        max_value: Maximum value
        inclusive: Whether to include boundary values (default: True)

    Returns:
        Dict with JavaScript expression condition

    """
    value_path = 'ctx?.["root"]?.["' + node_id + '"]?.["' + output_key + '"]'

    if inclusive:
        js_expression = f"{value_path} >= {min_value} && {value_path} <= {max_value}"
    else:
        js_expression = f"{value_path} > {min_value} && {value_path} < {max_value}"

    return {
        "condition": {
            "_$expression_": js_expression,
            "hasErrors": False,
            "type": "javascript",
        }
    }


def build_date_comparison_condition(
    node_id: str,
    date_key: str,
    comparison: Literal["before", "after", "equals"],
    reference_date: str,
) -> dict[str, Any]:
    """Build a condition that compares dates.

    Args:
        node_id: Node UUID
        date_key: Output key containing date string
        comparison: Type of comparison
        reference_date: Reference date string (ISO format)

    Returns:
        Dict with JavaScript expression condition

    Example:
        >>> build_date_comparison_condition(
        ...     "user-node", "created_at", "after", "2024-01-01"
        ... )

    """
    date_path = 'ctx?.["root"]?.["' + node_id + '"]?.["' + date_key + '"]'

    if comparison == "before":
        js_expression = f'new Date({date_path}) < new Date("{reference_date}")'
    elif comparison == "after":
        js_expression = f'new Date({date_path}) > new Date("{reference_date}")'
    elif comparison == "equals":
        js_expression = (
            f'new Date({date_path}).toISOString().split("T")[0] === "{reference_date}"'
        )
    else:
        raise ValueError(f"Invalid comparison: {comparison}")

    return {
        "condition": {
            "_$expression_": js_expression,
            "hasErrors": False,
            "type": "javascript",
        }
    }


def build_multi_field_validation_condition(
    validation_results: list[dict[str, str]], all_must_be_valid: bool = True
) -> dict[str, Any]:
    """Build a condition that checks multiple validation results.

    Args:
        validation_results: List of dicts with node_id and valid_key
                           e.g., [{"node_id": "validate1", "valid_key": "valid"}]
        all_must_be_valid: If True, all must be valid (AND); if False, at least one (OR)

    Returns:
        Dict with JavaScript expression condition

    """
    checks = []
    for result in validation_results:
        node_id = result["node_id"]
        valid_key = result.get("valid_key", "valid")
        checks.append(
            'ctx?.["root"]?.["' + node_id + '"]?.["' + valid_key + '"] === true'
        )

    operator = " && " if all_must_be_valid else " || "
    js_expression = operator.join(f"({check})" for check in checks)

    return {
        "condition": {
            "_$expression_": js_expression,
            "hasErrors": False,
            "type": "javascript",
        }
    }
