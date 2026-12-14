"""Error response node generators for BuildShip workflows."""

import copy
import json
import os
import uuid
from typing import Any

from ..templates.error_node_templates import (
    DATABASE_ERROR_MAPPER_TEMPLATE,
    ERROR_NODE_CONFIG_TEMPLATE,
    ERROR_NODE_OUTPUT_TEMPLATE,
    ERROR_RESPONSE_GENERATOR_INPUTS_TEMPLATE,
    ERROR_RESPONSE_GENERATOR_TEMPLATE,
    RESPONSE_BUILDER_TEMPLATE,
)
from ..workflow_utils.file_updaters import update_workflow_files


def create_error_response_node(
    workflow_path: str,
    node_label: str = "Error Response Generator",
    node_description: str | None = None,
    insert_position: str = "end",
    branch_path: list[str] | None = None,
) -> dict[str, Any]:
    """Create a standardized error response generator node.

    This node takes status, code, message, and optional fields (i18n_key, field, details)
    and generates a properly formatted error response.

    Args:
        workflow_path: Path to workflow directory
        node_label: Display name for the node
        node_description: Optional description
        insert_position: Where to insert the node

    Returns:
        Dict with success status, node_id, and details

    """
    try:
        # Generate node ID
        node_id = str(uuid.uuid4())

        # Set description
        if not node_description:
            node_description = (
                "Generates standardized error responses following API specification"
            )

        # Create node directory
        node_dir = os.path.join(workflow_path, "nodes", node_id)
        os.makedirs(node_dir, exist_ok=True)

        # Generate function name
        function_name = "errorResponseGenerator"

        # Write main.ts
        main_ts_content = ERROR_RESPONSE_GENERATOR_TEMPLATE.format(
            function_name=function_name
        )
        with open(os.path.join(node_dir, "main.ts"), "w") as f:
            f.write(main_ts_content)

        # Write config.json
        config = copy.deepcopy(ERROR_NODE_CONFIG_TEMPLATE)
        config = json.loads(
            json.dumps(config)
            .replace("{node_id}", node_id)
            .replace("{node_label}", node_label)
            .replace("{node_description}", node_description)
        )

        with open(os.path.join(node_dir, "config.json"), "w") as f:
            json.dump(config, f, indent=2)

        # Write inputs.json
        with open(os.path.join(node_dir, "inputs.json"), "w") as f:
            json.dump(ERROR_RESPONSE_GENERATOR_INPUTS_TEMPLATE, f, indent=2)

        # Write output.json
        with open(os.path.join(node_dir, "output.json"), "w") as f:
            json.dump(ERROR_NODE_OUTPUT_TEMPLATE, f, indent=2)

        # Update workflow files
        node_values = {
            "status": "400",
            "code": "BadRequest",
            "message": "Invalid request",
        }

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
            "node_type": "error_response_generator",
            "node_dir": node_dir,
            # CRITICAL: output key is `errors` (plural array), NEVER `error` (singular).
            # Always use source_output_key="errors" when wiring create_output_node.
            "output_fields": ["errors"],
            "message": (
                f"Created error response generator node: {node_label}. "
                "Output field is `errors` (plural array) — use source_output_key='errors'."
            ),
        }

    except Exception as e:
        return {
            "success": False,
            "error": f"Failed to create error response node: {str(e)}",
        }


def create_response_builder_node(
    workflow_path: str,
    node_label: str = "Response Builder",
    node_description: str | None = None,
    insert_position: str = "end",
    branch_path: list[str] | None = None,
) -> dict[str, Any]:
    """Create a response builder node that formats success/error responses.

    Args:
        workflow_path: Path to workflow directory
        node_label: Display name for the node
        node_description: Optional description
        insert_position: Where to insert the node

    Returns:
        Dict with success status, node_id, and details

    """
    try:
        # Generate node ID
        node_id = str(uuid.uuid4())

        # Set description
        if not node_description:
            node_description = "Builds standardized success or error responses"

        # Create node directory
        node_dir = os.path.join(workflow_path, "nodes", node_id)
        os.makedirs(node_dir, exist_ok=True)

        # Generate function name
        function_name = "responseBuilder"

        # Write main.ts
        main_ts_content = RESPONSE_BUILDER_TEMPLATE.format(function_name=function_name)
        with open(os.path.join(node_dir, "main.ts"), "w") as f:
            f.write(main_ts_content)

        # Write config.json
        config = copy.deepcopy(ERROR_NODE_CONFIG_TEMPLATE)
        config = json.loads(
            json.dumps(config)
            .replace("{node_id}", node_id)
            .replace("{node_label}", node_label)
            .replace("{node_description}", node_description)
        )

        with open(os.path.join(node_dir, "config.json"), "w") as f:
            json.dump(config, f, indent=2)

        # Write inputs.json
        inputs_template = {
            "properties": {
                "success": {
                    "buildship": {"index": 0, "sensitive": False},
                    "title": "Success",
                    "type": "boolean",
                    "description": "Whether the operation succeeded",
                },
                "data": {
                    "buildship": {"index": 1, "sensitive": False},
                    "title": "Data",
                    "type": "object",
                    "description": "Response data (for success)",
                },
                "error": {
                    "buildship": {"index": 2, "sensitive": False},
                    "title": "Error",
                    "type": "object",
                    "description": "Error object (for failure)",
                },
            },
            "required": ["success"],
            "sections": {},
            "structure": [
                {"depth": 0, "id": "success", "index": 0, "parentId": None},
                {"depth": 0, "id": "data", "index": 1, "parentId": None},
                {"depth": 0, "id": "error", "index": 2, "parentId": None},
            ],
            "type": "object",
        }

        with open(os.path.join(node_dir, "inputs.json"), "w") as f:
            json.dump(inputs_template, f, indent=2)

        # Write output.json
        with open(os.path.join(node_dir, "output.json"), "w") as f:
            json.dump(ERROR_NODE_OUTPUT_TEMPLATE, f, indent=2)

        # Update workflow files
        node_values = {
            "success": "true",
            "data": {"_$keys_": ["previous-node", "data"], "type": "path"},
        }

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
            "node_type": "response_builder",
            "node_dir": node_dir,
            "message": f"Created response builder node: {node_label}",
        }

    except Exception as e:
        return {
            "success": False,
            "error": f"Failed to create response builder node: {str(e)}",
        }


def create_database_error_mapper_node(
    workflow_path: str,
    node_label: str = "Database Error Mapper",
    node_description: str | None = None,
    insert_position: str = "end",
    branch_path: list[str] | None = None,
    db_error_source_node_id: str | None = None,
    db_error_code_key: str = "error_code",
    db_error_message_key: str = "error_message",
) -> dict[str, Any]:
    """Create a database error mapper node that converts PostgreSQL errors to HTTP error objects.

    **OUTPUT STRUCTURE (CRITICAL — always use the mapped_* prefix):**
        {
            mapped_status:  number  ← HTTP status code (409, 400, 500 …) — USE THIS in conditions
            mapped_code:    string  ← Error code ("Conflict", "BadRequest", …)
            mapped_message: string  ← Human-readable message
            original_error: object  ← { code: string, message: string }
        }

    **Access in branch conditions (correct):**
        build_simple_condition(mapper_node_id, "mapped_status", "===", 409)
        ctx?.["root"]?.["<mapper_node_id>"]?.mapped_status

    **WRONG (field does not exist):**
        ctx?.["root"]?.["<mapper_node_id>"]?.status
        build_simple_condition(mapper_node_id, "status", "===", 409)

    **Common PostgreSQL → HTTP mappings:**
        23505 (unique violation)     → 409 Conflict
        23503 (foreign key)          → 422 UnprocessableEntity
        23502 (not null violation)   → 400 BadRequest
        08000/08006 (connection)     → 503 ServiceUnavailable
        (everything else)            → 500 InternalServerError

    Args:
        workflow_path:            Path to workflow directory
        node_label:               Display name for the node
        node_description:         Optional description
        insert_position:          Where to insert the node
        branch_path:              Branch path for nested placement
        db_error_source_node_id:  Optional UUID of the node whose output contains the DB
                                  error (e.g. a failed API call node).  When provided,
                                  ``db_error_code`` and ``db_error_message`` inputs are
                                  pre-wired using ``_$expression_`` to that node's fields.
                                  If omitted, inputs are left empty for the agent to bind.
        db_error_code_key:        Field name on the source node that holds the PG error code
                                  (default "error_code").
        db_error_message_key:     Field name on the source node that holds the PG error message
                                  (default "error_message").

    Returns:
        Dict with success status, node_id, and details

    """
    try:
        # Generate node ID
        node_id = str(uuid.uuid4())

        # Set description
        if not node_description:
            node_description = (
                "Maps PostgreSQL error codes to standardized HTTP error responses"
            )

        # Create node directory
        node_dir = os.path.join(workflow_path, "nodes", node_id)
        os.makedirs(node_dir, exist_ok=True)

        # Generate function name
        function_name = "databaseErrorMapper"

        # Write main.ts
        main_ts_content = DATABASE_ERROR_MAPPER_TEMPLATE.format(
            function_name=function_name
        )
        with open(os.path.join(node_dir, "main.ts"), "w") as f:
            f.write(main_ts_content)

        # Write config.json
        config = copy.deepcopy(ERROR_NODE_CONFIG_TEMPLATE)
        config = json.loads(
            json.dumps(config)
            .replace("{node_id}", node_id)
            .replace("{node_label}", node_label)
            .replace("{node_description}", node_description)
        )

        with open(os.path.join(node_dir, "config.json"), "w") as f:
            json.dump(config, f, indent=2)

        # Write inputs.json
        inputs_template = {
            "properties": {
                "db_error_code": {
                    "buildship": {"index": 0, "sensitive": False},
                    "title": "Database Error Code",
                    "type": "string",
                    "description": "PostgreSQL error code (e.g., 23505)",
                },
                "db_error_message": {
                    "buildship": {"index": 1, "sensitive": False},
                    "title": "Database Error Message",
                    "type": "string",
                    "description": "Original database error message",
                },
            },
            "required": ["db_error_code"],
            "sections": {},
            "structure": [
                {"depth": 0, "id": "db_error_code", "index": 0, "parentId": None},
                {"depth": 0, "id": "db_error_message", "index": 1, "parentId": None},
            ],
            "type": "object",
        }

        with open(os.path.join(node_dir, "inputs.json"), "w") as f:
            json.dump(inputs_template, f, indent=2)

        # Write output.json — must match the mapped_* fields returned by main.ts
        db_mapper_output = {
            "buildship": {},
            "properties": {
                "mapped_status": {
                    "buildship": {"index": 0},
                    "title": "mapped_status",
                    "type": "number",
                    "description": "HTTP status code (409, 400, 500, etc.) — USE THIS in branch conditions",
                },
                "mapped_code": {
                    "buildship": {"index": 1},
                    "title": "mapped_code",
                    "type": "string",
                    "description": "Error code (Conflict, BadRequest, InternalServerError, etc.)",
                },
                "mapped_message": {
                    "buildship": {"index": 2},
                    "title": "mapped_message",
                    "type": "string",
                    "description": "Human-readable error message",
                },
                "original_error": {
                    "buildship": {"index": 3},
                    "title": "original_error",
                    "type": "object",
                    "description": "Original database error details",
                    "properties": {
                        "code": {"type": "string"},
                        "message": {"type": "string"},
                    },
                },
            },
            "type": "object",
        }
        with open(os.path.join(node_dir, "output.json"), "w") as f:
            json.dump(db_mapper_output, f, indent=2)

        # Build input bindings — use _$expression_ (javascript), not _$keys_ (path)
        # If the caller provided a source node, wire up the inputs now;
        # otherwise leave them empty so the agent fills them via schema_values.
        node_values: dict[str, Any] = {}
        if db_error_source_node_id:
            node_values["db_error_code"] = {
                "_$expression_": (
                    f'ctx?.["root"]?.["{db_error_source_node_id}"]?.{db_error_code_key}'
                ),
                "hasErrors": False,
                "type": "javascript",
            }
            node_values["db_error_message"] = {
                "_$expression_": (
                    f'ctx?.["root"]?.["{db_error_source_node_id}"]?.{db_error_message_key}'
                ),
                "hasErrors": False,
                "type": "javascript",
            }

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
            "node_type": "database_error_mapper",
            "node_dir": node_dir,
            "message": f"Created database error mapper node: {node_label}",
        }

    except Exception as e:
        return {
            "success": False,
            "error": f"Failed to create database error mapper node: {str(e)}",
        }
