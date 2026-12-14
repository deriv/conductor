"""Central registry of Conductor agent descriptions.

This is the **single source of truth** for per-agent metadata consumed by multiple
contexts across the codebase:

* ``src/slack_proactive/classify.py``         — Slack proactive classifier system prompt
* ``slack_orchestrator/prompts/load_prompt.py`` — "Your Team of Engineers" section
  (rendered via the ``{AGENT_TEAM_ROSTER}`` template variable)
* Future: onboarding docs, etc.

**Adding a new agent — checklist**
===================================
1. Add an ``AgentInfo`` entry to ``AGENT_REGISTRY`` in this file.
2. Set ``slack_short_description`` for Slack App Home tiles.
3. Set ``auth_name`` on the ``AgentInfo`` — ``AGENT_NAME_MAP`` is derived from it.
4. Add the ADK name → ``(module, attr)`` loader to ``_SPECIALIST_LOADERS`` in
   ``slack_orchestrator/specialists.py`` (Slack lazy specialist loaders).
5. If it can be scheduled, add it to ``CRON_AGENT_MODULES`` and
   ``CRON_ALLOWED_MODULE_PREFIXES`` in ``src/config/settings.py``.

The ``{AGENT_TEAM_ROSTER}`` placeholder in ``orchestrator_prompt.yaml`` will be
automatically populated from this registry — no manual YAML edits needed for the
team section.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class AgentInfo:
    """Metadata for one Conductor specialist agent.

    Fields are designed to satisfy multiple rendering targets:

    * ``description`` + ``capabilities`` + ``keywords`` → classifier system prompt
    * All fields → orchestrator "Your Team of Engineers" section
    * ``auth_name`` → ``settings.ORCHESTRATOR_READ_ONLY_AGENTS`` default values
    * ``emoji`` + ``slack_short_description`` → Slack App Home agent tiles
    * ``auth_name`` + ``display_name`` + ``description`` → serialized agent roster
    """

    agent_id: str
    """ADK / orchestrator agent name, e.g. ``business_rules_agent``."""

    display_name: str
    """Human-readable name, e.g. ``"Business Rules Engineer (Write Access)"``."""

    description: str
    """One-to-two sentence summary — the Specialization shown in the orchestrator."""

    capabilities: tuple[str, ...]
    """Specific tasks the agent handles (bullet points in prompts)."""

    routing_hint: str
    """Short "When to delegate" guidance for the orchestrator team section."""

    keywords: tuple[str, ...]
    """Trigger words/phrases for the classifier and routing heuristics."""

    auth_name: str = ""
    """Authorization / Okta name, e.g. ``"business_read_only"``.

    Mirrors ``settings.AGENT_NAME_MAP[agent_id]``.  Used to derive
    ``settings.ORCHESTRATOR_READ_ONLY_AGENTS`` defaults.
    """

    read_only: bool = False
    """True when the agent never performs write / modify operations."""

    persona: str = ""
    """One-liner persona description used in the orchestrator prompt."""

    important_notes: tuple[str, ...] = field(default_factory=tuple)
    """IMPORTANT notices appended to the orchestrator agent section."""

    emoji: str = ":robot_face:"
    """Slack emoji used in App Home agent tiles, e.g. ``":hammer_and_wrench:"``."""

    slack_short_description: str = ""
    """One-line description shown in Slack App Home tiles.

    Falls back to the first sentence of ``description`` if empty.
    """

    domain_hints: str = ""
    """Comma-separated entity types the context summarizer should preserve verbatim.

    Consumed by ``ContextSummarizationPlugin`` when truncating conversation history.
    Examples: ``"file paths, branch names"``, ``"order IDs, transaction IDs"``.
    Leave empty for agents that do not use the canonical context-summarization path
    (e.g. ``discovery_agent`` which has its own fork).
    """

    max_context_tokens: int | None = None
    """Unused numeric fallback. Do not put a cap here.

    Per-agent context ceilings live on ``settings`` (env-overridable) and are
    wired through ``ContextSummarizationPlugin``'s
    ``_LIVE_MAX_CONTEXT_TOKENS_SETTINGS`` map. This module cannot import
    ``settings`` (``ORCHESTRATOR_READ_ONLY_AGENTS``'s default_factory imports
    this module during ``Settings()`` construction), so a number here would
    drift from the live value. Leave ``None``.
    """

    internal: bool = False
    """True for sub-agents and specialists not directly addressable via the orchestrator.

    Internal agents are excluded from the classifier roster, orchestrator team
    section and App Home tiles, but still participate in
    context summarization and other plugin-level concerns.
    """

    has_browser_tool: bool = False
    """True when this agent's tool bundle includes ``create_browser_tool`` (browser_tool).

    Consumed by ``ContextSummarizationPlugin`` to opt the agent into the
    deterministic file/skill-result cache (``enable_tool_result_cache`` on
    ``make_handle_mcp_errors`` / ``make_handle_context_length_async``) so
    browser-exploration sessions don't lose read files or loaded skills to
    lossy LLM summarization. Leave ``False`` for agents that self-manage their
    own context pipeline (e.g. ``discovery_agent``, excluded from this plugin
    entirely) or that don't carry the browser tool.
    """


# ---------------------------------------------------------------------------
# Registry — ordered as they appear in the orchestrator's team list.
# ---------------------------------------------------------------------------

AGENT_REGISTRY: tuple[AgentInfo, ...] = (
    AgentInfo(
        agent_id="business_rules_agent",
        auth_name="business_rules",
        display_name="Business Rules Engineer (Write Access)",
        description=(
            "Implements and modifies business logic: GoRules / decision tables, "
            "eligibility rules, routing logic, threshold and policy configuration."
        ),
        capabilities=(
            "Create, update, or delete business rules and decision tables",
            "Modify eligibility criteria, approval logic, and validation logic",
            "Configure GoRules rule sets and workflows",
            "Enable or disable rules, adjust thresholds and tolerances",
            "Handle business rule changes in the configured GoRules repository",
        ),
        routing_hint=(
            "When the user needs to change, update, create, or modify business rules, "
            "decision tables, validations, eligibility criteria, or logic workflows. "
            "Keywords: change rule, update rule, create rule, modify rule, add rule, "
            "remove rule, enable/disable rule, decision table, gorules, routing logic, "
            "approval logic, validation logic, eligibility, threshold, policy."
        ),
        keywords=(
            "change rule",
            "update rule",
            "create rule",
            "modify rule",
            "add rule",
            "remove rule",
            "enable rule",
            "disable rule",
            "decision table",
            "gorules",
            "business rule",
            "eligibility",
            "approval logic",
            "validation logic",
            "routing logic",
            "policy",
            "threshold",
            "tolerance",
        ),
        persona=(
            "A proactive engineer who handles configuration changes and rule updates."
        ),
        emoji=":hammer_and_wrench:",
        slack_short_description=(
            "Design, implement, and optimise GoRules decision models and business logic."
        ),
        domain_hints="file paths, branch names, repository names",
        read_only=False,
    ),
    AgentInfo(
        agent_id="business_rules_readonly_agent",
        auth_name="business_read_only",
        display_name="Business Rules Analyst (Read-Only)",
        description=(
            "Analyses and explains existing GoRules decision tables "
            "without making any changes."
        ),
        capabilities=(
            "Explain how a rule or decision table works",
            "Trace decision paths and rule evaluation logic",
            "Analyse current eligibility or approval logic",
            "Answer read-only questions about business rule behaviour",
            "Document rule logic and impact analysis",
        ),
        routing_hint=(
            "When the user asks how a rule works, wants an explanation of existing "
            "logic, or has general inquiries about business rules without "
            "intent to change them. Keywords: explain, how does, why does, "
            "what happens when, walk me through, describe logic, rule meaning, "
            "rule evaluation, decision path, current behaviour, impact analysis, "
            "trace, read-only, no changes."
        ),
        keywords=(
            "explain rule",
            "how does rule work",
            "what happens when",
            "rule logic",
            "decision path",
            "read rule",
            "rule evaluation",
            "business rule analysis",
            "walk me through",
            "describe logic",
            "current behaviour",
            "impact analysis",
        ),
        persona=(
            "An analyst who provides deep insights into how the current system functions."
        ),
        emoji=":mag:",
        slack_short_description=(
            "Read-only analysis and explanation of existing GoRules business logic."
        ),
        read_only=True,
    ),
    AgentInfo(
        agent_id="api_builder_readonly_agent",
        auth_name="api_builder_readonly",
        display_name="API Builder Analyst (Read-Only)",
        description=(
            "Analyses and explains BuildShip API workflows and integrations "
            "from the API repository without making changes."
        ),
        capabilities=(
            "Explain BuildShip workflow structure and node configuration",
            "Answer read-only questions about API endpoints and integrations",
            "Describe workflow triggers, data transformations, and API flows",
            "Review existing workflow nodes and integration patterns",
        ),
        routing_hint=(
            "When the user asks about BuildShip workflows, API integrations, workflow "
            "nodes, or API endpoints from the API repository without intent to "
            "change them. Keywords: buildship, api workflow, workflow node, "
            "api integration, explain workflow, how does api work, api builder, "
            "workflow structure, node configuration, api flow."
        ),
        keywords=(
            "buildship",
            "api workflow",
            "workflow node",
            "api integration",
            "explain workflow",
            "how does api work",
            "api builder",
            "workflow structure",
            "node configuration",
            "api flow",
            "integration pattern",
        ),
        persona=(
            "A BuildShip specialist who explains API workflows, integrations, and node "
            "configurations."
        ),
        emoji=":electric_plug:",
        slack_short_description=(
            "Read-only analysis and explanation of BuildShip API workflows and integrations."
        ),
        domain_hints="file paths, branch names, repository names",
        read_only=True,
    ),
    AgentInfo(
        agent_id="code_review_agent",
        auth_name="code_reviewer",
        display_name="Code Reviewer",
        description=(
            "Performs comprehensive code reviews for application code: security "
            "vulnerabilities, software engineering best practices, architecture, and "
            "performance."
        ),
        capabilities=(
            "Review pull requests for security vulnerabilities and code quality",
            "Audit application code for OWASP issues (XSS, SQL injection, etc.)",
            "Evaluate architecture, performance, and test coverage",
            "Review backend and frontend application code",
            "Assess error handling, thread safety, and refactoring opportunities",
            "Enable automatic PR reviews in GitHub via shared workflow (one-time setup)",
        ),
        routing_hint=(
            "When the user asks for a review of a pull request, code changes, or general "
            "application code (not database-specific). Also when the user asks how to enable "
            "automatic PR reviews, set up the code review GitHub workflow, or automate "
            "pull request reviews. Keywords: review pr, pull request review, code review, "
            "security audit, code quality, best practices, vulnerability, xss, sql injection, "
            "race condition, error handling, test coverage, refactoring review, "
            "review application code, automatic pr review, enable automatic review, "
            "setup code review workflow, github actions code review."
        ),
        keywords=(
            "review pr",
            "pull request review",
            "code review",
            "security audit",
            "code quality",
            "best practices",
            "vulnerability",
            "review code",
            "xss",
            "sql injection",
            "race condition",
            "error handling",
            "test coverage",
            "refactoring review",
            "automatic pr review",
            "enable automatic review",
            "setup code review workflow",
            "automate pr review",
        ),
        persona=(
            "A senior code reviewer with expertise in security, architecture, and best "
            "practices across multiple languages and frameworks."
        ),
        important_notes=(
            "Use this agent for application code reviews. "
            "For automatic reviews on every PR, teams can enable the shared GitHub "
            "workflow — ask this agent for step-by-step setup instructions and the full "
            "guide link; Slack reviews still require manual confirmation before posting.",
        ),
        emoji=":mag:",
        slack_short_description=(
            "Comprehensive PR reviews covering quality, security, and architecture."
        ),
        domain_hints="repository names, PR numbers, branch names, file paths",
        read_only=False,
    ),
    AgentInfo(
        agent_id="security_review_agent",
        auth_name="security_reviewer",
        display_name="Security Reviewer",
        description=(
            "Dedicated security reviewer with deep expertise in application security, "
            "pentesting, and vulnerability research across all stack layers — frontend, "
            "backend, API, infrastructure/IaC, database, mobile, and supply chain. "
            "Runs multi-language SAST (semgrep, bandit, gosec, njsscan, Brakeman, CodeQL), "
            "secret scanning (gitleaks, TruffleHog), SCA across 8 ecosystems, IaC scanning "
            "(Checkov, tfsec, hadolint), supply-chain analysis (Syft, Scorecard), and "
            "API/AI security (Schemathesis, garak). Conducts authorized active pentesting "
            "(OWASP ZAP, Nuclei, nmap) against explicitly allowlisted targets."
        ),
        capabilities=(
            "Review pull requests for security vulnerabilities across all stack layers (frontend, backend, API, IaC, DB, mobile)",
            "Run SAST with semgrep, bandit, gosec, njsscan, Brakeman, find-sec-bugs, and CodeQL",
            "Scan for secrets with gitleaks, TruffleHog, and detect-secrets",
            "Audit dependencies across 8 ecosystems (npm, PyPI, RubyGems, Go, Maven, Cargo, NuGet, Composer) via OSV",
            "Scan IaC and containers with Checkov, tfsec, hadolint, kubesec, and Dockle",
            "Generate SBOMs with Syft and assess repo posture with OSSF Scorecard",
            "Test API security with Schemathesis and LLM safety with garak",
            "Conduct authorized active pentesting with OWASP ZAP, Nuclei, nmap, testssl (allowlisted targets only)",
            "Check OWASP Top 10 and CWE/SANS Top 25 compliance",
            "Enable automatic security reviews on every PR via shared GitHub workflow",
        ),
        routing_hint=(
            "When the user asks for a security review, penetration test, security audit, "
            "vulnerability scan, or security assessment of code, a pull request, a running "
            "application, or infrastructure. Also when the user mentions OWASP, CVE, CWE, "
            "XSS, SQL injection, SSRF, authentication bypass, secret scanning, dependency "
            "vulnerabilities, IaC misconfiguration, Docker hardening, or wants to know if "
            "code is secure. Keywords: security review, pentest, penetration testing, "
            "security audit, vulnerability scan, OWASP, XSS, SQL injection, SSRF, auth bypass, "
            "secrets in code, dependency CVE, IaC security, container hardening, SAST, SCA, "
            "gitleaks, semgrep, checkov, ZAP, nuclei, secure code review."
        ),
        keywords=(
            "security review",
            "pentest",
            "penetration testing",
            "security audit",
            "vulnerability scan",
            "OWASP",
            "XSS",
            "SQL injection",
            "SSRF",
            "auth bypass",
            "secrets in code",
            "dependency CVE",
            "IaC security",
            "container hardening",
            "SAST",
            "SCA",
            "gitleaks",
            "semgrep",
            "checkov",
            "ZAP",
            "nuclei",
            "secure code review",
            "security vulnerability",
            "CVE",
            "CWE",
            "prompt injection",
            "supply chain attack",
            "SBOM",
        ),
        persona=(
            "A Senior Security Engineer and Penetration Tester with expertise in "
            "application security, DevSecOps, and vulnerability research across all "
            "languages, frameworks, and stack layers."
        ),
        important_notes=(
            "Use this agent for SECURITY-FOCUSED reviews. For general code quality, "
            "architecture, and best-practices reviews use `code_review_agent` instead. "
            "Active pentesting requires PENTEST_ENABLED=true and the target in "
            "PENTEST_ALLOWED_TARGETS — always obtain written authorization before scanning.",
        ),
        emoji=":lock:",
        slack_short_description=(
            "Full-stack security reviews, vulnerability scanning, and authorized pentesting."
        ),
        domain_hints="repository names, PR numbers, branch names, file paths, target URLs",
        read_only=False,
    ),
    AgentInfo(
        agent_id="api_builder_agent",
        auth_name="api_builder",
        display_name="API Builder Engineer (BuildShip)",
        description=(
            "Creates, modifies, and validates BuildShip workflows and API integrations."
        ),
        capabilities=(
            "Create and configure BuildShip workflows and nodes",
            "Integrate external APIs into BuildShip workflows",
            "Set up workflow triggers and API endpoints",
            "Validate workflow files and JSON syntax",
            "Ensure workflow reliability and error handling",
        ),
        routing_hint=(
            "When the user needs to create, modify, manage, or validate BuildShip "
            "workflows, nodes, or API integrations. Keywords: buildship, create workflow, "
            "modify workflow, workflow automation, api builder, workflow trigger, "
            "workflow node, data transformation, validate workflow, validate buildship, "
            "serverless function."
        ),
        keywords=(
            "buildship",
            "create workflow",
            "modify workflow",
            "workflow automation",
            "api builder",
            "workflow trigger",
            "workflow node",
            "data transformation",
            "validate workflow",
            "validate buildship",
            "serverless function",
        ),
        persona=(
            "A workflow automation specialist who designs and implements scalable "
            "BuildShip workflows following best practices."
        ),
        emoji=":electric_plug:",
        slack_short_description=(
            "Build and optimise BuildShip backend workflows, APIs, and automations."
        ),
        domain_hints="workflow names, node names, branch names, repository names",
        read_only=False,
    ),
    AgentInfo(
        agent_id="discovery_agent",
        auth_name="web_quality_automation_engineer",
        display_name="Web Quality Automation Engineer",
        description=(
            "Handles web automation, Playwright end-to-end testing, "
            "PostHog product analytics investigation, "
            "TestMu public-site testing (cross-browser Automate, Percy visual "
            "regression, WCAG accessibility), native app explore via "
            "mobile_tool, and comprehensive web "
            "performance testing (Lighthouse audits, Core Web Vitals, and more)."
        ),
        capabilities=(
            "Generate or run Playwright end-to-end test suites",
            "Explore and automate web application flows",
            "Query PostHog for funnel analysis, retention, session recordings, and user journeys",
            "Run TestMu cross-browser layout tests on real devices and browsers",
            "Run custom native App Automate when the user supplies a real .apk/.ipa/bs:// (not the configured production app explore)",
            "Explore configured production native apps on a cloud real device via mobile_tool",
            "Run Percy visual regression on public marketing pages",
            "Run WCAG accessibility scans via TestMu (public pages, no auth)",
            "Heal flaky Playwright tests and create test pull requests",
            "File bugs with dual-issue traceability and dispatch hub issue-to-PR auto-fix when enabled",
            "Audit Lighthouse performance scores (LCP, CLS, FCP, TTI, TBT)",
            "Measure Core Web Vitals (LCP, CLS, INP) in a real Chromium browser",
            "Check HTTP caching, lazy loading, and AJAX response times",
            "Detect long tasks, low animation FPS, and excessive React re-renders",
            "Monitor JavaScript heap growth and DOM node leaks",
            "Audit network efficiency (HTTP/2, compression, redirects, DNS/TLS timing)",
            "Check resource quality (image formats, render-blocking assets, unused JS)",
            "Measure third-party script impact on page load",
            "Test Progressive Web App features (Service Worker, offline fallback)",
        ),
        routing_hint=(
            "When the user needs to explore a web app, generate or run Playwright tests, "
            "investigate live product / web analytics via PostHog, run TestMu "
            "layout / Percy / accessibility tests on public pages, custom native App "
            "Automate (.apk/.ipa/bs://), production native explore via "
            "mobile_tool, "
            "run any web performance test, or find bugs and auto-fix them in an application "
            "repo (issue filing + hub issue-to-PR dispatch). Keywords: playwright, e2e test, "
            "end-to-end test, browser automation, generate test, run tests, find and fix, "
            "auto-fix, discover bugs and fix, bug hunt with PR, explore and implement, "
            "posthog, funnel, user journey, session recording, retention, "
            "product analytics, testmu, layout test, layout testing, "
            "cross-browser, responsive layout, percy, visual regression, "
            "accessibility, wcag, a11y, app automate, native app test, "
            "mobile-discovery, mobile_tool, native explore, lighthouse, web vitals, lcp, cls, "
            "inp, performance audit, page speed, bundle size, cache headers, memory leak, "
            "third-party scripts, pwa, offline."
        ),
        keywords=(
            "playwright",
            "e2e test",
            "end-to-end test",
            "browser automation",
            "test generation",
            "run tests",
            "web scraping",
            "ui automation",
            "find and fix",
            "auto-fix",
            "discover bugs and fix",
            "bug hunt",
            "explore and implement",
            "posthog",
            "funnel",
            "user journey",
            "session recording",
            "retention",
            "product analytics",
            "testmu",
            "layout test",
            "layout testing",
            "cross-browser",
            "responsive layout",
            "percy",
            "visual regression",
            "accessibility",
            "wcag",
            "a11y",
            "app automate",
            "native app test",
            "mobile-discovery",
            "mobile_tool",
            "native explore",
            "lighthouse",
            "web vitals",
            "lcp",
            "cls",
            "inp",
            "fcp",
            "tti",
            "tbt",
            "performance audit",
            "page speed",
            "bundle size",
            "cache headers",
            "memory leak",
            "long tasks",
            "animation fps",
            "third-party scripts",
            "pwa",
            "service worker",
            "offline",
            "http/2",
            "compression",
        ),
        persona=(
            "A QA automation engineer who excels at browser-driven exploration, "
            "Playwright test generation and execution, "
            "PostHog product analytics investigation, "
            "TestMu public-site testing (cross-browser Automate, Percy, WCAG "
            "accessibility), and "
            "comprehensive web performance testing using Lighthouse and Playwright "
            "performance specs."
        ),
        important_notes=(
            "Run vs. Write distinction: if the user asks to run or execute a flow and "
            "existing Playwright specs are available, the agent RUNS those specs without "
            "writing new ones. It only generates new specs when no existing coverage "
            "exists or when explicitly asked.",
            "PostHog analytics capability: has a pre-authorised PostHog MCP connection "
            "and can run funnels, paths, retention, trends, session recordings, and "
            "error-tracking queries.",
            "TestMu testing capability: has TestMu MCP tools for "
            "Live manual sessions, cross-browser Automate layout runs, Percy visual "
            "regression, WCAG accessibility scans on public web pages (no auth), "
            "and custom native App Automate when the user supplies a real .apk/.ipa/bs://. "
            "Native app production explore is mobile_tool (mobile-discovery), not "
            "App Automate. Repo push to your configured QA automation repo or "
            "MOBILE_APP_REPO / SECONDARY_APP_REPO (native) only when the user confirms.",
            "Performance testing capability: has Lighthouse CI and Playwright "
            "performance specs available. Can run Lighthouse audits, Core Web Vitals "
            "checks, cache header audits, memory leak detection, network efficiency "
            "checks, and PWA validation against any URL.",
        ),
        emoji=":test_tube:",
        slack_short_description=(
            "Browser automation, Playwright testing, "
            "PostHog analytics, TestMu layout/Percy/accessibility, native mobile explore, and web performance "
            "testing (Lighthouse, Web Vitals)."
        ),
        domain_hints="file paths, URLs, GitHub issue numbers, skill names",
        read_only=False,
    ),
    AgentInfo(
        agent_id="release_automation_agent",
        auth_name="release_automation",
        display_name="Release Automation Engineer",
        description=(
            "Handles all GitHub Actions work: discovers, triggers, and monitors "
            "workflow_dispatch workflows across repositories and reports results."
        ),
        capabilities=(
            "List and inspect GitHub Actions workflows in any repository",
            "Trigger workflow_dispatch runs with specified inputs",
            "Monitor CI runs and report pass/fail conclusions with logs",
            "Discover ad-hoc workflows not in the routing table",
        ),
        routing_hint=(
            "When the user wants to trigger, list, or inspect GitHub Actions workflows, "
            "check CI runs, or work with anything that lives on GitHub Actions. Keywords: "
            "github actions, workflow dispatch, ci run, release workflow, trigger workflow, "
            "ci pipeline, release automation, github workflow, run workflow, ci/cd."
        ),
        keywords=(
            "github actions",
            "workflow dispatch",
            "ci run",
            "release workflow",
            "trigger workflow",
            "ci pipeline",
            "release automation",
            "github workflow",
            "run workflow",
            "ci/cd",
        ),
        persona=(
            "A CI/CD engineer who handles all GitHub Actions workflow needs — "
            "discovery, triggering, and results reporting."
        ),
        important_notes=(
            "Release-themed wording ('deployed to production', 'new version', pasted "
            "release summaries) by itself is NOT enough to skip confirmation — those "
            "messages still need a normal plan and explicit user approval unless the "
            "structured release envelope (rule 0b) or SRP handoff pattern (rule 0c) applies.",
        ),
        emoji=":rocket:",
        slack_short_description=(
            "Trigger GitHub Actions workflows and report results directly in Slack."
        ),
        domain_hints="repository names, workflow files, run IDs, branch names",
        read_only=False,
    ),
    AgentInfo(
        agent_id="system_analysis_agent",
        auth_name="system_analyst",
        display_name="System Analysis Engineer",
        description=(
            "Analyses your platform in three modes: reactive incident investigation "
            "(root cause via Datadog + incident.io), proactive system health analysis "
            "(7-day trend analysis, capacity prediction, risk scoring), and general system "
            "analysis (service architecture, behaviour, dependencies, code-level review). Read-only."
        ),
        capabilities=(
            "Investigate active incidents across your services and infrastructure",
            "Look up incident.io records, timelines, and follow-up actions",
            "Analyse 7-day Datadog metrics and error trends for any service",
            "Query your pre-configured Datadog dashboards (traffic/edge, database, infrastructure)",
            "Run read-only BigQuery queries (SELECT, schema inspection, dry-run) across your BigQuery project",
            "List BigQuery datasets and inspect table schemas",
            "Predict failure points under increased load (e.g. 10x traffic)",
            "Correlate code logic with observed metrics to identify bottlenecks",
            "Produce structured root-cause reports and system risk assessments",
            "Explain how a service works, its architecture, and its interactions with other services",
            "Analyse service dependencies, data flows, and integration patterns",
            "Review code-level logic, business rules, and service behaviour for any domain",
        ),
        routing_hint=(
            "When the user reports an incident, outage, or alert — or when they ask about "
            "system stability, capacity, 7-day health trends, or potential future failures — "
            "or when they ask for a general system analysis, service architecture review, "
            "explanation of how a service works, service dependency analysis, or code-level "
            "behaviour analysis — or when they need BigQuery for incident/system analysis "
            "(list datasets/tables, table schema, column check, read-only SQL). "
            "Keywords: incident, investigation, outage, anomaly, failure, error spike, "
            "degradation, root cause, system health, stability, capacity, 10x traffic, "
            "what could break, service analysis, reliability, system analysis, analyse service, "
            "how does X work, service architecture, service dependencies, service behaviour, "
            "code analysis, architecture review, integration analysis, data flow, "
            "bigquery, big query, bq, data warehouse, list datasets, table schema, run sql. "
            "Do NOT use for pure API reference questions — API details, request/response "
            "examples, or which authentication/M2M scope an endpoint requires (that is "
            "api_agent); route those there even when the endpoint belongs to a service "
            "this agent investigates."
        ),
        keywords=(
            "incident",
            "investigation",
            "outage",
            "anomaly",
            "failure",
            "error spike",
            "degradation",
            "root cause",
            "rca",
            "system health",
            "stability",
            "capacity",
            "10x traffic",
            "what could break",
            "service analysis",
            "reliability",
            "incident.io",
            "post-mortem",
            "on-call",
            "sev1",
            "sev2",
            "sev3",
            "system analysis",
            "analyse service",
            "service architecture",
            "how does",
            "service dependencies",
            "service behaviour",
            "code analysis",
            "architecture review",
            "integration analysis",
            "data flow",
            "analyse system",
            "explain service",
            "bigquery",
            "big query",
            "bq",
            "data warehouse",
            "list datasets",
            "table schema",
            "run sql",
        ),
        persona=(
            "A senior platform analyst who investigates active incidents, proactively "
            "assesses system reliability using Datadog telemetry and code-level analysis, "
            "explains service architecture and behaviour across your platform, and "
            "runs read-only BigQuery investigations when warehouse data is needed."
        ),
        important_notes=(
            "Read-only: cannot modify data, cancel orders, or trigger "
            "any write operations. All analysis is observational.",
            "Three modes: incident investigation (use incident-specific skills), "
            "proactive health analysis (use the *-health skills with a 7-day window), "
            "and general system analysis (architecture, service behaviour, dependencies, "
            "code-level review — no live incident or metrics window required).",
            "BigQuery capability covers your configured BigQuery project via all domain "
            "specialists. Route standalone BigQuery / data-warehouse questions here.",
            "BigQuery DDL and write statements are rejected by the SQL validator.",
        ),
        emoji=":rotating_light:",
        slack_short_description=(
            "Investigate incidents and assess system health across your services."
        ),
        read_only=True,
    ),
    AgentInfo(
        agent_id="issue_to_pr_agent",
        auth_name="issue_to_pr",
        display_name="Issue-to-PR Engineer",
        description=(
            "Converts GitHub issues or ClickUp tasks into pull requests by analysing "
            "the task description and generating the required code changes. Can explain "
            "how to enable automatic issue-to-PR via the shared GitHub Actions workflow."
        ),
        capabilities=(
            "Read a GitHub issue or ClickUp task and understand implementation requirements",
            "Generate code changes to fulfil the issue",
            "Open a pull request with the generated changes",
            "Handle issue-to-PR workflows end-to-end",
            "Explain how to enable automatic issue-to-PR via the shared workflow (conductor-fix label)",
        ),
        routing_hint=(
            "When the user wants to implement a GitHub issue or ClickUp task as a pull "
            "request, or wants help setting up automatic issue-to-PR via the shared "
            "GitHub Actions workflow. Keywords: issue to pr, github issue, clickup task, "
            "create pr from issue, implement issue, issue implementation, task to pr, "
            "conductor-fix, automatic issue to pr, setup shared workflow."
        ),
        keywords=(
            "issue to pr",
            "github issue",
            "clickup task",
            "create pr from issue",
            "implement issue",
            "issue implementation",
            "task to pr",
        ),
        persona=(
            "An engineer who turns tickets and issues into ready-to-review pull requests."
        ),
        emoji=":arrows_counterclockwise:",
        slack_short_description=(
            "Convert GitHub issues or ClickUp tasks into PRs; optional `conductor-fix` label automation."
        ),
        domain_hints=(
            "repository names, GitHub issue numbers, branch names, file paths, "
            "commit messages, pull request titles"
        ),
        read_only=False,
    ),
    AgentInfo(
        agent_id="spec_agent",
        auth_name="spec",
        display_name="OpenSpec Planner",
        description=(
            "OpenSpec Planner: explore requirements, propose/update change artifacts "
            "(PRD → mockup → specs/design/tasks), and "
            "open the feature PR for same-branch implementation. Never applies product code. Can "
            "fetch the configured design-system docs for planning mockups. Can also explain how to enable "
            "automatic Spec-to-PR (open feature PR → same-branch implementation) via the shared GitHub "
            "Actions org workflow."
        ),
        capabilities=(
            "Explore and propose OpenSpec changes",
            "Update planning artifacts only (never product Apply)",
            "Author PRD, mockup, specs, design, and tasks via org-skills",
            "Apply the OpenSpec v1 standard; code-to-spec and convert-spec",
            "Open feature PRs for same-branch implementation and review",
            "Fetch the configured design-system documentation for planning",
            "Look up synced OpenAPI contracts while planning",
            "Explain how to enable automatic Spec-to-PR via the shared org workflow "
            "(open OpenSpec feature PR → spec_coder_agent updates the same PR)",
        ),
        routing_hint=(
            "When the user wants OpenSpec planning, explore/propose/update, "
            "PRD/mockup/spec authoring, a spec PR, converting a repo or PRD to "
            "OpenSpec v1, or help setting up "
            "automatic Spec-to-PR via the shared GitHub Actions org workflow — not "
            "website implementation. Keywords: openspec, opsx, propose change, update "
            "change, planning artifacts, spec PR, design "
            "system (planning), spec-to-pr, setup shared workflow, org ruleset, "
            "code-to-spec, convert-spec, spec standard. Its OpenAPI contract lookup "
            "serves planning only — standalone 'API details / request-response example "
            "/ which scope' questions go to api_agent."
        ),
        keywords=(
            "openspec",
            "opsx",
            "proposal",
            "design",
            "tasks",
            "propose change",
            "update change",
            "planning artifacts",
            "spec lifecycle",
            "explore requirements",
            "spec PR",
            "design system",
            "design system documentation",
            "spec-to-pr",
            "spec to pr",
            "automatic spec to pr",
            "org ruleset",
            "setup shared workflow",
            "code-to-spec",
            "convert-spec",
            "spec standard",
            "OpenSpec v1",
        ),
        persona=(
            "An OpenSpec Planner who turns raw requirements into planning artifacts, "
            "issues, and a feature PR — never Apply of product code."
        ),
        important_notes=(
            "Owns Explore→Propose→Update only. Never Apply product code. "
            "Keep the feature PR open while the Executor applies and archives the change.",
        ),
        emoji=":page_facing_up:",
        slack_short_description=(
            "Plan OpenSpec changes; open the feature PR for implementation."
        ),
        domain_hints="OpenSpec change names, artifact paths, file paths, task names",
        read_only=False,
        has_browser_tool=True,
    ),
    AgentInfo(
        agent_id="spec_coder_agent",
        auth_name="spec_coder",
        display_name="Spec-based Coder",
        description=(
            "Executor + Verifier for OpenSpec changes across any stack: applies "
            "openspec/changes/, implements to the repo's conventions, verifies with "
            "the project's tests (Playwright/Vitest, and the configured design system when UI), then syncs and archives."
        ),
        capabilities=(
            "Apply OpenSpec changes from openspec/changes/ only",
            "Implement backend, libraries, scripts, or web UI from approved changes",
            "Build Next.js/React pages with the configured design system when the change is website UI",
            "Run repo test suites; Playwright/Vitest for web with coverage when applicable",
            "Sync and archive OpenSpec changes after verification",
            "Query PostHog product analytics when features need it",
            "Look up synced OpenAPI contracts and design-system component exports for web work",
        ),
        routing_hint=(
            "When the user wants to implement any code from an approved OpenSpec change "
            "(backend, libs, scripts, or your website), apply tasks, verify with "
            "tests, sync/archive specs, or build UI on the configured design system. Keywords: spec coder, "
            "spec-based coder, website builder, apply change, implement, "
            "playwright, vitest, design system, openspec apply, sync archive."
        ),
        keywords=(
            "spec coder",
            "spec-based coder",
            "spec based coder",
            "website builder",
            "example-web-app",
            "implement page",
            "apply change",
            "playwright",
            "vitest",
            "design system",
            "next.js",
            "openspec apply",
            "sync specs",
            "archive change",
        ),
        persona=(
            "A spec-based executor-verifier that implements only OpenSpec changes for any "
            "stack, verifies with the repo's tests, then syncs and archives."
        ),
        important_notes=(
            "Follow Core Profile Apply→Verify→Sync→Archive. Never invent features outside "
            "openspec/changes/. Update the existing feature PR branch; do not create a second PR.",
        ),
        emoji=":hammer_and_wrench:",
        slack_short_description=(
            "Apply OpenSpec changes for any stack, verify with tests, sync and archive."
        ),
        domain_hints="OpenSpec change names, file paths, modules, test paths",
        read_only=False,
        has_browser_tool=True,
    ),
    AgentInfo(
        agent_id="modify_pr_agent",
        auth_name="spec_coder",
        display_name="Modify-PR Engineer",
        description=(
            "Applies follow-up OpenSpec or review changes onto an existing pull request "
            "branch without opening a second PR."
        ),
        capabilities=(
            "Checkout an existing PR branch and apply additional code changes",
            "Address review comments on an open pull request",
            "Keep work on the original feature branch",
        ),
        routing_hint=(
            "When the user wants to fix or extend an existing pull request. Keywords: "
            "modify pr, update pr, fix this pr, address review comments, push to existing pr."
        ),
        keywords=(
            "modify pr",
            "update pr",
            "fix this pr",
            "existing pull request",
            "review comments",
        ),
        emoji=":wrench:",
        slack_short_description="Push follow-up changes onto an existing pull request.",
        domain_hints="pull request numbers, file paths, branch names",
        read_only=False,
        has_browser_tool=True,
    ),
    AgentInfo(
        agent_id="bughunt_agent",
        auth_name="bughunt",
        display_name="QA Manager",
        description=(
            "Reads a bughunt Slack channel — every message and thread reply, with "
            "each sender's Slack user-id and email — describes attached images "
            "with a multimodal model, writes the full conversation to a text file "
            "for verification, answers questions about what the channel is "
            "discussing (bugs raised, status, follow-ups), and posts comments on "
            "filed GitHub issues."
        ),
        capabilities=(
            "Pull all messages and thread replies from a bughunt Slack channel",
            "Resolve each sender to a display name, Slack user-id, and email",
            "Expand @mentions and describe attached images (screenshots, error PNGs)",
            "Write the full channel conversation to a single .txt file for review",
            "Answer 'what is this channel discussing' style questions with a "
            "PII-safe summary of the bugs/topics raised",
            "Add a comment on a GitHub issue (e.g. post a Slack permalink or status note)",
        ),
        routing_hint=(
            "When the user wants to dump, summarize, or extract the tasks/messages "
            "from a bughunt Slack channel (by channel id or URL), including sender "
            "user-ids and emails, for verification before summarisation or issue "
            "filing — or asks what a bughunt channel is discussing — or wants to "
            "add a comment on a GitHub issue (post a Slack link, status note, or "
            "other update as an issue comment). Keywords: bughunt, bug hunt, dump "
            "channel, channel text dump, summarize the tasks in the channel, what "
            "is this channel discussing, extract channel messages, channel messages "
            "with user id and email, add a comment, comment on issue, comment on "
            "the GitHub issue, post the Slack link on the GitHub issue."
        ),
        keywords=(
            "bughunt",
            "bug hunt",
            "dump channel",
            "channel dump",
            "channel text dump",
            "summarize the channel",
            "summarize the tasks in the channel",
            "extract channel messages",
            "channel messages",
            "user id and email",
            "add a comment",
            "comment on issue",
            "comment on the GitHub issue",
            "post the Slack link on the GitHub issue",
        ),
        persona=(
            "A QA Manager that produces a faithful, source-of-truth text dump of a "
            "bughunt channel so a human can verify the raw output, files bugs to "
            "GitHub, and comments on filed issues."
        ),
        important_notes=(
            "The bot must already be a member of the target channel — Slack returns "
            "no history for channels it has not been invited to.",
            "The dump contains emails (PII) and is written to a local gitignored "
            "directory; the agent shares the file path and counts, not the raw dump.",
            "Channel dump/status asks are read-only (no confirmation). Adding a "
            "GitHub issue comment is a write and requires plan + confirmation.",
        ),
        emoji=":lady_beetle:",
        slack_short_description=(
            "QA Manager: dump a bughunt Slack channel, file bugs, and comment on GitHub issues."
        ),
        domain_hints="Slack channel ids, channel names, file paths, GitHub issue numbers",
        read_only=True,
    ),
    AgentInfo(
        agent_id="github_project_agent",
        auth_name="github_project",
        display_name="GitHub Project Board Assistant",
        description=(
            "Manages GitHub Project boards and pull requests: add/update/archive "
            "board items, and create, close, list, or fetch PRs."
        ),
        capabilities=(
            "List and view GitHub Project boards for an org",
            "List board fields and items to discover IDs and Status options",
            "Add an issue or pull request to a board by URL",
            "Create draft items and update field values on board cards",
            "Archive or remove items from a board without closing underlying issues",
            "Create a same-repo pull request from an existing head branch",
            "Close a pull request",
            "List pull requests for a repository (open/closed/merged/all)",
            "Fetch pull request details by repository and number",
        ),
        routing_hint=(
            "When the user wants to manage GitHub Project boards (move an issue to a "
            "board, update project Status, list board items, add/remove cards, kanban) "
            "OR operate on PRs without implementing code (create PR from branches, "
            "close PR, list PRs, fetch/view PR details). Keywords: gh project, project "
            "board, move to board, board status, kanban, add to project, create pull "
            "request, close PR, list PRs, fetch PR, view PR. Do NOT use for "
            "implementing an issue as a PR (that is issue_to_pr_agent) or reviewing "
            "PR code quality (that is code_review_agent)."
        ),
        keywords=(
            "gh project",
            "github project",
            "project board",
            "move to board",
            "board status",
            "kanban",
            "add to project",
            "project item",
            "create pull request",
            "create pr",
            "close pr",
            "close pull request",
            "list prs",
            "list pull requests",
            "fetch pr",
            "view pr",
            "pr details",
        ),
        persona=(
            "A board and PR operator that keeps GitHub Project cards in sync and can "
            "create, close, list, and fetch pull requests."
        ),
        emoji=":clipboard:",
        slack_short_description=(
            "Manage GitHub Project boards and create, close, list, or fetch PRs."
        ),
        domain_hints=(
            "gh project commands, project numbers, item IDs, field IDs, issue/PR URLs, "
            "pull request numbers, repository names"
        ),
        read_only=False,
    ),
    AgentInfo(
        agent_id="api_agent",
        auth_name="api_agent",
        display_name="API Reference Analyst",
        description=(
            "Read-only API reference analyst: answers 'how do I call this API' "
            "questions — endpoint contracts, request/response examples, "
            "authentication method, and M2M scope requirements — grounded in the "
            "synced OpenAPI catalog, the unified Xano files knowledge base, "
            "and the M2M auth knowledge base."
        ),
        capabilities=(
            "Look up API operations from the synced OpenAPI catalog",
            "Look up Xano-backed service APIs (including services without an OpenAPI spec) from the xano_files catalog",
            "Return the full operation contract: parameters, request body, response schemas",
            "Produce request and response examples derived from the contract schema or XanoScript source",
            "Explain the authentication method an endpoint requires",
            "Name the exact M2M scope(s) a client credential needs for an endpoint",
            "Trace where a scope or resource server is defined in the M2M auth service",
        ),
        routing_hint=(
            "When the user asks for API details as a REFERENCE question — API details "
            "for an endpoint, request/response examples, how to call an endpoint, what "
            "authentication an endpoint needs, or which M2M scope / client credential "
            "is required to call it. Also covers Xano-backed service APIs via the "
            "xano_files KB, including services without an OpenAPI catalog. Keywords: api details, "
            "endpoint contract, request example, response example, how to call the "
            "api, which scope, required scope, m2m scope requirement, scope for "
            "endpoint, openapi, xano api. Do NOT use for "
            "live failures or error spikes (that is system_analysis_agent), BuildShip "
            "workflows (api_builder agents), or OpenSpec planning/implementation where "
            "the OpenAPI lookup only serves a larger change (spec_agent / "
            "spec_coder_agent)."
        ),
        keywords=(
            "api details",
            "api reference",
            "endpoint contract",
            "request example",
            "response example",
            "request response example",
            "how to call the api",
            "which scope",
            "required scope",
            "m2m scope requirement",
            "scope for endpoint",
            "endpoint authentication",
            "openapi lookup",
            "xano api",
            "xano endpoint",
        ),
        persona=(
            "A read-only API reference analyst who answers endpoint contract, "
            "authentication, and scope questions straight from the synced OpenAPI "
            "catalog, the Xano files KB, and the M2M auth source — never from memory."
        ),
        important_notes=(
            "Read-only: never creates credentials or changes scope configuration. "
            "Never invents endpoints or scopes; cites the catalog/KB it searched. "
            "Incident or outage framing belongs to system_analysis_agent."
        ),
        emoji=":books:",
        slack_short_description=(
            "API details on demand: request/response examples, auth, and required "
            "M2M scopes — OpenAPI catalog plus Xano-backed service APIs."
        ),
        domain_hints=(
            "API paths, HTTP methods, operation IDs, scope names, "
            "client credential IDs, resource server identifiers, Xano source_repo "
            "aliases, .xs file paths"
        ),
        read_only=True,
    ),
    # -----------------------------------------------------------------------
    # Internal sub-agents — not addressable via the orchestrator directly.
    # Listed here so that ContextSummarizationPlugin can look up domain_hints
    # from a single source of truth.  Excluded from all user-facing renders.
    # -----------------------------------------------------------------------
    AgentInfo(
        agent_id="engineer_manager",
        display_name="Engineer Manager (Orchestrator)",
        description="The Slack orchestrator that routes tasks to specialist agents.",
        capabilities=(),
        routing_hint="",
        keywords=(),
        domain_hints="file paths, branch names, repository names",
        internal=True,
    ),
    AgentInfo(
        agent_id="product_analyst_agent",
        display_name="Product Analyst",
        description="PostHog product-analytics specialist owned by discovery_agent.",
        capabilities=(),
        routing_hint="",
        keywords=(),
        domain_hints="PostHog event names, funnel names, page URLs, feature flags",
        internal=True,
    ),
    # --- system_analysis_agent domain specialists ---
    AgentInfo(
        agent_id="incident_io_analyst",
        display_name="Incident.io Analyst",
        description="Looks up incident.io records, timelines, and follow-up actions.",
        capabilities=(),
        routing_hint="",
        keywords=(),
        domain_hints=(
            "incident IDs, incident references, severity levels, timeline entries, "
            "follow-up actions"
        ),
        internal=True,
    ),
    AgentInfo(
        agent_id="traffic_system_analyst",
        display_name="Traffic System Analyst",
        description="Analyses CDN, network traffic, and gateway incidents.",
        capabilities=(),
        routing_hint="",
        keywords=(),
        domain_hints=(
            "IP addresses, CDN edge nodes, request paths, HTTP status codes, "
            "geographic regions"
        ),
        internal=True,
    ),
)

# ---------------------------------------------------------------------------
# Lookup helpers
# ---------------------------------------------------------------------------


def get_agent(agent_id: str) -> AgentInfo | None:
    """Return the ``AgentInfo`` for the given *agent_id*, or ``None``."""
    for agent in AGENT_REGISTRY:
        if agent.agent_id == agent_id:
            return agent
    return None


def get_agent_by_auth_name(auth_name: str) -> AgentInfo | None:
    """Return the ``AgentInfo`` for the given *auth_name*, or ``None``."""
    for agent in AGENT_REGISTRY:
        if agent.auth_name == auth_name:
            return agent
    return None


def get_routable_agents() -> tuple[AgentInfo, ...]:
    """Return non-internal agents whose services are configured in this deployment.

    See ``src/config/agent_availability.py``. Evaluated at call time (not import
    time) because this module is imported while ``Settings()`` is constructed.
    """
    from src.config.agent_availability import is_agent_available

    return tuple(
        a for a in AGENT_REGISTRY if not a.internal and is_agent_available(a.agent_id)
    )


def get_unavailable_agents() -> tuple[tuple[AgentInfo, str], ...]:
    """Return ``(agent, what_is_missing)`` for non-internal agents that are hidden."""
    from src.config.agent_availability import missing_requirement

    result: list[tuple[AgentInfo, str]] = []
    for agent in AGENT_REGISTRY:
        if agent.internal:
            continue
        missing = missing_requirement(agent.agent_id)
        if missing:
            result.append((agent, missing))
    return tuple(result)


def get_read_only_agents() -> tuple[AgentInfo, ...]:
    """Return all non-internal agents marked ``read_only=True``."""
    return tuple(a for a in AGENT_REGISTRY if a.read_only and not a.internal)


def get_domain_hints(agent_id: str) -> str:
    """Return ``domain_hints`` for *agent_id*, or ``""`` if not registered.

    Looks up ``agent_id`` first, then ``auth_name``, so runtime names like
    ``web_quality_automation_engineer`` resolve to ``discovery_agent``.
    Empty ``auth_name`` is ignored so internals without one never collide.
    """
    agent = get_agent(agent_id)
    if agent is None and agent_id:
        agent = get_agent_by_auth_name(agent_id)
    return agent.domain_hints if agent else ""


def get_max_context_tokens(agent_id: str) -> int | None:
    """Return a leftover numeric override, or ``None``.

    Per-agent ceilings belong on ``settings`` and
    ``ContextSummarizationPlugin``'s live-settings map. This stays as a
    last-resort fallback for callers that already consult settings first.
    """
    agent = get_agent(agent_id)
    return agent.max_context_tokens if agent else None


def get_has_browser_tool(agent_id: str) -> bool:
    """Return the registry's ``has_browser_tool`` flag for *agent_id*.

    Returns ``False`` if the agent is not registered or has no flag set.
    """
    agent = get_agent(agent_id)
    return bool(agent.has_browser_tool) if agent else False


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------


def build_classify_roster() -> str:
    """Render the full agent list for the Slack proactive classifier system prompt.

    The format is intentionally concise — sufficient for routing decisions without
    the full delegation prose that lives in the orchestrator YAML.

    Returns a single multi-line string ready to embed inside an f-string.
    """
    lines: list[str] = []
    for agent in get_routable_agents():
        tag = "[read-only]" if agent.read_only else "[read-write]"
        lines.append(f"**{agent.display_name}** (`{agent.agent_id}`) {tag}")
        lines.append(f"  {agent.description}")
        lines.append("  Handles:")
        for cap in agent.capabilities:
            lines.append(f"    - {cap}")
        lines.append("")
    return "\n".join(lines).strip()


def build_orchestrator_team_section() -> str:
    r"""Render the "Your Team of Engineers" body for the orchestrator system prompt.

    Produces numbered Markdown sections in the exact format expected by
    ``_get_dynamic_instruction_for_user`` in ``slack_orchestrator/agent.py``:

    * ``**N. Display Name**`` — section header matched by ``r"^\s*\*\*\d+\."``
    * ``**Agent Name:** \`agent_id\``` — matched by the agent-name regex

    Inject this into the orchestrator YAML via the ``{AGENT_TEAM_ROSTER}``
    template variable (see ``slack_orchestrator/prompts/load_prompt.py``).
    """
    return _render_team_sections(get_routable_agents())


def build_unavailable_agents_section() -> str:
    """Render a prompt section naming specialists this deployment can't route to.

    Returns ``""`` when every specialist is available. Starts with a ``###``
    heading so it never merges into the "Your Team of Engineers" section that
    ``slack_orchestrator/agent.py`` parses and filters per user.
    """
    unavailable = get_unavailable_agents()
    if not unavailable:
        return ""
    lines = [
        "### Specialists Not Set Up In This Deployment",
        "",
        "These specialists exist in Conductor, but the services they depend on "
        "are not configured here, so you cannot transfer to them. If a request "
        "needs one, tell the user it is not set up in this deployment and what "
        "an administrator would need to configure. Do not try another specialist "
        "as a substitute unless it genuinely covers the request.",
        "",
    ]
    lines.extend(
        f"- **{agent.display_name}** (`{agent.agent_id}`): needs {missing}"
        for agent, missing in unavailable
    )
    return "\n".join(lines)


def build_orchestrator_sections_for_agents(agent_ids: list[str]) -> list[str]:
    """Render individual orchestrator sections for the given *agent_ids*.

    Each element in the returned list is a fully formatted Markdown section for
    one agent, numbered sequentially starting from 1.  Used as a fallback in
    ``slack_orchestrator/agent.py`` when prompt-parsing yields no sections.

    Args:
        agent_ids: List of ``AgentInfo.agent_id`` values to include.

    Returns:
        List of formatted section strings, one per matched agent.

    """
    matched = [a for a in get_routable_agents() if a.agent_id in agent_ids]
    sections: list[str] = []
    for idx, agent in enumerate(matched, start=1):
        sections.append(_render_single_section(agent, idx))
    return sections


def build_agent_name_map() -> dict[str, str]:
    """Return ADK agent name → Okta auth name, derived from ``AGENT_REGISTRY``.

    Includes ``agent_id`` and ``auth_name`` as keys so both the registry id
    (``discovery_agent``) and the live ADK ``agent.name``
    (``web_quality_automation_engineer``) resolve. Historical aliases stay so
    old ConfigMaps and session state keep working.
    """
    mapping: dict[str, str] = {}
    for agent in AGENT_REGISTRY:
        if not agent.auth_name:
            continue
        mapping[agent.agent_id] = agent.auth_name
        mapping.setdefault(agent.auth_name, agent.auth_name)
    return mapping


def build_default_read_only_agents_config() -> dict[str, str]:
    """Return the default ``ORCHESTRATOR_READ_ONLY_AGENTS`` dict derived from the registry.

    The dict maps ``auth_name → "{display_name} - {description}"`` for every
    agent with ``read_only=True``.  This is the single-source replacement for
    the hardcoded strings previously living in ``settings.py``.
    """
    return {
        agent.auth_name: f"{agent.display_name} - {agent.description}"
        for agent in AGENT_REGISTRY
        if agent.read_only and agent.auth_name and not agent.internal
    }


def build_cron_agent_ids_list(cron_agent_modules: dict[str, str]) -> str:
    """Render the valid cron ``agent_id`` bullet list from *cron_agent_modules*.

    Inject into the orchestrator YAML via the ``{CRON_AGENT_IDS}`` template
    variable (see ``slack_orchestrator/prompts/load_prompt.py``).

    Args:
        cron_agent_modules: ``settings.CRON_AGENT_MODULES`` — maps agent_id to
            its Python import path.  Only the keys are used.

    Returns:
        Multi-line Markdown bullet list of valid agent IDs.

    """
    ids = sorted(set(cron_agent_modules.keys()))
    return "\n".join(f"  - `{aid}`" for aid in ids)


def build_app_home_agent_blocks() -> list[dict]:
    """Generate Slack Block Kit ``section`` blocks for the App Home agent grid.

    Agents are paired into two-column rows (``fields`` list).  Every agent this
    deployment can route to gets a tile showing its emoji, display name, and
    short description.

    Returns:
        List of Block Kit block dicts ready to splice into a home-view payload.

    """
    tiles: list[str] = []
    for agent in get_routable_agents():
        short = agent.slack_short_description or agent.description.split(".")[0] + "."
        tiles.append(f"{agent.emoji} *{agent.display_name}*\n{short}")

    blocks: list[dict] = []
    for i in range(0, len(tiles), 2):
        pair = tiles[i : i + 2]
        blocks.append(
            {
                "type": "section",
                "fields": [{"type": "mrkdwn", "text": t} for t in pair],
            }
        )
    return blocks


def build_agents_frontend_config() -> dict[str, dict[str, str]]:
    """Return a dict suitable for serialising to ``agents_config.json``.

    Keys are ``auth_name`` values; each value contains ``name`` and
    ``description`` fields.  Agents without an ``auth_name`` are skipped.
    """
    return {
        agent.auth_name: {
            "name": agent.display_name,
            "description": agent.description,
        }
        for agent in AGENT_REGISTRY
        if agent.auth_name and not agent.internal
    }


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _render_single_section(agent: AgentInfo, number: int) -> str:
    """Render one numbered orchestrator section for *agent*."""
    lines: list[str] = [
        f"**{number}. {agent.display_name}**",
        f"- **Agent Name:** `{agent.agent_id}`",
        f"- **Specialization:** {agent.description}",
        f"- **When to delegate:** {agent.routing_hint}",
    ]
    if agent.capabilities:
        lines.append("- **Key Responsibilities:**")
        for cap in agent.capabilities:
            lines.append(f"  - {cap}")
    if agent.persona:
        lines.append(f"- **Persona:** {agent.persona}")
    for note in agent.important_notes:
        lines.append(f"- **IMPORTANT:** {note}")
    return "\n".join(lines)


def _render_team_sections(agents: tuple[AgentInfo, ...]) -> str:
    """Render a full "Your Team of Engineers" body from *agents*."""
    return "\n\n".join(
        _render_single_section(agent, idx) for idx, agent in enumerate(agents, start=1)
    )
