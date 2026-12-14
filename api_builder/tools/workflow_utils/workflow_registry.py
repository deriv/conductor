"""Registry of known reusable BuildShip workflows (your-org/your-api-repo).

Two main services this module provides:

1. ``KNOWN_WORKFLOWS`` — a static dict keyed by workflow UUID that captures
   the expected inputs and outputs for every shared workflow.  This lets
   ``create_call_workflow_node`` auto-populate schemas without the agent
   having to look up the target workflow files at runtime.

2. Discovery helpers — ``discover_workflow_in_repo`` / ``get_workflow_inputs_schema``
   / ``get_workflow_output_schema`` fall back to reading the actual workflow
   files when the requested workflow ID is not in the registry.

The entries below use placeholder workflow IDs (``EXAMPLE_WF_*``). Replace them
with the IDs of the shared workflows in your own BuildShip project.
"""

import json
import os
from typing import Any

# ---------------------------------------------------------------------------
# Static registry of common reusable workflows
# ---------------------------------------------------------------------------

KNOWN_WORKFLOWS: dict[str, dict[str, Any]] = {
    # ------------------------------------------------------------------
    # Request M2M Token — obtains a machine-to-machine JWT access token
    # ------------------------------------------------------------------
    "EXAMPLE_WF_REQUEST_M2M_TOKEN": {
        "name": "Request M2M Token",
        "description": (
            "Requests a machine-to-machine access token from the identity service. "
            "Returns access_token on success."
        ),
        "inputs": {
            "scope": {
                "type": "string",
                "sensitive": False,
                "required": True,
                "description": "OAuth2 scope(s) for the token, e.g. 'users:read'",
            },
        },
        "outputs": {
            "access_token": {
                "type": "string",
                "description": "The JWT access token — access as ctx?.['root']?.['<node_id>']?.access_token",
            },
            "is_success": {
                "type": "boolean",
                "description": "True when the token was obtained successfully",
            },
            "error": {
                "type": "string",
                "description": "Error message; empty string on success",
            },
        },
    },
    # ------------------------------------------------------------------
    # Validate M2M Token — verifies a JWT against allowed scopes
    # ------------------------------------------------------------------
    "EXAMPLE_WF_VALIDATE_M2M_TOKEN": {
        "name": "Validate M2M Token",
        "description": "Validates an M2M token against a list of allowed scopes.",
        "inputs": {
            "token": {
                "type": "string",
                "sensitive": True,
                "required": True,
                "description": "The M2M JWT token to validate (from Authorization header)",
            },
            "allowed_scopes": {
                "type": "array",
                "sensitive": False,
                "required": False,
                "description": "Array of allowed scope strings",
            },
        },
        "outputs": {
            "is_valid_token": {
                "type": "boolean",
                "description": "True when the token is valid and has the required scope",
            },
            "error": {
                "type": "string",
                "description": "Error message; empty string on success",
            },
        },
    },
    # ------------------------------------------------------------------
    # Extract Headers — pulls auth headers from the trigger inputs
    # ------------------------------------------------------------------
    "EXAMPLE_WF_EXTRACT_HEADERS": {
        "name": "Extract Headers",
        "description": "Extracts authentication headers (Authorization, API key) from the request.",
        "inputs": {},
        "outputs": {
            "authorization": {
                "type": "string",
                "description": "The raw Authorization header value",
            },
            "api_key": {
                "type": "string",
                "description": "The X-API-Key header value",
            },
        },
    },
    # ------------------------------------------------------------------
    # Get User Status — checks whether an account is active
    # ------------------------------------------------------------------
    "EXAMPLE_WF_GET_USER_STATUS": {
        "name": "Get User Status",
        "description": "Retrieves whether an account is active and which plan it is on.",
        "inputs": {
            "account_id": {
                "type": "string",
                "sensitive": False,
                "required": True,
                "description": "The account UUID to check status for",
            },
        },
        "outputs": {
            "is_active": {
                "type": "boolean",
                "description": "True when the account is active",
            },
            "account_status": {
                "type": "string",
                "description": "Account status string (e.g. 'active', 'paused', 'closed')",
            },
            "error": {
                "type": "string",
                "description": "Error message; empty string on success",
            },
        },
    },
    # ------------------------------------------------------------------
    # Get Quantity Limits — retrieves quantity limits per item
    # ------------------------------------------------------------------
    "EXAMPLE_WF_GET_QUANTITY_LIMITS": {
        "name": "Get Quantity Limits",
        "description": "Retrieves the minimum and maximum quantity for an item.",
        "inputs": {
            "sku": {
                "type": "string",
                "sensitive": False,
                "required": True,
                "description": "The item code (e.g. 'item-1')",
            },
        },
        "outputs": {
            "min_quantity": {
                "type": "number",
                "description": "Minimum allowed quantity for this item",
            },
            "max_quantity": {
                "type": "number",
                "description": "Maximum allowed quantity for this item",
            },
            "error": {
                "type": "string",
                "description": "Error message; empty string on success",
            },
        },
    },
}


# ---------------------------------------------------------------------------
# Helper: convert registry output dict → BuildShip output node format
# ---------------------------------------------------------------------------


def _registry_outputs_to_buildship(outputs: dict[str, Any]) -> dict[str, Any]:
    """Convert a registry outputs dict into a BuildShip-compatible output object.

    Converts ``{field_name: {type, description}}`` mapping into the format
    suitable for a call-workflow node definition.

    Args:
        outputs: Mapping of field name to output definition dict containing
            ``"type"`` and ``"description"`` keys.

    Returns:
        BuildShip-compatible output object dict with ``"type"``,
        ``"buildship"``, and ``"properties"`` keys.

    """
    properties: dict[str, Any] = {}
    for idx, (field_name, field_def) in enumerate(outputs.items()):
        properties[field_name] = {
            "title": field_name,
            "type": field_def.get("type", "string"),
            "description": field_def.get("description", ""),
            "buildship": {"index": idx},
        }
    return {
        "type": "object",
        "buildship": {},
        "properties": properties,
    }


def _registry_inputs_to_schema(inputs: dict[str, Any]) -> dict[str, Any]:
    """Convert a registry inputs dict into the inputs_schema format.

    Converts ``{field_name: {type, sensitive, …}}`` mapping into the format
    expected by ``create_call_workflow_node``.

    Args:
        inputs: Mapping of field name to input definition dict containing
            optional ``"type"``, ``"sensitive"``, ``"required"``, and
            ``"description"`` keys.

    Returns:
        Dict mapping each field name to a normalised input schema dict with
        ``"type"``, ``"sensitive"``, ``"required"``, and ``"description"``
        keys.

    """
    return {
        field_name: {
            "type": field_def.get("type", "string"),
            "sensitive": field_def.get("sensitive", False),
            "required": field_def.get("required", True),
            "description": field_def.get("description", ""),
        }
        for field_name, field_def in inputs.items()
    }


# ---------------------------------------------------------------------------
# Discovery: find a workflow by ID inside a cloned repo
# ---------------------------------------------------------------------------


def discover_workflow_in_repo(repo_path: str, workflow_id: str) -> str | None:
    """Scan repo_path/workflows/ for a directory matching the given workflow_id.

    Searches each subdirectory's ``meta.json`` for a matching ``"id"`` or
    ``"workflowId"`` field. Also checks the ``flow-id-to-label`` mapping as a
    fallback.

    Args:
        repo_path: Absolute path to the cloned repository root.
        workflow_id: The workflow ID string to search for.

    Returns:
        Absolute path to the matching workflow directory, or ``None`` when the
        workflow cannot be found.

    """
    workflows_dir = os.path.join(repo_path, "workflows")
    if not os.path.isdir(workflows_dir):
        return None

    for entry in os.scandir(workflows_dir):
        if not entry.is_dir():
            continue
        meta_path = os.path.join(entry.path, "meta.json")
        if not os.path.isfile(meta_path):
            continue
        try:
            with open(meta_path) as f:
                meta = json.load(f)
            if meta.get("id") == workflow_id or meta.get("workflowId") == workflow_id:
                return entry.path
        except (json.JSONDecodeError, OSError):
            continue

    # Also check flow-id-to-label mapping if present
    flow_label_dir = os.path.join(repo_path, "flow-id-to-label")
    if os.path.isdir(flow_label_dir):
        label_file = os.path.join(flow_label_dir, f"{workflow_id}.txt")
        if os.path.isfile(label_file):
            with open(label_file) as f:
                folder_name = f.read().strip()
            candidate = os.path.join(workflows_dir, folder_name)
            if os.path.isdir(candidate):
                return candidate

    return None


def _read_workflow_inputs_from_files(workflow_dir: str) -> dict[str, Any] | None:
    """Read inputs.json from a workflow directory and convert it to inputs_schema format.

    Converts to the ``inputs_schema`` format used by
    ``create_call_workflow_node``. The ``headers`` field is always skipped as
    it is a trigger-level concern, not a call-workflow input.

    Args:
        workflow_dir: Absolute path to the workflow directory containing
            ``inputs.json``.

    Returns:
        Mapping of field name to input schema dict on success, ``None`` if the
        file is absent, unreadable, or contains no usable fields.

    """
    inputs_path = os.path.join(workflow_dir, "inputs.json")
    if not os.path.isfile(inputs_path):
        return None
    try:
        with open(inputs_path) as f:
            raw = json.load(f)
        properties = raw.get("properties", {})
        schema: dict[str, Any] = {}
        for field_name, field_def in properties.items():
            if field_name == "headers":
                continue  # Skip headers — they are trigger-level, not call-workflow inputs
            schema[field_name] = {
                "type": field_def.get("type", "string"),
                "sensitive": field_def.get("buildship", {}).get("sensitive", False),
                "required": True,
                "description": field_def.get("description", ""),
            }
        return schema if schema else None
    except (json.JSONDecodeError, OSError):
        return None


def _read_workflow_output_from_files(workflow_dir: str) -> dict[str, Any] | None:
    """Find the output schema for a workflow from its files.

    First checks the workflow-level ``output.json``, then traverses
    ``nodes.json`` to find the first ``output``-type node and reads its
    ``output.json``.

    Args:
        workflow_dir: Absolute path to the workflow directory.

    Returns:
        BuildShip output object dict (with ``"properties"`` key) on success,
        or ``None`` if nothing useful is found.

    """
    # Try workflow-level output.json first
    output_path = os.path.join(workflow_dir, "output.json")
    if os.path.isfile(output_path):
        try:
            with open(output_path) as f:
                data = json.load(f)
            if data.get("properties"):
                return data
        except (json.JSONDecodeError, OSError):
            pass

    # Walk nodes to find an output-type node's output.json
    nodes_path = os.path.join(workflow_dir, "nodes.json")
    if not os.path.isfile(nodes_path):
        return None
    try:
        with open(nodes_path) as f:
            nodes = json.load(f)
    except (json.JSONDecodeError, OSError):
        return None

    output_node_id = _find_output_node_id(nodes)
    if not output_node_id:
        return None

    node_output_path = os.path.join(
        workflow_dir, "nodes", output_node_id, "output.json"
    )
    if os.path.isfile(node_output_path):
        try:
            with open(node_output_path) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass

    return None


def _find_output_node_id(nodes: list[Any]) -> str | None:
    """Recursively find the first output-type node ID in a nodes tree.

    Args:
        nodes: The root nodes list to search, including nested ``then``/``else``
            and parallel ``nodes`` structures.

    Returns:
        The node ID string of the first ``"output"``-type node found, or
        ``None`` if no output node exists in the tree.

    """
    for node in nodes:
        if not isinstance(node, dict):
            continue
        if node.get("type") == "output":
            return node.get("id")
        for side in ("then", "else"):
            if isinstance(node.get(side), list):
                result = _find_output_node_id(node[side])
                if result:
                    return result
        if isinstance(node.get("nodes"), dict):
            for path_nodes in node["nodes"].values():
                if isinstance(path_nodes, list):
                    result = _find_output_node_id(path_nodes)
                    if result:
                        return result
    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def get_workflow_registry_entry(workflow_id: str) -> dict[str, Any] | None:
    """Return the full registry entry for a known workflow ID, or None.

    Args:
        workflow_id: The workflow ID to look up in ``KNOWN_WORKFLOWS``.

    Returns:
        The full registry entry dict for the workflow, or ``None`` when the ID
        is not found in the registry.

    """
    return KNOWN_WORKFLOWS.get(workflow_id)


def get_workflow_inputs_schema(
    workflow_id: str,
    repo_path: str | None = None,
) -> dict[str, Any] | None:
    """Return the inputs_schema for a workflow.

    Resolution order:
      1. ``KNOWN_WORKFLOWS`` registry (fastest, no I/O)
      2. Actual workflow files in ``repo_path`` (if provided)

    Args:
        workflow_id: The workflow ID to look up.
        repo_path: Optional absolute path to the cloned repository used for
            file-based discovery when the workflow is not in the registry.

    Returns:
        The ``inputs_schema`` dict mapping field names to schema objects, or
        ``None`` when the workflow is unknown and ``repo_path`` is not given
        (or when discovery fails).

    """
    entry = KNOWN_WORKFLOWS.get(workflow_id)
    if entry:
        return _registry_inputs_to_schema(entry["inputs"])

    if repo_path:
        workflow_dir = discover_workflow_in_repo(repo_path, workflow_id)
        if workflow_dir:
            return _read_workflow_inputs_from_files(workflow_dir)

    return None


def get_workflow_output_schema(
    workflow_id: str,
    repo_path: str | None = None,
) -> dict[str, Any]:
    """Return a BuildShip-compatible output object for a workflow.

    Resolution order:
      1. ``KNOWN_WORKFLOWS`` registry
      2. Actual workflow files in ``repo_path``

    Returns the generic fallback ``{"type":"object","buildship":{}, "properties":{"output":{…}}}``
    when no schema can be determined.

    Args:
        workflow_id: The workflow ID to look up.
        repo_path: Optional absolute path to the cloned repository used for
            file-based discovery when the workflow is not in the registry.

    Returns:
        BuildShip-compatible output object dict. Falls back to a generic
        ``{"type": "object", "buildship": {}, "properties": {"output": {…}}}``
        when no schema is found.

    """
    entry = KNOWN_WORKFLOWS.get(workflow_id)
    if entry and entry.get("outputs"):
        return _registry_outputs_to_buildship(entry["outputs"])

    if repo_path:
        workflow_dir = discover_workflow_in_repo(repo_path, workflow_id)
        if workflow_dir:
            output = _read_workflow_output_from_files(workflow_dir)
            if output:
                return output

    # Generic fallback
    return {
        "type": "object",
        "buildship": {},
        "properties": {
            "output": {"title": "Output", "buildship": {"index": 0}},
        },
    }


def validate_inputs_against_registry(
    workflow_id: str,
    provided_inputs: dict[str, Any],
    repo_path: str | None = None,
) -> list[str]:
    """Validate that provided_inputs matches the expected inputs for the given workflow.

    Args:
        workflow_id: The workflow ID whose input schema to validate against.
        provided_inputs: The actual inputs dict supplied by the caller.
        repo_path: Optional absolute path to the cloned repository used for
            file-based schema discovery when the workflow is not in the
            registry.

    Returns:
        List of warning strings (empty list = no issues found). Each warning
        describes either an unexpected key provided by the caller or a required
        key missing from ``provided_inputs``. Returns an empty list when no
        schema is available for validation.

    """
    expected = get_workflow_inputs_schema(workflow_id, repo_path)
    if not expected:
        return []  # Cannot validate — no schema available

    warnings: list[str] = []
    expected_keys = set(expected.keys())
    provided_keys = set(provided_inputs.keys())

    for extra in provided_keys - expected_keys:
        warnings.append(
            f"Unexpected input '{extra}' — workflow {workflow_id} does not accept this field. "
            f"Expected fields: {sorted(expected_keys)}"
        )
    for missing in expected_keys - provided_keys:
        if expected[missing].get("required", True):
            warnings.append(
                f"Required input '{missing}' is missing for workflow {workflow_id}."
            )

    return warnings
