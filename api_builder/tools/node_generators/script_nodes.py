"""Generic custom script node generator for BuildShip workflows.

Root cause fix: When no specific node generator exists, agents previously fell back to
write_file with hand-written inputs.json as a plain array — the wrong format.
This tool enforces the correct JSON Schema object format for all generated node files.
"""

import copy
import json
import os
import uuid
from typing import Any

from ..templates.error_node_templates import ERROR_NODE_CONFIG_TEMPLATE
from ..workflow_utils.file_updaters import update_workflow_files


def _build_inputs_json(
    input_fields: list[dict[str, Any]],
) -> dict[str, Any]:
    """Construct a valid BuildShip inputs.json from a list of field definitions.

    Args:
        input_fields: List of dicts. Each dict MUST have:
            - name (str): field name
            - type (str): JSON Schema type — "string" | "number" | "boolean" | "object" | "array"
            - description (str, opt): human-readable description
            - required (bool, opt): whether the field is required (default True)
            - sensitive (bool, opt): whether to hide in UI (default False)
            - default_expression_type (str, opt): "text" | "javascript" (default "text")

    Returns:
        A dict in the correct BuildShip inputs.json object-schema format.

    """
    properties: dict[str, Any] = {}
    required: list[str] = []
    structure: list[dict[str, Any]] = []

    for idx, field in enumerate(input_fields):
        name: str = field["name"]
        ftype: str = field.get("type", "string")
        desc: str = field.get("description", "")
        is_required: bool = field.get("required", True)
        sensitive: bool = field.get("sensitive", False)
        expr_type: str = field.get("default_expression_type", "text")

        prop: dict[str, Any] = {
            "buildship": {
                "defaultExpressionType": expr_type,
                "index": idx,
                "sensitive": sensitive,
            },
            "title": name,
            "type": ftype,
        }
        if desc:
            prop["description"] = desc

        # For object/array types, add placeholder so BuildShip renders the field correctly.
        if ftype == "object":
            prop.setdefault("properties", {})
        elif ftype == "array":
            prop.setdefault("items", {"type": "object"})

        properties[name] = prop

        if is_required:
            required.append(name)

        structure.append({"depth": 0, "id": name, "index": idx, "parentId": None})

    return {
        "type": "object",
        "required": required,
        "properties": properties,
        "sections": {},
        "structure": structure,
    }


def _build_output_json(
    output_fields: list[dict[str, Any]],
) -> dict[str, Any]:
    """Construct a valid BuildShip output.json from a list of output field definitions.

    Args:
        output_fields: List of dicts. Each dict MUST have:
            - ``name`` (str): field name.
            - ``type`` (str): JSON Schema type.
            - ``description`` (str, optional): human-readable description.

    Returns:
        Dict representing a BuildShip-compatible ``output.json`` payload with
        ``type``, ``properties``, and ``required`` keys.

    """
    properties: dict[str, Any] = {}
    for idx, field in enumerate(output_fields):
        name: str = field["name"]
        ftype: str = field.get("type", "any")
        desc: str = field.get("description", "")
        prop: dict[str, Any] = {
            "buildship": {"index": idx},
            "title": name,
            "type": ftype,
        }
        if desc:
            prop["description"] = desc
        properties[name] = prop

    return {
        "buildship": {},
        "properties": properties,
        "type": "object",
    }


def create_script_node(
    workflow_path: str,
    node_label: str,
    typescript_code: str,
    input_fields: list[dict[str, Any]] | None = None,
    output_fields: list[dict[str, Any]] | None = None,
    schema_values: dict[str, Any] | None = None,
    node_description: str | None = None,
    insert_position: str = "end",
    branch_path: list[str] | None = None,
) -> dict[str, Any]:
    """Create a generic custom TypeScript script node in a BuildShip workflow.

    Use this tool whenever NO specialised generator exists for the node you need
    (e.g. data-transformation, business-logic, formatting nodes).

    WARNING — inputs.json format:
    BuildShip REQUIRES inputs.json to be a JSON Schema object with `properties`,
    `required`, and `structure` keys.  It must NEVER be a plain JSON array.
    This tool always writes the correct format — do NOT use write_file as a fallback.

    Args:
        workflow_path:    Absolute path to the workflow directory (contains nodes/, schema.json).
        node_label:       Human-readable display name shown in BuildShip UI.
        typescript_code:  Complete TypeScript function body for main.ts.
                          Must be a valid `export default async function` that matches
                          the input_fields destructuring and returns an object whose keys
                          match output_fields.

        input_fields:     List of input field definitions. Each dict must have:
                            - name (str, REQUIRED): parameter name
                            - type (str): "string" | "number" | "boolean" | "object" | "array"
                            - description (str, opt)
                            - required (bool, opt): default True
                            - sensitive (bool, opt): default False
                            - default_expression_type (str, opt): "text" | "javascript"

        output_fields:    List of output field definitions. Each dict must have:
                            - name (str, REQUIRED): key returned by the function
                            - type (str): JSON Schema type
                            - description (str, opt)

        schema_values:    Optional dict of input bindings for nodes.json / schema.json.
                          Use _$expression_ for dynamic values.

        node_description: Optional description (auto-generated from node_label if omitted).
        insert_position:  "end" (default).
        branch_path:      None for root level. [branch_id, "then"] for inside a branch.

    Returns:
        Dict with keys:
            success (bool)
            node_id (str)
            node_label (str)
            node_type (str)             — "custom_script"
            node_dir (str)
            output_field_names (list)   — names of all output fields; use these when
                                          wiring create_output_node(source_output_key=...)
            message (str)

    """
    if not workflow_path or not os.path.isdir(workflow_path):
        return {
            "success": False,
            "error": f"workflow_path does not exist or is not a directory: {workflow_path}",
        }

    if not typescript_code or not typescript_code.strip():
        return {"success": False, "error": "typescript_code must not be empty"}

    try:
        node_id = str(uuid.uuid4())

        if not node_description:
            node_description = f"{node_label} — custom script node"

        effective_input_fields = input_fields or []
        effective_output_fields = output_fields or []

        inputs_json = _build_inputs_json(effective_input_fields)
        output_json = _build_output_json(effective_output_fields)

        config = copy.deepcopy(ERROR_NODE_CONFIG_TEMPLATE)
        config = json.loads(
            json.dumps(config)
            .replace("{node_id}", node_id)
            .replace("{node_label}", node_label)
            .replace("{node_description}", node_description)
        )

        node_dir = os.path.join(workflow_path, "nodes", node_id)
        os.makedirs(node_dir, exist_ok=True)

        with open(os.path.join(node_dir, "main.ts"), "w") as f:
            f.write(typescript_code)

        with open(os.path.join(node_dir, "config.json"), "w") as f:
            json.dump(config, f, indent=2)

        with open(os.path.join(node_dir, "inputs.json"), "w") as f:
            json.dump(inputs_json, f, indent=2)

        with open(os.path.join(node_dir, "output.json"), "w") as f:
            json.dump(output_json, f, indent=2)

        result = update_workflow_files(
            workflow_path,
            node_id,
            node_label,
            "script",
            node_description,
            schema_values or {},
            insert_position,
            branch_path=branch_path,
        )
        if not result["success"]:
            return result

        output_field_names = [f["name"] for f in effective_output_fields]

        return {
            "success": True,
            "node_id": node_id,
            "node_label": node_label,
            "node_type": "custom_script",
            "node_dir": node_dir,
            "output_field_names": output_field_names,
            "message": (
                f"Created custom script node '{node_label}' (ID: {node_id}). "
                f"Output fields: {output_field_names}"
            ),
        }

    except Exception as exc:
        return {
            "success": False,
            "error": f"Failed to create script node: {exc}",
        }
