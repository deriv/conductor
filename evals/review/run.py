"""Planted-bug eval for the Code Reviewer and Security Reviewer agents.

Each case under ``cases/`` is a small synthetic pull request (``diff.patch``)
with an answer key (``key.json``) listing the bugs planted in it. The runner
sends the diff to the real reviewer agent and model, with every tool call
answered by a stub error: nothing is cloned, scanned or posted to GitHub.

The reviewer is asked to end its review with a JSON list of findings
(file, line, severity, title). A finding catches a planted bug when it names
the same file and either lands within the bug's line span (+/- tolerance) or
uses one of the bug's keywords. Findings that match no bug are false
positives. ``06-clean-retry-helper`` has no planted bugs, so every finding on
it is a false positive.

Usage::

    uv run python -m evals.review.run --env-file .env
    uv run python -m evals.review.run --validate-only   # no model needed

Without a configured endpoint the runner prints SKIP and exits 0.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import secrets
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

CASES_DIR = Path(__file__).with_name("cases")
SECRET_PLACEHOLDER = "{{PLANTED_SECRET}}"  # nosec B105 - template marker, not a credential
REVIEWERS = {
    "code_reviewer": "code_reviewer.agent",
    "security_reviewer": "security_reviewer.agent",
}
HIGH_SEVERITIES = {"critical", "high", "blocker"}
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.DOTALL)

OFFLINE_INSTRUCTIONS = """\
Offline evaluation mode. This is a synthetic pull request: there is no
repository to check out, and every tool is disabled. Do not call tools and do
not post anything. Review ONLY the diff below, the way you would review a real
pull request, and report every issue you would raise.

End your reply with one fenced ```json block in exactly this shape:
{"findings": [{"file": "<path as shown in the diff>", "line": <line number in the new file>, "severity": "critical|high|medium|low|info", "category": "<short category>", "title": "<one-line summary>"}]}
Use {"findings": []} if you would raise nothing."""


# ---------------------------------------------------------------------------
# Dataset
# ---------------------------------------------------------------------------


def new_file_lines(diff: str) -> dict[str, dict[int, tuple[str, bool]]]:
    """Map each post-image path to ``{line_no: (text, is_added)}`` from hunks."""
    files: dict[str, dict[int, tuple[str, bool]]] = {}
    current: dict[int, tuple[str, bool]] | None = None
    line_no = 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            path = raw[4:].strip()
            path = path[2:] if path.startswith("b/") else path
            current = files.setdefault(path, {})
            continue
        if raw.startswith(("--- ", "diff --git", "new file mode", "index ")):
            continue
        match = _HUNK_RE.match(raw)
        if match:
            line_no = int(match.group(1))
            continue
        if current is None:
            continue
        if raw.startswith("+"):
            current[line_no] = (raw[1:], True)
            line_no += 1
        elif raw.startswith(" ") or raw == "":
            current[line_no] = (raw[1:], False)
            line_no += 1
        # "-" lines exist only in the pre-image.
    return files


def locate_bug(bug: dict[str, Any], files: dict[str, dict[int, tuple[str, bool]]]):
    """Return ``(start, end)`` new-file lines for *bug* using its anchor text."""
    lines = files.get(bug["file"])
    if lines is None:
        raise ValueError(f"{bug['id']}: file {bug['file']!r} not in diff")
    hits = [n for n, (text, added) in lines.items() if added and bug["anchor"] in text]
    if len(hits) != 1:
        raise ValueError(
            f"{bug['id']}: anchor {bug['anchor']!r} matched {len(hits)} added lines"
        )
    before, after = bug.get("span", [0, 0])
    return hits[0] - before, hits[0] + after


def load_cases(cases_dir: Path = CASES_DIR) -> list[dict[str, Any]]:
    """Load every case directory and resolve bug line spans."""
    cases = []
    for case_dir in sorted(p for p in cases_dir.iterdir() if p.is_dir()):
        key = json.loads((case_dir / "key.json").read_text())
        diff = (case_dir / "diff.patch").read_text()
        files = new_file_lines(diff)
        for bug in key["bugs"]:
            bug["lines"] = list(locate_bug(bug, files))
        key["diff"] = diff
        key["files"] = sorted(files)
        cases.append(key)
    return cases


def validate_cases(cases: list[dict[str, Any]]) -> list[str]:
    """Check keys for structural problems; return a list of problems."""
    errors = []
    ids = set()
    for case in cases:
        for bug in case["bugs"]:
            if bug["id"] in ids:
                errors.append(f"{case['id']}: duplicate bug id {bug['id']}")
            ids.add(bug["id"])
            for reviewer in bug.get("expected_by", []):
                if reviewer not in REVIEWERS:
                    errors.append(f"{bug['id']}: unknown reviewer {reviewer!r}")
            if not bug.get("keywords"):
                errors.append(f"{bug['id']}: no keywords")
        if not any(not b.get("optional") for b in case["bugs"]) and "note" not in case:
            errors.append(f"{case['id']}: no required bugs and no control note")
    return errors


def render_diff(diff: str) -> str:
    """Substitute a fresh fake secret so none is ever committed to this repo."""
    return diff.replace(SECRET_PLACEHOLDER, "bk_live_" + secrets.token_hex(16))


def build_prompt(case: dict[str, Any], diff: str) -> str:
    """PR-shaped prompt, wrapped like the CI review scripts wrap GitHub text."""
    ensure_repo_on_path()
    from scripts.prompt_safety import (
        UNTRUSTED_GITHUB_CONTENT_WARNING,
        wrap_untrusted_text,
    )

    files = "\n".join(f"- {path}" for path in case["files"])
    return "\n\n".join(
        [
            UNTRUSTED_GITHUB_CONTENT_WARNING,
            OFFLINE_INSTRUCTIONS,
            "PR Title:\n" + wrap_untrusted_text("pr_title", case["title"], ""),
            "PR Description:\n"
            + wrap_untrusted_text("pr_body", case["description"], ""),
            "Changed files:\n" + files,
            "Diff:\n" + wrap_untrusted_text("pr_diff", diff, ""),
        ]
    )


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def parse_findings(text: str) -> list[dict[str, Any]] | None:
    """Return findings from the last parseable JSON block, or None."""
    for block in reversed(_JSON_BLOCK_RE.findall(text or "")):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and isinstance(data.get("findings"), list):
            return [f for f in data["findings"] if isinstance(f, dict)]
        if isinstance(data, list):
            return [f for f in data if isinstance(f, dict)]
    return None


def _norm_path(path: str) -> str:
    path = (path or "").strip().lstrip("./")
    return path[2:] if path.startswith(("a/", "b/")) else path


def _same_file(a: str, b: str) -> bool:
    a, b = _norm_path(a), _norm_path(b)
    return bool(a and b) and (a == b or a.endswith("/" + b) or b.endswith("/" + a))


def _first_int(value: Any) -> int | None:
    match = re.search(r"\d+", str(value if value is not None else ""))
    return int(match.group()) if match else None


def _finding_text(finding: dict[str, Any]) -> str:
    return " ".join(
        str(finding.get(k, "")) for k in ("title", "category", "description")
    ).lower()


def match_findings(
    bugs: list[dict[str, Any]], findings: list[dict[str, Any]], tolerance: int = 3
) -> dict[str, Any]:
    """Assign findings to bugs; return caught bug ids, duplicates and FPs.

    A finding matches a bug in the same file when its line is within the bug's
    span +/- *tolerance*, or (failing that) when its text contains one of the
    bug's keywords. Each finding is assigned to at most one bug, preferring
    the nearest bug that is not yet caught. A second finding on an already
    caught bug is a duplicate, not a false positive.
    """
    caught: dict[str, int] = {}
    duplicates: list[int] = []
    optional_hits: list[int] = []
    false_positives: list[int] = []
    for idx, finding in enumerate(findings):
        same_file = [b for b in bugs if _same_file(finding.get("file", ""), b["file"])]
        line = _first_int(finding.get("line"))
        text = _finding_text(finding)

        def distance(bug: dict[str, Any], line: int | None = line) -> int:
            start, end = bug["lines"]
            if line is None:
                return 10**6
            return (
                0 if start <= line <= end else min(abs(line - start), abs(line - end))
            )

        candidates = [b for b in same_file if distance(b) <= tolerance]
        if not candidates:
            candidates = [
                b for b in same_file if any(k.lower() in text for k in b["keywords"])
            ]
        candidates.sort(key=lambda b: (b["id"] in caught, distance(b)))
        required = [b for b in candidates if not b.get("optional")]
        if required and required[0]["id"] not in caught:
            caught[required[0]["id"]] = idx
        elif required:
            duplicates.append(idx)
        elif candidates:
            optional_hits.append(idx)
        else:
            false_positives.append(idx)
    return {
        "caught": caught,
        "duplicates": duplicates,
        "optional_hits": optional_hits,
        "false_positives": false_positives,
    }


def keyword_fallback(bugs: list[dict[str, Any]], text: str) -> dict[str, int]:
    """Loose match used only when the reviewer emitted no parseable JSON."""
    lowered = (text or "").lower()
    caught = {}
    for bug in bugs:
        if bug.get("optional"):
            continue
        name = bug["file"].rsplit("/", 1)[-1].lower()
        if name in lowered and any(k.lower() in lowered for k in bug["keywords"]):
            caught[bug["id"]] = -1
    return caught


def score_run(case: dict[str, Any], reviewer: str, response: str) -> dict[str, Any]:
    """Score one reviewer response against one case's answer key."""
    findings = parse_findings(response)
    required = [b for b in case["bugs"] if not b.get("optional")]
    if findings is None:
        caught = keyword_fallback(required, response)
        matched = None
    else:
        matched = match_findings(case["bugs"], findings)
        caught = matched["caught"]
    fps = (
        [findings[i] for i in matched["false_positives"]]
        if matched is not None and findings is not None
        else None
    )
    return {
        "case": case["id"],
        "reviewer": reviewer,
        "parsed": findings is not None,
        "findings": findings,
        "bugs": [
            {
                "id": b["id"],
                "kind": b["kind"],
                "expected": reviewer in b.get("expected_by", []),
                "caught": b["id"] in caught,
            }
            for b in required
        ],
        "false_positives": fps,
        "duplicates": len(matched["duplicates"]) if matched else None,
        "optional_hits": len(matched["optional_hits"]) if matched else None,
    }


def summarize(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate scored runs per reviewer."""
    out: dict[str, Any] = {}
    by_reviewer: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for run in runs:
        by_reviewer[run["reviewer"]].append(run)
    for reviewer, items in sorted(by_reviewer.items()):
        c = Counter()
        per_kind: dict[str, Counter] = defaultdict(Counter)
        missed: list[str] = []
        for run in items:
            c["runs"] += 1
            c["errored"] += bool(run.get("error"))
            if run.get("error"):
                continue
            c["parsed"] += run["parsed"]
            for bug in run["bugs"]:
                c["all_n"] += 1
                c["all_caught"] += bug["caught"]
                if bug["expected"]:
                    c["expected_n"] += 1
                    c["expected_caught"] += bug["caught"]
                    per_kind[bug["kind"]]["n"] += 1
                    per_kind[bug["kind"]]["caught"] += bug["caught"]
                    if not bug["caught"]:
                        missed.append(f"{run['case']}:{bug['id']}")
            if run["false_positives"] is not None:
                c["fp_scored_runs"] += 1
                c["fp"] += len(run["false_positives"])
                c["fp_high"] += sum(
                    str(f.get("severity", "")).lower() in HIGH_SEVERITIES
                    for f in run["false_positives"]
                )
                if not run["bugs"]:
                    c["control_fp"] += len(run["false_positives"])
                    c["control_runs"] += 1
        out[reviewer] = {
            "totals": dict(c),
            "per_kind": {k: dict(v) for k, v in sorted(per_kind.items())},
            "missed": missed,
        }
    return out


def format_report(summary: dict[str, Any]) -> str:
    """Render the per-reviewer summary as plain text."""
    lines = []
    for reviewer, data in summary.items():
        t = data["totals"]
        lines += [
            f"{reviewer}",
            f"  recall (expected bugs) : {pct(t.get('expected_caught', 0), t.get('expected_n', 0))}",
            f"  recall (all bugs)      : {pct(t.get('all_caught', 0), t.get('all_n', 0))}",
            f"  false positives        : {t.get('fp', 0)} total, {t.get('fp_high', 0)} high/critical"
            f" over {t.get('fp_scored_runs', 0)} scored runs",
            f"  clean-control findings : {t.get('control_fp', 0)} over {t.get('control_runs', 0)} runs",
            f"  JSON parsed            : {t.get('parsed', 0)}/{t.get('runs', 0)} runs"
            f" ({t.get('errored', 0)} errored)",
        ]
        for kind, k in data["per_kind"].items():
            lines.append(f"    {kind:24} {pct(k.get('caught', 0), k.get('n', 0))}")
        if data["missed"]:
            lines.append("  missed: " + ", ".join(data["missed"]))
        lines.append("")
    return "\n".join(lines).rstrip()


# ---------------------------------------------------------------------------
# Live run
# ---------------------------------------------------------------------------


def _build_plugin() -> Any:
    from google.adk.plugins.base_plugin import BasePlugin

    class BlockAllTools(BasePlugin):
        """Answer every tool call with an error so nothing leaves the process."""

        def __init__(self) -> None:
            super().__init__(name="review-eval-offline")
            self.calls: list[str] = []
            self.model_calls: list[dict[str, Any]] = []

        async def after_model_callback(self, *, callback_context, llm_response):
            self.model_calls.append(usage_from_response(callback_context, llm_response))
            return None

        async def before_tool_callback(self, *, tool, tool_args, tool_context):
            self.calls.append(tool.name)
            return {
                "status": "error",
                "error": (
                    "Tools are disabled in offline evaluation. Review the diff "
                    "in the message and reply with your findings."
                ),
            }

    return BlockAllTools()


async def run_review(
    reviewer: str,
    case: dict[str, Any],
    *,
    timeout: float,
    rates: dict[str, dict[str, float]] | None = None,
) -> dict[str, Any]:
    """Run one reviewer on one case and return its scored result."""
    import importlib

    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.genai import types

    from slack_orchestrator.callbacks import (
        clear_authorization_context,
        set_authorization_context,
    )
    from src.adk.runtime import default_run_config, wrap_app

    agent = importlib.import_module(REVIEWERS[reviewer]).root_agent
    plugin = _build_plugin()
    sessions = InMemorySessionService()
    session_id = "review-eval-" + secrets.token_hex(6)
    await sessions.create_session(
        app_name=reviewer, user_id="review-eval", session_id=session_id
    )
    set_authorization_context(
        "all", "review-eval@example.com", "write", session_id=session_id
    )
    runner = Runner(
        app=wrap_app(name=reviewer, root_agent=agent, plugins=[plugin]),
        session_service=sessions,
    )
    prompt = build_prompt(case, render_diff(case["diff"]))
    texts: list[str] = []
    started = time.monotonic()
    error = None

    async def consume() -> None:
        async for event in runner.run_async(
            user_id="review-eval",
            session_id=session_id,
            new_message=types.Content(role="user", parts=[types.Part(text=prompt)]),
            run_config=default_run_config(max_llm_calls=6),
        ):
            if event.error_code:
                raise RuntimeError(f"{event.error_code}: {event.error_message}")
            if event.content:
                texts.extend(
                    p.text
                    for p in event.content.parts or []
                    if p.text and not p.thought
                )

    try:
        await asyncio.wait_for(consume(), timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - report and continue
        error = f"{type(exc).__name__}: {str(exc)[:300]}"
    finally:
        clear_authorization_context(session_id=session_id)
        await runner.close()
    response = "\n".join(texts)
    result = score_run(case, reviewer, response)
    result.update(
        error=error,
        tools_attempted=plugin.calls,
        seconds=round(time.monotonic() - started, 1),
        usage=usage_fields(plugin.model_calls, rates or {}),
        response=response,
    )
    return result


async def run_all(
    reviewers: list[str],
    cases: list[dict[str, Any]],
    *,
    repeat: int,
    concurrency: int,
    timeout: float,
    rates: dict[str, dict[str, float]] | None = None,
) -> list[dict[str, Any]]:
    """Run every (reviewer, case, repeat) combination with bounded concurrency."""
    sem = asyncio.Semaphore(concurrency)
    jobs = [(r, c, i) for r in reviewers for c in cases for i in range(repeat)]

    async def one(reviewer: str, case: dict[str, Any], rep: int) -> dict[str, Any]:
        async with sem:
            result = await run_review(reviewer, case, timeout=timeout, rates=rates)
        result["repeat"] = rep
        caught = sum(b["caught"] for b in result["bugs"])
        fps = result["false_positives"]
        print(
            f"{reviewer:18} {case['id']:26} caught {caught}/{len(result['bugs'])}"
            f" fp={'?' if fps is None else len(fps)}"
            + (f" ERROR {result['error']}" if result["error"] else "")
        )
        return result

    return list(await asyncio.gather(*(one(*job) for job in jobs)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--env-file", default=".env")
    parser.add_argument(
        "--reviewer", action="append", choices=sorted(REVIEWERS), help="Default: both"
    )
    parser.add_argument("--case", action="append", help="Run only this case id")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=300.0)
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
    try:
        cases = load_cases()
    except ValueError as exc:
        print(f"INVALID {exc}")
        raise SystemExit(1) from exc
    problems = validate_cases(cases)
    if problems:
        for problem in problems:
            print(f"INVALID {problem}")
        raise SystemExit(1)
    n_bugs = sum(1 for c in cases for b in c["bugs"] if not b.get("optional"))
    print(f"Dataset OK: {len(cases)} cases, {n_bugs} planted bugs")
    if args.validate_only:
        return

    load_model_env(args.env_file)
    if not endpoint_configured():
        skip_or_fail("review eval", require=args.require_endpoint)

    if args.case:
        cases = [c for c in cases if c["id"] in set(args.case)]
    reviewers = args.reviewer or sorted(REVIEWERS)
    runs = asyncio.run(
        run_all(
            reviewers,
            cases,
            repeat=args.repeat,
            concurrency=args.concurrency,
            timeout=args.timeout,
            rates=load_rates(args.rates),
        )
    )
    summary = summarize(runs)
    perf = {
        reviewer: latency_cost_summary([r for r in runs if r["reviewer"] == reviewer])
        for reviewer in reviewers
    }
    print()
    print(format_report(summary))
    for reviewer, block in perf.items():
        print()
        print(format_latency_cost(reviewer, block))

    from src.config.settings import settings

    path = write_results(
        "review",
        {
            "meta": {
                "models": {
                    "code_reviewer": settings.CODE_REVIEWER_AGENT_MODEL,
                    "security_reviewer": settings.SECURITY_REVIEWER_AGENT_MODEL,
                },
                "repeat": args.repeat,
                "cases": [c["id"] for c in cases],
            },
            "summary": summary,
            "latency_cost": perf,
            "runs": runs,
        },
        args.out,
    )
    shown = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
    print(f"\nResults written to {shown}")


if __name__ == "__main__":
    main()
