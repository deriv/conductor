"""Functions to safely update BuildShip workflow JSON files."""

import json
import os
import random
import string
import uuid
from typing import Any


def _find_node_anywhere(node_list: list[Any], node_id: str) -> dict[str, Any] | None:
    """Recursively search the entire nodes tree for a node with the given ID.

    Returns the node dict (mutable reference) or ``None`` if not found.
    Used by ``_find_node_list_by_path`` so that ``branch_path`` can use SHORT
    paths returned by ``create_branch_node`` (e.g. ``[inner_branch_id, "then"]``)
    without needing the caller to know the full ancestry chain.

    Args:
        node_list: The nodes list to search recursively, including nested
            ``then``/``else`` and parallel ``nodes`` structures.
        node_id: The node ID string to search for.

    Returns:
        The matching node dict (mutable reference into the original list), or
        ``None`` when no node with the given ID is found.

    """
    for node in node_list:
        if not isinstance(node, dict):
            continue
        if node.get("id") == node_id:
            return node
        for side in ("then", "else"):
            if isinstance(node.get(side), list):
                found = _find_node_anywhere(node[side], node_id)
                if found is not None:
                    return found
        if node.get("type") == "parallel" and isinstance(node.get("nodes"), dict):
            for path_nodes in node["nodes"].values():
                found = _find_node_anywhere(path_nodes, node_id)
                if found is not None:
                    return found
    return None


def _find_node_list_by_path(nodes: list[Any], path: list[str]) -> list[Any] | None:
    """Traverse the nested branch tree to return the list at the given path.

    ``path`` is a flat list of alternating ``[node_id, "then"/"else"]`` pairs::

        []                              → root nodes list
        [branch_id, "then"]             → branch's then list
        [branch_id, "then", b2, "else"] → deeply nested else list

    Each ``node_id`` is searched recursively through the whole tree at every
    step, so short paths (e.g. ``[inner_branch_id, "then"]``) work correctly
    even when the branch is deeply nested — the caller does NOT need to
    specify the full ancestry chain.

    Args:
        nodes: The root nodes list to traverse.
        path: Flat list of alternating node ID / side (``"then"``/``"else"``)
            pairs describing the target location. An empty list returns the
            root ``nodes`` list.

    Returns:
        The target list (mutable reference into the original structure), or
        ``None`` if the path is invalid or a node/side cannot be found.

    """
    if not path:
        return nodes
    if len(path) % 2 != 0:
        return None

    current_list = nodes
    for i in range(0, len(path), 2):
        node_id = path[i]
        key = path[i + 1]
        if key not in ("then", "else"):
            return None
        # First try the fast path: node is in the current list directly.
        node = next(
            (n for n in current_list if isinstance(n, dict) and n.get("id") == node_id),
            None,
        )
        # If not found at this level, search the whole tree recursively.
        # This handles the common case where create_branch_node returns
        # then_path=[inner_id, "then"] and inner_id lives inside another branch.
        if node is None:
            node = _find_node_anywhere(nodes, node_id)
        if node is None:
            return None
        if key not in node:
            node[key] = []
        current_list = node[key]

    return current_list


def _node_id_exists_in_tree(nodes: list[Any], node_id: str) -> bool:
    """Recursively search the entire nodes tree for a node with the given ID.

    Used to prevent duplicate nodes (same ID appearing in multiple places —
    e.g. root level AND inside a parallel/branch path).

    Args:
        nodes: The root nodes list to search recursively, including nested
            ``then``/``else`` and parallel ``nodes`` structures.
        node_id: The node ID string to check for existence.

    Returns:
        ``True`` when a node with ``node_id`` exists anywhere in the tree,
        ``False`` otherwise.

    """
    for node in nodes:
        if not isinstance(node, dict):
            continue
        if node.get("id") == node_id:
            return True
        # Recurse into branch then/else
        for side in ("then", "else"):
            if isinstance(node.get(side), list):
                if _node_id_exists_in_tree(node[side], node_id):
                    return True
        # Recurse into parallel path arrays
        if node.get("type") == "parallel" and isinstance(node.get("nodes"), dict):
            for path_nodes in node["nodes"].values():
                if _node_id_exists_in_tree(path_nodes, node_id):
                    return True
    return False


def add_node_to_nodes_json(
    workflow_path: str,
    node_config: dict[str, Any],
    insert_position: str = "end",
    reference_node_id: str | None = None,
    branch_path: list[str] | None = None,
) -> dict[str, Any]:
    """Add a node to the workflow's nodes.json file.

    BuildShip uses a NESTED BRANCH STRUCTURE — nodes live inside branch
    then/else arrays, NOT in a flat top-level array (except for the first
    sequential node before any branching).

    Args:
        workflow_path:      Path to workflow directory
        node_config:        Node configuration dict with id, type, label
        insert_position:    Where to insert within the target list:
                            "end"           – append (default)
                            "after_trigger" – insert at position 0 of root list
                            "before_output" – insert before last output node
        reference_node_id:  Unused (kept for backwards compat)
        branch_path:        Path into the branch tree, e.g. [branch_id, "then"].
                            None → insert into root nodes list.

    Example — root level:
        add_node_to_nodes_json(wf_path, {"id": "...", "type": "script", "label": "Validate"})

    Example — inside a branch:
        add_node_to_nodes_json(
            wf_path,
            {"id": "...", "type": "script", "label": "Fetch User"},
            branch_path=[branch_id, "then"]
        )

    Returns:
        Dict with ``"success"`` (bool) key. On success also includes
        ``"node_id"`` and ``"message"``; on failure includes ``"error"``.

    """
    nodes_path = os.path.join(workflow_path, "nodes.json")

    try:
        with open(nodes_path) as f:
            nodes = json.load(f)

        # Guard: prevent duplicate node IDs anywhere in the tree.
        # This is the primary cause of nodes appearing in multiple locations
        # (e.g. root level AND inside a parallel/branch path).
        new_node_id = node_config.get("id")
        if new_node_id and _node_id_exists_in_tree(nodes, new_node_id):
            return {
                "success": False,
                "error": (
                    f"Duplicate node ID detected: '{new_node_id}' already exists in nodes.json. "
                    "Each node must have a unique ID and must be placed in exactly ONE location. "
                    "Do NOT call a node-creation tool and then also call add_node_to_branch / "
                    "add_node_to_parallel with the same node_config — use branch_path on the "
                    "creation tool instead."
                ),
            }

        # Resolve the target list (root or nested inside a branch)
        target_list: list[Any]
        if branch_path:
            found = _find_node_list_by_path(nodes, branch_path)
            if found is None:
                return {
                    "success": False,
                    "error": (
                        f"branch_path {branch_path!r} not found in nodes.json. "
                        "Ensure the branch node exists before adding children."
                    ),
                }
            target_list = found
        else:
            target_list = nodes

        # Insert into target list.
        # NOTE: "after_trigger" only makes sense at root level — the trigger is NOT
        #       present inside a branch's then/else list.  When branch_path is set,
        #       "after_trigger" is treated the same as "start" (prepend).
        # NOTE: "before_output" searches only the immediate target_list (shallow).
        #       Output nodes nested deeper inside sub-branches are not considered —
        #       always prefer explicit branch_path placement over "before_output".
        if insert_position in ("end", "start", "after_trigger"):
            if insert_position == "end":
                target_list.append(node_config)
            else:  # "start" or "after_trigger"
                target_list.insert(0, node_config)
        elif insert_position == "before_output":
            # Find the last output node in this list and insert before it (shallow search only)
            inserted = False
            for i in range(len(target_list) - 1, -1, -1):
                if (
                    isinstance(target_list[i], dict)
                    and target_list[i].get("type") == "output"
                ):
                    target_list.insert(i, node_config)
                    inserted = True
                    break
            if not inserted:
                target_list.append(node_config)
        else:
            return {
                "success": False,
                "error": (
                    f"Unknown insert_position {insert_position!r}. "
                    "Valid values: 'end', 'start', 'after_trigger', 'before_output'."
                ),
            }
        # Write back (nodes is mutated in-place via target_list reference)
        with open(nodes_path, "w") as f:
            json.dump(nodes, f, indent=2)

        return {
            "success": True,
            "message": f"Added node {node_config['id']} to nodes.json",
        }

    except Exception as e:
        return {"success": False, "error": str(e)}


def add_node_to_meta_json(
    workflow_path: str, node_id: str, node_label: str
) -> dict[str, Any]:
    """Add a node to the workflow's meta.json nodeIdToLabel mapping.

    Args:
        workflow_path: Path to workflow directory
        node_id: Node UUID
        node_label: Node display label

    Returns:
        Dict with success status and message

    """
    meta_path = os.path.join(workflow_path, "meta.json")

    try:
        with open(meta_path) as f:
            meta = json.load(f)

        # Add to nodeIdToLabel
        if "nodeIdToLabel" not in meta:
            meta["nodeIdToLabel"] = {}

        meta["nodeIdToLabel"][node_id] = node_label

        # Write back
        with open(meta_path, "w") as f:
            json.dump(meta, f, indent=2)

        return {"success": True, "message": f"Added node {node_id} to meta.json"}

    except Exception as e:
        return {"success": False, "error": str(e)}


def add_node_to_schema_json(
    workflow_path: str, node_id: str, node_values: dict[str, Any]
) -> dict[str, Any]:
    """Add a node's values to the workflow's schema.json nodeValues.

    Args:
        workflow_path: Path to workflow directory
        node_id: Node UUID
        node_values: Dict of node input/output mappings

    Returns:
        Dict with success status and message

    Example node_values:
        {
            "field_definitions": {
                "_$expression_": "[{field: 'email', required: true, type: 'string'}]",
                "hasErrors": False,
                "type": "javascript"
            },
            # CORRECT: trigger inputs need _$expression_, NOT _$keys_ (Skill 23)
            "payload": {
                "_$expression_": 'ctx?.["root"]?.["inputs"]?.["body"]',
                "hasErrors": False,
                "type": "javascript"
            }
        }

    """
    schema_path = os.path.join(workflow_path, "schema.json")

    try:
        with open(schema_path) as f:
            schema = json.load(f)

        # Add to nodeValues
        if "nodeValues" not in schema:
            schema["nodeValues"] = {}

        schema["nodeValues"][node_id] = node_values

        # Write back
        with open(schema_path, "w") as f:
            json.dump(schema, f, indent=2)

        return {
            "success": True,
            "message": f"Added node {node_id} values to schema.json",
        }

    except Exception as e:
        return {"success": False, "error": str(e)}


def update_workflow_files(
    workflow_path: str,
    node_id: str,
    node_label: str,
    node_type: str,
    node_description: str,
    node_values: dict[str, Any],
    insert_position: str = "end",
    branch_path: list[str] | None = None,
) -> dict[str, Any]:
    """Atomically update all workflow files for a new node.

    Args:
        workflow_path:    Path to workflow directory
        node_id:          Node UUID
        node_label:       Node display label
        node_type:        Node type ("script", "branch", "output", etc.)
        node_description: Node description
        node_values:      Node values for schema.json
        insert_position:  Where to insert within the target list ("end", etc.)
        branch_path:      Optional path into the branch tree, e.g. [branch_id, "then"].
                          None → insert at root level.

    Returns:
        Dict with success status and details

    """
    try:
        # 1. Add to nodes.json
        nodes_result = add_node_to_nodes_json(
            workflow_path,
            {
                "id": node_id,
                "type": node_type,
                "label": node_label,
                "description": node_description,
            },
            insert_position,
            branch_path=branch_path,
        )

        if not nodes_result["success"]:
            return nodes_result

        # 2. Add to meta.json
        meta_result = add_node_to_meta_json(workflow_path, node_id, node_label)

        if not meta_result["success"]:
            return meta_result

        # 3. Add to schema.json
        schema_result = add_node_to_schema_json(workflow_path, node_id, node_values)

        if not schema_result["success"]:
            return schema_result

        return {
            "success": True,
            "message": f"Successfully added node {node_id} to all workflow files",
            "node_id": node_id,
            "node_label": node_label,
        }

    except Exception as e:
        return {"success": False, "error": f"Failed to update workflow files: {str(e)}"}


def create_output_node(
    workflow_path: str,
    node_label: str = "Output",
    status_code: str = "200",
    source_node_id: str | None = None,
    source_output_key: str = "data",
    branch_path: list[str] | None = None,
) -> dict[str, Any]:
    """Create a BuildShip output node and wire it up in one call.

    This is the CORRECT way to add an output node to a workflow.  Every branch
    path (then/else) that can terminate the request MUST end with its own output
    node placed via this tool.

    What it does:
      1. Adds ``{"id":..., "type":"output", "label":..., "properties":{}, "required":[]}``
         to nodes.json at the correct position (root or inside a branch path).
      2. Registers the node in meta.json nodeIdToLabel.
      3. Writes the nodeValues to schema.json:
           - ``_$bsStatusCode_``: the HTTP status code string
           - ``output``: a ``_$expression_`` javascript expression referencing
             ``ctx?.["root"]?.["<source_node_id>"]?.<source_output_key>``
             (omitted if ``source_node_id`` is not provided)

    Args:
        workflow_path:      Path to workflow directory
        node_label:         Display label (default "Output")
        status_code:        HTTP status code string, e.g. "200", "400", "201"
        source_node_id:     UUID of the node whose output to return.
                            If None the output field is left unset (BuildShip
                            will return the previous node's output automatically).
        source_output_key:  Key on source_node's output to return (default "data")
        branch_path:        Where to place this node in the branch tree.
                            None → root level (use for final success output).
                            [branch_id, "then"] → inside a branch path.

    Returns:
        {{"success": True, "node_id": "<uuid>", "message": "..."}}

    Example — success output at root level (after all branches resolve):
        create_output_node(wf_path, "201 Created", "201",
                           source_node_id=build_response_id, source_output_key="data")

    Example — 400 error output inside validation branch else path:
        create_output_node(wf_path, "400 Validation Error", "400",
                           source_node_id=val_error_node_id, source_output_key="error",
                           branch_path=[val_branch_id, "else"])

    Example — 401 error inside a nested branch:
        create_output_node(wf_path, "401 Unauthorized", "401",
                           source_node_id=auth_error_id, source_output_key="error",
                           branch_path=[inner_branch_id, "else"],
                           # if inner branch is inside outer_branch.then, caller should
                           # use add_node_to_branch with parent_branch_path instead)

    """
    node_id = str(uuid.uuid4())

    # 1. nodes.json entry — minimal output node structure matching BuildShip format
    node_config: dict[str, Any] = {
        "id": node_id,
        "type": "output",
        "label": node_label,
        "properties": {},
        "required": [],
    }

    nodes_result = add_node_to_nodes_json(
        workflow_path, node_config, insert_position="end", branch_path=branch_path
    )
    if not nodes_result["success"]:
        return nodes_result

    # 2. meta.json
    meta_result = add_node_to_meta_json(workflow_path, node_id, node_label)
    if not meta_result["success"]:
        return meta_result

    # 3. schema.json nodeValues — status code + optional data binding
    # CORRECT: output binding uses _$expression_ / javascript, NOT _$keys_ / path
    # ctx.root always contains every executed node's output (regardless of branch nesting),
    # so a flat ctx?.["root"]?.["<id>"]?.field reference is always valid.
    node_values: dict[str, Any] = {
        "_$bsStatusCode_": status_code,
    }
    if source_node_id:
        expression = f'ctx?.["root"]?.["{source_node_id}"]?.{source_output_key}'
        node_values["output"] = {
            "_$expression_": expression,
            "hasErrors": False,
            "type": "javascript",
        }

    schema_result = add_node_to_schema_json(workflow_path, node_id, node_values)
    if not schema_result["success"]:
        return schema_result

    return {
        "success": True,
        "node_id": node_id,
        "message": (
            f"Created output node '{node_label}' ({status_code})"
            + (f" ← {source_node_id}.{source_output_key}" if source_node_id else "")
        ),
    }


def get_workflow_nodes(workflow_path: str) -> dict[str, Any]:
    """Get all nodes from a workflow.

    Args:
        workflow_path: Path to workflow directory

    Returns:
        Dict with nodes list and metadata

    """
    nodes_path = os.path.join(workflow_path, "nodes.json")
    meta_path = os.path.join(workflow_path, "meta.json")

    try:
        with open(nodes_path) as f:
            nodes = json.load(f)

        with open(meta_path) as f:
            meta = json.load(f)

        return {
            "success": True,
            "nodes": nodes,
            "nodeIdToLabel": meta.get("nodeIdToLabel", {}),
        }

    except Exception as e:
        return {"success": False, "error": str(e)}


def create_branch_node(
    workflow_path: str,
    node_label: str,
    condition_source_node_id: str,
    condition_output_key: str,
    condition_operator: str = "===",
    condition_target_value: str | int | float | bool = True,
    node_description: str = "",
    branch_path: list[str] | None = None,
) -> dict[str, Any]:
    """Create a branch node with empty then/else arrays in nodes.json and write
    its condition expression to schema.json.

    BuildShip's execution graph is defined by nesting nodes inside branch
    then/else arrays — NOT by explicit edge arrays.  This tool creates the
    branch container; use add_node_to_branch() to populate the paths.

    Args:
        workflow_path:              Path to workflow directory
        node_label:                 Human-readable branch label
        condition_source_node_id:   ID of the upstream node whose output is tested
        condition_output_key:       Output key on that node (e.g. "is_valid", "success")
        condition_operator:         Comparison operator (default "===")
        condition_target_value:     Value to compare against (default True)
        node_description:           Optional description
        branch_path:                Where to insert this branch in the tree.
                                    None → root level.
                                    [parent_branch_id, "then"] → nested inside another branch.

    Returns:
        {
            "success": True,
            "branch_id": "<uuid>",
            "then_path": [branch_id, "then"],   ← pass to add_node_to_branch
            "else_path": [branch_id, "else"],
        }

    Example:
        result = create_branch_node(
            workflow_path,
            node_label="Check Validation",
            condition_source_node_id=val_node_id,
            condition_output_key="is_valid",
        )
        then_path = result["then_path"]  # e.g. ["abc123", "then"]
        else_path = result["else_path"]

    """
    branch_id = str(uuid.uuid4())

    branch_node: dict[str, Any] = {
        "id": branch_id,
        "type": "branch",
        "label": node_label,
        "condition": True,  # required by BuildShip (Skill 01 / nodes.json Format A)
        "description": node_description or f"Branch: {node_label}",
        "then": [],
        "else": [],
    }

    # 1. Insert into nodes.json
    nodes_result = add_node_to_nodes_json(
        workflow_path, branch_node, insert_position="end", branch_path=branch_path
    )
    if not nodes_result["success"]:
        return nodes_result

    # 2. Register in meta.json
    meta_result = add_node_to_meta_json(workflow_path, branch_id, node_label)
    if not meta_result["success"]:
        return meta_result

    # 3. Write condition to schema.json
    # Types are preserved as-is: bool → bool, int/float → number, str → str.
    # BuildShip JSON serialisation handles native types correctly.
    # Do NOT convert booleans to strings — that breaks ALL boolean comparisons.
    second_operand: str | int | float | bool = condition_target_value

    # Skill 06: firstOperand uses {"_$keys_": [...]} — no "type" key inside firstOperand
    node_values: dict[str, Any] = {
        "condition": {
            "_$conditions_": [
                {
                    "comparisonOperator": condition_operator,
                    "firstOperand": {
                        "_$keys_": [condition_source_node_id, condition_output_key],
                    },
                    "secondOperand": second_operand,
                }
            ],
            "_$expression_": " ",
            "hasErrors": False,
            "type": "condition",
        }
    }
    schema_result = add_node_to_schema_json(workflow_path, branch_id, node_values)
    if not schema_result["success"]:
        return schema_result

    return {
        "success": True,
        "branch_id": branch_id,
        "then_path": [branch_id, "then"],
        "else_path": [branch_id, "else"],
        "message": f"Created branch node '{node_label}' ({branch_id})",
    }


def add_node_to_branch(
    workflow_path: str,
    branch_id: str,
    branch_side: str,
    node_config: dict[str, Any],
    schema_values: dict[str, Any] | None = None,
    node_label: str | None = None,
    parent_branch_path: list[str] | None = None,
) -> dict[str, Any]:
    """Add a node inside a branch's then or else path.

    Use this whenever you need to place a node INSIDE a conditional path.
    Output nodes, error nodes, and any nodes after a branch decision MUST be
    added via this function — never appended to the root list.

    Args:
        workflow_path:        Path to workflow directory
        branch_id:            UUID of the branch node to insert into
        branch_side:          "then" or "else"
        node_config:          Node dict with at minimum {"id", "type", "label"}.
                              For branch nodes use create_branch_node() instead.
        schema_values:        Optional nodeValues dict to write into schema.json
        node_label:           Override label for meta.json (defaults to node_config["label"])
        parent_branch_path:   If the branch itself is nested, provide the path
                              leading up to it, e.g. [outer_branch_id, "then"].
                              None if the branch is at root level.

    Returns:
        {"success": True, "node_id": "<uuid>", "message": "..."}

    Example — add success output to the "then" path of a validation branch:
        add_node_to_branch(
            workflow_path,
            branch_id=val_branch_id,
            branch_side="then",
            node_config={"id": output_id, "type": "output", "label": "Success 201"},
            schema_values={"status": {"_$keys_": ["state", "_$bsStatusCode_"], ...}},
        )

    Example — nested branch (add node inside a branch that is itself inside another):
        add_node_to_branch(
            workflow_path,
            branch_id=inner_branch_id,
            branch_side="else",
            node_config={...},
            parent_branch_path=[outer_branch_id, "then"],
        )

    """
    if branch_side not in ("then", "else"):
        return {"success": False, "error": "branch_side must be 'then' or 'else'"}

    # Construct full path: path to the parent branch + this branch + side
    full_path = (parent_branch_path or []) + [branch_id, branch_side]

    # 1. Insert node into the correct list in nodes.json
    nodes_result = add_node_to_nodes_json(
        workflow_path, node_config, insert_position="end", branch_path=full_path
    )
    if not nodes_result["success"]:
        return nodes_result

    node_id: str = node_config["id"]
    label: str = node_label or node_config.get("label", node_id)

    # 2. Register in meta.json
    meta_result = add_node_to_meta_json(workflow_path, node_id, label)
    if not meta_result["success"]:
        return meta_result

    # 3. Write to schema.json if values provided
    if schema_values:
        schema_result = add_node_to_schema_json(workflow_path, node_id, schema_values)
        if not schema_result["success"]:
            return schema_result

    return {
        "success": True,
        "node_id": node_id,
        "message": f"Added '{label}' to branch {branch_id}.{branch_side}",
    }


def _parse_schema_description(field_name: str, description: str) -> dict[str, Any]:
    """Auto-convert a plain string description into a proper JSON schema object.

    Called when ``body_schema`` values are strings instead of dicts.

    Args:
        field_name: The name of the field being converted, used to infer type
            hints (e.g. ``_id``/``_uuid`` suffix → UUID pattern) and to
            generate the ``title``.
        description: A human-readable description string, possibly containing
            type hints such as ``"enum: a, b, c"``, ``"ARRAY"``, or
            ``"NUMBER"``.

    Returns:
        A JSON schema object dict with at least ``"type"`` and ``"title"``
        keys, and optionally ``"description"``, ``"enum"``, ``"pattern"``,
        or ``"items"`` depending on the inferred type.

    """
    desc_upper = description.upper()

    # UUID field (by name hint or description keyword)
    if (
        "UUID" in desc_upper
        or field_name.endswith("_id")
        or field_name.endswith("_uuid")
    ):
        return {
            "type": "string",
            "title": field_name.replace("_", " ").title(),
            "description": description,
            "pattern": "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
        }

    # Enum field  e.g. "enum: standard, plus"
    if description.lower().startswith("enum:"):
        values = [v.strip() for v in description[5:].split(",") if v.strip()]
        return {
            "type": "string",
            "title": field_name.replace("_", " ").title(),
            "enum": values,
        }

    # Array field
    if desc_upper.startswith("ARRAY") or description.startswith("["):
        return {
            "type": "array",
            "title": field_name.replace("_", " ").title(),
            "description": description,
            "items": {"type": "object"},
        }

    # Object field  e.g. "{street: string, city: string}"
    if description.startswith("{") and description.endswith("}"):
        return {
            "type": "object",
            "title": field_name.replace("_", " ").title(),
            "description": description,
            "properties": {},
        }

    # Number / integer hints
    if any(k in desc_upper for k in ("NUMBER", "INTEGER", "INT", "FLOAT", "DECIMAL")):
        return {
            "type": "number",
            "title": field_name.replace("_", " ").title(),
            "description": description,
        }

    # Boolean hints
    if any(k in desc_upper for k in ("BOOLEAN", "BOOL", "TRUE", "FALSE")):
        return {
            "type": "boolean",
            "title": field_name.replace("_", " ").title(),
            "description": description,
        }

    # Default: plain string
    return {
        "type": "string",
        "title": field_name.replace("_", " ").title(),
        "description": description,
    }


def _validate_and_normalise_body_schema(body_schema: dict[str, Any]) -> dict[str, Any]:
    """Ensure every field in body_schema is a proper JSON schema object.

    Every field must be a dict with at least a ``"type"`` key. String
    descriptions are auto-converted via ``_parse_schema_description``; anything
    else that is not a dict raises a clear ``ValueError``.

    Args:
        body_schema: Mapping of field name to either a JSON schema dict (must
            have ``"type"`` key) or a plain string description to be
            auto-converted.

    Returns:
        Normalised dict mapping each field name to a valid JSON schema object
        dict.

    """
    normalised: dict[str, Any] = {}
    for field_name, field_def in body_schema.items():
        if isinstance(field_def, str):
            # Auto-convert — never silently write raw strings to inputs.json
            normalised[field_name] = _parse_schema_description(field_name, field_def)
        elif isinstance(field_def, dict):
            if "type" not in field_def:
                raise ValueError(
                    f"Invalid body_schema for field '{field_name}': "
                    f"dict is missing required 'type' key. "
                    f"Example: {{'type': 'string', 'description': '...'}}"
                )
            normalised[field_name] = field_def
        else:
            raise ValueError(
                f"Invalid body_schema for field '{field_name}': "
                f"expected a JSON schema dict or a string description, "
                f"got {type(field_def).__name__}."
            )
    return normalised


def update_trigger_inputs(
    workflow_path: str,
    endpoint_type: str,
    query_params: list[str] | None = None,
    body_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Update workflow-level inputs.json for trigger configuration.

    Args:
        workflow_path: Path to workflow directory
        endpoint_type: HTTP method ("GET", "POST", "PUT", "DELETE")
        query_params: Optional list of query parameter names
        body_schema: Optional dict mapping field names to proper JSON schema
            objects.  Each value MUST be a dict containing at least {"type": ...}.
            String descriptions are auto-converted with a warning — prefer
            passing full schema objects for precision.

    Returns:
        Dict with success status and message

    Example for GET endpoint:
        update_trigger_inputs(
            "/path/to/workflow",
            "GET",
            query_params=["user_id", "page"]
        )

    Example for POST endpoint (correct format):
        update_trigger_inputs(
            "/path/to/workflow",
            "POST",
            body_schema={
                "user_id": {
                    "type": "string",
                    "title": "User ID",
                    "description": "UUID of the user",
                    "pattern": "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
                },
                "plan_code": {
                    "type": "string",
                    "title": "Plan Code",
                    "enum": ["standard", "plus"]
                },
                "items": {
                    "type": "array",
                    "title": "Order Items",
                    "items": {
                        "type": "object",
                        "required": ["product_id", "quantity", "sku"],
                        "properties": {
                            "product_id": {"type": "string"},
                            "quantity": {"type": "number", "minimum": 1},
                            "sku": {"type": "string"}
                        }
                    }
                }
            }
        )

    """
    inputs_path = os.path.join(workflow_path, "inputs.json")

    try:
        # Validate and normalise body_schema before touching the file
        validated_body: dict[str, Any] = {}
        if body_schema:
            validated_body = _validate_and_normalise_body_schema(body_schema)

        # Build inputs.json structure
        inputs: dict[str, Any] = {"properties": {}, "required": [], "type": "object"}

        # Always include headers (index 0)
        inputs["properties"]["headers"] = {
            "buildship": {"index": 0, "sensitive": True},
            "default": {},
            "properties": {},
            "title": "headers",
            "type": "object",
        }

        # Add query parameters if provided
        # Skill 24: properties MUST be empty {} — BuildShip handles extraction dynamically.
        # Specific param names are accessed at runtime via ctx.root.inputs.query?.param_name.
        if query_params or endpoint_type == "GET":
            inputs["properties"]["query"] = {
                "buildship": {"index": 2 if validated_body else 1, "sensitive": False},
                "default": {},
                "properties": {},
                "title": "query",
                "type": "object",
            }

        # Add body for POST/PUT/DELETE
        if validated_body or endpoint_type in ["POST", "PUT", "DELETE"]:
            inputs["properties"]["body"] = {
                "buildship": {"index": 1, "sensitive": False},
                "default": {},
                "properties": validated_body,
                "title": "body",
                "type": "object",
            }

        # Write inputs.json
        with open(inputs_path, "w") as f:
            json.dump(inputs, f, indent=2)

        return {
            "success": True,
            "message": f"Updated inputs.json for {endpoint_type} endpoint",
        }

    except ValueError as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        return {"success": False, "error": str(e)}


def _random_path_key(length: int = 6) -> str:
    """Generate a random alphanumeric path key (Skill 13 parallel path naming).

    Args:
        length: Number of characters in the generated key. Defaults to 6.

    Returns:
        Lowercase alphanumeric string of the requested length.

    """
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=length))  # nosec


def create_parallel_node(
    workflow_path: str,
    node_label: str,
    initial_path_count: int = 1,
    node_description: str | None = None,
    branch_path: list[str] | None = None,
) -> dict[str, Any]:
    """Create a parallel execution node in nodes.json (Skill 13).

    Parallel nodes run multiple independent paths simultaneously. Each path is a
    named array of node objects keyed by a random 6-character alphanumeric string
    (e.g. "j6f4ht"). This is the ONLY correct format — NOT arrays, NOT numeric keys.

    CORRECT structure:
        {
          "id": "<uuid>",
          "type": "parallel",
          "label": "Parallel - Fetch Data",
          "nodes": {
            "j6f4ht": [{"id": "node1-uuid", "type": "script", "label": "..."}],
            "j6f4hv": [{"id": "node2-uuid", "type": "script", "label": "..."}]
          }
        }

    After creation use add_node_to_parallel() to populate each path.

    Args:
        workflow_path:        Absolute path to the workflow directory.
        node_label:           Display label, e.g. "Parallel - Get M2M Tokens".
        initial_path_count:   Number of empty paths to pre-create (default 1).
                              Ignored — paths are created via add_node_to_parallel.
        node_description:     Optional description for the node.
        branch_path:          If the parallel node itself lives inside a branch,
                              supply the path e.g. [branch_id, "then"].

    Returns:
        {
          "success": True,
          "parallel_id": "<uuid>",
          "path_keys": ["j6f4ht", "j6f4hv", ...],   # keys for the created paths
          "message": "..."
        }

    Example:
        result = create_parallel_node(workflow_path, "Parallel - Get Tokens")
        parallel_id = result["parallel_id"]
        # Then add a call-workflow node to the first parallel path:
        add_node_to_parallel(workflow_path, parallel_id, result["path_keys"][0], {...})

    """
    parallel_id = str(uuid.uuid4())

    # Pre-create the requested number of empty path slots
    path_keys = [_random_path_key() for _ in range(max(1, initial_path_count))]
    nodes_dict: dict[str, list[Any]] = {key: [] for key in path_keys}

    parallel_node: dict[str, Any] = {
        "id": parallel_id,
        "type": "parallel",
        "label": node_label,
        "description": node_description or f"Parallel execution: {node_label}",
        "nodes": nodes_dict,
    }

    # 1. Insert into nodes.json
    nodes_result = add_node_to_nodes_json(
        workflow_path, parallel_node, insert_position="end", branch_path=branch_path
    )
    if not nodes_result["success"]:
        return nodes_result

    # 2. Register in meta.json
    meta_result = add_node_to_meta_json(workflow_path, parallel_id, node_label)
    if not meta_result["success"]:
        return meta_result

    return {
        "success": True,
        "parallel_id": parallel_id,
        "path_keys": path_keys,
        "message": f"Created parallel node '{node_label}' ({parallel_id}) with paths {path_keys}",
    }


def add_node_to_parallel(
    workflow_path: str,
    parallel_id: str,
    path_key: str | None,
    node_config: dict[str, Any],
    schema_values: dict[str, Any] | None = None,
) -> dict[str, Any]:
    r"""Append a node to a specific path inside an existing parallel node (Skill 13).

    Each parallel path (identified by its random alphanumeric key) is an ordered
    array of nodes that execute sequentially within that parallel branch.

    Access parallel outputs in schema.json using:
        ctx?.[\"root\"]?.[\"<parallel_id>\"]?.[\"<node_id>\"]?.property

    Args:
        workflow_path:  Absolute path to the workflow directory.
        parallel_id:    UUID of the parallel node to add into.
        path_key:       The alphanumeric path key (e.g. "j6f4ht").
                        Pass None to auto-create a new path.
        node_config:    Node dict with at minimum {"id", "type", "label"}.
        schema_values:  Optional nodeValues dict to write into schema.json.

    Returns:
        {
          "success": True,
          "node_id": "<uuid>",
          "path_key": "<key used>",
          "message": "..."
        }

    Example:
        add_node_to_parallel(
            workflow_path,
            parallel_id=parallel_id,
            path_key="j6f4ht",
            node_config={
                "id": str(uuid.uuid4()),
                "type": "call-workflow",
                "label": "Get Orders M2M Token",
                "workflowId": "EXAMPLE_WF_REQUEST_M2M_TOKEN",
                ...
            },
            schema_values={
                "_$bsAwait_": True,
                "token": {"_$expression_": "...", "hasErrors": False, "type": "javascript"},
            }
        )

    """
    nodes_path = os.path.join(workflow_path, "nodes.json")

    try:
        with open(nodes_path) as f:
            nodes_data = json.load(f)

        # Guard: prevent duplicate node IDs in the tree
        new_node_id = node_config.get("id")
        if new_node_id and _node_id_exists_in_tree(nodes_data, new_node_id):
            return {
                "success": False,
                "error": (
                    f"Duplicate node ID detected: '{new_node_id}' already exists in nodes.json. "
                    "Do NOT create a node with a creation tool and then also add the same node "
                    "to a parallel path — create a fresh node dict with a new UUID instead."
                ),
            }

        # Locate the parallel node in the (potentially nested) tree
        def _find_and_update(node_list: list[Any]) -> bool:
            for node in node_list:
                if isinstance(node, dict):
                    if node.get("id") == parallel_id and node.get("type") == "parallel":
                        parallel_nodes = node.setdefault("nodes", {})
                        used_key = path_key or _random_path_key()
                        parallel_nodes.setdefault(used_key, []).append(node_config)
                        return True
                    # Recurse into branch then/else
                    for side in ("then", "else"):
                        if isinstance(node.get(side), list):
                            if _find_and_update(node[side]):
                                return True
                    # Recurse into nested parallel paths
                    if node.get("type") == "parallel" and isinstance(
                        node.get("nodes"), dict
                    ):
                        for path_nodes in node["nodes"].values():
                            if _find_and_update(path_nodes):
                                return True
            return False

        # Track what key we actually used (closure trick)
        used_key_holder: list[str] = [path_key or _random_path_key()]

        def _find_and_update_tracked(node_list: list[Any]) -> bool:
            for node in node_list:
                if isinstance(node, dict):
                    if node.get("id") == parallel_id and node.get("type") == "parallel":
                        parallel_nodes = node.setdefault("nodes", {})
                        key = used_key_holder[0]
                        parallel_nodes.setdefault(key, []).append(node_config)
                        return True
                    for side in ("then", "else"):
                        if isinstance(node.get(side), list):
                            if _find_and_update_tracked(node[side]):
                                return True
                    if node.get("type") == "parallel" and isinstance(
                        node.get("nodes"), dict
                    ):
                        for path_nodes in node["nodes"].values():
                            if _find_and_update_tracked(path_nodes):
                                return True
            return False

        if not _find_and_update_tracked(nodes_data):
            return {
                "success": False,
                "error": f"Parallel node '{parallel_id}' not found",
            }

        with open(nodes_path, "w") as f:
            json.dump(nodes_data, f, indent=2)

        node_id: str = node_config["id"]

        # Register in meta.json
        meta_result = add_node_to_meta_json(
            workflow_path, node_id, node_config.get("label", node_id)
        )
        if not meta_result["success"]:
            return meta_result

        # Write schema values if provided
        if schema_values:
            schema_result = add_node_to_schema_json(
                workflow_path, node_id, schema_values
            )
            if not schema_result["success"]:
                return schema_result

        return {
            "success": True,
            "node_id": node_id,
            "path_key": used_key_holder[0],
            "message": f"Added '{node_config.get('label', node_id)}' to parallel {parallel_id}[{used_key_holder[0]}]",
        }

    except Exception as e:
        return {"success": False, "error": str(e)}


def create_call_workflow_node(
    workflow_path: str,
    node_label: str,
    target_workflow_id: str,
    inputs_schema: dict[str, Any] | None = None,
    schema_values: dict[str, Any] | None = None,
    node_description: str | None = None,
    branch_path: list[str] | None = None,
    parallel_path: list[str] | None = None,
    repo_path: str | None = None,
) -> dict[str, Any]:
    r"""Create a call-workflow node with the COMPLETE mandatory structure (Skill 11).

    MANDATORY: Every call-workflow node MUST have:
    - workflowId (the target workflow UUID)
    - Complete inputs object with buildship metadata per property
    - Complete output object with buildship metadata
    - _$bsAwait_: true in schema.json (required for synchronous execution)

    CRITICAL: Outputs from call-workflow nodes are accessed DIRECTLY — no .output wrapper:
        CORRECT: ctx?.[\"root\"]?.[\"node-id\"]?.is_valid_token
        WRONG:   ctx?.[\"root\"]?.[\"node-id\"]?.output.is_valid_token

    SCHEMA AUTO-DISCOVERY:
    When ``inputs_schema`` is None (or omitted), the tool automatically
    looks up the target workflow in the KNOWN_WORKFLOWS registry and uses
    the registered inputs.  The output schema is always auto-resolved from
    the registry (or discovered in ``repo_path`` if provided).  If a
    mismatch is detected between ``inputs_schema`` and the registry,
    a warning is returned in the result but the node is still created.

    PLACEMENT:
    - Default: appended to the root nodes.json array.
    - ``branch_path``: place inside a branch then/else array
      e.g. branch_path=[branch_id, "then"]
    - ``parallel_path``: place inside a parallel node path
      e.g. parallel_path=[parallel_id, "j6f4ht"]
      Use this (NOT branch_path) when the node belongs inside a parallel block.

    Args:
        workflow_path:        Absolute path to the workflow directory.
        node_label:           Display label, e.g. "Validate M2M Token".
        target_workflow_id:   BuildShip workflow UUID to call, e.g. "EXAMPLE_WF_VALIDATE_M2M_TOKEN".
        inputs_schema:        Optional dict of input parameters.  If omitted (None),
                              inputs are auto-loaded from KNOWN_WORKFLOWS registry.
                              Each key maps to a dict with:
                              {"type": "string"|"array"|"object",
                               "sensitive": True|False,
                               "required": True|False,
                               "description": "..."}
        schema_values:        Input bindings for schema.json nodeValues (besides _$bsAwait_).

    Example:
                              {
                                "token": {
                                    "_$expression_": "ctx?.[\"root\"]?.[\"inputs\"]?.[\"headers\"]?.authorization",
                                    "hasErrors": False, "type": "javascript"
                                },
                              }
        node_description:     Optional description of what this node does.
        branch_path:          Place inside a branch then/else: [branch_id, "then"|"else"].
        parallel_path:        Place inside a parallel path: [parallel_id, path_key].
                              Takes precedence over branch_path when both are provided.
        repo_path:            Optional path to the cloned repo root.  Used as fallback
                              for schema discovery when workflow_id is not in registry.

    Returns:
        {"success": True, "node_id": "<uuid>", "output_fields": [...], "warnings": [...], "message": "..."}

    Common Reusable Workflow IDs (your-org/your-api-repo):
        Request M2M Token   → EXAMPLE_WF_REQUEST_M2M_TOKEN  (inputs: scope → outputs: access_token, is_success, error)
        Validate M2M Token  → EXAMPLE_WF_VALIDATE_M2M_TOKEN  (inputs: token, allowed_scopes → outputs: is_valid_token, error)
        Extract Headers     → EXAMPLE_WF_EXTRACT_HEADERS  (inputs: none → outputs: authorization, api_key)
        Get User Status      → EXAMPLE_WF_GET_USER_STATUS  (inputs: account_id → outputs: is_active, account_status, error)
        Get Quantity Limits  → EXAMPLE_WF_GET_QUANTITY_LIMITS  (inputs: sku → outputs: min_quantity, max_quantity, error)

    Example (registry lookup — omit inputs_schema for known workflows):
        result = create_call_workflow_node(
            workflow_path,
            node_label="Request M2M Token",
            target_workflow_id="EXAMPLE_WF_REQUEST_M2M_TOKEN",
            schema_values={{
                "scope": {{"_$expression_": '"users:read"',
                           "hasErrors": False, "type": "javascript"}},
            }},
        )
        # result["output_fields"] == ["access_token", "is_success", "error"]

    Example (parallel placement):
        result = create_call_workflow_node(
            workflow_path,
            node_label="Get Orders Token",
            target_workflow_id="EXAMPLE_WF_REQUEST_M2M_TOKEN",
            schema_values={{...}},
            parallel_path=[parallel_id, "j6f4ht"],
        )

    """
    from .workflow_registry import (
        get_workflow_inputs_schema,
        get_workflow_output_schema,
        validate_inputs_against_registry,
    )

    node_id = str(uuid.uuid4())
    warnings: list[str] = []

    # ------------------------------------------------------------------
    # 1. Resolve inputs_schema
    # ------------------------------------------------------------------
    if inputs_schema is None:
        discovered = get_workflow_inputs_schema(target_workflow_id, repo_path)
        if discovered:
            inputs_schema = discovered
        else:
            inputs_schema = {}
            warnings.append(
                f"inputs_schema not provided and workflow '{target_workflow_id}' is not in the "
                "registry. Node created with empty inputs — supply schema_values manually."
            )
    else:
        # Validate provided schema against registry (warn on mismatches, never block)
        mismatches = validate_inputs_against_registry(
            target_workflow_id, inputs_schema, repo_path
        )
        warnings.extend(mismatches)

    # ------------------------------------------------------------------
    # 2. Build the inputs object (per Skill 11 mandatory format)
    # ------------------------------------------------------------------
    properties: dict[str, Any] = {}
    required_fields: list[str] = []
    for idx, (param_name, param_def) in enumerate(inputs_schema.items()):
        properties[param_name] = {
            "type": param_def.get("type", "string"),
            "title": param_def.get("title", param_name),
            "description": param_def.get("description", ""),
            "default": param_def.get("default", ""),
            "pattern": param_def.get("pattern", ""),
            "buildship": {
                "index": idx,
                "sensitive": param_def.get("sensitive", False),
                "defaultExpressionType": "",
                "placeholder": "",
            },
        }
        if param_def.get("required", True):
            required_fields.append(param_name)

    # ------------------------------------------------------------------
    # 3. Resolve output schema
    # ------------------------------------------------------------------
    output_schema: dict[str, Any] = get_workflow_output_schema(
        target_workflow_id, repo_path
    ) or {
        "type": "object",
        "buildship": {},
        "properties": {"output": {"title": "Output", "buildship": {"index": 0}}},
    }
    # Exclude the generic "output" sentinel — only surface real domain fields
    raw_fields = list(output_schema.get("properties", {}).keys())
    output_fields = [f for f in raw_fields if f != "output"] or raw_fields

    # ------------------------------------------------------------------
    # 4. Compose the node dict
    # ------------------------------------------------------------------
    call_workflow_node: dict[str, Any] = {
        "id": node_id,
        "type": "call-workflow",
        "label": node_label,
        "description": node_description
        or (
            "Execute a BuildShip workflow from another workflow within your current workspace"
        ),
        "workflowId": target_workflow_id,
        "inputs": {
            "type": "object",
            "required": required_fields,
            "properties": properties,
        },
        "output": output_schema,
    }

    # ------------------------------------------------------------------
    # 5. Insert into nodes.json / parallel
    # ------------------------------------------------------------------
    if parallel_path:
        # parallel_path takes precedence — route via add_node_to_parallel
        if len(parallel_path) < 2:
            return {
                "success": False,
                "error": (
                    "parallel_path must have two elements: [parallel_id, path_key]. "
                    f"Got: {parallel_path}"
                ),
            }
        p_id, p_key = parallel_path[0], parallel_path[1]
        node_values_par: dict[str, Any] = {"_$bsAwait_": True}
        if schema_values:
            node_values_par.update(schema_values)
        par_result = add_node_to_parallel(
            workflow_path, p_id, p_key, call_workflow_node, node_values_par
        )
        if not par_result["success"]:
            return par_result
    else:
        nodes_result = add_node_to_nodes_json(
            workflow_path,
            call_workflow_node,
            insert_position="end",
            branch_path=branch_path,
        )
        if not nodes_result["success"]:
            return nodes_result

        meta_result = add_node_to_meta_json(workflow_path, node_id, node_label)
        if not meta_result["success"]:
            return meta_result

        node_values: dict[str, Any] = {"_$bsAwait_": True}
        if schema_values:
            node_values.update(schema_values)
        schema_result = add_node_to_schema_json(workflow_path, node_id, node_values)
        if not schema_result["success"]:
            return schema_result

    return {
        "success": True,
        "node_id": node_id,
        "output_fields": output_fields,
        "warnings": warnings,
        "message": (
            f"Created call-workflow node '{node_label}' ({node_id}) "
            f"→ workflowId={target_workflow_id}"
            + (f" [warnings: {len(warnings)}]" if warnings else "")
        ),
    }


def create_call_workflow_in_parallel(
    workflow_path: str,
    parallel_id: str,
    path_key: str,
    node_label: str,
    target_workflow_id: str,
    schema_values: dict[str, Any] | None = None,
    node_description: str | None = None,
    repo_path: str | None = None,
) -> dict[str, Any]:
    """One-shot helper: creates a call-workflow node AND immediately places it
    inside a specific parallel path.

    This is the correct way to add call-workflow nodes to a parallel block.
    Using ``create_call_workflow_node`` without ``parallel_path`` followed by
    a separate ``add_node_to_parallel`` call would cause duplicate IDs.

    Inputs and output schemas are auto-resolved from KNOWN_WORKFLOWS (or
    discovered from ``repo_path`` when provided).

    Args:
        workflow_path:        Absolute path to the workflow directory.
        parallel_id:          UUID of the parallel node to add into.
        path_key:             The alphanumeric path key (e.g. "j6f4ht").
        node_label:           Display label for the new call-workflow node.
        target_workflow_id:   BuildShip workflow UUID to call.
        schema_values:        Input bindings for schema.json nodeValues.
                              Example for Request M2M Token:
                              {{
                                "scope": {{"_$expression_": '"users:read"',
                                           "hasErrors": False, "type": "javascript"}},
                              }}
        node_description:     Optional description.
        repo_path:            Optional cloned repo root for schema discovery fallback.

    Returns:
        {{"success": True, "node_id": "<uuid>", "output_fields": [...], "path_key": "...", "message": "..."}}

    Example:
        # Add M2M token request inside the "orders" path of a parallel block
        result = create_call_workflow_in_parallel(
            workflow_path,
            parallel_id=parallel_id,
            path_key="j6f4ht",
            node_label="Get Orders M2M Token",
            target_workflow_id="EXAMPLE_WF_REQUEST_M2M_TOKEN",
            schema_values={{
                "scope": {{"_$expression_": '"orders:read"',
                           "hasErrors": False, "type": "javascript"}},
            }},
        )
        orders_token_node_id = result["node_id"]
        # Access: ctx?.["root"]?.["<parallel_id>"]?.["<orders_token_node_id>"]?.access_token

    """
    result = create_call_workflow_node(
        workflow_path=workflow_path,
        node_label=node_label,
        target_workflow_id=target_workflow_id,
        inputs_schema=None,  # auto-resolved from registry
        schema_values=schema_values,
        node_description=node_description,
        parallel_path=[parallel_id, path_key],
        repo_path=repo_path,
    )
    if result.get("success"):
        result["path_key"] = path_key
    return result
