"""Carry runner metadata separately from untrusted text without a DB migration."""

from __future__ import annotations

import json

VERIFICATION_STATE_KEY = "_ctx_verification_ledger"
_VERSION_KEY = "ci_browser_prompt_version"


def encode_verification_prompt(prompt: str, inputs: str) -> str:
    """JSON-escape external text; nested marker strings cannot become metadata."""
    return json.dumps(
        {_VERSION_KEY: 1, "prompt": prompt, "verification_inputs": inputs}
    )


def decode_verification_prompt(value: str) -> tuple[str, dict]:
    """Accept the runner envelope or an unchanged legacy plain-text prompt."""
    try:
        payload = json.loads(value)
    except (ValueError, TypeError):
        return value, {}
    if not isinstance(payload, dict) or _VERSION_KEY not in payload:
        return value, {}
    if (
        payload[_VERSION_KEY] != 1
        or not isinstance(payload.get("prompt"), str)
        or not isinstance(payload.get("verification_inputs"), str)
    ):
        raise ValueError("Invalid CI verification prompt envelope.")
    return payload["prompt"], {
        VERIFICATION_STATE_KEY: {
            "inputs": payload["verification_inputs"],
            "checkpoints": [],
        }
    }
