"""Utility to analyze and show diffs between release versions."""

import json
from difflib import unified_diff
from typing import Any

from src.tools.go_rules_client.client import GoRulesClient
from src.tools.go_rules_client.models import ReleaseFile


def format_diff_as_string(diff_result: dict[str, Any]) -> str:
    """Format diff result as a clean string for AI agent output.

    Args:
        diff_result: The result from get_release_diff()

    Returns:
        Formatted string with git-style unified diff output

    """
    lines = []

    # Header
    lines.append(
        f"Comparing v{diff_result['release_info']['target_version']} vs v{diff_result['release_info']['compare_version']}"
    )
    lines.append("=" * 80)

    # Summary
    summary = diff_result["summary"]
    lines.append(
        f"\nSummary: {summary['added']} added, {summary['modified']} modified, {summary['removed']} removed"
    )

    # Added files
    if diff_result["added_files"]:
        lines.append(f"\n{'=' * 80}")
        lines.append("ADDED FILES")
        lines.append("=" * 80)
        for file in diff_result["added_files"]:
            lines.append(f"  + {file['path']}")

    # Removed files
    if diff_result["removed_files"]:
        lines.append(f"\n{'=' * 80}")
        lines.append("REMOVED FILES")
        lines.append("=" * 80)
        for file in diff_result["removed_files"]:
            lines.append(f"  - {file['path']}")

    # Modified files with unified diffs
    if diff_result["modified_files"]:
        lines.append(f"\n{'=' * 80}")
        lines.append("MODIFIED FILES (Unified Diff)")
        lines.append("=" * 80)

        for file in diff_result["modified_files"]:
            lines.append(f"\n{'-' * 80}")
            lines.append(f"File: {file['path']}")
            lines.append("-" * 80)

            if file.get("error"):
                lines.append(f"  Error: {file['error']}")
                continue

            if file.get("unified_diff"):
                for line in file["unified_diff"]:
                    lines.append(line)
            else:
                lines.append("  (No diff available)")

            lines.append("")

    return "\n".join(lines)


def get_value_display(value: Any, max_length: int = 150) -> str:
    """Get a displayable string for a value."""
    if isinstance(value, str):
        if len(value) > max_length:
            return f'"{value[:max_length]}..."'
        return f'"{value}"'
    elif isinstance(value, int | float | bool | type(None)):
        return str(value)
    elif isinstance(value, list):
        return f"[{len(value)} items]"
    elif isinstance(value, dict):
        return f"{{{len(value)} keys}}"
    else:
        s = str(value)
        if len(s) > max_length:
            return s[:max_length] + "..."
        return s


def compare_lists(old_list: list, new_list: list, path: str) -> list[str]:
    """Compare two lists and return differences."""
    differences = []

    if len(old_list) != len(new_list):
        differences.append(
            f"  ~ LIST SIZE: {path} changed from {len(old_list)} to {len(new_list)} items"
        )

    min_len = min(len(old_list), len(new_list))

    for i in range(min_len):
        item_path = f"{path}[{i}]"
        old_item = old_list[i]
        new_item = new_list[i]

        if old_item != new_item:
            if isinstance(old_item, dict) and isinstance(new_item, dict):
                differences.extend(compare_dicts(old_item, new_item, item_path))
            elif isinstance(old_item, list) and isinstance(new_item, list):
                differences.extend(compare_lists(old_item, new_item, item_path))
            else:
                differences.append(f"  ~ CHANGED: {item_path}")
                differences.append(f"      OLD: {get_value_display(old_item)}")
                differences.append(f"      NEW: {get_value_display(new_item)}")

    if len(new_list) > len(old_list):
        for i in range(len(old_list), len(new_list)):
            differences.append(
                f"  + ADDED: {path}[{i}] = {get_value_display(new_list[i])}"
            )

    if len(old_list) > len(new_list):
        for i in range(len(new_list), len(old_list)):
            differences.append(f"  - REMOVED: {path}[{i}]")

    return differences


def compare_dicts(old_dict: dict, new_dict: dict, path: str = "") -> list[str]:
    """Compare two dictionaries recursively and return detailed differences."""
    differences = []

    added_keys = set(new_dict.keys()) - set(old_dict.keys())
    for key in sorted(added_keys):
        key_path = f"{path}.{key}" if path else key
        value_display = get_value_display(new_dict[key])
        differences.append(f"  + ADDED: {key_path} = {value_display}")

    removed_keys = set(old_dict.keys()) - set(new_dict.keys())
    for key in sorted(removed_keys):
        key_path = f"{path}.{key}" if path else key
        value_display = get_value_display(old_dict[key])
        differences.append(f"  - REMOVED: {key_path} (was: {value_display})")

    common_keys = set(old_dict.keys()) & set(new_dict.keys())
    for key in sorted(common_keys):
        key_path = f"{path}.{key}" if path else key
        old_val = old_dict[key]
        new_val = new_dict[key]

        if old_val != new_val:
            if isinstance(old_val, dict) and isinstance(new_val, dict):
                differences.extend(compare_dicts(old_val, new_val, key_path))
            elif isinstance(old_val, list) and isinstance(new_val, list):
                differences.extend(compare_lists(old_val, new_val, key_path))
            else:
                differences.append(f"  ~ CHANGED: {key_path}")
                differences.append(f"      OLD: {get_value_display(old_val)}")
                differences.append(f"      NEW: {get_value_display(new_val)}")

    return differences


def analyze_decision_graph(old_content: dict, new_content: dict) -> dict[str, Any]:
    """Analyze changes specific to GoRules decision graphs."""
    analysis = {
        "nodes_added": [],
        "nodes_removed": [],
        "nodes_modified": [],
        "edges_added": 0,
        "edges_removed": 0,
        "total_changes": 0,
    }

    old_nodes = old_content.get("nodes", [])
    new_nodes = new_content.get("nodes", [])

    old_node_ids = {
        node.get("id"): node for node in old_nodes if isinstance(node, dict)
    }
    new_node_ids = {
        node.get("id"): node for node in new_nodes if isinstance(node, dict)
    }

    added_nodes = set(new_node_ids.keys()) - set(old_node_ids.keys())
    removed_nodes = set(old_node_ids.keys()) - set(new_node_ids.keys())
    common_nodes = set(old_node_ids.keys()) & set(new_node_ids.keys())

    for node_id in added_nodes:
        node = new_node_ids[node_id]
        analysis["nodes_added"].append(
            {"name": node.get("name", "unnamed"), "type": node.get("type", "unknown")}
        )

    for node_id in removed_nodes:
        node = old_node_ids[node_id]
        analysis["nodes_removed"].append(
            {"name": node.get("name", "unnamed"), "type": node.get("type", "unknown")}
        )

    for node_id in common_nodes:
        if old_node_ids[node_id] != new_node_ids[node_id]:
            node = new_node_ids[node_id]
            analysis["nodes_modified"].append(
                {
                    "name": node.get("name", "unnamed"),
                    "type": node.get("type", "unknown"),
                }
            )

    old_edges = old_content.get("edges", [])
    new_edges = new_content.get("edges", [])

    old_edge_ids = {edge.get("id") for edge in old_edges if isinstance(edge, dict)}
    new_edge_ids = {edge.get("id") for edge in new_edges if isinstance(edge, dict)}

    analysis["edges_added"] = len(new_edge_ids - old_edge_ids)
    analysis["edges_removed"] = len(old_edge_ids - new_edge_ids)

    analysis["total_changes"] = (
        len(analysis["nodes_added"])
        + len(analysis["nodes_removed"])
        + len(analysis["nodes_modified"])
        + analysis["edges_added"]
        + analysis["edges_removed"]
    )

    return analysis


def generate_unified_diff(
    old_content: dict, new_content: dict, file_path: str
) -> list[str]:
    """Generate unified diff output like git diff.

    Args:
        old_content: Old version of the file content
        new_content: New version of the file content
        file_path: Path of the file for diff headers

    Returns:
        List of diff lines

    """
    old_json = json.dumps(old_content, indent=2, sort_keys=True)
    new_json = json.dumps(new_content, indent=2, sort_keys=True)

    old_lines = old_json.splitlines(keepends=True)
    new_lines = new_json.splitlines(keepends=True)

    diff_lines = list(
        unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{file_path}",
            tofile=f"b/{file_path}",
            lineterm="",
        )
    )

    return diff_lines


def analyze_file_diff(
    client: GoRulesClient,
    project_id: str,
    file: ReleaseFile,
    new_release_id: str,
    old_release_id: str,
    include_unified_diff: bool = True,
) -> dict[str, Any]:
    """Analyze differences for a single file.

    Args:
        client: GoRules client instance
        project_id: Project ID
        file: File to analyze
        new_release_id: New release ID
        old_release_id: Old release ID
        include_unified_diff: Whether to include unified diff output

    Returns:
        Dictionary with file diff information

    """
    result = {
        "path": file.path,
        "name": file.name,
        "diff_status": file.diff_status,
        "content_hash": file.content_hash,
        "structural_changes": [],
        "decision_graph_analysis": None,
        "unified_diff": None,
        "error": None,
    }

    if file.diff_status == "added":
        result["structural_changes"] = ["File was added in this release"]
        return result

    if file.diff_status == "removed":
        result["structural_changes"] = ["File was removed in this release"]
        return result

    if file.diff_status == "unchanged":
        result["structural_changes"] = ["File is unchanged"]
        return result

    if not file.previous_id:
        result["error"] = "No previous file ID available"
        return result

    try:
        newer_file = client.get_release_file(project_id, new_release_id, file.id)
        older_file = client.get_release_file(
            project_id, old_release_id, file.previous_id
        )

        newer_content = newer_file.get("content", {})
        older_content = older_file.get("content", {})

        if isinstance(newer_content, dict) and isinstance(older_content, dict):
            result["structural_changes"] = compare_dicts(older_content, newer_content)

            if "nodes" in newer_content or "edges" in newer_content:
                result["decision_graph_analysis"] = analyze_decision_graph(
                    older_content, newer_content
                )

            # Generate unified diff if requested
            if include_unified_diff:
                result["unified_diff"] = generate_unified_diff(
                    older_content, newer_content, file.path
                )
        else:
            result["structural_changes"] = ["Content is not in expected format"]

    except Exception as e:
        result["error"] = str(e)

    return result
