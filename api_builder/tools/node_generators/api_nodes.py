"""API call node generators for BuildShip workflows."""

import json
import os
import uuid
from typing import Any

from ..templates.api_node_templates import (
    API_GET_NODE_INPUTS_TEMPLATE,
    API_GET_REQUEST_TEMPLATE,
    API_NODE_CONFIG_TEMPLATE,
    API_POST_NODE_INPUTS_TEMPLATE,
    API_POST_REQUEST_TEMPLATE,
    API_REQUEST_WITH_RETRY_TEMPLATE,
    build_output_json,
    inject_field_extraction,
)
from ..workflow_utils.file_updaters import update_workflow_files


def create_api_call_node(
    workflow_path: str,
    node_label: str,
    http_method: str = "GET",
    url: str | dict[str, Any] | None = None,
    headers: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    with_retry: bool = False,
    max_retries: int = 3,
    retry_delay_ms: int = 1000,
    expected_response_fields: dict[str, str] | None = None,
    node_description: str | None = None,
    insert_position: str = "end",
    branch_path: list[str] | None = None,
) -> dict[str, Any]:
    """Create an API call node in the workflow.

    This is the main entry point for creating API nodes.

    Args:
        workflow_path: Path to workflow directory
        node_label:    Display name for the node
        http_method:   HTTP method ("GET", "POST", "PUT", "DELETE")
        url:           REQUIRED. Actual endpoint URL (string) or a BuildShip expression dict.
        headers:       Optional expression dict for request headers.
        body:          Optional expression dict for request body.
        with_retry:    Whether to include retry logic
        max_retries:   Max retry attempts (default 3)
        retry_delay_ms: Initial retry delay in ms (default 1000)
        expected_response_fields: Optional mapping of field_name → JSON-schema type to extract
                       from the response and surface as top-level node outputs.
                       Example: {"is_active": "boolean", "order_total": "number"}
                       These fields become accessible as:
                           ctx?.["root"]?.["<node_id>"]?.is_active
                       rather than requiring ctx?.["root"]?.["<node_id>"]?.data?.is_active.
        node_description: Optional description
        insert_position:  Where to insert the node
        branch_path:      Branch path for nested placement

    Returns:
        Dict with success status, node_id, and details

    """
    if not url:
        return {
            "success": False,
            "error": (
                "url parameter is required — never use placeholder URLs. "
                "Provide the actual endpoint or a javascript expression dict."
            ),
        }
    if http_method.upper() == "GET":
        return create_api_get_node(
            workflow_path,
            node_label,
            url,
            headers,
            body,
            with_retry,
            max_retries,
            retry_delay_ms,
            expected_response_fields,
            node_description,
            insert_position,
            branch_path,
        )
    elif http_method.upper() in ["POST", "PUT", "DELETE"]:
        return create_api_post_node(
            workflow_path,
            node_label,
            http_method.upper(),
            url,
            headers,
            body,
            with_retry,
            max_retries,
            retry_delay_ms,
            expected_response_fields,
            node_description,
            insert_position,
            branch_path,
        )
    else:
        return {"success": False, "error": f"Unsupported HTTP method: {http_method}"}


def create_api_get_node(
    workflow_path: str,
    node_label: str,
    url: str | dict[str, Any] | None = None,
    headers: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    with_retry: bool = False,
    max_retries: int = 3,
    retry_delay_ms: int = 1000,
    expected_response_fields: dict[str, str] | None = None,
    node_description: str | None = None,
    insert_position: str = "end",
    branch_path: list[str] | None = None,
) -> dict[str, Any]:
    """Create an API GET request node.

    Args:
        workflow_path: Path to workflow directory
        node_label:    Display name for the node
        url:           REQUIRED. Actual endpoint URL (str) or expression dict.
        headers:       Optional expression dict for request headers.
        body:          Optional expression dict for request body.
        with_retry:    Whether to include retry logic
        max_retries:   Max retry attempts (only used when with_retry=True)
        retry_delay_ms: Initial delay in ms (only used when with_retry=True)
        expected_response_fields: Optional mapping of field_name → JSON-schema type.
                       Fields are extracted from the response body and surfaced as
                       top-level outputs so branch conditions can reference them directly.
                       Example: {{"is_active": "boolean", "account_status": "string"}}
                       Access: ctx?.["root"]?.["<node_id>"]?.is_active  (NOT .data.is_active)
        node_description: Optional description
        insert_position:  Where to insert the node
        branch_path:      Branch path for nested placement

    Returns:
        Dict with success status, node_id, and details

    """
    if not url:
        return {
            "success": False,
            "error": "url parameter is required — provide the actual endpoint URL.",
        }
    try:
        node_id = str(uuid.uuid4())

        if not node_description:
            node_description = (
                f"Makes HTTP GET request{' with automatic retry' if with_retry else ''}"
            )

        node_dir = os.path.join(workflow_path, "nodes", node_id)
        os.makedirs(node_dir, exist_ok=True)

        function_name = node_label.lower().replace(" ", "_").replace("-", "_")
        function_name = "".join(c for c in function_name if c.isalnum() or c == "_")

        def _build_url_value(u: str | dict) -> str | dict:
            return u

        if with_retry:
            template = API_REQUEST_WITH_RETRY_TEMPLATE
            inputs_template = {
                "properties": {
                    "url": {
                        "buildship": {"index": 0, "sensitive": False},
                        "title": "URL",
                        "type": "string",
                        "description": "The API endpoint URL",
                    },
                    "method": {
                        "buildship": {"index": 1, "sensitive": False},
                        "title": "Method",
                        "type": "string",
                        "description": "HTTP method",
                    },
                    "headers": {
                        "buildship": {"index": 2, "sensitive": False},
                        "title": "Headers",
                        "type": "object",
                        "description": "Optional request headers",
                    },
                    "body": {
                        "buildship": {"index": 3, "sensitive": False},
                        "title": "Body",
                        "type": "object",
                        "description": "Request body (for non-GET requests)",
                    },
                    "max_retries": {
                        "buildship": {"index": 4, "sensitive": False},
                        "title": "Max Retries",
                        "type": "number",
                        "description": "Maximum number of retry attempts",
                    },
                    "retry_delay_ms": {
                        "buildship": {"index": 5, "sensitive": False},
                        "title": "Retry Delay (ms)",
                        "type": "number",
                        "description": "Initial retry delay in milliseconds",
                    },
                },
                "required": ["url", "method"],
                "sections": {},
                "structure": [
                    {"depth": 0, "id": "url", "index": 0, "parentId": None},
                    {"depth": 0, "id": "method", "index": 1, "parentId": None},
                    {"depth": 0, "id": "headers", "index": 2, "parentId": None},
                    {"depth": 0, "id": "body", "index": 3, "parentId": None},
                    {"depth": 0, "id": "max_retries", "index": 4, "parentId": None},
                    {"depth": 0, "id": "retry_delay_ms", "index": 5, "parentId": None},
                ],
                "type": "object",
            }
            node_values: dict[str, Any] = {
                "url": _build_url_value(url),
                "method": "GET",
                "max_retries": max_retries,
                "retry_delay_ms": retry_delay_ms,
            }
            if headers:
                node_values["headers"] = headers
            if body:
                node_values["body"] = body
        else:
            template = API_GET_REQUEST_TEMPLATE
            inputs_template = API_GET_NODE_INPUTS_TEMPLATE
            node_values = {"url": _build_url_value(url)}
            if headers:
                node_values["headers"] = headers

        # Render main.ts — inject field-extraction lines if requested
        main_ts_content = inject_field_extraction(
            template.format(function_name=function_name),
            expected_response_fields,
        )
        with open(os.path.join(node_dir, "main.ts"), "w") as f:
            f.write(main_ts_content)

        config = json.loads(
            json.dumps(API_NODE_CONFIG_TEMPLATE)
            .replace("{node_id}", node_id)
            .replace("{node_label}", node_label)
            .replace("{node_description}", node_description)
        )
        with open(os.path.join(node_dir, "config.json"), "w") as f:
            json.dump(config, f, indent=2)

        with open(os.path.join(node_dir, "inputs.json"), "w") as f:
            json.dump(inputs_template, f, indent=2)

        # Build output.json — generic or with domain-specific fields
        with open(os.path.join(node_dir, "output.json"), "w") as f:
            json.dump(build_output_json(expected_response_fields), f, indent=2)

        result = update_workflow_files(
            workflow_path,
            node_id,
            node_label,
            "script",
            node_description,
            node_values,
            insert_position,
            branch_path=branch_path,
        )
        if not result["success"]:
            return result

        return {
            "success": True,
            "node_id": node_id,
            "node_label": node_label,
            "node_type": "api_get_request" + ("_with_retry" if with_retry else ""),
            "node_dir": node_dir,
            "extracted_fields": list(expected_response_fields.keys())
            if expected_response_fields
            else [],
            "message": f"Created API GET node: {node_label}",
        }

    except Exception as e:
        return {"success": False, "error": f"Failed to create API GET node: {str(e)}"}


def create_api_post_node(
    workflow_path: str,
    node_label: str,
    http_method: str = "POST",
    url: str | dict[str, Any] | None = None,
    headers: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    with_retry: bool = False,
    max_retries: int = 3,
    retry_delay_ms: int = 1000,
    expected_response_fields: dict[str, str] | None = None,
    node_description: str | None = None,
    insert_position: str = "end",
    branch_path: list[str] | None = None,
) -> dict[str, Any]:
    """Create an API POST/PUT/DELETE request node.

    Args:
        workflow_path: Path to workflow directory
        node_label:    Display name for the node
        http_method:   HTTP method ("POST", "PUT", "DELETE")
        url:           REQUIRED. Actual endpoint URL (str) or expression dict.
        headers:       Optional expression dict for request headers.
        body:          Optional expression dict for request body.
        with_retry:    Whether to include retry logic
        max_retries:   Max retry attempts (only used when with_retry=True)
        retry_delay_ms: Initial delay in ms (only used when with_retry=True)
        expected_response_fields: Optional mapping of field_name → JSON-schema type.
                       Fields are extracted from the response body and surfaced as
                       top-level outputs so branch conditions can reference them directly.
                       Example: {{"order_id": "string", "in_stock": "boolean"}}
                       Access: ctx?.["root"]?.["<node_id>"]?.in_stock
        node_description: Optional description
        insert_position:  Where to insert the node
        branch_path:      Branch path for nested placement

    Returns:
        Dict with success status, node_id, and details

    """
    if not url:
        return {
            "success": False,
            "error": "url parameter is required — provide the actual endpoint URL.",
        }
    try:
        # Generate node ID
        node_id = str(uuid.uuid4())

        # Set description
        if not node_description:
            node_description = f"Makes HTTP {http_method} request{' with automatic retry' if with_retry else ''}"

        # Create node directory
        node_dir = os.path.join(workflow_path, "nodes", node_id)
        os.makedirs(node_dir, exist_ok=True)

        # Generate function name
        function_name = node_label.lower().replace(" ", "_").replace("-", "_")
        function_name = "".join(c for c in function_name if c.isalnum() or c == "_")

        # Choose template based on retry flag
        if with_retry:
            template = API_REQUEST_WITH_RETRY_TEMPLATE
            inputs_template = {
                "properties": {
                    "url": {
                        "buildship": {"index": 0, "sensitive": False},
                        "title": "URL",
                        "type": "string",
                        "description": "The API endpoint URL",
                    },
                    "method": {
                        "buildship": {"index": 1, "sensitive": False},
                        "title": "Method",
                        "type": "string",
                        "description": "HTTP method",
                    },
                    "headers": {
                        "buildship": {"index": 2, "sensitive": False},
                        "title": "Headers",
                        "type": "object",
                        "description": "Optional request headers",
                    },
                    "body": {
                        "buildship": {"index": 3, "sensitive": False},
                        "title": "Body",
                        "type": "object",
                        "description": "Request body data",
                    },
                    "max_retries": {
                        "buildship": {"index": 4, "sensitive": False},
                        "title": "Max Retries",
                        "type": "number",
                        "description": "Maximum number of retry attempts",
                    },
                    "retry_delay_ms": {
                        "buildship": {"index": 5, "sensitive": False},
                        "title": "Retry Delay (ms)",
                        "type": "number",
                        "description": "Initial retry delay in milliseconds",
                    },
                },
                "required": ["url", "method"],
                "sections": {},
                "structure": [
                    {"depth": 0, "id": "url", "index": 0, "parentId": None},
                    {"depth": 0, "id": "method", "index": 1, "parentId": None},
                    {"depth": 0, "id": "headers", "index": 2, "parentId": None},
                    {"depth": 0, "id": "body", "index": 3, "parentId": None},
                    {"depth": 0, "id": "max_retries", "index": 4, "parentId": None},
                    {"depth": 0, "id": "retry_delay_ms", "index": 5, "parentId": None},
                ],
                "type": "object",
            }
            node_values: dict[str, Any] = {
                "url": url,
                "method": http_method,
                "max_retries": max_retries,
                "retry_delay_ms": retry_delay_ms,
            }
            if headers:
                node_values["headers"] = headers
            # body defaults to forwarding the validated payload if not explicitly set
            node_values["body"] = (
                body
                if body
                else {
                    "_$expression_": 'ctx?.["root"]?.["inputs"]?.["body"]',
                    "hasErrors": False,
                    "type": "javascript",
                }
            )
        else:
            template = API_POST_REQUEST_TEMPLATE
            inputs_template = API_POST_NODE_INPUTS_TEMPLATE
            node_values = {"url": url}
            if headers:
                node_values["headers"] = headers
            node_values["body"] = (
                body
                if body
                else {
                    "_$expression_": 'ctx?.["root"]?.["inputs"]?.["body"]',
                    "hasErrors": False,
                    "type": "javascript",
                }
            )

        # Render main.ts — inject field-extraction lines if requested
        main_ts_content = inject_field_extraction(
            template.format(function_name=function_name),
            expected_response_fields,
        )
        with open(os.path.join(node_dir, "main.ts"), "w") as f:
            f.write(main_ts_content)

        config = json.loads(
            json.dumps(API_NODE_CONFIG_TEMPLATE)
            .replace("{node_id}", node_id)
            .replace("{node_label}", node_label)
            .replace("{node_description}", node_description)
        )
        with open(os.path.join(node_dir, "config.json"), "w") as f:
            json.dump(config, f, indent=2)

        with open(os.path.join(node_dir, "inputs.json"), "w") as f:
            json.dump(inputs_template, f, indent=2)

        # Build output.json — generic or with domain-specific fields
        with open(os.path.join(node_dir, "output.json"), "w") as f:
            json.dump(build_output_json(expected_response_fields), f, indent=2)

        result = update_workflow_files(
            workflow_path,
            node_id,
            node_label,
            "script",
            node_description,
            node_values,
            insert_position,
            branch_path=branch_path,
        )
        if not result["success"]:
            return result

        return {
            "success": True,
            "node_id": node_id,
            "node_label": node_label,
            "node_type": f"api_{http_method.lower()}_request"
            + ("_with_retry" if with_retry else ""),
            "node_dir": node_dir,
            "extracted_fields": list(expected_response_fields.keys())
            if expected_response_fields
            else [],
            "message": f"Created API {http_method} node: {node_label}",
        }

    except Exception as e:
        return {
            "success": False,
            "error": f"Failed to create API {http_method} node: {str(e)}",
        }


def create_api_request_with_retry_node(
    workflow_path: str,
    node_label: str,
    http_method: str = "GET",
    url: str | dict[str, Any] | None = None,
    headers: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    max_retries: int = 3,
    retry_delay_ms: int = 1000,
    expected_response_fields: dict[str, str] | None = None,
    node_description: str | None = None,
    insert_position: str = "end",
    branch_path: list[str] | None = None,
) -> dict[str, Any]:
    """Create an API request node with automatic retry logic.

    Args:
        workflow_path: Path to workflow directory
        node_label:    Display name for the node
        http_method:   HTTP method ("GET", "POST", "PUT", "DELETE")
        url:           REQUIRED. Actual endpoint URL (str) or expression dict.
        headers:       Optional expression dict for request headers.
        body:          Optional expression dict for request body.
        max_retries:   Maximum retry attempts (default 3)
        retry_delay_ms: Initial delay between retries in ms (default 1000, exponential backoff)
        expected_response_fields: Optional mapping of field_name → JSON-schema type.
                       Fields are extracted from the response body and surfaced as
                       top-level outputs so branch conditions can reference them directly.
                       Example: {{"is_active": "boolean", "in_stock": "boolean"}}
                       Access: ctx?.["root"]?.["<node_id>"]?.is_active
        node_description: Optional description
        insert_position:  Where to insert the node
        branch_path:      Branch path for nested placement

    Returns:
        Dict with success status, node_id, and details

    """
    return create_api_call_node(
        workflow_path,
        node_label,
        http_method,
        url=url,
        headers=headers,
        body=body,
        with_retry=True,
        max_retries=max_retries,
        retry_delay_ms=retry_delay_ms,
        expected_response_fields=expected_response_fields,
        node_description=node_description,
        insert_position=insert_position,
        branch_path=branch_path,
    )
