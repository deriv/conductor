"""Exercise a running Conductor backend against its real model provider.

Run with ``uv run python scripts/ci/smoke_agent.py --url http://127.0.0.1:8000
--env-file .env``. Uses ADK_INTERNAL_SERVICE_TOKEN from the environment file.
Requires a real configured model. Fails on missing tools, errors, or lost memory;
never substitutes model responses. Creates a uniquely named test session.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
from datetime import UTC, datetime

import httpx
from dotenv import dotenv_values


def run_turn(client: httpx.Client, session: str, prompt: str) -> tuple[str, list[dict]]:
    """Consume a real SSE response and reject provider/tool failure events."""
    body = {
        "appName": "slack_orchestrator",
        "userId": "release-smoke",
        "sessionId": session,
        "authContext": {
            "user_email": "release-smoke@example.com",
            "access_level": "write",
            "allowed_agents": [
                "slack_orchestrator",
                "business_rules",
                "discovery_agent",
                "api_agent",
            ],
        },
        "newMessage": {"role": "user", "parts": [{"text": prompt}]},
    }
    events = []
    with client.stream("POST", "/run_sse", json=body) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if not line.startswith("data:"):
                continue
            raw = line.removeprefix("data:").strip()
            if raw == "[DONE]":
                continue
            event = json.loads(raw)
            if (
                event.get("error")
                or event.get("errorCode")
                or event.get("error_category")
            ):
                raise RuntimeError(
                    f"Agent returned an error: {event.get('errorCode') or event.get('error_category') or event.get('error')}"
                )
            events.append(event)
    texts = [
        part["text"]
        for event in events
        for part in (event.get("content") or {}).get("parts", [])
        if part.get("text") and not part.get("thought")
    ]
    if not texts:
        raise RuntimeError("Agent produced no user-facing response")
    return "\n".join(texts), events


def require(condition: bool, message: str) -> None:
    """Fail a runtime check even when Python assertions are disabled."""
    if not condition:
        raise RuntimeError(message)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--env-file", default=".env")
    parser.add_argument(
        "--delegate",
        action="store_true",
        help="Also require a real date tool call by a delegated specialist",
    )
    args = parser.parse_args()
    config = {**dotenv_values(args.env_file), **os.environ}
    token = config.get("ADK_INTERNAL_SERVICE_TOKEN")
    if not token:
        parser.error("ADK_INTERNAL_SERVICE_TOKEN must be configured")
    session = "release-smoke-" + secrets.token_hex(8)
    nonce = "CHECK-" + secrets.token_hex(6)
    with httpx.Client(
        base_url=args.url.rstrip("/"),
        headers={"X-Internal-Service-Token": token},
        timeout=180,
    ) as client:
        response = client.post(
            f"/apps/slack_orchestrator/users/release-smoke/sessions/{session}", json={}
        )
        response.raise_for_status()
        text, events = run_turn(
            client,
            session,
            f"This is an isolated release smoke test. Remember the code {nonce} in this conversation. Call get_current_date to obtain today's UTC date and report the returned date and this code. Do not contact Slack or GitHub, delegate, or create external records.",
        )
        calls = [
            (part.get("functionCall") or part["function_call"])["name"]
            for event in events
            for part in (event.get("content") or {}).get("parts", [])
            if part.get("functionCall") or part.get("function_call")
        ]
        require(
            "get_current_date" in calls,
            f"Expected real get_current_date tool call; got {calls}",
        )
        require(
            nonce in text and datetime.now(UTC).strftime("%Y-%m-%d") in text,
            'Runtime verification failed: nonce in text and datetime.now(UTC).strftime("%Y-%m-%d") in text',
        )
        followup, _ = run_turn(
            client,
            session,
            "What was the CHECK code I asked you to remember? Repeat it exactly. Use only this conversation and do not call tools.",
        )
        require(nonce in followup, "The real agent failed to retain the previous turn")
        if args.delegate:
            _, delegated = run_turn(
                client,
                session,
                "Please transfer this request to the Business Rules Engineer (business_rules_agent). The specialist itself must call get_current_date and quote the returned UTC date as the timestamp for a rules report. This is an explicit routing/tool check: do not answer as the manager, access repositories, send Slack messages, or create external records.",
            )
            if not any(
                event.get("author") == "business_rules_agent"
                and any(
                    (part.get("functionCall") or part.get("function_call") or {}).get(
                        "name"
                    )
                    == "get_current_date"
                    for part in (event.get("content") or {}).get("parts", [])
                )
                for event in delegated
            ):
                _, confirmed = run_turn(
                    client,
                    session,
                    "Confirmed and approved. Proceed now: Business Rules Engineer, call your get_current_date tool and quote its UTC date. No repository work or other external side effects are authorized.",
                )
                delegated.extend(confirmed)
            require(
                any(
                    event.get("author") == "business_rules_agent" for event in delegated
                ),
                "The orchestrator did not transfer to the business-rules specialist",
            )
            specialist_calls = [
                (part.get("functionCall") or part["function_call"])["name"]
                for event in delegated
                if event.get("author") == "business_rules_agent"
                for part in (event.get("content") or {}).get("parts", [])
                if part.get("functionCall") or part.get("function_call")
            ]
            require(
                "get_current_date" in specialist_calls,
                "The delegated specialist did not execute its real tool",
            )
            print("PASS live delegation: specialist executed its real date tool")
            _, resumed = run_turn(
                client,
                session,
                "Call get_current_date again now and report its freshly measured epoch_seconds and UTC date. Do not reuse the earlier tool result.",
            )
            require(
                any(
                    event.get("author") == "business_rules_agent"
                    and any(
                        (
                            part.get("functionCall") or part.get("function_call") or {}
                        ).get("name")
                        == "get_current_date"
                        for part in (event.get("content") or {}).get("parts", [])
                    )
                    for event in resumed
                ),
                "The delegated specialist lost its tools on a follow-up request",
            )
            print("PASS live specialist follow-up: real tools retained across requests")
    print(
        "PASS live agent: authenticated SSE, real model, real date tool, accurate response, multi-turn session memory"
    )


if __name__ == "__main__":
    main()
