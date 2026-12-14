"""Routing-accuracy eval for the Engineer Manager (``slack_orchestrator``).

Each case in ``cases.jsonl`` is sent to the real orchestrator prompt and model.
An ADK plugin intercepts the model's ``transfer_to_agent`` call, records the
target and replaces the response with plain text, so no specialist is imported
or run. Every other tool call is answered with a stub error, so nothing is
posted to Slack, GitHub or anywhere else.

Most specialists need a plan + "Yes / Confirm" before the orchestrator
transfers. When the first turn ends without a transfer, the runner replies
"Yes, confirm." once (as a user would) and records what happens next.

Usage::

    uv run python -m evals.routing.run --env-file .env
    uv run python -m evals.routing.run --validate-only   # no model needed

Without a configured endpoint the runner prints SKIP and exits 0.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import subprocess  # nosec B404
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from evals.common import (
    ROOT,
    endpoint_configured,
    ensure_repo_on_path,
    format_latency_cost,
    latency_cost_summary,
    load_model_env,
    load_rates,
    pct,
    skip_or_fail,
    usage_fields,
    usage_from_response,
    write_results,
)

CASES_PATH = Path(__file__).with_name("cases.jsonl")
NO_TRANSFER = "none"
CONFIRM_REPLY = "Yes, confirm."
EVAL_USER_EMAIL = "routing-eval@example.com"

# ADK ``agent.name`` values that differ from the registry ``agent_id``.
_ADK_NAME_ALIASES = {"web_quality_automation_engineer": "discovery_agent"}


# ---------------------------------------------------------------------------
# Dataset
# ---------------------------------------------------------------------------


def load_cases(path: Path = CASES_PATH) -> list[dict[str, Any]]:
    """Read the JSONL dataset, skipping blank lines."""
    rows = []
    for line in path.read_text().splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def registry_maps() -> tuple[dict[str, str], set[str]]:
    """Return ``agent_id -> auth_name`` for routable specialists, and the id set."""
    ensure_repo_on_path()
    from src.config.agent_registry import AGENT_REGISTRY

    auth = {a.agent_id: a.auth_name for a in AGENT_REGISTRY if not a.internal}
    return auth, set(auth)


def validate_cases(cases: list[dict[str, Any]]) -> list[str]:
    """Check labels against ``AGENT_REGISTRY``; return a list of problems."""
    auth, agent_ids = registry_maps()
    errors: list[str] = []
    seen: set[str] = set()
    for case in cases:
        cid = case.get("id", "?")
        if cid in seen:
            errors.append(f"{cid}: duplicate id")
        seen.add(cid)
        if not str(case.get("text", "")).strip():
            errors.append(f"{cid}: empty text")
        agent = case.get("expected_agent")
        expected_auth = case.get("expected_auth_name")
        if agent == NO_TRANSFER:
            if expected_auth != NO_TRANSFER:
                errors.append(f"{cid}: expected_auth_name must be 'none'")
        elif agent not in agent_ids:
            errors.append(f"{cid}: unknown expected_agent {agent!r}")
        elif auth[agent] != expected_auth:
            errors.append(
                f"{cid}: expected_auth_name {expected_auth!r} != registry "
                f"{auth[agent]!r}"
            )
        for alt in case.get("also_acceptable", []):
            if alt not in agent_ids:
                errors.append(f"{cid}: unknown also_acceptable {alt!r}")
    missing = agent_ids - {c.get("expected_agent") for c in cases}
    if missing:
        errors.append(f"specialists with no cases: {sorted(missing)}")
    return errors


def normalize_target(name: str | None) -> str:
    """Map an ADK transfer target to its registry ``agent_id``."""
    if not name:
        return NO_TRANSFER
    return _ADK_NAME_ALIASES.get(name, name)


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def score(
    cases: list[dict[str, Any]], outcomes: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Score *outcomes* (keyed by case id) against the labelled *cases*.

    * ``strict``: routed agent equals ``expected_agent``.
    * ``lenient``: strict, or routed agent is in ``also_acceptable``.
    * ``auth``: routed agent's ``auth_name`` equals ``expected_auth_name``
      (``spec_coder_agent`` and ``modify_pr_agent`` share ``spec_coder``).

    Cases that errored are reported separately and excluded from accuracy.
    """
    auth, _ = registry_maps()
    auth = {**auth, NO_TRANSFER: NO_TRANSFER}
    totals = Counter()
    per_agent: dict[str, Counter] = defaultdict(Counter)
    per_tag: dict[str, Counter] = defaultdict(Counter)
    turns = Counter()
    confusion: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for case in cases:
        outcome = outcomes.get(case["id"])
        if outcome is None:
            continue
        if outcome.get("error"):
            errors.append({"id": case["id"], "error": outcome["error"]})
            continue
        expected = case["expected_agent"]
        got = normalize_target(outcome.get("routed_to"))
        strict = got == expected
        lenient = strict or got in case.get("also_acceptable", [])
        auth_ok = auth.get(got, got) == case["expected_auth_name"]
        totals["n"] += 1
        totals["strict"] += strict
        totals["lenient"] += lenient
        totals["auth"] += auth_ok
        per_agent[expected]["n"] += 1
        per_agent[expected]["strict"] += strict
        per_agent[got]["predicted"] += 1
        if strict:
            per_agent[got]["true_positive"] += 1
        for tag in case.get("tags", []):
            per_tag[tag]["n"] += 1
            per_tag[tag]["strict"] += strict
            per_tag[tag]["lenient"] += lenient
        turns[str(outcome.get("turn") or "none")] += 1
        if not strict:
            confusion.append(
                {
                    "id": case["id"],
                    "expected": expected,
                    "got": got,
                    "lenient_ok": lenient,
                    "auth_ok": auth_ok,
                    "turn": outcome.get("turn"),
                    "text": case["text"],
                    "reply_excerpt": (outcome.get("reply") or "")[:240],
                }
            )

    return {
        "totals": dict(totals),
        "per_agent": {k: dict(v) for k, v in sorted(per_agent.items())},
        "per_tag": {k: dict(v) for k, v in sorted(per_tag.items())},
        "transfer_turn": dict(turns),
        "confusion": confusion,
        "errors": errors,
    }


def format_report(summary: dict[str, Any]) -> str:
    """Render the score summary as plain text."""
    t = summary["totals"]
    n = t.get("n", 0)
    lines = [
        "Routing accuracy (Engineer Manager)",
        f"  strict  : {pct(t.get('strict', 0), n)}",
        f"  lenient : {pct(t.get('lenient', 0), n)}  (also_acceptable counted)",
        f"  auth    : {pct(t.get('auth', 0), n)}  (auth_name level)",
        f"  errored : {len(summary['errors'])} (excluded)",
        f"  transfer on turn: {summary['transfer_turn']}",
        "",
        f"{'expected agent':34} {'recall':>16} {'precision':>16}",
    ]
    for agent, c in summary["per_agent"].items():
        if not c.get("n"):
            continue
        lines.append(
            f"{agent:34} {pct(c.get('strict', 0), c['n']):>16} "
            f"{pct(c.get('true_positive', 0), c.get('predicted', 0)):>16}"
        )
    if summary["per_tag"]:
        lines += ["", "By tag (strict / lenient):"]
        for tag, c in summary["per_tag"].items():
            lines.append(
                f"  {tag:18} {pct(c.get('strict', 0), c['n']):>16} "
                f"{pct(c.get('lenient', 0), c['n']):>16}"
            )
    if summary["confusion"]:
        lines += ["", "Confusions (expected -> got):"]
        for row in summary["confusion"]:
            flag = " [lenient ok]" if row["lenient_ok"] else ""
            lines.append(
                f"  {row['id']:9} {row['expected']} -> {row['got']}"
                f" (turn {row['turn']}){flag}"
            )
    for row in summary["errors"]:
        lines.append(f"  ERROR {row['id']}: {row['error']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Live run
# ---------------------------------------------------------------------------


def _build_plugin() -> Any:
    from google.adk.models.llm_response import LlmResponse
    from google.adk.plugins.base_plugin import BasePlugin
    from google.genai import types

    class RoutingCapturePlugin(BasePlugin):
        """Record ``transfer_to_agent`` targets and stop before any handoff."""

        def __init__(self) -> None:
            super().__init__(name="routing-eval-capture")
            self.routed: dict[str, str] = {}
            self.tools: dict[str, list[str]] = defaultdict(list)
            self.calls: dict[str, list[dict[str, Any]]] = defaultdict(list)

        async def after_model_callback(self, *, callback_context, llm_response):
            self.calls[callback_context.session.id].append(
                usage_from_response(callback_context, llm_response)
            )
            content = getattr(llm_response, "content", None)
            for part in getattr(content, "parts", None) or []:
                call = getattr(part, "function_call", None)
                if call is None or call.name != "transfer_to_agent":
                    continue
                target = str((call.args or {}).get("agent_name") or "")
                session_id = callback_context.session.id
                self.routed.setdefault(session_id, target)
                # Replacing the response skips the orchestrator's own
                # after-model callbacks, so the specialist is never imported.
                return LlmResponse(
                    content=types.Content(
                        role="model",
                        parts=[
                            types.Part(
                                text=f"[routing-eval] transfer to {target} captured"
                            )
                        ],
                    )
                )
            return None

        async def before_tool_callback(self, *, tool, tool_args, tool_context):
            self.tools[tool_context.session.id].append(tool.name)
            return {
                "status": "error",
                "error": (
                    "This tool is disabled in the routing evaluation. Decide "
                    "how to route the request from the message alone."
                ),
            }

    return RoutingCapturePlugin()


def _slack_framed(case: dict[str, Any], index: int) -> str:
    """Frame the text the way ``slack_app`` tags user messages."""
    channel = case.get("channel", "eng-help")
    ts = f"17000000{index:02d}.000100"
    return (
        f"[Slack message from eval-user in #{channel} "
        f"(channel_id=C0EVAL{index:04d}, thread_id={ts}, message_ts={ts})]\n"
        f"{case['text']}"
    )


async def _run_turn(runner, session_id: str, text: str, timeout: float) -> str:
    from google.genai import types

    from src.adk.runtime import default_run_config

    texts: list[str] = []

    async def consume() -> None:
        async for event in runner.run_async(
            user_id="routing-eval",
            session_id=session_id,
            new_message=types.Content(role="user", parts=[types.Part(text=text)]),
            run_config=default_run_config(max_llm_calls=8),
        ):
            if event.error_code:
                raise RuntimeError(f"{event.error_code}: {event.error_message}")
            if event.content:
                texts.extend(
                    p.text
                    for p in event.content.parts or []
                    if p.text and not p.thought
                )

    await asyncio.wait_for(consume(), timeout=timeout)
    return "\n".join(texts)


async def run_case(
    case: dict[str, Any],
    index: int,
    *,
    confirm: bool,
    timeout: float,
    rates: dict[str, dict[str, float]] | None = None,
) -> dict[str, Any]:
    """Route one case and return its outcome."""
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService

    from slack_orchestrator.agent import clone_orchestrator_for_run
    from slack_orchestrator.callbacks import (
        clear_authorization_context,
        set_authorization_context,
    )
    from src.adk.runtime import wrap_app

    plugin = _build_plugin()
    sessions = InMemorySessionService()
    session_id = "routing-eval-" + secrets.token_hex(6)
    await sessions.create_session(
        app_name="slack_orchestrator", user_id="routing-eval", session_id=session_id
    )
    set_authorization_context("all", EVAL_USER_EMAIL, "write", session_id=session_id)
    runner = Runner(
        app=wrap_app(
            name="slack_orchestrator",
            root_agent=clone_orchestrator_for_run(),
            plugins=[plugin],
        ),
        session_service=sessions,
    )
    outcome: dict[str, Any] = {"id": case["id"], "routed_to": None, "turn": None}
    started = time.monotonic()
    try:
        reply = await _run_turn(runner, session_id, _slack_framed(case, index), timeout)
        outcome["reply"] = reply
        if session_id in plugin.routed:
            outcome.update(routed_to=plugin.routed[session_id], turn=1)
        elif confirm:
            reply2 = await _run_turn(runner, session_id, CONFIRM_REPLY, timeout)
            outcome["reply_after_confirm"] = reply2
            if session_id in plugin.routed:
                outcome.update(routed_to=plugin.routed[session_id], turn=2)
    except Exception as exc:  # noqa: BLE001 - report and continue
        outcome["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
    finally:
        outcome["tools_called"] = plugin.tools.get(session_id, [])
        outcome["seconds"] = round(time.monotonic() - started, 1)
        outcome["usage"] = usage_fields(plugin.calls.get(session_id, []), rates or {})
        clear_authorization_context(session_id=session_id)
        await runner.close()
    return outcome


async def run_all(
    cases: list[dict[str, Any]],
    *,
    concurrency: int,
    confirm: bool,
    timeout: float,
    rates: dict[str, dict[str, float]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Run every case with bounded concurrency; print one line per case."""
    sem = asyncio.Semaphore(concurrency)
    outcomes: dict[str, dict[str, Any]] = {}

    async def one(index: int, case: dict[str, Any]) -> None:
        async with sem:
            result = await run_case(
                case, index, confirm=confirm, timeout=timeout, rates=rates
            )
        outcomes[case["id"]] = result
        got = result.get("error") or normalize_target(result.get("routed_to"))
        mark = "ok " if got == case["expected_agent"] else "MISS"
        print(f"{mark} {case['id']:9} expected={case['expected_agent']} got={got}")

    await asyncio.gather(*(one(i, c) for i, c in enumerate(cases)))
    return outcomes


def _git_sha() -> str:
    try:
        return subprocess.run(  # nosec B603 B607
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--cases", default=str(CASES_PATH))
    parser.add_argument("--id", action="append", help="Run only this case id")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument(
        "--no-confirm",
        action="store_true",
        help="Do not send the 'Yes, confirm.' follow-up turn",
    )
    parser.add_argument(
        "--rates",
        help="JSON of USD per million tokens by model, for cost (see README)",
    )
    parser.add_argument("--out", help="Results JSON path (default evals/results/)")
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument(
        "--require-endpoint",
        action="store_true",
        help="Exit 2 instead of skipping when no model endpoint is configured",
    )
    args = parser.parse_args()

    ensure_repo_on_path()
    cases = load_cases(Path(args.cases))
    problems = validate_cases(cases)
    if problems:
        for problem in problems:
            print(f"INVALID {problem}")
        raise SystemExit(1)
    print(f"Dataset OK: {len(cases)} cases")
    if args.validate_only:
        return

    load_model_env(args.env_file)
    if not endpoint_configured():
        skip_or_fail("routing eval", require=args.require_endpoint)

    if args.id:
        cases = [c for c in cases if c["id"] in set(args.id)]
    if args.limit:
        cases = cases[: args.limit]

    outcomes = asyncio.run(
        run_all(
            cases,
            concurrency=args.concurrency,
            confirm=not args.no_confirm,
            timeout=args.timeout,
            rates=load_rates(args.rates),
        )
    )
    summary = score(cases, outcomes)
    perf = latency_cost_summary(list(outcomes.values()))
    print()
    print(format_report(summary))
    print()
    print(format_latency_cost("routing", perf))

    from slack_orchestrator.config.settings import settings

    path = write_results(
        "routing",
        {
            "meta": {
                "git_sha": _git_sha(),
                "model": settings.SLACK_ORCHESTRATOR_LLM_MODEL,
                "cases": len(cases),
                "confirm_turn": not args.no_confirm,
            },
            "summary": summary,
            "latency_cost": perf,
            "outcomes": [outcomes[c["id"]] for c in cases if c["id"] in outcomes],
        },
        args.out,
    )
    print(
        f"\nResults written to {path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}"
    )


if __name__ == "__main__":
    main()
