"""JSON optimizer for BuildShip workflow files to make them more token efficient."""

import json
import re


def preprocess_wrapped_nodes(data: dict | list) -> dict | list:
    """Preprocess and unwrap nodes if they use the wrapped format.

    Some workflows store nodes in a flat list with path information:
    [{"node": {...}, "path": [0]}, {"node": {...}, "path": [0, "then", 0]}, ...]

    This function detects this format and reconstructs the hierarchical structure.

    Args:
        data: Raw workflow data (dict or list)

    Returns:
        Preprocessed data with proper hierarchy if wrapped format detected

    """
    if not isinstance(data, list) or len(data) == 0:
        return data

    # Check if first element has 'node' wrapper with 'path'
    first_item = data[0]
    if not (
        isinstance(first_item, dict) and "node" in first_item and "path" in first_item
    ):
        return data

    # This is a wrapped format - reconstruct the hierarchy
    # Step 1: Extract nodes with their paths
    nodes_with_paths = []
    for item in data:
        if isinstance(item, dict) and "node" in item and "path" in item:
            nodes_with_paths.append({"node": item["node"].copy(), "path": item["path"]})

    # Step 2: Build the tree structure
    # Start with top-level nodes (path length == 1)
    root_nodes = []

    for item in nodes_with_paths:
        path = item["path"]
        node = item["node"]

        if len(path) == 1:
            # Top-level node
            root_nodes.append(node)
        else:
            # Nested node - find its parent and insert it
            # Determine parent path and position
            if len(path) >= 3 and path[-3] == "parallel":
                # Special case: path like [..., 'parallel', 'branch_id', index]
                parent_path = path[:-3]  # Remove parallel, branch_id, and index
                parent_key = "parallel"
                branch_id = path[-2]  # e.g., '08g48n'
                child_index = path[-1]  # Position in branch list
            else:
                # Normal case: path like [..., 'then', index]
                parent_path = path[:-2]  # Remove last two elements
                parent_key = (
                    path[-2] if len(path) >= 2 else None
                )  # e.g., "then", "else"
                branch_id = None
                child_index = path[-1] if len(path) >= 1 else 0

            # Find the parent node
            if len(parent_path) == 0:
                # Parent is a root node
                parent_index = path[0]
                if parent_index < len(root_nodes):
                    parent = root_nodes[parent_index]
                else:
                    continue
            else:
                # Navigate through the tree to find parent
                parent = None
                for root_item in nodes_with_paths:
                    if root_item["path"] == parent_path:
                        parent = root_item["node"]
                        break
                if parent is None:
                    continue

            # Insert node into parent's structure
            if isinstance(parent_key, str):
                # Initialize parent structure if needed
                if parent_key not in parent:
                    if parent_key in ["then", "else"]:
                        parent[parent_key] = []
                    elif parent_key == "nodes":
                        parent[parent_key] = (
                            {} if parent.get("type") == "parallel" else []
                        )
                    elif parent_key == "parallel":
                        parent[parent_key] = {}

                if parent_key == "parallel" and branch_id is not None:
                    # Handle parallel branches with branch IDs
                    if branch_id not in parent[parent_key]:
                        parent[parent_key][branch_id] = []
                    # Extend list to accommodate the index
                    while len(parent[parent_key][branch_id]) <= child_index:
                        parent[parent_key][branch_id].append(None)
                    parent[parent_key][branch_id][child_index] = node
                elif isinstance(parent[parent_key], list):
                    # Normal list structure (then/else branches)
                    while len(parent[parent_key]) <= child_index:
                        parent[parent_key].append(None)
                    parent[parent_key][child_index] = node
                elif isinstance(parent[parent_key], dict) and branch_id:
                    # For nodes dict structures with branch IDs
                    if branch_id not in parent[parent_key]:
                        parent[parent_key][branch_id] = []
                    while len(parent[parent_key][branch_id]) <= child_index:
                        parent[parent_key][branch_id].append(None)
                    parent[parent_key][branch_id][child_index] = node

    # Remove any None placeholders
    def clean_tree(node):
        """Remove None values from lists."""
        if isinstance(node, dict):
            for key in ["then", "else"]:
                if key in node and isinstance(node[key], list):
                    node[key] = [n for n in node[key] if n is not None]
                    # Recursively clean children
                    for child in node[key]:
                        if isinstance(child, dict):
                            clean_tree(child)
            if "nodes" in node:
                if isinstance(node["nodes"], dict):
                    for branch_nodes in node["nodes"].values():
                        if isinstance(branch_nodes, list):
                            for child in branch_nodes:
                                if isinstance(child, dict):
                                    clean_tree(child)
                elif isinstance(node["nodes"], list):
                    node["nodes"] = [n for n in node["nodes"] if n is not None]
                    for child in node["nodes"]:
                        if isinstance(child, dict):
                            clean_tree(child)
        return node

    for root in root_nodes:
        if isinstance(root, dict):
            clean_tree(root)

    return root_nodes


def optimize_buildship_json(file_path: str | dict | list) -> str:
    """Optimise BuildShip workflow JSON files to be more token efficient.

    This function can accept either a file path or parsed JSON data.

    Args:
        file_path: Path to the BuildShip workflow JSON file, or parsed JSON data (dict/list)

    Returns:
        Optimized string representation of the workflow

    """
    # If it's a string, treat it as a file path
    if isinstance(file_path, str):
        with open(file_path, encoding="utf-8") as f:
            data = json.load(f)
    else:
        # It's already parsed data
        data = file_path

    # Preprocess to handle wrapped node format
    data = preprocess_wrapped_nodes(data)
    return optimize_buildship_data(data)


def _extract_script_purpose(script: str) -> str:
    """Extract purpose/functionality from script code.

    Args:
        script: Script code string

    Returns:
        Summary of what the script does

    """
    if not script:
        return ""

    purpose_parts = []

    # Extract function name
    func_match = re.search(r"export\s+default\s+(?:async\s+)?function\s+(\w+)", script)
    if func_match:
        purpose_parts.append(f"Function: {func_match.group(1)}")

    # Extract comments that explain purpose
    comment_lines = []
    for line in script.split("\n"):
        stripped = line.strip()
        # Look for meaningful comments (not just //)
        if stripped.startswith("//") and len(stripped) > 3:
            comment = stripped[2:].strip()
            # Skip common patterns
            if not any(
                skip in comment.lower() for skip in ["log", "todo", "fixme", "note"]
            ):
                comment_lines.append(comment)
                if len(comment_lines) >= 2:
                    break

    if comment_lines:
        purpose_parts.append("Purpose: " + " ".join(comment_lines[:2]))

    # Extract return value type/purpose
    return_match = re.search(
        r"return\s+(\{[^}]*\}|\[[^\]]*\]|[\w.]+)", script, re.DOTALL
    )
    if return_match:
        return_val = return_match.group(1).strip()[:50]
        if return_val:
            purpose_parts.append(f"Returns: {return_val}")

    return " | ".join(purpose_parts) if purpose_parts else ""


def _get_node_purpose(node: dict) -> str:
    """Get a clear explanation of what this node does.

    Args:
        node: Node dictionary

    Returns:
        String explaining what the node does

    """
    node_type = node.get("type", "unknown")
    node_name = node.get("name", node.get("label", ""))

    purpose_parts = []

    # For script nodes, extract purpose from code
    if node_type == "script":
        script = node.get("script", "")
        script_purpose = _extract_script_purpose(script)
        if script_purpose:
            purpose_parts.append(script_purpose)
        elif node_name:
            purpose_parts.append(f"Executes custom logic: {node_name}")
        else:
            purpose_parts.append("Executes custom JavaScript/TypeScript code")

    # For call-workflow nodes
    elif node_type == "call-workflow":
        workflow_id = node.get("workflowId", "")
        if node_name:
            purpose_parts.append(f"Calls workflow '{node_name}' (ID: {workflow_id})")
        else:
            purpose_parts.append(f"Calls external workflow (ID: {workflow_id})")

    # For branch nodes
    elif node_type == "branch":
        if node_name:
            purpose_parts.append(f"Conditional logic: {node_name}")
        else:
            purpose_parts.append("Conditional branching (if/else)")

    # For parallel nodes
    elif node_type == "parallel":
        purpose_parts.append("Executes multiple branches in parallel")

    # For output nodes
    elif node_type == "output":
        purpose_parts.append("Returns the workflow output/response")

    # For set-variable nodes
    elif node_type == "set-variable":
        var_name = (
            node.get("inputs", {})
            .get("properties", {})
            .get("name", {})
            .get("default", "")
        )
        if var_name:
            purpose_parts.append(f"Sets workflow variable: {var_name}")
        else:
            purpose_parts.append("Sets a workflow variable")

    # Use description if available
    description = node.get("description", "")
    if description and not purpose_parts:
        # Extract first meaningful sentence
        desc_clean = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", description)
        first_sentence = desc_clean.split(".")[0].strip()
        if first_sentence:
            purpose_parts.append(first_sentence[:100])

    return " | ".join(purpose_parts) if purpose_parts else "Performs workflow operation"


def _process_node(node: dict, node_index: int, indent_level: int = 0) -> list[str]:
    """Process a single node and return formatted output lines.

    Args:
        node: Node dictionary
        node_index: Index of the node (for display)
        indent_level: Indentation level for nested nodes

    Returns:
        List of formatted output lines

    """
    output = []
    indent = "  " * indent_level

    node_id = node.get("id", "unknown")
    node_type = node.get("type", "unknown")
    node_name = node.get("name", node.get("label", "Unnamed"))
    description = node.get("description", "")

    output.append(f"{indent}--- Node {node_index}: {node_name} ---")
    output.append(f"{indent}ID: {node_id}")
    output.append(f"{indent}Type: {node_type}")

    # What this node does - clear purpose explanation
    node_purpose = _get_node_purpose(node)
    if node_purpose:
        output.append(f"{indent}What this node does: {node_purpose}")

    # Node description - explains what the node does
    if description:
        # Clean up description - remove markdown links but keep text
        desc_lines = description.split("\n")
        cleaned_desc = []
        for line in desc_lines:
            # Remove markdown links but keep the text
            line = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", line)
            cleaned_desc.append(line.strip())
        if cleaned_desc:
            output.append(f"{indent}Description: {' '.join(cleaned_desc[:3])}")
            if len(cleaned_desc) > 3:
                output.append(
                    f"{indent}  ... ({len(cleaned_desc) - 3} more description lines)"
                )

        # Integration information
        integration = node.get("integrations", [])
        if integration:
            integration_name = (
                integration[0] if isinstance(integration, list) else integration
            )
            output.append(f"{indent}Integration: {integration_name}")

    # Branch node logic - explain condition and branches
    if node_type == "branch":
        condition = node.get("condition")
        if condition is not None:
            # Try to extract condition description
            if isinstance(condition, bool):
                output.append(f"{indent}Condition: {condition}")
            elif isinstance(condition, str):
                output.append(f"{indent}Condition: {condition[:100]}")
            else:
                output.append(f"{indent}Condition: {str(condition)[:100]}")

        then_nodes = node.get("then", [])
        else_nodes = node.get("else", [])
        if then_nodes:
            output.append(f"{indent}THEN branch ({len(then_nodes)} node(s)):")
            for idx, then_node in enumerate(then_nodes, 1):
                if isinstance(then_node, dict):
                    nested_output = _process_node(then_node, idx, indent_level + 1)
                    output.extend(nested_output)
                else:
                    output.append(f"{indent}  - Node ID: {then_node}")
        if else_nodes:
            output.append(f"{indent}ELSE branch ({len(else_nodes)} node(s)):")
            for idx, else_node in enumerate(else_nodes, 1):
                if isinstance(else_node, dict):
                    nested_output = _process_node(else_node, idx, indent_level + 1)
                    output.extend(nested_output)
                else:
                    output.append(f"{indent}  - Node ID: {else_node}")

    # Handle conditionSequences format (switch/conditional nodes)
    if "conditionSequences" in node:
        condition_sequences = node.get("conditionSequences", {})
        condition_order = node.get("conditionOrder", [])
        if condition_sequences:
            output.append(
                f"{indent}Conditional Sequences ({len(condition_sequences)} condition(s)):"
            )
            # Process in order if available
            sequences_to_process = (
                condition_order if condition_order else list(condition_sequences.keys())
            )
            for cond_id in sequences_to_process:
                if cond_id in condition_sequences:
                    seq_nodes = condition_sequences[cond_id]
                    if isinstance(seq_nodes, list):
                        output.append(
                            f"{indent}  Condition '{cond_id}' ({len(seq_nodes)} node(s)):"
                        )
                        for idx, seq_node in enumerate(seq_nodes, 1):
                            if isinstance(seq_node, dict):
                                nested_output = _process_node(
                                    seq_node, idx, indent_level + 2
                                )
                                output.extend(nested_output)
                            else:
                                output.append(f"{indent}    - Node ID: {seq_node}")

    # Parallel node - process nested parallel branches
    if node_type == "parallel":
        # Check if using "parallel" key (wrapped format) or "nodes" key (standard)
        parallel_data = node.get("parallel", node.get("nodes", {}))

        if parallel_data:
            if isinstance(parallel_data, dict):
                # Dict format with branch IDs
                output.append(
                    f"{indent}Parallel branches ({len(parallel_data)} branch(es)):"
                )
                for branch_id, branch_nodes in parallel_data.items():
                    if isinstance(branch_nodes, list):
                        output.append(
                            f"{indent}  Branch {branch_id} ({len(branch_nodes)} node(s)):"
                        )
                        for idx, branch_node in enumerate(branch_nodes, 1):
                            if isinstance(branch_node, dict):
                                nested_output = _process_node(
                                    branch_node, idx, indent_level + 2
                                )
                                output.extend(nested_output)
                            else:
                                output.append(f"{indent}    - Node ID: {branch_node}")
            elif isinstance(parallel_data, list):
                # List format (shouldn't happen after preprocessing, but handle it)
                output.append(f"{indent}Parallel nodes ({len(parallel_data)} node(s)):")
                for idx, branch_node in enumerate(parallel_data, 1):
                    if isinstance(branch_node, dict):
                        nested_output = _process_node(
                            branch_node, idx, indent_level + 1
                        )
                        output.extend(nested_output)
                    else:
                        output.append(f"{indent}  - Node ID: {branch_node}")

    # Workflow execution node
    if node_type == "call-workflow":
        workflow_id = node.get("workflowId", "")
        if workflow_id:
            output.append(f"{indent}Executes Workflow ID: {workflow_id}")

        # Script/Code content - show logic and explain what it does
        script = node.get("script", "")
        if script:
            # Extract purpose from script
            script_purpose = _extract_script_purpose(script)

        if script_purpose:
            output.append(f"{indent}Code Purpose: {script_purpose}")

            # Minify script - remove comments and extra whitespace
            script_lines = [
                line.strip()
                for line in script.split("\n")
                if line.strip() and not line.strip().startswith("//")
            ]
        if script_lines:
            output.append(f"{indent}Code Logic:")
            # Show more lines for better understanding
            max_lines = 30 if indent_level == 0 else 15
            # Show key parts: function signature, return statement, main logic
            key_lines = []
            for i, line in enumerate(script_lines[:max_lines]):
                # Prioritize function definitions, return statements, and important operations
                if any(
                    keyword in line
                    for keyword in [
                        "export",
                        "function",
                        "return",
                        "await",
                        "if",
                        "for",
                        "const",
                        "let",
                    ]
                ):
                    key_lines.append(line)
                elif i < 10:  # Always include first 10 lines
                    key_lines.append(line)

            if key_lines:
                output.append(f"{indent}  " + "\n  ".join(key_lines[:max_lines]))
            else:
                output.append(f"{indent}  " + "\n  ".join(script_lines[:max_lines]))

            if len(script_lines) > max_lines:
                output.append(
                    f"{indent}  ... ({len(script_lines) - max_lines} more lines)"
                )

        # Input configuration - explain what inputs the node expects
        inputs = node.get("inputs", {})
        if inputs and isinstance(inputs, dict):
            properties = inputs.get("properties", {})

        required = inputs.get("required", [])
        if properties:
            output.append(f"{indent}Inputs:")
            for prop_name, prop_def in list(properties.items())[
                :10
            ]:  # Limit to first 10
                prop_title = prop_def.get("title", prop_name)
                prop_desc = prop_def.get("description", "")
                prop_type = prop_def.get("type", "unknown")
                is_required = prop_name in required
                req_marker = " (required)" if is_required else ""
                if prop_desc:
                    # Clean markdown links
                    prop_desc = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", prop_desc)
                    output.append(
                        f"{indent}  - {prop_title} ({prop_type}){req_marker}: {prop_desc[:80]}"
                    )
                else:
                    output.append(f"{indent}  - {prop_title} ({prop_type}){req_marker}")
            if len(properties) > 10:
                output.append(
                    f"{indent}  ... ({len(properties) - 10} more input properties)"
                )

    # Output configuration - explain what the node produces
    output_schema = node.get("output", {})
    if output_schema:
        output_desc = output_schema.get("description", "")
        output_title = output_schema.get("title", "")
        if output_desc or output_title:
            output.append(f"{indent}Output:")
            if output_title:
                output.append(f"{indent}  Title: {output_title}")
            if output_desc:
                output_desc = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", output_desc)
                output.append(f"{indent}  Description: {output_desc[:150]}")
        output_props = output_schema.get("properties", {})
        if output_props:
            output.append(f"{indent}  Properties: {len(output_props)} field(s)")

    return output


def optimize_buildship_data(data: dict | list) -> str:
    """Optimise BuildShip workflow JSON data by optimizing metadata only.

    Keeps the full JSON structure intact (nodes, edges, nodeValues, etc.),
    only optimizes top-level metadata fields to reduce token usage and remove duplicates.

    Args:
        data: BuildShip workflow dictionary or nodes list

    Returns:
        JSON string with optimized metadata and full workflow structure (no duplicates)

    """
    # Create a deep copy to avoid modifying the original
    if isinstance(data, list):
        # nodes.json format - just a list of nodes, return as-is
        optimized_data = json.loads(json.dumps(data))
    elif isinstance(data, dict):
        # Full workflow format - keep all data, only optimize metadata
        optimized_data = json.loads(json.dumps(data))

        # Remove duplicate/redundant metadata fields to ensure no duplicate information:
        # - nodeIdToLabel: duplicate of node.label/name fields (nodes already have labels)
        # - hash, hashVersion: build/deployment metadata (not needed for workflow understanding)
        # - gitIntegrationVersion: version metadata (not needed)
        # - collectionPath: path metadata (not needed)
        # - syncableChangeAt: timestamp metadata (not needed for workflow understanding)
        redundant_metadata = {
            "nodeIdToLabel",  # Duplicate: nodes already have label/name
            "hash",  # Build metadata
            "hashVersion",  # Build metadata
            "gitIntegrationVersion",  # Version metadata
            "collectionPath",  # Path metadata
            "syncableChangeAt",  # Timestamp metadata
        }
        for key in redundant_metadata:
            optimized_data.pop(key, None)

        # Remove empty optional metadata fields to save tokens
        empty_fields = ["stickyNotes", "testExamples", "edges", "env"]
        for key in empty_fields:
            if not optimized_data.get(key):
                optimized_data.pop(key, None)
    else:
        # Fallback for unexpected types
        return json.dumps({"error": f"Unsupported data type: {type(data)}"})

    # Return as compact JSON string (no extra whitespace)
    return json.dumps(optimized_data, separators=(",", ":"), ensure_ascii=False)
