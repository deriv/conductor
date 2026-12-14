"""Web performance testing tool for the discovery_agent.

Exposes a single unified ``performance_tool`` with an ``action`` parameter
that dispatches to the correct test runner.

Actions
-------
lighthouse_audit — Full Lighthouse audit via npx lighthouse on the executor
web_vitals       — Core Web Vitals + bundle budget via Playwright
cache_check      — Cache headers, ISR, lazy-load, AJAX latency via Playwright
rendering_check  — Long tasks, FPS, re-renders via Playwright
memory_check     — Heap growth, DOM nodes via Playwright
network_check    — HTTP/2, compression, redirects, DNS/TLS via Playwright
resource_check   — Image formats, render-blocking, unused JS via Playwright
third_party_check— Third-party script FCP impact via Playwright
pwa_check        — Service Worker, offline fallback via Playwright
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.logging import get_logger
from src.tools.cloudflare_access import cf_access_headers_for_url
from src.tools.session_workspace_files import write_workspace_file
from src.utils.routed_command import run_routed_command_blocking as run_routed_command
from src.utils.session_workspace import current_session_name, current_session_workspace
from src.utils.subprocess_env import (
    drop_execution_hijacking_env_vars,
    trusted_env_scope,
)

from ..config.settings import settings

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

PERF_TOOL_ACTIONS: list[str] = [
    "lighthouse_audit",
    "web_vitals",
    "cache_check",
    "rendering_check",
    "memory_check",
    "network_check",
    "resource_check",
    "third_party_check",
    "pwa_check",
]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_URL_RE = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.IGNORECASE)

_PERF_EXTRA_HTTP_HEADERS_ENV = "PERF_EXTRA_HTTP_HEADERS"
_PERF_STAGE_DIR = "_perf_playwright"


def _cloudflare_access_headers(url: str = "") -> dict[str, str]:
    """CF Access service-token headers for ``url``.

    Domain-scoped credentials (``src.tools.cloudflare_access``) are resolved
    against the URL's hostname from ``CF_ACCESS_DOMAIN_MAP`` — e.g. an entry
    for ``test-home-agent.your-app.com``. Hostnames without a map entry get no
    headers. Query-string bypass tokens are a Vercel trick; Cloudflare Access
    ignores them — these headers are what actually unlock a protected
    preview GET.
    """
    return cf_access_headers_for_url(url)


def _request_headers(params: dict[str, Any], url: str | None = None) -> dict[str, str]:
    """Merge optional ``http_headers`` with CF Access env headers (env wins).

    The target URL comes from the explicit ``url`` argument or the ``url``
    param, and decides which domain-scoped CF Access credentials apply.
    """
    headers: dict[str, str] = {}
    extra = params.get("http_headers") or {}
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except json.JSONDecodeError:
            extra = {}
    if isinstance(extra, dict):
        for key, value in extra.items():
            if value is None:
                continue
            headers[str(key)] = str(value)
    target = url if url is not None else str(params.get("url") or "")
    headers.update(_cloudflare_access_headers(target))
    return headers


def _extra_headers_env(headers: dict[str, str]) -> dict[str, str]:
    """Pass extra headers to Lighthouse/Playwright without secret-named env vars."""
    if not headers:
        return {}
    return {_PERF_EXTRA_HTTP_HEADERS_ENV: json.dumps(headers)}


def _validate_url(url: str) -> str | None:
    """Return None if URL is valid, or an error string."""
    if not url or not isinstance(url, str):
        return "Error: 'url' parameter is required"
    url = url.strip()
    if not _URL_RE.match(url):
        return f"Error: invalid URL '{url}' — must start with http:// or https://"
    return None


def _run(
    cmd: list[str],
    env: dict[str, str] | None = None,
    timeout: int | None = None,
    working_directory: str | None = None,
) -> tuple[int, str, str]:
    """Run a command via code-executor (conductor-server) or local subprocess (hub CI)."""
    del timeout  # ponytail: routed run_command uses a fixed 300s timeout
    # `env` is assembled by this module (CF Access headers, BASE_URL, …), not
    # chosen by the model; drop hijacking names and skip the allow-list.
    if env:
        env, dropped = drop_execution_hijacking_env_vars(env)
        if dropped:
            logger.warning("perf_dropped_execution_hijacking_env_vars", names=dropped)
    with trusted_env_scope():
        result = run_routed_command(
            cmd, env_vars=env, working_directory=working_directory
        )
    if result.returncode == 124:
        return (
            1,
            "",
            f"Error: command timed out after {settings.PERF_TOOL_TIMEOUT_SECONDS}s",
        )
    if result.returncode == 127:
        return 1, "", f"Error: executable not found: {cmd[0]}"
    if result.returncode != 0:
        return result.returncode, result.stdout, result.stderr or result.combined
    return 0, result.stdout, result.stderr


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def _parse_lighthouse_json(stdout: str) -> dict[str, Any] | None:
    text = stdout.strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        parsed = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


_LH_NETWORKS: dict[str, dict[str, float]] = {
    # Lighthouse mobileSlow4G — static_site PERF-WEB / CWV lab condition.
    "slow_4g": {
        "rttMs": 150,
        "throughputKbps": 1638.4,
        "cpuSlowdownMultiplier": 4,
    },
    "4g": {
        "rttMs": 70,
        "throughputKbps": 4096,
        "cpuSlowdownMultiplier": 4,
    },
    "wifi": {
        "rttMs": 10,
        "throughputKbps": 30720,
        "cpuSlowdownMultiplier": 1,
    },
}

# Spec § web-performance / core-web-vitals for static marketing.
_STATIC_MARKETING_BUDGETS_MS = {
    "lcp_ms": 3000,
    "tti_ms": 4000,
    "tbt_ms": 800,
    "ttfb_ms": 800,
}


def _audit_numeric(audits: dict[str, Any], key: str) -> float | None:
    raw = (audits.get(key) or {}).get("numericValue")
    if isinstance(raw, int | float):
        return float(raw)
    return None


def _lcp_breakdown(audits: dict[str, Any]) -> tuple[str, str]:
    """Return (element_label, subparts_line) from Lighthouse LCP insight."""
    details = (audits.get("lcp-breakdown-insight") or {}).get("details") or {}
    items = details.get("items") if isinstance(details, dict) else None
    element = "absent"
    parts: list[str] = []
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "node":
                element = (
                    str(
                        item.get("selector")
                        or item.get("snippet")
                        or item.get("nodeLabel")
                        or ""
                    ).strip()[:180]
                    or element
                )
            nested = item.get("items")
            if item.get("type") == "table" and isinstance(nested, list):
                for row in nested:
                    if not isinstance(row, dict):
                        continue
                    label = str(row.get("label") or row.get("subpart") or "").strip()
                    duration = row.get("duration")
                    if label and isinstance(duration, int | float):
                        parts.append(f"{label} {int(duration)}ms")
    # Older Lighthouse: largest-contentful-paint-element
    if element == "absent":
        legacy = (audits.get("largest-contentful-paint-element") or {}).get(
            "details"
        ) or {}
        legacy_items = legacy.get("items") if isinstance(legacy, dict) else None
        if isinstance(legacy_items, list):
            for item in legacy_items:
                if not isinstance(item, dict):
                    continue
                node = item.get("node") if isinstance(item.get("node"), dict) else item
                snippet = str(
                    node.get("snippet")
                    or node.get("selector")
                    or node.get("nodeLabel")
                    or ""
                ).strip()
                if snippet:
                    element = snippet[:180]
                    break
    return element, "; ".join(parts) if parts else "absent"


def _format_lighthouse_report(
    url: str,
    report: dict[str, Any],
    *,
    network: str = "slow_4g",
    form_factor: str = "mobile",
) -> str:
    cats = report.get("categories") or {}
    audits = report.get("audits") or {}
    score = int((cats.get("performance", {}).get("score") or 0) * 100)
    throttle = _LH_NETWORKS.get(network, _LH_NETWORKS["slow_4g"])
    lcp_ms = _audit_numeric(audits, "largest-contentful-paint")
    tti_ms = _audit_numeric(audits, "interactive")
    tbt_ms = _audit_numeric(audits, "total-blocking-time")
    ttfb_ms = _audit_numeric(audits, "server-response-time")
    fcp_ms = _audit_numeric(audits, "first-contentful-paint")
    cls = _audit_numeric(audits, "cumulative-layout-shift")
    lcp_element, lcp_parts = _lcp_breakdown(audits)
    lines = [
        "Lighthouse audit: PASS",
        f"URL: {url}",
        f"Network: {network} (simulated rtt={throttle['rttMs']}ms "
        f"throughput={throttle['throughputKbps']}kbps "
        f"cpu={throttle['cpuSlowdownMultiplier']}x)",
        f"Form factor: {form_factor}",
        f"Performance score: {score}",
        f"FCP:  {(audits.get('first-contentful-paint') or {}).get('displayValue', 'N/A')}"
        + (f" ({int(fcp_ms)} ms)" if fcp_ms is not None else ""),
        f"LCP:  {(audits.get('largest-contentful-paint') or {}).get('displayValue', 'N/A')}"
        + (f" ({int(lcp_ms)} ms)" if lcp_ms is not None else ""),
        f"LCP element: {lcp_element}",
        f"LCP sub-parts: {lcp_parts}",
        f"CLS:  {(audits.get('cumulative-layout-shift') or {}).get('displayValue', 'N/A')}"
        + (f" ({cls})" if cls is not None else ""),
        f"TBT:  {(audits.get('total-blocking-time') or {}).get('displayValue', 'N/A')}"
        + (f" ({int(tbt_ms)} ms)" if tbt_ms is not None else ""),
        f"TTI:  {(audits.get('interactive') or {}).get('displayValue', 'N/A')}"
        + (f" ({int(tti_ms)} ms)" if tti_ms is not None else ""),
        f"TTFB: {(audits.get('server-response-time') or {}).get('displayValue', 'N/A')}"
        + (f" ({int(ttfb_ms)} ms)" if ttfb_ms is not None else ""),
        f"Speed Index: {(audits.get('speed-index') or {}).get('displayValue', 'N/A')}",
    ]
    budgets = _STATIC_MARKETING_BUDGETS_MS
    lines.append(
        "Static marketing budgets (slow_4g / mid-range): "
        f"LCP {budgets['lcp_ms']}ms, TTI {budgets['tti_ms']}ms, "
        f"TBT {budgets['tbt_ms']}ms, TTFB {budgets['ttfb_ms']}ms"
    )
    gates: list[str] = []
    pairs = (
        ("LCP", lcp_ms, budgets["lcp_ms"]),
        ("TTI", tti_ms, budgets["tti_ms"]),
        ("TBT", tbt_ms, budgets["tbt_ms"]),
        ("TTFB", ttfb_ms, budgets["ttfb_ms"]),
    )
    for name, actual, limit in pairs:
        if actual is None:
            gates.append(f"{name} inconclusive")
        elif actual > limit:
            gates.append(f"{name} over budget ({int(actual)}ms > {limit}ms)")
        else:
            gates.append(f"{name} within budget ({int(actual)}ms ≤ {limit}ms)")
    lines.append("Budget gate: " + "; ".join(gates))
    opps: list[tuple[float, str, str]] = []
    for audit in audits.values():
        if not isinstance(audit, dict):
            continue
        details = audit.get("details") or {}
        if details.get("type") != "opportunity":
            continue
        numeric = audit.get("numericValue") or 0
        title = str(audit.get("title") or "")
        display = str(audit.get("displayValue") or "")
        if title:
            opps.append((float(numeric), title, display))
    opps.sort(key=lambda item: -item[0])
    if opps:
        lines.append("Biggest opportunities:")
        for _numeric, title, display in opps[:5]:
            suffix = f" — {display}" if display else ""
            lines.append(f"• {title}{suffix}")
    return "\n".join(lines)


def _lighthouse_cmd(
    url: str,
    headers: dict[str, str],
    *,
    network: str = "slow_4g",
    form_factor: str = "mobile",
) -> list[str]:
    key = network if network in _LH_NETWORKS else "slow_4g"
    throttle = _LH_NETWORKS[key]
    mobile = form_factor != "desktop"
    cmd = [
        "npx",
        "--yes",
        "lighthouse",
        url,
        "--output",
        "json",
        "--quiet",
        "--only-categories=performance",
        "--throttling-method=simulate",
        f"--throttling.rttMs={throttle['rttMs']}",
        f"--throttling.throughputKbps={throttle['throughputKbps']}",
        f"--throttling.cpuSlowdownMultiplier={throttle['cpuSlowdownMultiplier']}",
        f"--form-factor={'mobile' if mobile else 'desktop'}",
        f"--screenEmulation.mobile={str(mobile).lower()}",
        f"--screenEmulation.width={'412' if mobile else '1350'}",
        f"--screenEmulation.height={'823' if mobile else '940'}",
        f"--screenEmulation.deviceScaleFactor={'1.75' if mobile else '1'}",
        "--chrome-flags=--no-sandbox --headless --disable-dev-shm-usage",
    ]
    if headers:
        cmd.extend(["--extra-headers", json.dumps(headers)])
    return cmd


def _stage_perf_files(spec_rel_paths: list[str]) -> tuple[str | None, str]:
    """Copy playwright.config.ts + specs into a dir the executor can run.

    Returns ``(error, cwd)``. The agent host has the specs; the session
    workspace (product clone) does not.
    """
    repo = _repo_root()
    files: dict[str, str] = {}
    config = repo / "playwright.config.ts"
    if not config.is_file():
        return "Error: playwright.config.ts missing from conductor checkout", ""
    files["playwright.config.ts"] = config.read_text(encoding="utf-8")
    missing: list[str] = []
    for rel in spec_rel_paths:
        src = repo / rel
        if src.is_file():
            files[rel] = src.read_text(encoding="utf-8")
        else:
            missing.append(rel)
    if missing:
        return f"Error: perf specs not in checkout: {', '.join(missing)}", ""

    session = current_session_name()
    ws = current_session_workspace()
    if session and ws:
        for rel, content in files.items():
            result = write_workspace_file(f"{_PERF_STAGE_DIR}/{rel}", content)
            if result.get("error"):
                return (
                    f"Error: could not stage {rel}: {result['error']}",
                    "",
                )
        return None, os.path.join(ws, _PERF_STAGE_DIR)

    root = Path(tempfile.mkdtemp(prefix="perf-playwright-"))
    for rel, content in files.items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
    return None, str(root)


def _playwright_run(spec_paths: list[str], extra_env: dict[str, str]) -> str:
    """Run playwright test for the given spec files and return a summary."""
    stage_error, cwd = _stage_perf_files(spec_paths)
    if stage_error:
        return stage_error

    cmd = ["npx", "playwright", "test", *spec_paths, "--reporter=list"]

    base_env: dict[str, str] = {
        # The staged _perf_playwright dir has no node_modules; the executor
        # image installs @playwright/test globally, so put the global root on
        # Node's resolve path or the config's `import '@playwright/test'`
        # fails with "Cannot find module '@playwright/test'".
        "NODE_PATH": "/usr/lib/node_modules",
        "BASE_URL": extra_env.get(
            "BASE_URL", settings.DISCOVERY_STAGING_BASE_URL or "http://localhost:3000"
        ),
        "PERF_LCP_THRESHOLD_MS": str(settings.PERF_LCP_THRESHOLD_MS),
        "PERF_CLS_THRESHOLD": str(settings.PERF_CLS_THRESHOLD),
        "PERF_INP_THRESHOLD_MS": str(settings.PERF_INP_THRESHOLD_MS),
        "PERF_FCP_THRESHOLD_MS": str(settings.PERF_FCP_THRESHOLD_MS),
        "PERF_TTI_THRESHOLD_MS": str(settings.PERF_TTI_THRESHOLD_MS),
        "PERF_TBT_THRESHOLD_MS": str(settings.PERF_TBT_THRESHOLD_MS),
        "PERF_JS_BUNDLE_BUDGET_KB": str(settings.PERF_JS_BUNDLE_BUDGET_KB),
        "PERF_UNUSED_JS_MAX_PERCENT": str(settings.PERF_UNUSED_JS_MAX_PERCENT),
        "PERF_LAZY_ASSET_LOAD_MS": str(settings.PERF_LAZY_ASSET_LOAD_MS),
        "PERF_AJAX_RESPONSE_MS": str(settings.PERF_AJAX_RESPONSE_MS),
        "PERF_LONG_TASK_MAX_MS": str(settings.PERF_LONG_TASK_MAX_MS),
        "PERF_ANIMATION_MIN_FPS": str(settings.PERF_ANIMATION_MIN_FPS),
        "PERF_MEMORY_HEAP_GROWTH_MB": str(settings.PERF_MEMORY_HEAP_GROWTH_MB),
        "PERF_REACT_MAX_RERENDERS": str(settings.PERF_REACT_MAX_RERENDERS),
        "PERF_THIRD_PARTY_FCP_DELAY_MS": str(settings.PERF_THIRD_PARTY_FCP_DELAY_MS),
        "PERF_MAX_HTTP_REDIRECTS": str(settings.PERF_MAX_HTTP_REDIRECTS),
        "PERF_ISR_REVALIDATE_SECONDS": str(settings.PERF_ISR_REVALIDATE_SECONDS),
    }
    merged = {**base_env, **extra_env}

    rc, stdout, stderr = _run(cmd, env=merged, working_directory=cwd)
    output = stdout + (f"\n{stderr}" if stderr.strip() else "")

    if rc == 0:
        return f"PASS\n\n{output.strip()}"
    return f"FAIL (exit {rc})\n\n{output.strip()}"


# ---------------------------------------------------------------------------
# Action handlers
# ---------------------------------------------------------------------------


def _act_lighthouse_audit(params: dict[str, Any]) -> str:
    url = params["url"].strip()
    headers = _request_headers(params)
    env = _extra_headers_env(headers)
    network = str(params.get("network") or "slow_4g").strip().lower()
    form_factor = str(params.get("form_factor") or "mobile").strip().lower()
    if network not in _LH_NETWORKS:
        network = "slow_4g"
    if form_factor not in {"mobile", "desktop"}:
        form_factor = "mobile"

    cmd = _lighthouse_cmd(url, headers, network=network, form_factor=form_factor)
    rc, stdout, stderr = _run(
        cmd, env=env or None, timeout=settings.PERF_TOOL_TIMEOUT_SECONDS
    )
    if rc == 0:
        report = _parse_lighthouse_json(stdout)
        if report:
            return _format_lighthouse_report(
                url, report, network=network, form_factor=form_factor
            )

    output = (stdout + "\n" + stderr).strip()
    status = "PASS" if rc == 0 else "FAIL"
    return f"Lighthouse audit: {status}\nURL: {url}\n\n{output[:3000]}"


def _run_playwright_specs(
    url: str, spec_names: list[str], params: dict[str, Any] | None = None
) -> str:
    """Build spec paths relative to CWD and run them via Playwright."""
    tests_dir = settings.PERF_PLAYWRIGHT_TESTS_DIR
    spec_paths = [f"{tests_dir}/{name}.spec.ts" for name in spec_names]
    extra_env: dict[str, str] = {"BASE_URL": url}
    extra_env.update(_extra_headers_env(_request_headers(params or {}, url=url)))
    return _playwright_run(spec_paths, extra_env)


def _act_web_vitals(params: dict[str, Any]) -> str:
    url = params["url"].strip()
    return _run_playwright_specs(
        url, ["web-vitals", "bundle-budget", "network-throttle"], params
    )


def _act_cache_check(params: dict[str, Any]) -> str:
    url = params["url"].strip()
    return _run_playwright_specs(
        url, ["cache-headers", "lazy-load", "partial-updates"], params
    )


def _act_rendering_check(params: dict[str, Any]) -> str:
    url = params["url"].strip()
    return _run_playwright_specs(
        url, ["long-tasks", "animation", "react-rerenders"], params
    )


def _act_memory_check(params: dict[str, Any]) -> str:
    url = params["url"].strip()
    return _run_playwright_specs(url, ["memory"], params)


def _act_network_check(params: dict[str, Any]) -> str:
    url = params["url"].strip()
    return _run_playwright_specs(url, ["network-efficiency"], params)


def _act_resource_check(params: dict[str, Any]) -> str:
    url = params["url"].strip()
    return _run_playwright_specs(
        url, ["resource-optimisation", "resource-hints"], params
    )


def _act_third_party_check(params: dict[str, Any]) -> str:
    url = params["url"].strip()
    return _run_playwright_specs(url, ["third-party"], params)


def _act_pwa_check(params: dict[str, Any]) -> str:
    url = params["url"].strip()
    return _run_playwright_specs(url, ["pwa"], params)


# ---------------------------------------------------------------------------
# Dispatch table
# ---------------------------------------------------------------------------

_ACTION_DISPATCH: dict[str, Callable[[dict[str, Any]], str]] = {
    "lighthouse_audit": _act_lighthouse_audit,
    "web_vitals": _act_web_vitals,
    "cache_check": _act_cache_check,
    "rendering_check": _act_rendering_check,
    "memory_check": _act_memory_check,
    "network_check": _act_network_check,
    "resource_check": _act_resource_check,
    "third_party_check": _act_third_party_check,
    "pwa_check": _act_pwa_check,
}

# ---------------------------------------------------------------------------
# Tool schema — defaults sourced from settings at creation time
# ---------------------------------------------------------------------------


def _build_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": PERF_TOOL_ACTIONS,
                "description": "Which performance test to run.",
            },
            "url": {
                "type": "string",
                "description": "Target origin URL, e.g. https://example.com",
            },
            "http_headers": {
                "type": "object",
                "description": (
                    "Extra request headers. lighthouse_audit / Playwright "
                    "actions: sent as Lighthouse --extra-headers / Playwright "
                    "extraHTTPHeaders. Use for CF-Access-Client-Id / "
                    "CF-Access-Client-Secret on a Cloudflare Access preview. "
                    "CF Access headers are also auto-injected per target "
                    "domain from CF_ACCESS_DOMAIN_MAP."
                ),
            },
            "network": {
                "type": "string",
                "enum": ["slow_4g", "4g", "wifi"],
                "default": "slow_4g",
                "description": (
                    "lighthouse_audit: simulated network. Default slow_4g "
                    "(static_site PERF-WEB / CWV lab condition)."
                ),
            },
            "form_factor": {
                "type": "string",
                "enum": ["mobile", "desktop"],
                "default": "mobile",
                "description": "lighthouse_audit: mobile (mid-range) or desktop viewport.",
            },
        },
        "required": ["action", "url"],
    }


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def create_performance_tool() -> Callable:
    """Create the unified performance_tool (single tool, action dispatch).

    Returns a callable with ``.name``, ``.description``, ``.parameters``,
    and ``.label`` attributes.

    Returns:
        A ``performance_tool`` callable with ADK tool metadata attributes.

    """
    parameters = _build_schema()

    def performance_tool(
        tool_context: Any,  # noqa: ARG001 – injected by ADK, reserved for future use
        args: dict[str, Any],
    ) -> str:
        """Run a web performance test action.

        Dispatches to the appropriate test runner (Lighthouse or Playwright)
        based on the ``action`` key in ``args``.

        Args:
            tool_context: ADK ToolContext injected at runtime (reserved for
                future use).
            args: Dict of action parameters.  Must contain at least
                ``"action"`` and ``"url"``.

        Returns:
            Human-readable result string for the LLM.

        """
        if isinstance(args, str):
            try:
                params: dict[str, Any] = json.loads(args)
            except json.JSONDecodeError as exc:
                return f"Error: invalid JSON in args: {exc}"
        elif isinstance(args, dict):
            params = args
        else:
            params = {}

        action = (params.get("action") or "").strip()
        handler = _ACTION_DISPATCH.get(action)
        if not handler:
            return (
                f"Error: unknown action '{action}'. "
                f"Valid actions: {', '.join(PERF_TOOL_ACTIONS)}"
            )

        url_error = _validate_url(str(params.get("url", "")))
        if url_error:
            return url_error

        logger.info("performance_tool called", action=action, url=params.get("url"))
        try:
            return handler(params)
        except Exception as exc:  # noqa: BLE001
            logger.error("performance_tool_action_failed", action=action, error=exc)
            return f"Error: {exc}"

    tool_description = " ".join(
        [
            "Comprehensive web performance testing tool. Required params: action, url.",
            "Actions:",
            "lighthouse_audit — Full Lighthouse audit. Defaults to simulated slow_4g / mobile (static marketing budgets). Returns score, LCP (+ element), CLS, FCP, TTI, TBT, TTFB, and budget gate.",
            "  Sends domain-scoped CF Access headers resolved from CF_ACCESS_DOMAIN_MAP",
            "  (e.g. an entry for test-home-agent.your-app.com), or explicit http_headers, via",
            "  --extra-headers. Do not skip when the map covers the target domain.",
            "web_vitals — Core Web Vitals + bundle budget in real Chromium browser.",
            "  Same CF Access extraHTTPHeaders as run_playwright_script / the other Playwright actions.",
            "cache_check — HTTP cache headers, lazy-load timing, AJAX latency.",
            "rendering_check — Long tasks, animation FPS, React re-render counts.",
            "memory_check — JS heap growth, DOM node count.",
            "network_check — HTTP/2, compression, redirect count, DNS/TLS timing.",
            "resource_check — Image formats, render-blocking resources, unused JS %.",
            "third_party_check — Third-party script FCP impact.",
            "pwa_check — Service Worker, offline fallback.",
            "Use when asked to audit performance, check Web Vitals,",
            "verify caching, detect memory leaks, or measure any web performance metric.",
        ]
    )

    performance_tool.name = "performance_tool"  # type: ignore[attr-defined]
    performance_tool.description = tool_description  # type: ignore[attr-defined]
    performance_tool.parameters = parameters  # type: ignore[attr-defined]
    performance_tool.label = "Web Performance"  # type: ignore[attr-defined]

    return performance_tool
