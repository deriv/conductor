"""Cloudflare Access headers on performance_tool (Lighthouse + Playwright)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from discovery_agent.tools import performance as perf

URL = "https://preview.example.com"
APP_URL = "https://test-home-agent.your-app.com/home"
_LH_REPORT = {
    "categories": {"performance": {"score": 0.91}},
    "audits": {
        "first-contentful-paint": {"displayValue": "1.2 s"},
        "largest-contentful-paint": {"displayValue": "2.0 s"},
        "cumulative-layout-shift": {"displayValue": "0.05"},
        "total-blocking-time": {"displayValue": "50 ms"},
        "interactive": {"displayValue": "2.1 s"},
        "speed-index": {"displayValue": "1.8 s"},
        "unused-javascript": {
            "title": "Reduce unused JavaScript",
            "displayValue": "Est savings of 200 KiB",
            "numericValue": 200,
            "details": {"type": "opportunity"},
        },
    },
}


@pytest.fixture(autouse=True)
def _no_domain_map(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hermetic: no CF Access domain map unless a test sets one."""
    monkeypatch.delenv("CF_ACCESS_DOMAIN_MAP", raising=False)


def _set_map(monkeypatch: pytest.MonkeyPatch, mapping: dict) -> None:
    monkeypatch.setenv("CF_ACCESS_DOMAIN_MAP", json.dumps(mapping))


def _app_map(
    monkeypatch: pytest.MonkeyPatch, cid: str = "cid", csecret: str = "csecret"
) -> None:
    _set_map(
        monkeypatch,
        {"test-home-agent.your-app.com": {"client_id": cid, "client_secret": csecret}},
    )


def test_cloudflare_access_headers_require_a_complete_map_pair(monkeypatch) -> None:
    assert perf._cloudflare_access_headers(APP_URL) == {}  # nosec

    _set_map(monkeypatch, {"test-home-agent.your-app.com": {"client_id": "cid"}})
    assert perf._cloudflare_access_headers(APP_URL) == {}  # nosec

    _set_map(
        monkeypatch,
        {
            "test-home-agent.your-app.com": {
                "client_id": "cid",
                "client_secret": "csecret",
            }
        },
    )
    assert perf._cloudflare_access_headers(APP_URL) == {  # nosec
        "CF-Access-Client-Id": "cid",
        "CF-Access-Client-Secret": "csecret",
    }


def test_request_headers_merges_params_then_map_env(monkeypatch) -> None:
    _app_map(monkeypatch, "env-id", "env-secret")

    headers = perf._request_headers(
        {
            "url": APP_URL,
            "http_headers": {
                "CF-Access-Client-Id": "prompt-id",
                "X-Extra": "1",
            },
        }
    )

    assert headers["X-Extra"] == "1"  # nosec
    assert headers["CF-Access-Client-Id"] == "env-id"  # nosec
    assert headers["CF-Access-Client-Secret"] == "env-secret"  # nosec


def test_domain_scoped_cf_headers_for_app_preview(monkeypatch) -> None:
    """The your-app map entry applies only to test-home-agent.your-app.com."""
    _app_map(monkeypatch, "your-cf-id", "your-cf-secret")

    assert perf._cloudflare_access_headers(APP_URL) == {  # nosec
        "CF-Access-Client-Id": "your-cf-id",
        "CF-Access-Client-Secret": "your-cf-secret",
    }
    # The org pair must not leak onto unrelated domains.
    assert perf._cloudflare_access_headers(URL) == {}  # nosec


def test_unmapped_domain_gets_no_cf_headers(monkeypatch) -> None:
    """There is no global pair: unmapped domains get no CF Access headers."""
    _app_map(monkeypatch, "your-cf-id", "your-cf-secret")

    assert perf._cloudflare_access_headers(URL) == {}  # nosec
    assert perf._cloudflare_access_headers("https://www.example.com") == {}  # nosec


def test_request_headers_uses_url_param_for_domain_lookup(monkeypatch) -> None:
    _app_map(monkeypatch, "your-cf-id", "your-cf-secret")

    headers = perf._request_headers({"url": APP_URL})
    assert headers["CF-Access-Client-Id"] == "your-cf-id"  # nosec
    headers = perf._request_headers({}, url=APP_URL)
    assert headers["CF-Access-Client-Id"] == "your-cf-id"  # nosec


def test_lighthouse_cli_passes_extra_headers(monkeypatch) -> None:
    _set_map(
        monkeypatch,
        {"preview.example.com": {"client_id": "cid", "client_secret": "csecret"}},
    )

    captured: list[tuple[list[str], dict[str, str] | None]] = []

    def fake_run(cmd, env=None, timeout=None, working_directory=None):
        captured.append((cmd, env))
        return 1, "", "fail"

    monkeypatch.setattr(perf, "_run", fake_run)

    result = perf._act_lighthouse_audit({"url": URL})

    assert captured, result  # nosec
    cmd, env = captured[0]
    assert cmd[:3] == ["npx", "--yes", "lighthouse"]  # nosec
    assert "--extra-headers" in cmd  # nosec
    headers = json.loads(cmd[cmd.index("--extra-headers") + 1])
    assert headers["CF-Access-Client-Id"] == "cid"  # nosec
    assert headers["CF-Access-Client-Secret"] == "csecret"  # nosec
    assert env is not None  # nosec
    assert json.loads(env["PERF_EXTRA_HTTP_HEADERS"]) == headers  # nosec


def test_lighthouse_omits_extra_headers_when_unprotected(monkeypatch) -> None:
    captured: list[tuple[list[str], dict[str, str] | None]] = []

    def fake_run(cmd, env=None, timeout=None, working_directory=None):
        captured.append((cmd, env))
        return 1, "", "fail"

    monkeypatch.setattr(perf, "_run", fake_run)

    perf._act_lighthouse_audit({"url": URL})

    cmd, env = captured[0]
    assert "--extra-headers" not in cmd  # nosec
    assert env is None  # nosec


def test_lighthouse_runs_via_npx_when_host_has_no_binary(monkeypatch) -> None:
    """Do not probe shutil.which on conductor-server — binaries live on the executor."""
    captured: list[list[str]] = []

    def fake_run(cmd, env=None, timeout=None, working_directory=None):
        captured.append(cmd)
        return 0, json.dumps(_LH_REPORT), ""

    monkeypatch.setattr(perf, "_run", fake_run)

    result = perf._act_lighthouse_audit({"url": URL})

    assert captured[0][:3] == ["npx", "--yes", "lighthouse"]  # nosec
    assert "Performance score: 91" in result  # nosec
    assert "neither 'lhci' nor 'lighthouse' found" not in result  # nosec


def test_web_vitals_passes_extra_http_headers_env(monkeypatch) -> None:
    _set_map(
        monkeypatch,
        {"preview.example.com": {"client_id": "cid", "client_secret": "csecret"}},
    )

    captured: dict[str, dict[str, str]] = {}

    def fake_playwright_run(spec_paths, extra_env):
        captured["env"] = extra_env
        return "PASS"

    monkeypatch.setattr(perf, "_playwright_run", fake_playwright_run)

    result = perf._act_web_vitals({"url": URL})

    assert result == "PASS"  # nosec
    headers = json.loads(captured["env"]["PERF_EXTRA_HTTP_HEADERS"])
    assert headers["CF-Access-Client-Id"] == "cid"  # nosec
    assert headers["CF-Access-Client-Secret"] == "csecret"  # nosec
    assert captured["env"]["BASE_URL"] == URL  # nosec


def test_cache_check_also_forwards_access_headers(monkeypatch) -> None:
    _set_map(
        monkeypatch,
        {"preview.example.com": {"client_id": "cid", "client_secret": "csecret"}},
    )

    captured: dict[str, dict[str, str]] = {}

    def fake_playwright_run(spec_paths, extra_env):
        captured["env"] = extra_env
        return "PASS"

    monkeypatch.setattr(perf, "_playwright_run", fake_playwright_run)

    perf._act_cache_check({"url": URL})

    headers = json.loads(captured["env"]["PERF_EXTRA_HTTP_HEADERS"])
    assert "CF-Access-Client-Id" in headers  # nosec


def test_http_headers_param_reaches_playwright_without_env(monkeypatch) -> None:
    captured: dict[str, dict[str, str]] = {}

    def fake_playwright_run(spec_paths, extra_env):
        captured["env"] = extra_env
        return "PASS"

    monkeypatch.setattr(perf, "_playwright_run", fake_playwright_run)

    perf._act_web_vitals(
        {
            "url": URL,
            "http_headers": {
                "CF-Access-Client-Id": "prompt-id",
                "CF-Access-Client-Secret": "prompt-secret",
            },
        }
    )

    headers = json.loads(captured["env"]["PERF_EXTRA_HTTP_HEADERS"])
    assert headers["CF-Access-Client-Id"] == "prompt-id"  # nosec
    assert headers["CF-Access-Client-Secret"] == "prompt-secret"  # nosec


def test_playwright_run_stages_repo_specs_and_uses_npx(monkeypatch) -> None:
    """Specs live in this repo; the executor CWD is a product clone — stage them."""
    monkeypatch.setattr(perf, "current_session_name", lambda: None)
    monkeypatch.setattr(perf, "current_session_workspace", lambda: None)

    captured: dict[str, object] = {}

    def fake_run(cmd, env=None, timeout=None, working_directory=None):
        captured["cmd"] = cmd
        captured["cwd"] = working_directory
        captured["env"] = env
        return 0, "ok", ""

    monkeypatch.setattr(perf, "_run", fake_run)

    result = perf._playwright_run(
        ["tests/performance/web-vitals.spec.ts"],
        {"BASE_URL": URL},
    )

    assert result.startswith("PASS")  # nosec
    cmd = captured["cmd"]
    assert cmd[:3] == ["npx", "playwright", "test"]  # nosec
    assert "tests/performance/web-vitals.spec.ts" in cmd  # nosec
    cwd = captured["cwd"]
    assert cwd  # nosec
    staged = Path(str(cwd))
    assert (staged / "playwright.config.ts").is_file()  # nosec
    assert (staged / "tests/performance/web-vitals.spec.ts").is_file()  # nosec


def test_playwright_run_sets_node_path_for_global_sdk(monkeypatch) -> None:
    """The staged dir has no node_modules; resolve @playwright/test globally."""
    monkeypatch.setattr(perf, "current_session_name", lambda: None)
    monkeypatch.setattr(perf, "current_session_workspace", lambda: None)

    captured: dict[str, object] = {}

    def fake_run(cmd, env=None, timeout=None, working_directory=None):
        captured["env"] = env
        return 0, "ok", ""

    monkeypatch.setattr(perf, "_run", fake_run)

    perf._playwright_run(["tests/performance/web-vitals.spec.ts"], {"BASE_URL": URL})

    env = captured["env"]
    assert env["NODE_PATH"] == "/usr/lib/node_modules"  # nosec


def test_lighthouse_cmd_defaults_to_slow_4g_mobile() -> None:
    cmd = perf._lighthouse_cmd(URL, {})
    assert "--throttling-method=simulate" in cmd  # nosec
    assert "--throttling.rttMs=150" in cmd  # nosec
    assert "--form-factor=mobile" in cmd  # nosec
    assert "--throttling.throughputKbps=1638.4" in cmd  # nosec


def test_lighthouse_report_states_network_and_static_budget_gate() -> None:
    report = {
        "categories": {"performance": {"score": 0.5}},
        "audits": {
            "first-contentful-paint": {"displayValue": "1.4 s", "numericValue": 1400},
            "largest-contentful-paint": {"displayValue": "4.4 s", "numericValue": 4400},
            "largest-contentful-paint-element": {
                "details": {"items": [{"node": {"snippet": "<img class='hero'>"}}]}
            },
            "cumulative-layout-shift": {"displayValue": "0", "numericValue": 0},
            "total-blocking-time": {"displayValue": "40 ms", "numericValue": 40},
            "interactive": {"displayValue": "5.8 s", "numericValue": 5800},
            "server-response-time": {
                "displayValue": "Root document took 80 ms",
                "numericValue": 80,
            },
            "speed-index": {"displayValue": "3.6 s", "numericValue": 3600},
        },
    }
    text = perf._format_lighthouse_report(URL, report)
    assert "Network: slow_4g" in text  # nosec
    assert "LCP element: <img class='hero'>" in text  # nosec
    assert "LCP over budget" in text  # nosec
    assert "TTI over budget" in text  # nosec
    assert "TBT within budget" in text  # nosec
    assert "TTFB within budget" in text  # nosec


def test_lighthouse_lcp_breakdown_from_insight() -> None:
    report = {
        "categories": {"performance": {"score": 0.7}},
        "audits": {
            "largest-contentful-paint": {"displayValue": "4.3 s", "numericValue": 4335},
            "lcp-breakdown-insight": {
                "details": {
                    "type": "list",
                    "items": [
                        {
                            "type": "table",
                            "items": [
                                {
                                    "subpart": "timeToFirstByte",
                                    "label": "Time to first byte",
                                    "duration": 207.8,
                                },
                                {
                                    "subpart": "elementRenderDelay",
                                    "label": "Element render delay",
                                    "duration": 14.8,
                                },
                            ],
                        },
                        {
                            "type": "node",
                            "selector": "div > section.hero > img",
                            "snippet": "<img alt=''>",
                        },
                    ],
                }
            },
            "first-contentful-paint": {"displayValue": "1 s", "numericValue": 1000},
            "cumulative-layout-shift": {"displayValue": "0", "numericValue": 0},
            "total-blocking-time": {"displayValue": "20 ms", "numericValue": 20},
            "interactive": {"displayValue": "5 s", "numericValue": 5000},
            "server-response-time": {"displayValue": "50 ms", "numericValue": 50},
            "speed-index": {"displayValue": "3 s", "numericValue": 3000},
        },
    }
    text = perf._format_lighthouse_report(URL, report)
    assert "LCP element: div > section.hero > img" in text  # nosec
    assert "Time to first byte 207ms" in text  # nosec
    assert "Element render delay 14ms" in text  # nosec


def test_extra_headers_env_name_is_not_a_secret_suffix() -> None:
    """command_line_allowed_paths rejects secret-named env vars; this must pass."""
    from src.tools.command_line_allowed_paths import _is_secret_env_var_name

    assert not _is_secret_env_var_name(perf._PERF_EXTRA_HTTP_HEADERS_ENV)  # nosec
    # The domain map carries inline credentials and must stay covered by the guard.
    assert _is_secret_env_var_name("CF_ACCESS_DOMAIN_MAP")  # nosec
