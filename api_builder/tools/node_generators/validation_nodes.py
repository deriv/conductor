"""Validation node generators for BuildShip workflows."""

import copy
import json
import os
import uuid
from typing import Any

from ..templates.validation_node_templates import (
    DYNAMIC_ZOD_VALIDATION_TEMPLATE,
    HARDCODED_ZOD_VALIDATION_TEMPLATE,
    VALIDATION_NODE_CONFIG_TEMPLATE,
    VALIDATION_NODE_INPUTS_DYNAMIC_TEMPLATE,
    VALIDATION_NODE_INPUTS_HARDCODED_TEMPLATE,
    VALIDATION_NODE_OUTPUT_TEMPLATE,
)
from ..workflow_utils.file_updaters import update_workflow_files


def _build_validation_config(
    node_id: str, node_label: str, node_description: str
) -> dict[str, Any]:
    """Deep-copy the validation config template and populate all id/label/description fields.

    Args:
        node_id: Unique identifier to assign to the node.
        node_label: Display label for the node.
        node_description: Human-readable description of the node.

    Returns:
        Deep-copied and populated validation config dict ready for insertion
        into a BuildShip workflow.

    """
    config = copy.deepcopy(VALIDATION_NODE_CONFIG_TEMPLATE)
    config["id"] = node_id
    config["label"] = node_label
    config["description"] = node_description
    config["meta"]["id"] = node_id
    config["meta"]["name"] = node_label
    config["meta"]["description"] = node_description
    return config


def create_validation_node(
    workflow_path: str,
    node_label: str,
    validation_type: str = "dynamic",
    zod_schema_fields: dict[str, str] | None = None,
    field_definitions: list[dict[str, Any]] | None = None,
    node_description: str | None = None,
    insert_position: str = "end",
    branch_path: list[str] | None = None,
) -> dict[str, Any]:
    """Create a validation node in the workflow.

    Args:
        workflow_path:     Path to workflow directory
        node_label:        Display name for the node
        validation_type:   "dynamic" or "hardcoded"
        zod_schema_fields: For hardcoded type — dict of field_name → zod_type
        field_definitions: For dynamic type — list of field definition dicts, e.g.:
                           [{"field": "order_id", "required": True, "type": "string", "validation": "uuid"},
                            {"field": "quantity", "required": True, "type": "number", "min": 1},
                            {"field": "sku",      "required": True, "type": "string"}]
        node_description:  Optional description (auto-generated if None)
        insert_position:   Where to insert within the target list ("end", etc.)
        branch_path:       Where to place the node in the branch tree.
                           None → root level.
                           [branch_id, "then"] → inside a branch's then path.

    Returns:
        Dict with the validation result including node ID, label, and paths
        to the created/updated files.

    """
    if validation_type == "dynamic":
        return create_dynamic_zod_validation_node(
            workflow_path,
            node_label,
            field_definitions,
            node_description,
            insert_position,
            branch_path,
        )
    elif validation_type == "hardcoded":
        if not zod_schema_fields:
            return {
                "success": False,
                "error": "zod_schema_fields required for hardcoded validation",
            }
        return create_hardcoded_zod_validation_node(
            workflow_path,
            node_label,
            zod_schema_fields,
            node_description,
            insert_position,
            branch_path,
        )
    else:
        return {
            "success": False,
            "error": f"Unsupported validation_type: {validation_type}",
        }


def create_dynamic_zod_validation_node(
    workflow_path: str,
    node_label: str,
    field_definitions: list[dict[str, Any]] | None = None,
    node_description: str | None = None,
    insert_position: str = "end",
    branch_path: list[str] | None = None,
) -> dict[str, Any]:
    """Create a dynamic Zod validation node.

    This node accepts a field_definitions array and dynamically generates
    the Zod schema at runtime.

    Args:
        workflow_path:    Path to workflow directory
        node_label:       Display name for the node
        field_definitions: List of field definition dicts passed as the node's
                           field_definitions input. Each dict should have:
                             - field (str): field name
                             - required (bool): whether required
                             - type (str): "string" | "number" | "boolean" | "object" | "array"
                             - validation (str, opt): e.g. "uuid", "email"
                             - min (number, opt): minimum value/length
                             - enum (list, opt): allowed values
                           Example:
                             [
                               {"field": "order_id", "required": True,  "type": "string", "validation": "uuid"},
                               {"field": "quantity", "required": True,  "type": "number", "min": 1},
                               {"field": "sku",      "required": True,  "type": "string"},
                             ]
                           If None, creates an EMPTY definitions array — the agent MUST supply
                           actual fields; the hardcoded email placeholder is NEVER used.
        node_description: Optional description
        insert_position:  Where to insert the node
        branch_path:      Branch path for nested placement

    Returns:
        Dict with success status, node_id, and file paths

    OUTPUT STRUCTURE (always use these keys):
        { is_valid: boolean, errors: array, payload: object }
        Access validated data:  ctx?.["root"]?.["<node_id>"]?.payload?.field_name
        NEVER use:              ctx?.["root"]?.["<node_id>"]?.validated_payload

    """
    try:
        # Generate node ID
        node_id = str(uuid.uuid4())

        # Set description
        if not node_description:
            node_description = (
                "Validates payload using dynamic Zod schema based on field definitions"
            )

        # Create node directory
        node_dir = os.path.join(workflow_path, "nodes", node_id)
        os.makedirs(node_dir, exist_ok=True)

        # Generate function name from label
        function_name = node_label.lower().replace(" ", "_").replace("-", "_")
        function_name = "".join(c for c in function_name if c.isalnum() or c == "_")

        # Write main.ts
        main_ts_content = DYNAMIC_ZOD_VALIDATION_TEMPLATE.format(
            function_name=function_name
        )
        with open(os.path.join(node_dir, "main.ts"), "w") as f:
            f.write(main_ts_content)

        # Write config.json
        config = _build_validation_config(node_id, node_label, node_description)
        with open(os.path.join(node_dir, "config.json"), "w") as f:
            json.dump(config, f, indent=2)

        # Write inputs.json
        with open(os.path.join(node_dir, "inputs.json"), "w") as f:
            json.dump(VALIDATION_NODE_INPUTS_DYNAMIC_TEMPLATE, f, indent=2)

        # Write output.json
        with open(os.path.join(node_dir, "output.json"), "w") as f:
            json.dump(VALIDATION_NODE_OUTPUT_TEMPLATE, f, indent=2)

        # Build field_definitions expression from the supplied list.
        # Never fall back to a hardcoded placeholder — use an empty array if nothing given.
        fields_js = json.dumps(field_definitions if field_definitions else [], indent=2)

        # Update workflow files (nodes.json, meta.json, schema.json)
        # payload uses _$expression_ — _$keys_ does NOT work for trigger inputs (Skill 23)
        node_values = {
            "field_definitions": {
                "_$expression_": fields_js,
                "hasErrors": False,
                "type": "javascript",
            },
            "payload": {
                "_$expression_": 'ctx?.["root"]?.["inputs"]?.["body"]',
                "hasErrors": False,
                "type": "javascript",
            },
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
            "node_type": "dynamic_zod_validation",
            "node_dir": node_dir,
            "message": f"Created dynamic validation node: {node_label}",
        }

    except Exception as e:
        return {
            "success": False,
            "error": f"Failed to create dynamic validation node: {str(e)}",
        }


def create_hardcoded_zod_validation_node(
    workflow_path: str,
    node_label: str,
    zod_schema_fields: dict[str, str],
    node_description: str | None = None,
    insert_position: str = "end",
    branch_path: list[str] | None = None,
) -> dict[str, Any]:
    """Create a hardcoded Zod validation node.

    This node has a fixed schema defined at development time.

    Args:
        workflow_path: Path to workflow directory
        node_label: Display name for the node
        zod_schema_fields: Dict mapping field names to Zod validation strings
                          e.g., {"email": 'z.string().email()', "quantity": 'z.number()'}
        node_description: Optional description
        insert_position: Where to insert the node

    Returns:
        Dict with success status, node_id, and file paths

    Example:
        create_hardcoded_zod_validation_node(
            "/path/to/workflow",
            "Validate Login",
            {
                "email": 'z.string().email("Invalid email address")',
                "password": 'z.string().min(8, "Password must be at least 8 characters")'
            }
        )

    """
    try:
        # Generate node ID
        node_id = str(uuid.uuid4())

        # Set description
        if not node_description:
            field_list = ", ".join(zod_schema_fields.keys())
            node_description = f"Validates payload fields: {field_list}"

        # Create node directory
        node_dir = os.path.join(workflow_path, "nodes", node_id)
        os.makedirs(node_dir, exist_ok=True)

        # Generate function name from label
        function_name = node_label.lower().replace(" ", "_").replace("-", "_")
        function_name = "".join(c for c in function_name if c.isalnum() or c == "_")

        # Build schema definition
        schema_lines = []
        for field_name, zod_type in zod_schema_fields.items():
            schema_lines.append(f"  {field_name}: {zod_type}")
        schema_definition = ",\n".join(schema_lines)

        # Write main.ts
        main_ts_content = HARDCODED_ZOD_VALIDATION_TEMPLATE.format(
            function_name=function_name, schema_definition=schema_definition
        )
        with open(os.path.join(node_dir, "main.ts"), "w") as f:
            f.write(main_ts_content)

        # Write config.json
        config = _build_validation_config(node_id, node_label, node_description)
        with open(os.path.join(node_dir, "config.json"), "w") as f:
            json.dump(config, f, indent=2)

        # Write inputs.json
        with open(os.path.join(node_dir, "inputs.json"), "w") as f:
            json.dump(VALIDATION_NODE_INPUTS_HARDCODED_TEMPLATE, f, indent=2)

        # Write output.json
        with open(os.path.join(node_dir, "output.json"), "w") as f:
            json.dump(VALIDATION_NODE_OUTPUT_TEMPLATE, f, indent=2)

        # Update workflow files (nodes.json, meta.json, schema.json)
        # payload uses _$expression_ — _$keys_ does NOT work for trigger inputs (Skill 23)
        node_values = {
            "payload": {
                "_$expression_": 'ctx?.["root"]?.["inputs"]?.["body"]',
                "hasErrors": False,
                "type": "javascript",
            }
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
            "node_type": "hardcoded_zod_validation",
            "node_dir": node_dir,
            "schema_fields": list(zod_schema_fields.keys()),
            "message": f"Created hardcoded validation node: {node_label}",
        }

    except Exception as e:
        return {
            "success": False,
            "error": f"Failed to create hardcoded validation node: {str(e)}",
        }
