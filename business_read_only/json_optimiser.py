"""JSON optimizer for GoRules files to make them more token efficient."""

import csv
import io
import json
import re


def optimize_gorules_json(file_path: str) -> str:
    """Optimise json files to be more token efficient."""
    with open(file_path, encoding="utf-8") as f:
        data = json.load(f)
    return optimize_gorules_data(data)


def _clean_csv_value(value: str) -> str:
    """Normalise a single already-parsed CSV field value for clean display.

    - Strips residual outer GoRules-style quotes: ``"p1"`` -> ``p1``
    - Converts JSON array strings to pipe-separated: ``["addon-a"]`` -> ``addon-a``,
      ``["addon-a","addon-b"]`` -> ``addon-a|addon-b``
    """
    # Strip outer GoRules string-literal quotes: "p1" -> p1
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        value = value[1:-1]
    # Convert JSON array to pipe-separated list (no embedded quotes in output)
    if value.startswith("[") and value.endswith("]"):
        try:
            arr = json.loads(value)
            if isinstance(arr, list):
                return "|".join(str(x) for x in arr)
        except (json.JSONDecodeError, ValueError):
            pass
    return value


def _reparse_csv_block(csv_text: str) -> str:
    """Re-parse a CSV block through csv.reader/writer for a clean representation.

    Uses Python's csv module (doublequote=True) to correctly decode all quoting
    variants produced by older ingestion paths and rebuilds the block with
    minimal quoting.  Falls back to the original text if parsing fails.
    """
    try:
        rows = list(csv.reader(io.StringIO(csv_text.strip()), doublequote=True))
        if not rows:
            return csv_text
        out = io.StringIO()
        writer = csv.writer(out, quoting=csv.QUOTE_MINIMAL)
        for row in rows:
            writer.writerow([_clean_csv_value(v) for v in row])
        return "\n" + out.getvalue()
    except Exception:  # noqa: BLE001
        return csv_text


_CSV_SECTION_MARKER = "\n--- Rules Table (CSV Representation) ---\n"
_NODE_HEADER_RE = re.compile(r"\n=== NODE: ")


def clean_stored_optimized_content(content: str) -> str:
    """Remove CSV quoting artefacts from previously stored optimized content.

    Handles quoting variants produced by older ingestion paths:
    - Backslash-escaped triple-quoted form (double-encoded content)
    - Plain triple-quoted CSV form from csv.writer
    - Outer-quoted JSON arrays like the add-ons column

    The CSV sections are re-parsed through Python's csv module so all standard
    quoting rules are applied correctly.  Safe to call on already-clean content.
    """
    if not content:
        return content

    # Fast path — skip re-parsing overhead if no quoting artefacts present
    if (
        _CSV_SECTION_MARKER not in content
        and '"""' not in content
        and '\\"' not in content
    ):
        return content

    # Pass 1 — backslash-escaped triple-quoted form: \"\"\"value\"\"\"
    content = re.sub(r'\\"\\"\\"([^"\\]*)\\"\\"\\"', r"\1", content)

    # Pass 2 — plain triple-quoted CSV form: """value"""
    content = re.sub(r'"""([^"]*)"""', r"\1", content)

    # Pass 3 — re-parse each CSV section through csv.reader for remaining artefacts
    #           (handles "["addon-a"]" and any other CSV-quoted values)
    if _CSV_SECTION_MARKER not in content:
        return content

    parts: list[str] = []
    remaining = content
    while _CSV_SECTION_MARKER in remaining:
        pre, _, rest = remaining.partition(_CSV_SECTION_MARKER)
        parts.append(pre)
        parts.append(_CSV_SECTION_MARKER)
        end_match = _NODE_HEADER_RE.search(rest)
        if end_match:
            csv_block = rest[: end_match.start()]
            remaining = rest[end_match.start() :]
        else:
            csv_block = rest
            remaining = ""
        parts.append(_reparse_csv_block(csv_block))
    parts.append(remaining)
    return "".join(parts)


def _unquote_gorules_value(value: object) -> object:
    """Normalise a GoRules rule field value for clean CSV output.

    GoRules stores string literals with surrounding double-quotes (e.g. the
    string ``"p1"``) to distinguish them from variable references, and stores
    add-on lists as JSON arrays (e.g. ``["addon-a"]``).  Both forms cause
    csv.writer to emit heavily-escaped output when left unprocessed.

    - String literals: ``"p1"`` -> ``p1``
    - JSON arrays: ``["addon-a"]`` -> ``addon-a``;
      ``["addon-a","addon-b"]`` -> ``addon-a|addon-b``
    """
    if not isinstance(value, str):
        return value
    stripped = value
    # Strip outer GoRules string-literal quotes
    if len(stripped) >= 2 and stripped.startswith('"') and stripped.endswith('"'):
        stripped = stripped[1:-1]
    # Convert JSON array to pipe-separated (avoids embedded quotes in CSV)
    if stripped.startswith("[") and stripped.endswith("]"):
        try:
            arr = json.loads(stripped)
            if isinstance(arr, list):
                return "|".join(str(x) for x in arr)
        except (json.JSONDecodeError, ValueError):
            pass
    return stripped


def optimize_gorules_data(data: dict | list) -> str:
    """Optimise GoRules JSON data (dict or list) to be more token efficient."""
    optimized_output = []

    # Handle both dict (full workflow) and list (nodes only) formats
    if isinstance(data, list):
        # nodes.json format - just a list of nodes
        nodes = data
        edges = []
    elif isinstance(data, dict):
        # Full workflow format - dict with nodes and edges
        nodes = data.get("nodes", [])
        edges = data.get("edges", [])
    else:
        # Fallback for unexpected types
        return f"Unsupported data type: {type(data)}"

    # 1. Process Edges (Logic Flow) - only if edges exist
    if edges:
        optimized_output.append("=== EDGES (Logic Flow) ===")
        node_map = {
            n.get("id", ""): n.get("name", n.get("label", ""))
            for n in nodes
            if isinstance(n, dict)
        }

        for edge in edges:
            source = node_map.get(
                edge.get("sourceId", ""), edge.get("sourceId", "unknown")
            )
            target = node_map.get(
                edge.get("targetId", ""), edge.get("targetId", "unknown")
            )
            optimized_output.append(f"{source} -> {target}")

        optimized_output.append("\n")

    # 2. Process Nodes
    for node in nodes:
        if not isinstance(node, dict):
            continue

        # Handle both "name" and "label" fields (different formats)
        name = node.get("name") or node.get("label", "Unnamed")
        node_type = node.get("type", "unknown")

        optimized_output.append(f"=== NODE: {name} ({node_type}) ===")

        # Handle both "content" field (GoRules) and direct properties (BuildShip)
        content = node.get("content", {})

        # If no content field, use the node itself for BuildShip nodes
        if not content and node_type != "decisionTableNode":
            # For BuildShip nodes, extract relevant fields
            relevant_fields = {}
            for key in [
                "description",
                "inputs",
                "output",
                "label",
                "workflowId",
                "condition",
            ]:
                if key in node:
                    relevant_fields[key] = node[key]
            if relevant_fields:
                content = relevant_fields

        # Handle Decision Tables (The large parts)
        if node_type == "decisionTableNode":
            inputs = [i["name"] for i in content.get("inputs", [])]
            output_parts = []
            for o in content.get("outputs", []):
                name = o.get("name", "")
                field = o.get("field", "")
                output_parts.append(f"{name} (field: {field})" if field else name)
            optimized_output.append(f"Inputs: {', '.join(inputs)}")
            optimized_output.append(f"Outputs: {', '.join(output_parts)}")

            # Map internal IDs to human readable names for the columns
            col_id_to_name = {}
            for i in content.get("inputs", []):
                col_id_to_name[i["id"]] = i["name"] or "Input"
            for o in content.get("outputs", []):
                col_id_to_name[o["id"]] = o.get("field") or o["name"]

            # Convert rules to CSV format
            rules = content.get("rules", [])
            if rules:
                # Get all column keys involved (excluding internal _id, _description)
                keys = [k for k in rules[0].keys() if not k.startswith("_")]

                # Create Header row using human names
                header = [col_id_to_name.get(k, k) for k in keys]

                output = io.StringIO()
                writer = csv.writer(output)
                writer.writerow(header)

                for rule in rules:
                    row = [_unquote_gorules_value(rule.get(k, "")) for k in keys]
                    writer.writerow(row)

                optimized_output.append("\n--- Rules Table (CSV Representation) ---")
                optimized_output.append(output.getvalue())

        # Handle Function Nodes
        elif node_type == "functionNode":
            optimized_output.append("--- Code ---")
            optimized_output.append(content.get("source", ""))
            optimized_output.append("\n")

        # Handle other generic content
        else:
            # simple dump for small nodes
            optimized_output.append(json.dumps(content, indent=2))
            optimized_output.append("\n")

    return "\n".join(optimized_output)
