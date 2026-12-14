"""Check actual HTTP processes and tool execution, without external credentials.

Run with ``uv run python scripts/ci/smoke_runtime.py --browser`` after installing
the browser's locked Node dependencies and Chromium. No mocks or model stubs.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import subprocess  # nosec B404
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


@contextmanager
def serve(command: list[str], env: dict[str, str], ready_path: str):
    """Start a real service on an unused local port and always stop it."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    args = [part.replace("{port}", str(port)) for part in command]
    with tempfile.TemporaryFile(mode="w+") as log:
        process = subprocess.Popen(
            args,
            cwd=ROOT,
            env={**env, "PORT": str(port)},
            stdout=log,
            stderr=subprocess.STDOUT,
        )  # nosec B603
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    break
                try:
                    if httpx.get(base + ready_path, timeout=1).is_success:
                        yield base
                        return
                except httpx.HTTPError:
                    pass
                time.sleep(0.2)
            log.seek(0)
            raise RuntimeError(
                f"Service failed to start: {args[2:]}\n{log.read()[-5000:]}"
            )
        finally:
            process.terminate()
            try:
                process.wait(timeout=25)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def require(condition: bool, message: str) -> None:
    """Fail a runtime check even when Python assertions are disabled."""
    if not condition:
        raise RuntimeError(message)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", action="store_true")
    args = parser.parse_args()
    token = secrets.token_hex(32)
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "ADK_INTERNAL_SERVICE_TOKEN": token,
        "CORE_AUTOMATION_SUPABASE_URL": "",
        "CORE_AUTOMATION_SUPABASE_API_KEY": "",
        "ENABLE_LANGFUSE": "false",
        "ORG_SKILLS_SYNC_ENABLED": "false",
        "SPEC_AGENT_BUSINESS_CONTEXT_SYNC_ENABLED": "false",
        "QA_SKILLS_SYNC_ENABLED": "false",
        "ADK_MEMORY_SERVICE_ENABLED": "false",
        "CORE_BRAIN_CHANNELS": "[]",
    }
    uvicorn = [sys.executable, "-m", "uvicorn"]
    with (
        tempfile.TemporaryDirectory(prefix="conductor-smoke-") as workspace,
        ExitStack() as stack,
    ):
        executor_env = {
            **env,
            "CODE_EXECUTOR_SECRET": token,
            "CODE_EXECUTOR_WORKSPACE_PATH": workspace,
        }
        executor_url = stack.enter_context(
            serve(
                uvicorn
                + ["code_executor.main:app", "--host", "127.0.0.1", "--port", "{port}"],
                executor_env,
                "/health",
            )
        )
        with httpx.Client(base_url=executor_url, timeout=20) as client:
            command = {
                "session_name": "smoke",
                "command": [sys.executable, "-c", "print(6 * 7)"],
            }
            require(
                client.post("/execute", json=command).status_code == 403,
                'Runtime verification failed: client.post("/execute", json=command).status_code == 403',
            )
            client.headers["X-Executor-Secret"] = token
            response = client.post("/execute", json=command)
            response.raise_for_status()
            require(
                response.json()["exit_code"] == 0,
                'Runtime verification failed: response.json()["exit_code"] == 0',
            )
            require(
                response.json()["stdout"].strip() == "42",
                'Runtime verification failed: response.json()["stdout"].strip() == "42"',
            )
            path = str(Path(workspace) / "exec/smoke/result.txt")
            written = client.post(
                "/files/write",
                json={
                    "session_name": "smoke",
                    "path": path,
                    "content": "real file roundtrip",
                },
            )
            require(
                written.is_success and written.json().get("success"),
                'Runtime verification failed: written.is_success and written.json().get("success")',
            )
            read = client.post(
                "/files/read", json={"session_name": "smoke", "path": path}
            )
            require(
                read.is_success and "real file roundtrip" in str(read.json()),
                'Runtime verification failed: read.is_success and "real file roundtrip" in str(read.json())',
            )
            require(
                client.post(
                    "/files/read",
                    json={
                        "session_name": "smoke",
                        "path": str(Path(workspace) / "outside.txt"),
                    },
                ).status_code
                == 400,
                'Runtime verification failed: client.post(\n                    "/files/read",\n                    json={\n                        "session_name": "smoke",\n                        "path": str(Path(workspace) / "outside.txt"),\n                    },\n                ).status_code\n                == 400',
            )
        print(
            "PASS executor: authenticated command, file roundtrip, traversal rejection",
            flush=True,
        )

        api_url = stack.enter_context(
            serve(
                uvicorn + ["adk_server:app", "--host", "127.0.0.1", "--port", "{port}"],
                env,
                "/health",
            )
        )
        with httpx.Client(base_url=api_url, timeout=10) as client:
            health = client.get("/health").json()
            require(
                health["status"] == "ok" and health["cron_scheduler"] == "disabled",
                'Runtime verification failed: health["status"] == "ok" and health["cron_scheduler"] == "disabled"',
            )
            path = "/apps/slack_orchestrator/users/smoke/sessions/runtime-smoke"
            require(
                client.post(path, json={}).status_code == 403,
                "Runtime verification failed: client.post(path, json={}).status_code == 403",
            )
            client.headers["X-Internal-Service-Token"] = token
            require(
                client.post(path, json={}).status_code == 200,
                "Runtime verification failed: client.post(path, json={}).status_code == 200",
            )
            require(
                client.post(path, json={}).status_code == 409,
                "Runtime verification failed: client.post(path, json={}).status_code == 409",
            )
        print(
            "PASS ADK backend: startup without Supabase, health, authentication, persistent-in-process session",
            flush=True,
        )

        web_url = stack.enter_context(
            serve(
                [
                    sys.executable,
                    "-m",
                    "google.adk.cli",
                    "web",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "{port}",
                    "--session_service_uri=memory://",
                    "--memory_service_uri=memory://",
                ],
                env,
                "/list-apps",
            )
        )
        apps = httpx.get(web_url + "/list-apps", timeout=10).json()
        require(
            "slack_orchestrator" in apps and "business_rules" in apps,
            'Runtime verification failed: "slack_orchestrator" in apps and "business_rules" in apps',
        )
        print(
            "PASS ADK web: real UI process discovers orchestrator and specialists",
            flush=True,
        )

        if args.browser:
            fixture_dir = Path(workspace) / "website"
            fixture_dir.mkdir()
            (fixture_dir / "index.html").write_text(
                '<title>Conductor smoke</title><h1>Browser works</h1><a href="/second.html">Second page</a>'
            )
            (fixture_dir / "second.html").write_text(
                "<title>Navigation works</title><h1>Second page</h1>"
            )
            fixture_url = stack.enter_context(
                serve(
                    [
                        sys.executable,
                        "-m",
                        "http.server",
                        "{port}",
                        "--bind",
                        "127.0.0.1",
                        "--directory",
                        str(fixture_dir),
                    ],
                    env,
                    "/",
                )
            )
            browser_env = {
                **env,
                "BROWSER_HOST": "127.0.0.1",
                "NODE_PATH": str(ROOT / "src/browser/node_modules"),
            }
            browser_url = stack.enter_context(
                serve(["node", "browser-server.js"], browser_env, "/")
            )
            from src.browser.browser_tool import create_browser_tool

            tool = create_browser_tool(sandbox_bridge_url=browser_url)
            context = SimpleNamespace(invocation_id="runtime-smoke")

            def call(**params):
                result = tool(context, params)
                return json.loads(result["content"][0]["text"])

            opened = call(action="open", targetUrl=fixture_url, width=800, height=600)
            require(opened.get("targetId"), opened)
            snapshot = tool(
                context, {"action": "snapshot", "targetId": opened["targetId"]}
            )
            if snapshot.get("error"):
                raise RuntimeError("Browser snapshot failed")
            navigated = call(
                action="navigate",
                targetId=opened["targetId"],
                targetUrl=fixture_url + "/second.html",
            )
            require(not navigated.get("error"), navigated)
            evaluated = call(
                action="act",
                request={
                    "kind": "evaluate",
                    "targetId": opened["targetId"],
                    "fn": "() => document.title",
                },
            )
            require("Navigation works" in str(evaluated), evaluated)
            screenshot = httpx.post(
                browser_url + "/screenshot",
                json={"targetId": opened["targetId"]},
                timeout=20,
            )
            screenshot.raise_for_status()
            require(
                screenshot.content.startswith(b"\x89PNG\r\n\x1a\n"),
                'Runtime verification failed: screenshot.content.startswith(b"\\x89PNG\\r\\n\\x1a\\n")',
            )
            print(
                "PASS browser tool: open, navigate, evaluate, screenshot through real Chromium",
                flush=True,
            )


if __name__ == "__main__":
    main()
