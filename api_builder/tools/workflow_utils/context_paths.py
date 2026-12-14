"""Build context path objects for BuildShip schema.json."""

from typing import Any, Literal


def build_context_path(
    source_type: Literal["node_output", "trigger_input", "variable"],
    source_id: str,
    output_key: str,
) -> dict[str, Any]:
    """Build a properly formatted context path object for schema.json.

    Args:
        source_type: Type of source ("node_output", "trigger_input", "variable")
        source_id: Node ID, trigger ID, or variable name
        output_key: Output key or input field name

    Returns:
        Dict with _$keys_ and type fields

    Examples:
        >>> build_context_path("node_output", "validate-node-uuid", "valid")
        {"_$keys_": ["validate-node-uuid", "valid"], "type": "path"}

        >>> build_context_path("trigger_input", "trigger-uuid", "query")
        {"_$keys_": ["inputs", "query"], "type": "path"}

        >>> build_context_path("variable", "state", "user_id")
        {"_$keys_": ["state", "user_id"], "type": "path"}

    """
    if source_type == "node_output":
        return {"_$keys_": [source_id, output_key], "type": "path"}
    elif source_type == "trigger_input":
        # Trigger inputs MUST use _$expression_ — _$keys_ does NOT work for ctx.root.inputs.*
        # (Skill 23: direct access, no "request" wrapper, always use _$expression_)
        js_code = 'ctx?.["root"]?.["inputs"]?.["' + output_key + '"]'
        return {"_$expression_": js_code, "hasErrors": False, "type": "javascript"}
    elif source_type == "variable":
        # Variables are accessed via ctx.root.state
        return {"_$keys_": ["state", output_key], "type": "path"}
    else:
        raise ValueError(f"Unsupported source_type: {source_type}")


def build_trigger_query_path(param_name: str) -> dict[str, Any]:
    """Build expression for trigger query parameter.

    CRITICAL: Must use ``_$expression_`` — ``_$keys_`` does NOT work for
    trigger inputs (Skill 23).
    Access pattern: ``ctx.root.inputs.query.{param_name}``  (NO "request" wrapper)

    Example:
        >>> build_trigger_query_path("user_id")
        {"_$expression_": 'ctx?.["root"]?.["inputs"]?.["query"]?.["user_id"]',
         "hasErrors": False, "type": "javascript"}

    Args:
        param_name: The query parameter name to reference in the JavaScript
            expression.

    Returns:
        Dict with ``_$expression_``, ``hasErrors``, and ``type`` keys forming
        a BuildShip JavaScript expression object.

    """
    js_code = 'ctx?.["root"]?.["inputs"]?.["query"]?.["' + param_name + '"]'
    return {"_$expression_": js_code, "hasErrors": False, "type": "javascript"}


def build_trigger_body_path(field_name: str) -> dict[str, Any]:
    """Build expression for trigger body field.

    CRITICAL: Must use ``_$expression_`` — ``_$keys_`` does NOT work for
    trigger inputs (Skill 23).
    Access pattern: ``ctx.root.inputs.body.{field_name}``  (NO "request" wrapper)

    Example:
        >>> build_trigger_body_path("email")
        {"_$expression_": 'ctx?.["root"]?.["inputs"]?.["body"]?.["email"]',
         "hasErrors": False, "type": "javascript"}

    Args:
        field_name: The body field name to reference in the JavaScript
            expression.

    Returns:
        Dict with ``_$expression_``, ``hasErrors``, and ``type`` keys forming
        a BuildShip JavaScript expression object.

    """
    js_code = 'ctx?.["root"]?.["inputs"]?.["body"]?.["' + field_name + '"]'
    return {"_$expression_": js_code, "hasErrors": False, "type": "javascript"}


def build_trigger_headers_path(header_name: str) -> dict[str, Any]:
    """Build expression for trigger header.

    CRITICAL: Must use ``_$expression_`` — ``_$keys_`` does NOT work for
    trigger inputs (Skill 23).
    Access pattern: ``ctx.root.inputs.headers.{header_name}``  (NO "request" wrapper)

    Example:
        >>> build_trigger_headers_path("authorization")
        {"_$expression_": 'ctx?.["root"]?.["inputs"]?.["headers"]?.["authorization"]',
         "hasErrors": False, "type": "javascript"}

    Args:
        header_name: The header name to reference in the JavaScript expression.

    Returns:
        Dict with ``_$expression_``, ``hasErrors``, and ``type`` keys forming
        a BuildShip JavaScript expression object.

    """
    js_code = 'ctx?.["root"]?.["inputs"]?.["headers"]?.["' + header_name + '"]'
    return {"_$expression_": js_code, "hasErrors": False, "type": "javascript"}


def build_trigger_params_path(param_name: str) -> dict[str, Any]:
    """Build expression for trigger path parameter.

    CRITICAL: Must use ``_$expression_`` — ``_$keys_`` does NOT work for
    trigger inputs (Skill 23).
    Access pattern: ``ctx.root.inputs.params.{param_name}``  (NO "request" wrapper)

    Example:
        >>> build_trigger_params_path("id")
        {"_$expression_": 'ctx?.["root"]?.["inputs"]?.["params"]?.["id"]',
         "hasErrors": False, "type": "javascript"}

    Args:
        param_name: The path parameter name to reference in the JavaScript
            expression.

    Returns:
        Dict with ``_$expression_``, ``hasErrors``, and ``type`` keys forming
        a BuildShip JavaScript expression object.

    """
    js_code = 'ctx?.["root"]?.["inputs"]?.["params"]?.["' + param_name + '"]'
    return {"_$expression_": js_code, "hasErrors": False, "type": "javascript"}


def build_expression(javascript_code: str, has_errors: bool = False) -> dict[str, Any]:
    """Build a JavaScript expression object for schema.json.

    Args:
        javascript_code: JavaScript code string
        has_errors: Whether the expression has errors (default: False)

    Returns:
        Dict with _$expression_, hasErrors, and type fields

    Example:
        >>> build_expression("ctx?.['root']?.['validate-node']?.valid === true")
        {
            "_$expression_": "ctx?.['root']?.['validate-node']?.valid === true",
            "hasErrors": False,
            "type": "javascript"
        }

    """
    return {
        "_$expression_": javascript_code,
        "hasErrors": has_errors,
        "type": "javascript",
    }


def build_node_output_expression(
    node_id: str, output_key: str | None = None
) -> dict[str, Any]:
    """Build a JavaScript expression for accessing node output.

    Args:
        node_id: Node UUID
        output_key: Optional output key (if None, returns entire node output)

    Returns:
        Dict with JavaScript expression

    Example:
        >>> build_node_output_expression("validate-node-uuid", "valid")
        {
            "_$expression_": 'ctx?.["root"]?.["validate-node-uuid"]?.["valid"]',
            "hasErrors": False,
            "type": "javascript"
        }

    """
    if output_key:
        js_code = 'ctx?.["root"]?.["' + node_id + '"]?.["' + output_key + '"]'
    else:
        js_code = 'ctx?.["root"]?.["' + node_id + '"]'

    return build_expression(js_code)


def build_trigger_input_expression(
    input_type: Literal["query", "body", "headers", "params"],
    field_name: str | None = None,
) -> dict[str, Any]:
    """Build a JavaScript expression for accessing trigger input.

    CRITICAL: Direct access pattern - NO "request" wrapper level

    Args:
        input_type: Type of input ("query", "body", "headers", "params")
        field_name: Optional field name (if None, returns entire input object)

    Returns:
        Dict with JavaScript expression

    Example:
        >>> build_trigger_input_expression("query", "user_id")
        {
            "_$expression_": 'ctx?.["root"]?.["inputs"]?.["query"]?.["user_id"]',
            "hasErrors": False,
            "type": "javascript"
        }

    """
    if field_name:
        js_code = (
            'ctx?.["root"]?.["inputs"]?.["' + input_type + '"]?.["' + field_name + '"]'
        )
    else:
        js_code = 'ctx?.["root"]?.["inputs"]?.["' + input_type + '"]'

    return build_expression(js_code)


def build_variable_expression(variable_name: str) -> dict[str, Any]:
    """Build a JavaScript expression for accessing a workflow variable.

    Args:
        variable_name: Variable name

    Returns:
        Dict with JavaScript expression

    Example:
        >>> build_variable_expression("user_id")
        {
            "_$expression_": 'ctx?.["root"]?.["state"]?.["user_id"]',
            "hasErrors": False,
            "type": "javascript"
        }

    """
    js_code = 'ctx?.["root"]?.["state"]?.["' + variable_name + '"]'
    return build_expression(js_code)
