"""Functions for connecting nodes in BuildShip workflows."""

import json
import os
from typing import Any


def connect_nodes(
    workflow_path: str,
    source_node_id: str,
    target_node_id: str,
    output_mapping: dict[str, str],
) -> dict[str, Any]:
    """Create connection between two nodes by updating schema.json.

    Args:
        workflow_path: Path to workflow directory
        source_node_id: Source node UUID
        target_node_id: Target node UUID
        output_mapping: Maps source output keys to target input keys
                       e.g., {"valid": "is_valid", "data": "payload"}

    Returns:
        Dict with success status and message

    Example:
        connect_nodes(
            "/path/to/workflow",
            "validate-node-uuid",
            "format-node-uuid",
            {"valid": "is_valid", "data": "payload"}
        )

    This updates schema.json to set format-node's inputs from validate-node's outputs.

    """
    schema_path = os.path.join(workflow_path, "schema.json")

    try:
        with open(schema_path) as f:
            schema = json.load(f)

        # Ensure nodeValues exists
        if "nodeValues" not in schema:
            schema["nodeValues"] = {}

        # Ensure target node exists in nodeValues
        if target_node_id not in schema["nodeValues"]:
            schema["nodeValues"][target_node_id] = {}

        # Create connections for each output->input mapping
        for source_key, target_key in output_mapping.items():
            schema["nodeValues"][target_node_id][target_key] = {
                "_$keys_": [source_node_id, source_key],
                "type": "path",
            }

        # Write back
        with open(schema_path, "w") as f:
            json.dump(schema, f, indent=2)

        return {
            "success": True,
            "message": f"Connected {source_node_id} to {target_node_id}",
        }

    except Exception as e:
        return {"success": False, "error": str(e)}


def get_trigger_id(workflow_path: str) -> dict[str, Any]:
    """Get the trigger node ID from schema.json.

    Args:
        workflow_path: Path to workflow directory

    Returns:
        Dict with trigger_id or error

    """
    schema_path = os.path.join(workflow_path, "schema.json")
    triggers_path = os.path.join(workflow_path, "triggers.json")

    try:
        # Try to get from triggers.json first (most reliable)
        if os.path.exists(triggers_path):
            with open(triggers_path) as f:
                triggers = json.load(f)

            if triggers and len(triggers) > 0:
                trigger_id = triggers[0].get("id")
                if trigger_id:
                    return {"success": True, "trigger_id": trigger_id}

        # Fallback: search schema.json for node with config.path
        with open(schema_path) as f:
            schema = json.load(f)

        node_values = schema.get("nodeValues", {})
        for node_id, values in node_values.items():
            if "config.path" in values:
                return {"success": True, "trigger_id": node_id}

        return {"success": False, "error": "Could not find trigger node ID"}

    except Exception as e:
        return {"success": False, "error": str(e)}


def _collect_output_nodes(node_list: list[Any], result: list[str]) -> None:
    """Recursively walk the nested branch tree and collect all output node IDs.

    Args:
        node_list: The nodes list to walk, including nested ``then``/``else``
            branches.
        result: Mutable list to which output node ID strings are appended
            in-place.

    Returns:
        None. Results are accumulated in the ``result`` list in place.

    """
    for node in node_list:
        if not isinstance(node, dict):
            continue
        if node.get("type") == "output" and "id" in node:
            result.append(node["id"])
        # Recurse into branch paths
        for key in ("then", "else"):
            if key in node and isinstance(node[key], list):
                _collect_output_nodes(node[key], result)


def get_output_nodes(workflow_path: str) -> dict[str, Any]:
    """Get all output node IDs from nodes.json.

    Performs a full recursive search through nested branch trees.

    Args:
        workflow_path: Absolute path to the workflow directory containing
            ``nodes.json``.

    Returns:
        Dict with ``"success"`` (bool) and ``"output_nodes"`` (list of node ID
        strings) on success, or ``"success": False`` and ``"error"`` on
        failure.

    """
    nodes_path = os.path.join(workflow_path, "nodes.json")

    try:
        with open(nodes_path) as f:
            nodes = json.load(f)

        output_nodes: list[str] = []
        if isinstance(nodes, list):
            _collect_output_nodes(nodes, output_nodes)

        return {"success": True, "output_nodes": output_nodes}

    except Exception as e:
        return {"success": False, "error": str(e)}


def connect_to_output(
    workflow_path: str,
    source_node_id: str,
    output_key: str = "data",
    status_code: str = "200",
    output_node_id: str | None = None,
) -> dict[str, Any]:
    """Connect a node's output to a workflow output node.

    Args:
        workflow_path:   Path to workflow directory
        source_node_id:  Node UUID whose output to connect
        output_key:      Output key from source node (default: "data")
        status_code:     HTTP status code string (default: "200")
        output_node_id:  UUID of the specific output node to wire to.
                         STRONGLY RECOMMENDED — pass this explicitly whenever
                         the output node lives inside a branch path.
                         If omitted, falls back to auto-discovery (first found).

    Returns:
        Dict with success status, message, and output_node_id used.

    """
    schema_path = os.path.join(workflow_path, "schema.json")

    try:
        # Resolve which output node to target
        if not output_node_id:
            output_result = get_output_nodes(workflow_path)
            if not output_result["success"]:
                return output_result
            found = output_result["output_nodes"]
            if not found:
                return {
                    "success": False,
                    "error": "No output nodes found in workflow. Pass output_node_id explicitly.",
                }
            output_node_id = found[0]

        # Update schema.json
        with open(schema_path) as f:
            schema = json.load(f)

        if "nodeValues" not in schema:
            schema["nodeValues"] = {}
        if output_node_id not in schema["nodeValues"]:
            schema["nodeValues"][output_node_id] = {}

        schema["nodeValues"][output_node_id]["output"] = {
            "_$keys_": [source_node_id, output_key],
            "type": "path",
        }
        schema["nodeValues"][output_node_id]["_$bsStatusCode_"] = status_code

        with open(schema_path, "w") as f:
            json.dump(schema, f, indent=2)

        return {
            "success": True,
            "message": f"Connected {source_node_id}.{output_key} → output node ({status_code})",
            "output_node_id": output_node_id,
        }

    except Exception as e:
        return {"success": False, "error": str(e)}


def get_node_by_label(workflow_path: str, label: str) -> dict[str, Any]:
    """Find a node ID by its label.

    Args:
        workflow_path: Path to workflow directory
        label: Node label to search for

    Returns:
        Dict with node_id or error

    """
    meta_path = os.path.join(workflow_path, "meta.json")

    try:
        with open(meta_path) as f:
            meta = json.load(f)

        node_id_to_label = meta.get("nodeIdToLabel", {})

        # Search for matching label
        for node_id, node_label in node_id_to_label.items():
            if node_label == label:
                return {"success": True, "node_id": node_id}

        return {"success": False, "error": f"No node found with label: {label}"}

    except Exception as e:
        return {"success": False, "error": str(e)}


def _insert_after_in_list(
    node_list: list[Any], after_id: str, new_node: dict[str, Any]
) -> bool:
    """Recursively search node_list for after_id and insert new_node after it.

    Args:
        node_list: The nodes list to search recursively, including nested
            ``then``/``else`` branches.
        after_id: The node ID after which ``new_node`` should be inserted.
        new_node: The node dict to insert immediately after the target node.

    Returns:
        ``True`` when the target node was found and ``new_node`` was inserted;
        ``False`` when ``after_id`` was not found anywhere in the tree.

    """
    for i, node in enumerate(node_list):
        if not isinstance(node, dict):
            continue
        if node.get("id") == after_id:
            node_list.insert(i + 1, new_node)
            return True
        # Recurse into branch paths
        for key in ("then", "else"):
            if key in node and isinstance(node[key], list):
                if _insert_after_in_list(node[key], after_id, new_node):
                    return True
    return False


def insert_node_after(
    workflow_path: str,
    new_node_id: str,
    new_node_label: str,
    new_node_type: str,
    after_node_id: str,
) -> dict[str, Any]:
    """Insert a new node immediately after an existing node anywhere in the branch tree.

    Searches recursively through all ``then``/``else`` paths.

    Args:
        workflow_path: Absolute path to the workflow directory containing
            ``nodes.json``.
        new_node_id: UUID string to assign to the new node.
        new_node_label: Display label for the new node.
        new_node_type: BuildShip node type string (e.g. ``"script"``).
        after_node_id: UUID of the existing node after which the new node
            should be inserted.

    Returns:
        Dict with ``"success"`` (bool) and ``"message"`` on success, or
        ``"success": False`` and ``"error"`` when the target node was not
        found or an I/O error occurred.

    """
    nodes_path = os.path.join(workflow_path, "nodes.json")

    try:
        with open(nodes_path) as f:
            nodes = json.load(f)

        new_node = {"id": new_node_id, "type": new_node_type, "label": new_node_label}
        found = _insert_after_in_list(nodes, after_node_id, new_node)

        if not found:
            return {
                "success": False,
                "error": f"Node {after_node_id} not found in nodes.json",
            }

        with open(nodes_path, "w") as f:
            json.dump(nodes, f, indent=2)

        return {
            "success": True,
            "message": f"Inserted {new_node_id} after {after_node_id}",
        }

    except Exception as e:
        return {"success": False, "error": str(e)}
