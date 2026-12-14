"""Load workflow definitions and render them into agent-readable markdown."""

from pathlib import Path
from textwrap import indent

import yaml

from .schemas import WorkflowDefinition, WorkflowRegistry

WORKFLOWS_FILE = Path(__file__).parent / "workflows.yaml"


def load_workflows(file_path: Path = WORKFLOWS_FILE) -> list[WorkflowDefinition]:
    """Load and validate workflow definitions from workflows.yaml."""
    with open(file_path) as f:
        data = yaml.safe_load(f)
    return WorkflowRegistry(**data).workflows


def render_routing_table(workflows: list[WorkflowDefinition]) -> str:
    """Render the routing table for the agent instruction.

    Includes repo, workflow_id, and ref per entry so the agent can call
    get_repo_workflow_inputs directly without a separate lookup step.
    """
    lines = [
        "## Supported Workflows\n",
        "Match requests using TRIGGER PHRASES ONLY — the label is informational and may be stale. "
        "Once matched, call `get_repo_workflow_inputs(repo, workflow_id, ref)` "
        "to fetch live inputs and the current workflow name from GitHub before proceeding.\n",
    ]

    for w in workflows:
        phrases = ", ".join(f'"{p}"' for p in w.trigger_phrases)
        lines.append(f"- **{w.name}**")
        lines.append(f"  Repo: `{w.repo}` | ID: `{w.workflow_id}` | Ref: `{w.ref}`")
        lines.append(f"  Match ONLY when user says: {phrases}")
        if w.additional_instructions:
            instructions = indent(w.additional_instructions.strip(), "    ")
            lines.append("  Additional instructions:")
            lines.append(instructions)
        lines.append("")

    return "\n".join(lines)
