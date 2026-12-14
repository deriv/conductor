"""Docker runtime checks for the code-executor image toolchain."""

from pathlib import Path

import code_executor
from src.utils.command_line_constants import PLAYWRIGHT_TEST_PIN


def test_executor_dockerfile_installs_testmu_toolchain() -> None:
    """The executor image should ship Playwright + Playwright Node SDK + HyperExecute."""
    dockerfile = Path("Dockerfile.executor").read_text()

    assert "npm install -g" in dockerfile
    assert f"@playwright/test@{PLAYWRIGHT_TEST_PIN}" in dockerfile
    assert "@lambdatest/playwright-node-sdk" in dockerfile
    assert "hyperexecute" in dockerfile
    assert "playwright install-deps" in dockerfile
    assert "playwright install chromium webkit" in dockerfile


def test_executor_env_example_documents_testmu_creds() -> None:
    """Executor env documents the TestMu hub credentials."""
    text = Path("code_executor/.env.example").read_text(encoding="utf-8")
    assert "TESTMU_USERNAME=" in text
    assert "TESTMU_ACCESS_KEY=" in text
    assert "CODE_EXECUTOR_MAX_CONCURRENT_EXECUTES=" in text
    assert "CODE_EXECUTOR_MAX_HEAVY_EXECUTES" not in text
    assert "CODE_EXECUTOR_MAX_EXECUTES_PER_SESSION" not in text


def test_executor_package_does_not_import_src() -> None:
    """The executor image only copies code_executor/; src imports would crash."""
    root = Path(code_executor.__file__).resolve().parent
    offenders = []
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "from src." in text or "import src." in text or "import src\n" in text:
            offenders.append(str(path.relative_to(root.parent)))
    assert offenders == []  # nosec
