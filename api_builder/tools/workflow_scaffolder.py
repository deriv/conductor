"""Deterministic Workflow Scaffolder Tool.

This tool creates new BuildShip workflows by copying a reference workflow
and programmatically updating all IDs, names, and configurations.

NO LLM INVOLVEMENT - Pure deterministic Python operations.

Configuration is loaded from settings (environment variables or .env file).
The reference workflow is fetched from GitHub repository.
"""

import json
import os
import re
import shutil
import uuid
from typing import Any


class WorkflowScaffolder:
    """Deterministically creates workflow scaffolding from reference workflow."""

    def __init__(
        self,
        repo_path: str,
        reference_workflow_path: str,
    ) -> None:
        """Initialize scaffolder with repository paths.

        Args:
            repo_path: Local path to the cloned repository (e.g., "/tmp/your-api-repo")
            reference_workflow_path: Relative path to reference workflow within repo (e.g., "workflows/reference-workflow-qbkg")

        """
        self.repo_path = repo_path
        self.reference_workflow_path = os.path.join(repo_path, reference_workflow_path)
        self.target_base = os.path.join(repo_path, "workflows")

    def _verify_reference_workflow(self) -> tuple[bool, str]:
        """Verify the reference workflow exists locally.

        Returns:
            Tuple of (success, error_message)

        """
        # 1. Already exists locally — done
        if os.path.isdir(self.reference_workflow_path):
            return True, ""

        # 2. Auto-discover any workflow directory in workflows/
        workflows_dir = os.path.join(self.repo_path, "workflows")
        if os.path.isdir(workflows_dir):
            candidates = sorted(
                [
                    e
                    for e in os.listdir(workflows_dir)
                    if os.path.isdir(os.path.join(workflows_dir, e))
                ]
            )
            if candidates:
                self.reference_workflow_path = os.path.join(
                    workflows_dir, candidates[0]
                )
                return True, ""

        return False, (
            f"Reference workflow '{self.reference_workflow_path}' not found. "
            f"Ensure the repo was cloned successfully before calling "
            f"create_workflow_scaffolding."
        )

    def create_workflow_scaffolding(
        self,
        workflow_name: str,
        workflow_suffix: str,
        endpoint_path: str,
        http_method: str = "GET",
        workflow_description: str = "",
    ) -> dict[str, Any]:
        """Deterministically create a new workflow by copying and modifying reference.

        This function performs ZERO probabilistic operations. All modifications
        are pure string replacements and UUID generation.

        Args:
            workflow_name: Human-readable name (e.g., "Get User Profile")
            workflow_suffix: 4-char suffix for workflow ID (e.g., "ABCD")
            endpoint_path: API endpoint path (e.g., "/user-profile")
            http_method: HTTP method (GET, POST, PUT, DELETE, PATCH)
            workflow_description: Optional workflow description

        Returns:
            Dict with:
                - success: bool
                - workflow_path: str (path to new workflow)
                - workflow_id: str (new workflow ID)
                - node_mapping: dict (old UUID -> new UUID)
                - summary: str (human-readable summary)
                - error: str (if failed)

        Example:
            >>> scaffolder = WorkflowScaffolder()
            >>> result = scaffolder.create_workflow_scaffolding(
            ...     workflow_name="Get User Profile",
            ...     workflow_suffix="TEST",
            ...     endpoint_path="/user-profile",
            ...     http_method="GET",
            ... )
            >>> print(result["workflow_path"])
            '/path/to/workflows/get-user-profile-TEST'

        """
        try:
            # Step 1: Verify reference workflow exists
            success, error = self._verify_reference_workflow()
            if not success:
                return {"success": False, "error": error}

            # Step 2: Validate inputs
            validation_error = self._validate_inputs(
                workflow_name, workflow_suffix, endpoint_path, http_method
            )
            if validation_error:
                return {"success": False, "error": validation_error}

            # Step 3: Generate new workflow directory name
            workflow_dir_name = self._generate_workflow_dir_name(
                endpoint_path, workflow_suffix
            )
            target_path = os.path.join(self.target_base, workflow_dir_name)

            # Step 4: Check if target already exists
            if os.path.exists(target_path):
                return {
                    "success": False,
                    "error": f"Workflow directory already exists: {target_path}",
                }

            # Step 5: Copy reference workflow
            shutil.copytree(self.reference_workflow_path, target_path)

            # Step 6: Read reference workflow to extract all UUIDs
            old_node_ids = self._extract_all_node_ids(target_path)

            # Step 7: Generate new UUIDs for all nodes
            node_mapping = self._generate_uuid_mapping(old_node_ids)

            # Step 8: Generate new workflow ID
            new_workflow_id = self._generate_workflow_id(workflow_suffix)

            # Step 9: Update all workflow files deterministically
            # (includes _reset_to_clean_slate which returns trigger_id)
            self._update_workflow_files(
                target_path=target_path,
                workflow_name=workflow_name,
                workflow_id=new_workflow_id,
                endpoint_path=endpoint_path,
                http_method=http_method,
                workflow_description=workflow_description,
                node_mapping=node_mapping,
            )

            # Step 10: Re-read trigger_id from the cleaned schema.json
            schema_path = os.path.join(target_path, "schema.json")
            with open(schema_path) as f:
                schema = json.load(f)
            trigger_id = next(
                (
                    nid
                    for nid, vals in schema.get("nodeValues", {}).items()
                    if isinstance(vals, dict) and "config.path" in vals
                ),
                None,
            )

            # Step 11: Create flow-id-to-label mapping file (required by BuildShip discovery)
            flow_label_dir = os.path.join(self.repo_path, "flow-id-to-label")
            os.makedirs(flow_label_dir, exist_ok=True)
            flow_label_file = os.path.join(flow_label_dir, f"{new_workflow_id}.txt")
            with open(flow_label_file, "w") as f:
                f.write(workflow_dir_name)

            # Step 12: Auto-initialize inputs.json with the correct HTTP structure.
            # _reset_to_clean_slate set it to headers-only.  We now populate the
            # proper body/query skeleton so that ctx.root.inputs.body (and .query)
            # are always defined — even if the agent hasn't called
            # update_trigger_inputs yet.  The agent should still call
            # update_trigger_inputs with the actual field schemas afterward.
            from .workflow_utils.file_updaters import update_trigger_inputs as _uti

            _uti(target_path, http_method)

            # Step 14: Return success with details
            return {
                "success": True,
                "workflow_path": target_path,
                "workflow_id": new_workflow_id,
                "workflow_name": workflow_name,
                "endpoint_path": endpoint_path,
                "http_method": http_method,
                "trigger_id": trigger_id,
                "node_mapping": node_mapping,
                "flow_label_file": flow_label_file,
                "summary": self._generate_summary(
                    workflow_name,
                    target_path,
                    endpoint_path,
                    http_method,
                    len(node_mapping),
                ),
            }

        except Exception as e:
            return {"success": False, "error": f"Scaffolding failed: {str(e)}"}

    def _validate_inputs(
        self,
        workflow_name: str,
        workflow_suffix: str,
        endpoint_path: str,
        http_method: str,
    ) -> str | None:
        """Validate all scaffolding inputs.

        Args:
            workflow_name: Human-readable name for the workflow.
            workflow_suffix: Exactly 4 alphanumeric characters appended to the
                workflow directory name and ID.
            endpoint_path: API endpoint path; must start with ``/``.
            http_method: HTTP verb (GET, POST, PUT, DELETE, or PATCH).

        Returns:
            An error message string if any input is invalid, or ``None`` when
            all inputs pass validation.

        """
        if not workflow_name or not workflow_name.strip():
            return "workflow_name cannot be empty"

        if not workflow_suffix or len(workflow_suffix) != 4:
            return "workflow_suffix must be exactly 4 characters"

        if not re.match(r"^[A-Za-z0-9]{4}$", workflow_suffix):
            return "workflow_suffix must contain only alphanumeric characters"

        if not endpoint_path or not endpoint_path.startswith("/"):
            return "endpoint_path must start with /"

        if http_method.upper() not in ["GET", "POST", "PUT", "DELETE", "PATCH"]:
            return f"http_method must be one of: GET, POST, PUT, DELETE, PATCH (got: {http_method})"

        return None

    def _generate_workflow_dir_name(self, endpoint_path: str, suffix: str) -> str:
        """Generate workflow directory name from endpoint path and suffix.

        Example:
            /user-profile -> get-user-profile-ABCD
            /client/status -> get-client-status-ABCD

        Args:
            endpoint_path: API endpoint path (e.g. ``/user-profile``).
            suffix: 4-character alphanumeric suffix appended to the directory
                name.

        Returns:
            Lowercase hyphen-separated directory name string
            (e.g. ``"get-user-profile-abcd"``).

        """
        # Remove leading/trailing slashes
        path_clean = endpoint_path.strip("/")

        # Replace slashes with hyphens
        path_clean = path_clean.replace("/", "-")

        # Convert to lowercase
        path_clean = path_clean.lower()

        # Add method prefix (default: get)
        dir_name = f"get-{path_clean}-{suffix.lower()}"

        return dir_name

    def _extract_all_node_ids(self, workflow_path: str) -> list[str]:
        """Extract all node UUIDs from the workflow.

        Reads meta.json to get complete list of node IDs.

        Args:
            workflow_path: Absolute path to the workflow directory containing
                ``meta.json``.

        Returns:
            List of node UUID strings found in the ``nodeIdToLabel`` mapping.

        """
        meta_path = os.path.join(workflow_path, "meta.json")

        with open(meta_path) as f:
            meta = json.load(f)

        # Extract all node IDs from nodeIdToLabel mapping
        node_ids = list(meta.get("nodeIdToLabel", {}).keys())

        return node_ids

    def _generate_uuid_mapping(self, old_node_ids: list[str]) -> dict[str, str]:
        """Generate new UUIDs for all nodes.

        Args:
            old_node_ids: List of existing node UUID strings to be replaced.

        Returns:
            Dict mapping each old UUID to a freshly generated UUID
            (``{old_uuid: new_uuid}``).

        """
        mapping = {}

        for old_id in old_node_ids:
            new_id = str(uuid.uuid4())
            mapping[old_id] = new_id

        return mapping

    def _generate_workflow_id(self, suffix: str) -> str:
        """Generate new workflow ID.

        Format: Random alphanumeric string + suffix.
        Example: "6FDUbEaiSKkeqlj" + "ABCD" = "6FDUbEaiSKkeqljABCD".
        BuildShip uses base62-like IDs; this generates a similar format.

        Args:
            suffix: 4-character alphanumeric suffix to append to the random
                prefix.

        Returns:
            19-character workflow ID string (15 random chars + 4-char suffix).

        """
        # Generate random 15-character alphanumeric string
        chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
        import random

        random_part = "".join(random.choices(chars, k=15))  # nosec

        return f"{random_part}{suffix}"

    def _update_workflow_files(
        self,
        target_path: str,
        workflow_name: str,
        workflow_id: str,
        endpoint_path: str,
        http_method: str,
        workflow_description: str,
        node_mapping: dict[str, str],
    ) -> None:
        """Update all workflow files with new IDs and configurations.

        This is the core deterministic update function. It performs:
        1. UUID replacements (all files)
        2. Workflow ID/name updates (meta.json, schema.json)
        3. Endpoint path update (schema.json, triggers.json)
        4. HTTP method update (schema.json, triggers.json)

        Args:
            target_path: Absolute path to the scaffolded workflow directory.
            workflow_name: Human-readable name written into schema and meta
                files.
            workflow_id: Unique workflow ID string to assign.
            endpoint_path: API endpoint path (e.g. ``/v1/users``).
            http_method: HTTP verb (e.g. ``"GET"``).
            workflow_description: Optional description written into schema.json.
            node_mapping: Mapping of old node UUIDs to new node UUIDs used for
                text-replacement across all workflow files.

        Returns:
            None. All changes are written directly to disk.

        """
        # Step 1: Update schema.json
        self._update_schema_json(
            target_path,
            workflow_name,
            workflow_id,
            endpoint_path,
            http_method,
            workflow_description,
            node_mapping,
        )

        # Step 2: Update meta.json
        self._update_meta_json(target_path, workflow_name, node_mapping)

        # Step 3: Update triggers.json
        self._update_triggers_json(
            target_path, endpoint_path, http_method, node_mapping
        )

        # Step 4: Update nodes.json (UUID replacement only — reset happens in step 8)
        self._update_nodes_json(target_path, node_mapping)

        # Step 5: Update inputs.json (if needed)
        self._update_inputs_json(target_path, node_mapping)

        # Step 6: Update output.json (if needed)
        self._update_output_json(target_path, node_mapping)

        # Step 7: Update all script node files in nodes/ directory
        self._update_script_nodes(target_path, node_mapping)

        # Step 8: Reset to a clean slate — clear reference nodes so the agent
        # builds the proper nested branch structure from scratch.
        self._reset_to_clean_slate(target_path)

    def _update_schema_json(
        self,
        target_path: str,
        workflow_name: str,
        workflow_id: str,
        endpoint_path: str,
        http_method: str,
        workflow_description: str,
        node_mapping: dict[str, str],
    ) -> None:
        """Update schema.json with new workflow details and UUIDs.

        Args:
            target_path: Absolute path to the scaffolded workflow directory.
            workflow_name: Human-readable workflow name to write into schema.
            workflow_id: Unique workflow ID to assign.
            endpoint_path: API endpoint path to set on the trigger node.
            http_method: HTTP verb to set on the trigger node.
            workflow_description: Optional description to write into schema.
            node_mapping: Mapping of old node UUIDs to new UUIDs used for
                text-replacement inside the schema.

        Returns:
            None. Changes are written directly to ``schema.json`` on disk.

        """
        schema_path = os.path.join(target_path, "schema.json")

        with open(schema_path) as f:
            schema = json.load(f)

        # Update workflow metadata
        schema["id"] = workflow_id
        schema["name"] = workflow_name
        if workflow_description:
            schema["description"] = workflow_description

        # Convert schema to string for UUID replacement
        schema_str = json.dumps(schema, indent=2)

        # Replace all old UUIDs with new UUIDs
        for old_id, new_id in node_mapping.items():
            schema_str = schema_str.replace(old_id, new_id)

        # Parse back to dict
        schema = json.loads(schema_str)

        # Update endpoint path in trigger node values
        # Find trigger node (has config.path)
        for node_id, node_value in schema.get("nodeValues", {}).items():
            if "config.path" in node_value:
                node_value["config.path"] = endpoint_path
            if "config.method" in node_value:
                node_value["config.method"] = http_method.upper()

        # Write back
        with open(schema_path, "w") as f:
            json.dump(schema, f, indent=2)

    def _update_meta_json(
        self,
        target_path: str,
        workflow_name: str,
        node_mapping: dict[str, str],
    ) -> None:
        """Update meta.json with new node IDs.

        Args:
            target_path: Absolute path to the scaffolded workflow directory.
            workflow_name: Human-readable workflow name (currently unused in
                body but reserved for future metadata fields).
            node_mapping: Mapping of old node UUIDs to new UUIDs used to
                rebuild ``nodeIdToLabel``.

        Returns:
            None. Changes are written directly to ``meta.json`` on disk.

        """
        meta_path = os.path.join(target_path, "meta.json")

        with open(meta_path) as f:
            meta = json.load(f)

        # Update nodeIdToLabel mapping with new UUIDs
        new_node_id_to_label = {}
        for old_id, label in meta.get("nodeIdToLabel", {}).items():
            new_id = node_mapping.get(old_id, old_id)
            new_node_id_to_label[new_id] = label

        meta["nodeIdToLabel"] = new_node_id_to_label

        # Update hash (regenerate)
        # Note: We'll set a placeholder; BuildShip will regenerate on import
        meta["hash"] = "placeholder"

        # Write back
        with open(meta_path, "w") as f:
            json.dump(meta, f, indent=2)

    def _update_triggers_json(
        self,
        target_path: str,
        endpoint_path: str,
        http_method: str,
        node_mapping: dict[str, str],
    ) -> None:
        """Update triggers.json with new endpoint and UUIDs.

        Args:
            target_path: Absolute path to the scaffolded workflow directory.
            endpoint_path: API endpoint path to set on the first trigger.
            http_method: HTTP verb to set on the first trigger.
            node_mapping: Mapping of old node UUIDs to new UUIDs for
                text-replacement inside the triggers file.

        Returns:
            None. Changes are written directly to ``triggers.json`` on disk.

        """
        triggers_path = os.path.join(target_path, "triggers.json")

        with open(triggers_path) as f:
            content = f.read()

        # Replace UUIDs
        for old_id, new_id in node_mapping.items():
            content = content.replace(old_id, new_id)

        # Parse and update specific fields
        triggers = json.loads(content)

        # Update trigger configuration
        if triggers and len(triggers) > 0:
            trigger = triggers[0]

            # Update method
            if "config" in trigger and "properties" in trigger["config"]:
                if "method" in trigger["config"]["properties"]:
                    trigger["config"]["properties"]["method"]["default"] = (
                        http_method.upper()
                    )

            # Update path
            if "config" in trigger and "properties" in trigger["config"]:
                if "path" in trigger["config"]["properties"]:
                    trigger["config"]["properties"]["path"]["default"] = endpoint_path

        # Write back
        with open(triggers_path, "w") as f:
            json.dump(triggers, f, indent=2)

    def _update_nodes_json(
        self, target_path: str, node_mapping: dict[str, str]
    ) -> None:
        """Update nodes.json with new UUIDs.

        Args:
            target_path: Absolute path to the scaffolded workflow directory.
            node_mapping: Mapping of old node UUIDs to new UUIDs for
                text-replacement inside ``nodes.json``.

        Returns:
            None. Changes are written directly to ``nodes.json`` on disk.

        """
        nodes_path = os.path.join(target_path, "nodes.json")

        with open(nodes_path) as f:
            content = f.read()

        # Replace all UUIDs
        for old_id, new_id in node_mapping.items():
            content = content.replace(old_id, new_id)

        # Write back
        with open(nodes_path, "w") as f:
            f.write(content)

    def _update_inputs_json(
        self, target_path: str, node_mapping: dict[str, str]
    ) -> None:
        """Update inputs.json with new UUIDs if any references exist.

        Args:
            target_path: Absolute path to the scaffolded workflow directory.
            node_mapping: Mapping of old node UUIDs to new UUIDs for
                text-replacement inside ``inputs.json``.

        Returns:
            None. Changes are written directly to ``inputs.json`` on disk, or
            returns immediately if the file does not exist.

        """
        inputs_path = os.path.join(target_path, "inputs.json")

        if not os.path.exists(inputs_path):
            return

        with open(inputs_path) as f:
            content = f.read()

        # Replace all UUIDs
        for old_id, new_id in node_mapping.items():
            content = content.replace(old_id, new_id)

        # Write back
        with open(inputs_path, "w") as f:
            f.write(content)

    def _update_output_json(
        self, target_path: str, node_mapping: dict[str, str]
    ) -> None:
        """Update output.json with new UUIDs if any references exist.

        Args:
            target_path: Absolute path to the scaffolded workflow directory.
            node_mapping: Mapping of old node UUIDs to new UUIDs for
                text-replacement inside ``output.json``.

        Returns:
            None. Changes are written directly to ``output.json`` on disk, or
            returns immediately if the file does not exist.

        """
        output_path = os.path.join(target_path, "output.json")

        if not os.path.exists(output_path):
            return

        with open(output_path) as f:
            content = f.read()

        # Replace all UUIDs
        for old_id, new_id in node_mapping.items():
            content = content.replace(old_id, new_id)

        # Write back
        with open(output_path, "w") as f:
            f.write(content)

    def _reset_to_clean_slate(self, target_path: str) -> str | None:
        """Purge all reference workflow nodes so the agent builds a fresh structure.

        After UUID remapping this method resets:
          - ``nodes.json``  → empty array ``[]``
          - ``schema.json`` → only the trigger ``nodeValue`` (the one with
                              ``config.path``) is kept; all others are removed,
                              along with any stray top-level ``"nodes"`` array.
          - ``meta.json``   → only the trigger entry in ``nodeIdToLabel``
          - ``inputs.json`` → minimal clean base with only the ``headers``
                              property

        Args:
            target_path: Absolute path to the scaffolded workflow directory.

        Returns:
            The trigger node ID string when found, or ``None`` if no trigger
            node could be identified in ``schema.json``.

        """
        # ── 1. Identify the trigger node from schema.json ──────────────────
        schema_path = os.path.join(target_path, "schema.json")
        with open(schema_path) as f:
            schema = json.load(f)

        trigger_node_id: str | None = None
        trigger_node_values: dict[str, Any] | None = None
        for node_id, node_vals in schema.get("nodeValues", {}).items():
            if isinstance(node_vals, dict) and "config.path" in node_vals:
                trigger_node_id = node_id
                trigger_node_values = node_vals
                break

        # ── 2. Clean schema.json ────────────────────────────────────────────
        #  • Remove any stray top-level "nodes" array (wrong structure)
        #  • Keep only the trigger in nodeValues
        schema_clean = {k: v for k, v in schema.items() if k != "nodes"}
        schema_clean["nodeValues"] = {}
        if trigger_node_id and trigger_node_values:
            schema_clean["nodeValues"][trigger_node_id] = trigger_node_values

        with open(schema_path, "w") as f:
            json.dump(schema_clean, f, indent=2)

        # ── 3. Reset nodes.json to empty array ─────────────────────────────
        nodes_path = os.path.join(target_path, "nodes.json")
        with open(nodes_path, "w") as f:
            json.dump([], f, indent=2)

        # ── 4. Clean meta.json ──────────────────────────────────────────────
        meta_path = os.path.join(target_path, "meta.json")
        with open(meta_path) as f:
            meta = json.load(f)

        if trigger_node_id and "nodeIdToLabel" in meta:
            trigger_label = meta["nodeIdToLabel"].get(trigger_node_id, "Trigger")
            meta["nodeIdToLabel"] = {trigger_node_id: trigger_label}

        with open(meta_path, "w") as f:
            json.dump(meta, f, indent=2)

        # ── 5. Reset inputs.json to a clean, minimal base ───────────────────
        # The reference workflow's inputs.json content must not bleed into the new
        # workflow. After this reset, the agent MUST call update_trigger_inputs()
        # to populate body/query with the correct schema for the new endpoint.
        # We keep only the mandatory "headers" property that every trigger needs.
        inputs_path = os.path.join(target_path, "inputs.json")
        clean_inputs = {
            "properties": {
                "headers": {
                    "buildship": {"index": 0, "sensitive": True},
                    "default": {},
                    "properties": {},
                    "title": "headers",
                    "type": "object",
                }
            },
            "required": [],
            "type": "object",
        }
        with open(inputs_path, "w") as f:
            json.dump(clean_inputs, f, indent=2)

        return trigger_node_id

    def _update_script_nodes(
        self, target_path: str, node_mapping: dict[str, str]
    ) -> None:
        """Update all script node files in nodes/ directory.

        For each node folder in nodes/, update:
        - config.json
        - inputs.json
        - output.json
        - main.ts (TypeScript code might reference node IDs)

        Args:
            target_path: Absolute path to the scaffolded workflow directory.
            node_mapping: Mapping of old node UUIDs to new UUIDs for
                text-replacement inside each node file.

        Returns:
            None. Changes are written directly to each node file on disk.

        """
        nodes_dir = os.path.join(target_path, "nodes")

        if not os.path.exists(nodes_dir):
            return

        # Iterate through all node directories
        for node_folder in os.listdir(nodes_dir):
            node_path = os.path.join(nodes_dir, node_folder)

            if not os.path.isdir(node_path):
                continue

            # Update each file in the node directory
            for filename in ["config.json", "inputs.json", "output.json", "main.ts"]:
                file_path = os.path.join(node_path, filename)

                if not os.path.exists(file_path):
                    continue

                with open(file_path) as f:
                    content = f.read()

                # Replace all UUIDs
                for old_id, new_id in node_mapping.items():
                    content = content.replace(old_id, new_id)

                with open(file_path, "w") as f:
                    f.write(content)

    def _generate_summary(
        self,
        workflow_name: str,
        workflow_path: str,
        endpoint_path: str,
        http_method: str,
        node_count: int,
    ) -> str:
        """Generate human-readable summary of the scaffolding operation.

        Args:
            workflow_name: Human-readable name of the created workflow.
            workflow_path: Absolute path to the created workflow directory.
            endpoint_path: API endpoint path (e.g. ``/v1/users``).
            http_method: HTTP verb used for the endpoint (e.g. ``"GET"``).
            node_count: Number of nodes present in the scaffolded workflow.

        Returns:
            Multi-line string summarising the scaffolding result and listing
            recommended next steps for the developer.

        """
        return f"""
Workflow Scaffolding Created Successfully!

Workflow Name: {workflow_name}
Workflow Path: {workflow_path}
Endpoint: {http_method.upper()} {endpoint_path}
Nodes Created: {node_count}

Next Steps:
1. Review the scaffolded workflow structure
2. Modify node logic in script files (nodes/*/main.ts)
3. Update input/output schemas as needed
4. Test the workflow
5. Deploy to BuildShip

Note: All UUIDs have been regenerated. All structures are complete and ready for modification.
""".strip()


def create_workflow_scaffolding(
    repo_path: str,
    workflow_name: str,
    workflow_suffix: str,
    endpoint_path: str,
    http_method: str = "GET",
    workflow_description: str = "",
    reference_workflow_path: str = "workflows/reference-workflow-qbkg",
) -> dict[str, Any]:
    """Tool function for agent to create workflow scaffolding.

    This is a pure deterministic function - NO LLM involvement!

    IMPORTANT: The agent must first clone the repository using the clone_repository tool,
    then pass the cloned repo path to this function.

    Args:
        repo_path: Path to the cloned repository (from clone_repository tool)
        workflow_name: Human-readable name (e.g., "Get User Profile")
        workflow_suffix: 4-char suffix for workflow ID (e.g., "TEST")
        endpoint_path: API endpoint path (e.g., "/user-profile")
        http_method: HTTP method (default: "GET")
        workflow_description: Optional description
        reference_workflow_path: Relative path to reference workflow within the repo
            (default: "workflows/reference-workflow-qbkg")

    Returns:
        Dict with success status and details

    Example Usage in Agent:
        # Step 1: Clone the repository (uses agent's GitHub auth)
        from api_builder.tools.github import clone_repository
        repo_path = clone_repository("https://github.com/your-org/your-api-repo.git")

        # Step 2: Create scaffolding from the cloned repo
        result = create_workflow_scaffolding(
            repo_path=repo_path,
            workflow_name="Get User Profile",
            workflow_suffix="TEST",
            endpoint_path="/user-profile",
            http_method="GET",
            workflow_description="Fetches user profile data"
        )

        if result['success']:
            print(f"✅ Scaffolding created: {result['workflow_path']}")
            print(f"📊 Summary: {result['summary']}")
        else:
            print(f"❌ Error: {result['error']}")

    """
    # Create scaffolder with the cloned repository path
    scaffolder = WorkflowScaffolder(
        repo_path=repo_path,
        reference_workflow_path=reference_workflow_path,
    )

    return scaffolder.create_workflow_scaffolding(
        workflow_name=workflow_name,
        workflow_suffix=workflow_suffix,
        endpoint_path=endpoint_path,
        http_method=http_method,
        workflow_description=workflow_description,
    )


if __name__ == "__main__":
    # Example usage for testing
    # Note: You must first clone the repository manually or use clone_repository tool
    # Example:
    #   from api_builder.tools.github import clone_repository
    #   repo_path = clone_repository("git@github.com:your-org/your-api-repo.git")

    # For testing, assume repo is already cloned at:
    test_repo_path = (
        "/tmp/your-api-repo"  # Change this to your cloned repo path # nosec
    )

    result = create_workflow_scaffolding(
        repo_path=test_repo_path,
        workflow_name="Test Workflow",
        workflow_suffix="TEST",
        endpoint_path="/test-endpoint",
        http_method="GET",
        workflow_description="This is a test workflow",
    )
