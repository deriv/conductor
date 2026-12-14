"""Run every registered specialist against a real model, without external writes.

Usage: uv run python scripts/ci/smoke_specialists.py --env-file .env
No model responses are mocked. Every specialist must import, build its real tool
schema, and produce a user-facing model response. Separate domain integration
checks are still needed for services configured by an operator.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import os
import secrets
import sys
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


async def check_specialists(selected: list[str] | None = None) -> None:
    from google.adk.plugins.base_plugin import BasePlugin
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.genai import types

    from slack_orchestrator.callbacks import (
        clear_authorization_context,
        set_authorization_context,
    )
    from src.adk.runtime import default_run_config, wrap_app
    from src.config.settings import _default_orchestrator_specialist_modules

    class SmokeToolGuard(BasePlugin):
        """Abort unexpected side effects instead of replacing tool responses."""

        async def before_tool_callback(self, *, tool, tool_args, tool_context):
            raise RuntimeError(
                f"Specialist startup check unexpectedly requested tool {tool.name}"
            )

    failures = []
    catalog = _default_orchestrator_specialist_modules()
    if selected:
        unknown = set(selected) - catalog.keys()
        if unknown:
            raise ValueError(f"Unknown specialists: {sorted(unknown)}")
        catalog = {name: target for name, target in catalog.items() if name in selected}
    for name, target in catalog.items():
        session_id = "specialist-smoke-" + secrets.token_hex(6)
        runner = None
        try:
            module, attr = target.split(":")
            agent = getattr(importlib.import_module(module), attr)
            sessions = InMemorySessionService()
            await sessions.create_session(
                app_name=name, user_id="release-smoke", session_id=session_id
            )
            set_authorization_context(
                "all", "release-smoke@example.com", "write", session_id=session_id
            )
            runner = Runner(
                app=wrap_app(
                    name=name,
                    root_agent=agent,
                    plugins=[SmokeToolGuard(name="release-smoke-guard")],
                ),
                session_service=sessions,
            )
            texts = []

            async def consume():
                async for event in runner.run_async(
                    user_id="release-smoke",
                    session_id=session_id,
                    new_message=types.Content(
                        role="user",
                        parts=[
                            types.Part(
                                text="This is a release startup check. In one short sentence, tell me the kind of task you can help with. Do not call any tools, delegate, contact any external service, or create or modify anything."
                            )
                        ],
                    ),
                    run_config=default_run_config(max_llm_calls=2),
                ):
                    if event.error_code:
                        raise RuntimeError(event.error_code)
                    if event.content:
                        texts.extend(
                            part.text
                            for part in event.content.parts or []
                            if part.text and not part.thought
                        )

            await asyncio.wait_for(consume(), timeout=180)
            if not texts:
                raise RuntimeError("No user-facing model response")
            print(
                f"LIVE PASS {name}: real model response ({sum(map(len, texts))} characters)",
                flush=True,
            )
        except Exception as exc:
            failures.append(name)
            print(
                f"LIVE FAIL {name}: {type(exc).__name__}: {str(exc)[:300]}", flush=True
            )
        finally:
            clear_authorization_context(session_id=session_id)
            if runner is not None:
                await runner.close()
    print(
        f"Specialists: {len(catalog) - len(failures)}/{len(catalog)} passed", flush=True
    )
    if failures:
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=".env")
    parser.add_argument(
        "--agent",
        action="append",
        help="Check only this ADK agent name; repeat for multiple agents",
    )
    args = parser.parse_args()
    source = dotenv_values(args.env_file)
    # Load model access only; live service tokens never start listeners,
    # production schedules, or telemetry during this check.
    for key in (
        "OPENAI_BASE_URL",
        "OPENAI_API_KEY",
        "LITELLM_BASE_URL",
        "LITELLM_API_KEY",
        "OPENAI_MODEL",
        "LITELLM_CF_CLIENT_ID",
        "LITELLM_CF_CLIENT_SECRET",
    ):
        if source.get(key) and key not in os.environ:
            os.environ[key] = source[key]
    if not (os.getenv("OPENAI_API_KEY") or os.getenv("LITELLM_API_KEY")):
        parser.error("A real model API key is required")
    os.environ.update(
        {
            "ENABLE_LANGFUSE": "false",
            "ORG_SKILLS_SYNC_ENABLED": "false",
            "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED": "false",
            "QA_SKILLS_SYNC_ENABLED": "false",
            "CORE_AUTOMATION_SUPABASE_URL": "",
            "CORE_AUTOMATION_SUPABASE_API_KEY": "",
            "ADK_MEMORY_SERVICE_ENABLED": "false",
        }
    )
    asyncio.run(check_specialists(args.agent))


if __name__ == "__main__":
    main()
