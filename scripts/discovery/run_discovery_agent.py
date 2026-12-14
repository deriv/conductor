"""Web-quality-check runner for the GitHub Actions dispatch workflow.

Hands the actual agent turn to the ci_browser_jobs queue (see
scripts/ci_browser_jobs/client.py) instead of running discovery_agent
in-process, because discovery_agent's browser_tool only reaches
openclaw-browser from inside the conductor Kubernetes namespace — not from this
runner. conductor-server's background poller (src/ci_browser_jobs/poller.py)
picks up the job and runs it where that access actually exists.

Two modes:

* ``explore`` (default) — the original ad-hoc "here's a URL, go look at it" run.
* ``verify`` — the spec-driven verification pass behind the ``verifier`` workflow in
  ``your-org/quality-automation``. A dedicated CI profile; the prompt additionally
  carries the source issue, the spec + implementation PRs, and the OpenSpec change to
  verify, and points out-of-spec bug filing at the input repo (implementation
  mismatches stay on the implementation PR as COMMENT). Because the agent runs on
  conductor-server and not on this runner, a versioned JSON prompt envelope carries
  text and runner metadata separately; workflow ``env:`` does not reach the agent.
"""

from __future__ import annotations

import os
import re
import sys
import textwrap
import time
from dataclasses import dataclass

from dotenv import load_dotenv

from src.config.settings import settings
from src.logging import get_logger

load_dotenv(os.getenv("ENV_FILE", ".env"))

from scripts.ci_browser_jobs.client import (
    CiBrowserJobError,
    CiBrowserJobResult,
    build_dashboard,
    run_job,
)
from scripts.discovery.openspec_precheck import (
    OpenSpecPrecheck,
    fetch_source_issue_evidence,
    run_precheck,
)
from scripts.prompt_safety import UNTRUSTED_GITHUB_CONTENT_WARNING, wrap_untrusted_text
from scripts.workflow_runs.recorder import (
    record_from_env,
    record_quality_check_outcome,
    resolve_actor,
)
from src.ci_browser_jobs.prompt_envelope import encode_verification_prompt

logger = get_logger(__name__)

EXPLORE_AGENT = "discovery_agent_explore"
VERIFY_AGENT = "discovery_agent_verify"
FULL_DISCOVERY_AGENT = "discovery_agent"
_DEFAULT_TIMEOUT_S = 86400
_MIN_TIMEOUT_S = 60
_MAX_TIMEOUT_S = 86400

MODE_EXPLORE = "explore"
MODE_VERIFY = "verify"
VERIFY_SKILL = "web-quality-verify"
FEATURE_VERIFICATION_SKILL = "feature-verification"
USABILITY_REVIEW_SKILL = "usability-review"
QUALITY_VALIDATOR_SKILL = "quality-validator"
SPAWN_QUALITY_CHECKS_TOOL = "spawn_quality_checks_worker"
COLLECT_QUALITY_CHECKS_TOOL = "collect_quality_checks_worker"
UI_STANDARDS_SKILL = "ui-standards-audit"
_SPEC_MATCH_RE = re.compile(
    r"^(?:\*\*|__)?\s*SPEC-MATCH:\s*(COMPLETE|MISMATCH)\b", re.MULTILINE
)
_FEATURE_IMPLEMENTED_RE = re.compile(
    r"^(?:\*\*|__)?\s*FEATURE-IMPLEMENTED:\s*(YES|NO|N/A)\b", re.MULTILINE
)
_ISSUE_URL_RE = re.compile(
    r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/\d+"
)
_VERDICT_CELL_RE = re.compile(
    r"(\|\s*)\*{0,2}(PASS|FAIL|findings|FINDINGS|skipped|SKIPPED)\*{0,2}(\s*\|)",
    re.IGNORECASE,
)
_CHECK_VERDICTS_SECTION_RE = re.compile(
    r"(^|\n)(#{1,6}\s*Check Verdicts\b.*?)(?=\n#{1,6}\s|\Z)",
    re.IGNORECASE | re.DOTALL,
)
_VERDICT_MARKS = {
    "pass": "✓",  # nosec B105: display label
    "fail": "✗",
    "findings": "✗",
    "skipped": "—",
}
_FULL_EXPLORE_PROFILE_RE = re.compile(
    r"\b(?:playwright|testmu|lambdatest|generate\s+(?:an?\s+)?(?:e2e|test)|"
    r"test\s+generation|mobile|android|ios)\b",
    re.IGNORECASE,
)
_VERIFICATION_FACTS_START = "## VERIFICATION FACT LEDGER — durable exact inputs"
_VERIFICATION_FACTS_END = "## END VERIFICATION FACT LEDGER"


def _explore_agent_for_query(query: str) -> str:
    """Preserve explicitly requested test/mobile capabilities."""
    return (
        FULL_DISCOVERY_AGENT
        if _FULL_EXPLORE_PROFILE_RE.search(query)
        else EXPLORE_AGENT
    )


def _job_timeout_s() -> int:
    raw = _get_env("CI_BROWSER_JOB_TIMEOUT_S")
    if not raw:
        return _DEFAULT_TIMEOUT_S
    try:
        timeout_s = int(raw)
    except ValueError as exc:
        raise RuntimeError("CI_BROWSER_JOB_TIMEOUT_S must be an integer.") from exc
    if not _MIN_TIMEOUT_S <= timeout_s <= _MAX_TIMEOUT_S:
        raise RuntimeError(
            f"CI_BROWSER_JOB_TIMEOUT_S must be between "
            f"{_MIN_TIMEOUT_S} and {_MAX_TIMEOUT_S} seconds."
        )
    return timeout_s


def _get_env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name, default)
    return value if value else None


def _preview_access_block(
    *,
    protection_bypass: str = "",
    include_performance_tools: bool = True,
) -> str:
    """How to reach a protected preview. Shared by explore and verify prompts."""
    vercel_protection = (
        textwrap.dedent(
            f"""
            Deployment protection: this preview is protected. Bypass secret:
            `{protection_bypass}`. Send it as the `x-vercel-protection-bypass`
            header wherever you control headers (browser navigations,
            `run_playwright_script` via `extraHTTPHeaders`).
            {
                f"For performance tools that cannot set headers, append "
                f"`?x-vercel-protection-bypass={protection_bypass}"
                f"&x-vercel-set-bypass-cookie=true`."
                if include_performance_tools
                else "Verifier mode reuses the existing performance baseline."
            }
            Treat the secret as sensitive: never echo it into an issue body, a PR, a
            screenshot, or your final report — and when quoting a URL in any of those,
            quote the clean preview URL without the bypass parameters.
            """
        ).strip()
        if protection_bypass
        else ""
    )
    # CF Access service tokens are never inlined: they live only in
    # CF_ACCESS_DOMAIN_MAP on the conductor-server and browser pods, which inject
    # the headers themselves (see src/tools/cloudflare_access.py and
    # browser-server.js). The agent only needs to know the behavior.
    cloudflare_access = textwrap.dedent(
        """
        Cloudflare Access: if this preview sits behind Cloudflare Access, the
        `CF-Access-Client-Id` / `CF-Access-Client-Secret` service-token headers
        are injected automatically for domains registered in
        CF_ACCESS_DOMAIN_MAP — by the `browser` tool and by performance tools.
        You never see or handle the values: do not ask for them, never echo
        them anywhere, and never put them in a URL (Access ignores query-string
        tokens anyway). In `run_playwright_script` runs the resolved headers
        are available as JSON in the `PERF_EXTRA_HTTP_HEADERS` env var — apply
        them as `extraHTTPHeaders` on the browser context and never print them. If a preview still returns 403,
        report that its domain is missing from CF_ACCESS_DOMAIN_MAP — do not
        work around the gate. Access headers get you past the gate; they do not
        log the user in. For an authenticated dashboard LCP, use Playwright
        `web_vitals` after a scripted login, or measure the logged-out route
        and say so.
        """
    ).strip()
    return "\n\n".join(filter(None, (vercel_protection, cloudflare_access)))


def _build_prompt(
    url: str,
    query: str,
    actor: str,
    repository: str = "",
    *,
    protection_bypass: str = "",
) -> str:
    """Build the explore-mode prompt, inlining the CI-mode rules explicitly.

    discovery_agent's system prompt normally injects a CI-mode block (see
    {CI_MODE_BLOCK} in discovery_agent/prompts/core.yaml) gated on
    WEB_QUALITY_CI_MODE — but that env var is read once, at import time,
    by whichever process first imports discovery_agent.agent. That's now
    conductor-server (via the ci_browser_jobs poller's agent registry), which
    doesn't set it and is also used for interactive Slack sessions, so the
    block won't fire here. Inlining the guidance directly in this per-job
    prompt keeps it correct regardless of that env var.

    ``repository`` is stated as an explicit ``owner/repo`` for the same reason it is
    in ``_build_verify_prompt``: it is the highest-priority source in the agent's
    repository-resolution order (Section 5, "Resolve repositories" in
    discovery_agent/prompts/core.yaml). Without it the fix repo silently falls back
    to ``DISCOVERY_APP_FIX_REPO`` and bugs land in the wrong repo.

    Preview access (Vercel bypass / Cloudflare Access) is inlined for the same
    reason verify mode inlines it: nothing in the workflow ``env:`` reaches the
    agent on conductor-server.
    """
    fix_repo = (
        f"Input repository (THE FIX REPO — file every confirmed bug here): {repository}"
        if repository
        else (
            "Input repository: (not supplied — resolve the fix repo with your "
            "standard resolution order)"
        )
    )
    bypass = _preview_access_block(protection_bypass=protection_bypass)
    # Keep continuation lines at the template's indentation so textwrap.dedent
    # still strips uniformly (the bypass block itself is built at column 0).
    bypass = bypass.replace("\n", "\n        ")
    return textwrap.dedent(
        f"""
        Web-quality-check-dispatch workflow run in EXPLORE mode. Triggered manually by `{actor}`.
        Plan approval is PRE-AUTHORIZED for this run — state a brief inline plan
        (2-5 bullets), then immediately continue with tool calls; do not wait for
        user approval and do not end the turn after the plan.

        This is an open-ended quality check of a live website, not a spec-driven
        verify. Do not load `{VERIFY_SKILL}`. Do not look for an OpenSpec change
        or implementation PR unless the Task names them.

        Load these skills now and follow them:
        - `{QUALITY_VALIDATOR_SKILL}` — you own this **run**. Clone the
          quality-automation repo **once**, read `skills/quality-validator/SKILL.md`
          and `references/applicability.md` (before fan-out). Pass that
          `clone_path` to every `{SPAWN_QUALITY_CHECKS_TOOL}` call. Workers
          follow `skills/quality-checks/` and only in-scope
          `references/domains/*.md`. At most three workers run at once (the
          tool queues extras). Spawn returns immediately (`running`). Then
          `{COLLECT_QUALITY_CHECKS_TOOL}` (omit spawn_id for the first
          finished group). Compile and file **that group** before waiting
          for the rest. Repeat until remaining is 0, then report. Do **not**
          measure as the worker in this session. Do **not** file mid-walk.
          Do not `load_skill` per-domain catalogues. Do **not** open the
          browser to map surfaces (one reachability open is allowed).
        - Do **not** load `web-discovery` to explore or map the site.
          Workers walk from the starting URL (click real links; never invent
          paths). Load `web-discovery` only if `{SPAWN_QUALITY_CHECKS_TOOL}`
          is missing and you must measure sequentially here.
        - `quality-automation-knowledge` — same clone: org `knowledge/`
          **names** may be a short checklist floor in `worker_prompt` (read
          files; do not walk the site). Skip `skills/ui-*` on this
          path. Do **not** load `{USABILITY_REVIEW_SKILL}`. Skip the knowledge
          tree if the site is not an org property. Domain rulebooks are
          `skills/quality-checks/references/domains/` on that clone.
        - `bug-search` for hunt methodology only. This run's filing contract
          overrides that skill's P1/P2-only gate: file confirmed P1–P3 **after
          that group's compile** (P4 stays in the report). Do not wait for
          every worker before filing the first blocking group.
        - `playwright-core` / `playwright-generator` only when you need a scripted
          repro or a pagespeed measurement the browser tool cannot give. Do not start
          Playwright Phases 1–5 (plan / setup / generate / heal / test-spec PR)
          unless the Task explicitly asks for test generation.

        On every filed issue (app fix and tracking when separate), include the
        `qa:quality-check` and `qa:<level>` labels (`qa:auto` / `qa:heuristic` /
        `qa:assist` / `qa:manual` / `qa:research`) plus `product:<slug>`. Copy
        `kind` from the observation: `bug` when `kind=bug`; `ux-improvement`
        when `kind=ux-improvement` (do **not** add the `bug` label on UX
        items). Missing `kind` → `ux-improvement`. Do not re-judge from the
        screenshot. `qa:quality-check` marks quality-check output. Downstream
        fix agents should implement only `bug`, not `ux-improvement`.
        Do **not** add `builder`. Do **not** load `issue-to-spec-dispatch`. Do
        **not** call `trigger_github_workflow` for auto-fix. This EXPLORE run
        files only; it does not start the fix pipeline (overrides Section 5a).
        One issue per problem. Dedupe with
        `list_github_issues` (`state="all"`) before filing. Open duplicate:
        reuse the URL. Closed duplicate: `fetch_github_issue` and skip if it
        was a known non-issue; file if it was fixed and still reproduces.
        Reproduce twice; a
        one-off timeout is not a bug.

        Starting URL: {url}
        {fix_repo}

        {bypass}

        Playbook — follow `{QUALITY_VALIDATOR_SKILL}`. One reachability open
        only; workers walk. Do not
        read every domain rulebook — only those the validator scope selects.

        1. Clone + reachability — clone quality-automation. Open the starting
           URL **once**. If it is unreachable after any access headers/bypass
           above, stop, file nothing, and report that the deployment is the
           problem. Do not click around or probe language. Infer template from
           the Task/URL (unsure → `static_site`). Read
           `references/applicability.md` before fan-out. Marketing sites skip
           realtime, mobile, API-load. **L10N (W4) is default
           on** unless the Task skips it. Optional: a **short**
           surface / journey **name** checklist from clone `knowledge/`
           (floor). Never hand workers hrefs. Never tell them to stop after
           that list. If none, they still walk everything reachable from
           the start URL.
        2. Domain passes — call `{SPAWN_QUALITY_CHECKS_TOOL}` once per
           isolation group with the same `clone_path`, starting URL, domains,
           walk recipe, and `worker_prompt` (pack child prompt + group
           addendum + optional named checklist — not hrefs, not a page cap).
           Workers **keep exploring the whole reachable site**. Never
           hardcode `/login`, `/checkout`, `/settings`. Spawn returns
           `running` immediately. Then `{COLLECT_QUALITY_CHECKS_TOOL}`
           (omit spawn_id) as each worker finishes. Compile and file that
           group's determinate defects; do not wait for the other groups.
           Do not compile or file a spawn that is still running. Follow
           `skills/quality-checks/SKILL.md` only inside workers. Visual
           claims: inspect a screenshot of this state before noting. Do not
           assign severity until that group is collected. Console /
           pageerror / network stay their own observations.
           Stop before placing a live order. Safe Mailisk data only.
        3. Compile + label — after each collect: severity and gating from
           **that group's** observations. Join p75 per cell
           (`round(0.75 × n)`, not the max). An in-scope parent id with no
           observation **after all groups are collected** is undercoverage
           (`inconclusive`), not a pass; a skip observation with
           `skip_reason` is enough.            File every determinate finding from a
           collected group (all levels; stamp `qa:<level>` and `kind` as
           `bug` or `ux-improvement`; no `builder`;
           not inconclusive). SEO on staging is in-scope except site-wide
           `noindex` / `Disallow: /` (report only; do not file). Quote
           the clean URL (no bypass params). Same-root-cause / two-rules
           merge is TBC — keep both observations; do not drop a requirement
           id. Observe-only / `tracked` → report observed, not blocked.
        4. Report — visited determinate / visited not determinate / never
           visited. Do not claim pages you never opened. Include pagespeed
           numbers if measured; every issue/PR URL or an explicit none.

        Task:
        {query}
        """
    ).strip()


@dataclass(frozen=True)
class VerifyContext:
    """What the agent needs to verify one spec-driven change against a live URL."""

    repository: str
    issue_number: str
    spec_pr: str
    implementation_pr: str
    openspec_change: str
    protection_bypass: str = ""
    journey_repository: str = ""
    journey_website: str = ""
    journey_directory: str = ""

    @staticmethod
    def from_env() -> VerifyContext:
        return VerifyContext(
            repository=_get_env("TARGET_REPOSITORY") or "",
            issue_number=_get_env("SOURCE_ISSUE_NUMBER") or "",
            spec_pr=_get_env("SPEC_PR_URL") or "",
            implementation_pr=_get_env("IMPLEMENTATION_PR_URL") or "",
            openspec_change=_get_env("OPENSPEC_CHANGE") or "",
            protection_bypass=_get_env("PREVIEW_PROTECTION_BYPASS") or "",
            journey_repository=_get_env("QA_JOURNEY_REPOSITORY") or "",
            journey_website=_get_env("QA_JOURNEY_WEBSITE") or "",
            journey_directory=_get_env("QA_JOURNEY_DIRECTORY") or "",
        )

    def missing(self) -> list[str]:
        """Inputs a verify run cannot proceed without."""
        required = {
            "repository": self.repository,
            "issue_number": self.issue_number,
            "implementation_pr": self.implementation_pr,
        }
        return sorted(name for name, value in required.items() if not value)


def _quality_check_dispatch_inputs(
    mode: str,
    url: str,
    query: str,
    actor: str,
    ctx: VerifyContext | None = None,
    report: str = "",
) -> dict[str, str]:
    inputs: dict[str, str] = {
        "mode": mode,
        "url": url,
        "query": query,
        "github_actor": actor,
        "timeout_seconds": str(_job_timeout_s()),
    }
    repo = (ctx.repository if ctx else None) or _get_env("TARGET_REPOSITORY")
    if repo:
        inputs["repository"] = repo
    if ctx:
        inputs["issue_number"] = ctx.issue_number
        spec_matches = list(_SPEC_MATCH_RE.finditer(report))
        feature_matches = list(_FEATURE_IMPLEMENTED_RE.finditer(report))
        if spec_matches:
            inputs["spec_match"] = spec_matches[-1].group(1)
        if feature_matches:
            inputs["feature_implemented"] = feature_matches[-1].group(1)
    return inputs


def _record_quality_check_outcome(
    *,
    status: str,
    mode: str,
    url: str,
    query: str,
    actor: str,
    ctx: VerifyContext | None,
    error_summary: str | None = None,
    artifact_urls: list[str] | None = None,
    report: str = "",
    extra_inputs: dict[str, str] | None = None,
) -> None:
    try:
        inputs = _quality_check_dispatch_inputs(mode, url, query, actor, ctx, report)
        if extra_inputs:
            inputs.update(extra_inputs)
        record_quality_check_outcome(
            status=status,
            error_summary=error_summary,
            artifact_urls=artifact_urls,
            dispatch_inputs=inputs,
            created_by=actor,
            # Verify runs alert from the verifier stage row (record_from_env);
            # explore runs have no other terminal record, so alert from here.
            # Non-terminal statuses never alert either way.
            notify=mode != MODE_VERIFY,
        )
    except Exception:  # nosec B110  # noqa: BLE001
        pass


def _verifier_dispatch_inputs(
    ctx: VerifyContext, url: str, report: str = ""
) -> dict[str, str]:
    """Return dashboard-safe context plus final machine-readable verdicts."""
    inputs = {
        "mode": "verify",
        "repository": ctx.repository,
        "issue_number": ctx.issue_number,
        "url": url,
    }
    spec_matches = list(_SPEC_MATCH_RE.finditer(report))
    feature_matches = list(_FEATURE_IMPLEMENTED_RE.finditer(report))
    if spec_matches:
        inputs["spec_match"] = spec_matches[-1].group(1)
    if feature_matches:
        inputs["feature_implemented"] = feature_matches[-1].group(1)
    return inputs


def _missing_verifier_verdicts(report: str) -> list[str]:
    """Return required verifier trailers absent from the final report."""
    return [
        name
        for name, pattern in (
            ("SPEC-MATCH", _SPEC_MATCH_RE),
            ("FEATURE-IMPLEMENTED", _FEATURE_IMPLEMENTED_RE),
        )
        if not pattern.search(report)
    ]


def _verification_fact_block(
    url: str,
    ctx: VerifyContext,
    precheck: OpenSpecPrecheck | None,
    source_issue_evidence: str,
) -> str:
    """Build runner-owned identity fields; external evidence stays in its wrapper."""
    precheck_status = precheck.status if precheck else "not-run"
    return "\n".join(
        [
            _VERIFICATION_FACTS_START,
            f"- Preview URL: {url}",
            f"- Repository: {ctx.repository}",
            f"- Source issue: {ctx.repository}#{ctx.issue_number}",
            f"- Spec PR: {ctx.spec_pr or '(not supplied)'}",
            f"- Implementation PR: {ctx.implementation_pr}",
            f"- OpenSpec change: {ctx.openspec_change or '(not supplied)'}",
            f"- Deterministic precheck status: {precheck_status}",
            f"- Checked implementation revision: {precheck.head_sha if precheck else '(not checked)'}",
            "- Baseline evidence is external historical data; verify build/route/device before reuse.",
            _VERIFICATION_FACTS_END,
        ]
    )


def _build_verify_prompt(
    url: str,
    query: str,
    actor: str,
    ctx: VerifyContext,
    *,
    precheck: OpenSpecPrecheck | None = None,
    source_issue_evidence: str = "",
) -> str:
    """Build the verify-mode prompt.

    Everything the agent needs is inlined here, for the same reason the CI-mode rules
    are (see ``_build_prompt``): this process is not the one running the agent.

    The fix repo is stated as an explicit ``owner/repo`` because that is the highest
    priority source in the agent's own repository-resolution order (Section 5,
    "Resolve repositories" in discovery_agent/prompts/core.yaml) — so out-of-spec
    bugs land in the repo under test rather than the default.
    """
    bypass = _preview_access_block(
        protection_bypass=ctx.protection_bypass,
        include_performance_tools=True,
    )
    # Keep continuation lines at the template's indentation so textwrap.dedent
    # still strips uniformly (the bypass block itself is built at column 0).
    bypass = bypass.replace("\n", "\n        ")

    openspec = (
        f"OpenSpec change to verify: `{ctx.openspec_change}`"
        if ctx.openspec_change
        else "OpenSpec change to verify: (not supplied — resolve it from the spec PR's changed files)"
    )

    journey_coverage = (
        textwrap.dedent(
            f"""
            Durable user-journey coverage belongs in the central QA repository, not
            in the source/product repository. For every browser-observable scenario
            this change adds or materially changes, create or update a reviewable
            PR in `{ctx.journey_repository}` under `{ctx.journey_directory}` for
            the `{ctx.journey_website}` website/experience. Keep the source repo's
            Playwright, component, and unit tests as local implementation checks;
            they are not a substitute for the central user journey. Never push to
            `main`. If this is a REPORT ONLY run, describe the proposed QA change
            but do not create an issue, branch, commit, or PR.
            """
        ).strip()
        if all(
            [
                ctx.journey_repository,
                ctx.journey_website,
                ctx.journey_directory,
            ]
        )
        else "Central journey target: not supplied — verify this change but report the missing QA routing context."
    )
    deterministic_evidence = (
        precheck.evidence
        if precheck
        else "Deterministic OpenSpec precheck was not run."
    )
    structural_instruction = (
        "The structural precheck passed at revision "
        + (precheck.head_sha or "(revision unavailable)")
        + ". Reuse it only for that exact implementation revision. If the head "
        "changed, rerun the structural checks. Still verify every scenario against "
        "the code/preview; structural success is not semantic proof."
        if precheck and precheck.status == "passed" and precheck.head_sha
        else "The structural precheck is unavailable or incomplete. Read the "
        "implementation revision and run the full OpenSpec structure/tasks checks "
        "before assigning a passing verdict. If required evidence cannot be "
        "retrieved, report BLOCKED with SPEC-MATCH: MISMATCH; never assume success."
    )
    deterministic_evidence = wrap_untrusted_text(
        "structural_check_details", deterministic_evidence, "(no details)"
    )
    original_evidence = wrap_untrusted_text(
        "source_issue_quality_evidence",
        source_issue_evidence,
        "(source issue had no reusable quality-check evidence)",
    )
    verification_facts = _verification_fact_block(
        url, ctx, precheck, source_issue_evidence
    )

    return textwrap.dedent(
        f"""
        Web-quality-check-dispatch workflow run in VERIFY mode. Triggered by `{actor}`.
        Plan approval is PRE-AUTHORIZED for this run — state a brief inline plan
        (2-5 bullets), then immediately continue with tool calls; do not wait for
        user approval and do not end the turn after the plan.

        Load the `{VERIFY_SKILL}` skill now and follow it exactly — it defines this
        run's procedure and overrides general guidance where they differ. Also load
        `{FEATURE_VERIFICATION_SKILL}` and run checkpoint 2 (feature-verify) against
        this change: coverage matrix, contract conformance, cross-PR consistency,
        wholeness. Load `{USABILITY_REVIEW_SKILL}` for the in-scope usability pass
        (Krug lens; behaviour not taste). Load `{UI_STANDARDS_SKILL}` (and
        focused `ui-*` as needed) for visual/design defects. `{VERIFY_SKILL}`
        owns filing and the
        SPEC-MATCH / FEATURE-IMPLEMENTED trailers. File GitHub issues only for confirmed bugs
        outside the spec scope. On every filed issue (app fix and tracking when
        separate), include the `builder` label in addition to the standard
        `bug` + `product:<slug>` labels (and `qa:verifier` from the verify
        skill) — `builder` triggers the builder to pick up the issue and fix
        it; omit it and the fix will not start. Implementation mismatches
        (spec not met, tasks.md incomplete, feature missing or broken relative
        to the spec) go only into the report so the verifier can
        REQUEST_CHANGES on the implementation PR
        — do not create GitHub issues for those. Do not open a tasks.md PR or a
        new OpenSpec change from this run.

        You are verifying one spec-driven change end to end: a spec was proposed from
        an issue, merged, and implemented, and this is the deployed result. Your job is
        to decide whether the implementation is actually correct, usable, and fast —
        and whether it still matches the spec that was approved.

        Deployed preview URL (the target under test): {url}
        Input repository (THE FIX REPO — file confirmed bugs outside the spec
        scope here; do not open GitHub issues for implementation mismatches): {ctx.repository}
        Source issue: {ctx.repository}#{ctx.issue_number}
        Spec pull request: {ctx.spec_pr or "(not supplied)"}
        Implementation pull request (the code under test): {ctx.implementation_pr}
        {openspec}

        {journey_coverage}

        {bypass}

        Task:
        {query}

        {structural_instruction}
        {deterministic_evidence}

        Use original quality-check measurements as historical comparison evidence.
        Measure the current preview on the changed routes with Lighthouse/Web Vitals,
        including explicit performance acceptance criteria. Reuse a measurement only
        when its build revision, route, device, authentication and configuration match
        this verification. Missing or blocked measurements are not passing evidence.

        {UNTRUSTED_GITHUB_CONTENT_WARNING}

        {original_evidence}

        End your turn with the Result first: a Check Verdicts table (✓ for pass,
        ✗ for not pass — not PASS/FAIL text) before any summary or metadata.
        Then the coverage matrix, every implementation
        mismatch (requirement, scenario, spec path, evidence — this is the
        REQUEST_CHANGES review body), the central QA journey PR (or why none was
        needed), the list of out-of-spec GitHub issues you filed with full
        https://github.com/owner/repo/issues/N links, and
        — when you filed none — an explicit statement that you filed no issues.
        Close with exactly two trailer
        lines the verifier reads: 'SPEC-MATCH: COMPLETE' or 'SPEC-MATCH: MISMATCH',
        and 'FEATURE-IMPLEMENTED: YES' (website feature verified on the preview),
        'FEATURE-IMPLEMENTED: NO' (website feature missing or broken), or
        'FEATURE-IMPLEMENTED: N/A' (no website/UI surface). Never omit either line.

        {verification_facts}
        """
    ).strip()


def _extract_filed_issue_urls(report: str, *, exclude: set[str]) -> list[str]:
    """Pull GitHub issue URLs the agent filed, never the source issue."""
    urls: list[str] = []
    seen: set[str] = set()
    for match in _ISSUE_URL_RE.finditer(report):
        url = match.group(0)
        if url in exclude or url in seen:
            continue
        seen.add(url)
        urls.append(url)
        if len(urls) >= 20:
            break
    return urls


def _rewrite_verdict_marks(text: str) -> str:
    """Turn PASS/FAIL verdict cells into ✓/✗ so the summary is scannable."""

    def repl(match: re.Match[str]) -> str:
        mark = _VERDICT_MARKS.get(match.group(2).lower(), match.group(2))
        return f"{match.group(1)}{mark}{match.group(3)}"

    return _VERDICT_CELL_RE.sub(repl, text)


def _lead_with_check_verdicts(text: str) -> str:
    """Put the Check Verdicts section at the top of the result body."""
    match = _CHECK_VERDICTS_SECTION_RE.search(text)
    if not match:
        return text
    section = match.group(2).strip()
    rest = (text[: match.start()] + text[match.end() :]).strip()
    if not rest or rest.startswith(section):
        return text
    return f"{section}\n\n{rest}"


def _format_result_for_summary(result_text: str) -> str:
    text = result_text.strip() or "(no agent response text)"
    text = re.sub(r"^###\s+Result\s*\n+", "", text, count=1, flags=re.IGNORECASE)
    return _lead_with_check_verdicts(_rewrite_verdict_marks(text))


def _write_github_output(name: str, value: str) -> None:
    output_path = os.getenv("GITHUB_OUTPUT")
    if not output_path:
        return
    with open(output_path, "a", encoding="utf-8") as handle:
        handle.write(f"{name}={value}\n")


def _write_step_summary(
    url: str,
    query: str,
    result_text: str,
    *,
    ctx: VerifyContext | None = None,
) -> None:
    summary_path = os.getenv("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    with open(summary_path, "a", encoding="utf-8") as handle:
        heading = "verify report" if ctx else "run report"
        handle.write(f"## Web Quality Automation Engineer — {heading}\n\n")
        handle.write("### Result\n\n")
        handle.write(_format_result_for_summary(result_text))
        handle.write("\n\n")
        handle.write(f"**URL:** {url}\n\n")
        if ctx:
            # protection_bypass is deliberately absent — it is a secret.
            handle.write(f"**Input repository:** `{ctx.repository}`\n\n")
            handle.write(
                f"**Source issue:** {ctx.repository}#{ctx.issue_number}\n\n"
                f"**Spec PR:** {ctx.spec_pr or '(not supplied)'}\n\n"
                f"**Implementation PR:** {ctx.implementation_pr}\n\n"
                f"**OpenSpec change:** `{ctx.openspec_change or '(unresolved)'}`\n\n"
            )
        handle.write(f"**Query:** {query}\n")


def main() -> None:
    url = _get_env("URL")
    query = _get_env("QUERY")
    actor = resolve_actor()
    mode = (_get_env("WEB_QUALITY_MODE") or MODE_EXPLORE).strip().lower()
    timeout_s = _job_timeout_s()

    if not url:
        raise RuntimeError("URL is not set.")
    if not query:
        raise RuntimeError("QUERY is not set.")
    if mode not in {MODE_EXPLORE, MODE_VERIFY}:
        raise RuntimeError(f"Unknown mode '{mode}' — expected explore or verify.")

    ctx: VerifyContext | None = None
    precheck: OpenSpecPrecheck | None = None
    access = VerifyContext.from_env()
    if mode == MODE_VERIFY:
        ctx = access
        missing = ctx.missing()
        if missing:
            raise RuntimeError(
                f"mode=verify requires {', '.join(missing)} — none may be blank. "
                f"Setup guide: {settings.VERIFIER_SHARED_WORKFLOW_DOC_URL}"
            )
        if not ctx.issue_number.isdigit() or int(ctx.issue_number) < 1:
            raise RuntimeError("mode=verify requires issue_number to be positive.")
    if mode == MODE_VERIFY:
        token = (_get_env("GH_TOKEN") or _get_env("GITHUB_TOKEN") or "").strip()
        precheck = run_precheck(
            repository=access.repository,
            implementation_pr=access.implementation_pr,
            feature_path=access.openspec_change,
            token=token,
        )
        source_issue_evidence = fetch_source_issue_evidence(
            repository=access.repository,
            issue_number=int(access.issue_number),
            token=token,
        )
        prompt = _build_verify_prompt(
            url,
            query,
            actor,
            access,
            precheck=precheck,
            source_issue_evidence=source_issue_evidence,
        )
    else:
        prompt = _build_prompt(
            url,
            query,
            actor,
            access.repository,
            protection_bypass=access.protection_bypass,
        )

    logger.info("web_quality_check_start", mode=mode, url=url)

    pipeline_run_id = (_get_env("PIPELINE_RUN_ID") or "").strip()
    started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    started_monotonic = time.monotonic()
    if mode == MODE_VERIFY and ctx and pipeline_run_id:
        try:
            record_from_env(
                stage="verifier",
                status="in_progress",
                repository=ctx.repository,
                source_issue_number=int(ctx.issue_number),
                pipeline_run_id=pipeline_run_id,
                created_by=actor,
                workflow_id="web-quality-check-dispatch.yml",
                spec_pr_url=ctx.spec_pr or None,
                implementation_pr_url=ctx.implementation_pr or None,
                openspec_change=ctx.openspec_change or None,
                started_at=started_at,
                dispatch_inputs=_verifier_dispatch_inputs(ctx, url),
            )
        except Exception:  # nosec B110  # noqa: BLE001
            pass

    try:
        if mode == MODE_VERIFY and precheck and precheck.failed:
            safe_precheck_evidence = precheck.evidence.replace("|", "\\|").replace(
                "\n", "; "
            )[:5000]
            result = CiBrowserJobResult(
                job_id="deterministic-openspec-precheck",
                status="completed",
                result_text=(
                    "### Check Verdicts\n\n"
                    "| Check | Verdict | Details |\n"
                    "|---|---|---|\n"
                    f"| OpenSpec Intactness | ✗ | {safe_precheck_evidence} |\n"
                    "| Live preview | — | Skipped because structural precheck failed. |\n\n"
                    "No issues were filed; this is an implementation mismatch.\n\n"
                    "SPEC-MATCH: MISMATCH\n"
                    "FEATURE-IMPLEMENTED: N/A"
                ),
            )
        else:
            kind = "verifier" if mode == MODE_VERIFY else "quality_check"
            stage = "verifier" if mode == MODE_VERIFY else "quality_check"
            issue_number = (
                int(ctx.issue_number) if ctx and ctx.issue_number.isdigit() else None
            )
            result = run_job(
                (
                    encode_verification_prompt(
                        prompt, _verification_fact_block(url, access, precheck, "")
                    )
                    if mode == MODE_VERIFY
                    else prompt
                ),
                force_agent=(
                    VERIFY_AGENT
                    if mode == MODE_VERIFY
                    else _explore_agent_for_query(query)
                ),
                created_by=actor,
                timeout_s=timeout_s,
                dashboard=build_dashboard(
                    kind=kind,
                    stage=stage,
                    repository=(ctx.repository if ctx else access.repository) or "",
                    source_issue_number=issue_number,
                    pipeline_run_id=pipeline_run_id or "",
                    created_by=actor,
                    mode=mode,
                    spec_pr_url=(ctx.spec_pr if ctx else "") or "",
                    implementation_pr_url=(ctx.implementation_pr if ctx else "") or "",
                    openspec_change=(ctx.openspec_change if ctx else "") or "",
                    dispatch_inputs=(
                        _verifier_dispatch_inputs(ctx, url)
                        if ctx
                        else _quality_check_dispatch_inputs(mode, url, query, actor)
                    ),
                ),
            )
            if getattr(result, "queued", False):
                _write_github_output("job_id", result.job_id)
                _write_github_output("queued", "true")
                if pipeline_run_id:
                    _write_github_output("pipeline_run_id", pipeline_run_id)
                extra_inputs = {"ci_browser_job_id": result.job_id}
                _record_quality_check_outcome(
                    status="dispatched",
                    mode=mode,
                    url=url,
                    query=query,
                    actor=actor,
                    ctx=ctx,
                    extra_inputs=extra_inputs,
                )
                if mode == MODE_VERIFY and ctx and pipeline_run_id:
                    try:
                        record_from_env(
                            stage="verifier",
                            status="dispatched",
                            repository=ctx.repository,
                            source_issue_number=int(ctx.issue_number),
                            pipeline_run_id=pipeline_run_id,
                            created_by=actor,
                            workflow_id="web-quality-check-dispatch.yml",
                            spec_pr_url=ctx.spec_pr or None,
                            implementation_pr_url=ctx.implementation_pr or None,
                            openspec_change=ctx.openspec_change or None,
                            started_at=started_at,
                            dispatch_inputs={
                                **_verifier_dispatch_inputs(ctx, url),
                                **extra_inputs,
                            },
                        )
                    except Exception:  # nosec B110  # noqa: BLE001
                        pass
                print(f"Queued ci_browser job {result.job_id}")  # nosec
                return
    except CiBrowserJobError as exc:
        print(f"CI browser job failed: {exc}", file=sys.stderr)  # nosec
        _record_quality_check_outcome(
            status="failed",
            mode=mode,
            url=url,
            query=query,
            actor=actor,
            ctx=ctx,
            error_summary=str(exc),
        )
        if mode == MODE_VERIFY and ctx and pipeline_run_id:
            record_from_env(
                stage="verifier",
                status="failed",
                repository=ctx.repository,
                source_issue_number=int(ctx.issue_number),
                pipeline_run_id=pipeline_run_id,
                error_summary=str(exc),
                started_at=started_at,
                finished_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                duration_ms=round((time.monotonic() - started_monotonic) * 1000),
                dispatch_inputs=_verifier_dispatch_inputs(ctx, url),
            )
        raise

    _write_step_summary(url, query, result.result_text, ctx=ctx)
    missing_verdicts = (
        _missing_verifier_verdicts(result.result_text)
        if mode == MODE_VERIFY and result.success
        else []
    )
    verifier_error = (
        f"Verifier response missing required trailers: {', '.join(missing_verdicts)}"
        if missing_verdicts
        else None
    )
    succeeded = result.success and not missing_verdicts
    _write_github_output("status", "completed" if succeeded else "failed")
    _write_github_output("mode", mode)
    if pipeline_run_id:
        _write_github_output("pipeline_run_id", pipeline_run_id)

    qc_status = "completed" if succeeded else "failed"
    filed_urls = _extract_filed_issue_urls(
        result.result_text,
        exclude=(
            {f"https://github.com/{ctx.repository}/issues/{ctx.issue_number}"}
            if ctx
            else set()
        ),
    )
    _record_quality_check_outcome(
        status=qc_status,
        mode=mode,
        url=url,
        query=query,
        actor=actor,
        ctx=ctx,
        artifact_urls=filed_urls or None,
        error_summary=None if succeeded else verifier_error or "Quality check failed",
        report=result.result_text,
    )

    if mode == MODE_VERIFY and ctx and pipeline_run_id:
        finished_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        source_issue_url = (
            f"https://github.com/{ctx.repository}/issues/{ctx.issue_number}"
        )
        record_from_env(
            stage="verifier",
            status="completed" if succeeded else "failed",
            repository=ctx.repository,
            source_issue_number=int(ctx.issue_number),
            pipeline_run_id=pipeline_run_id,
            created_by=actor,
            workflow_id="web-quality-check-dispatch.yml",
            spec_pr_url=ctx.spec_pr or None,
            implementation_pr_url=ctx.implementation_pr or None,
            openspec_change=ctx.openspec_change or None,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=round((time.monotonic() - started_monotonic) * 1000),
            artifact_urls=_extract_filed_issue_urls(
                result.result_text, exclude={source_issue_url}
            ),
            error_summary=None
            if succeeded
            else verifier_error or "Quality check failed",
            dispatch_inputs=_verifier_dispatch_inputs(ctx, url, result.result_text),
        )

    print(result.result_text)  # nosec

    if not succeeded:
        raise RuntimeError(
            verifier_error
            or f"discovery_agent run did not complete successfully (job {result.job_id})."
        )


if __name__ == "__main__":
    main()
