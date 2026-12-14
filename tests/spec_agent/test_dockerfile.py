"""Docker runtime checks for spec_agent OpenSpec support."""

from pathlib import Path


def test_executor_dockerfile_installs_openspec_cli() -> None:
    """The code-executor image should include the OpenSpec CLI on PATH.

    OpenSpec commands run via the routed code-executor (spec_agent openspec_tools),
    so the CLI lives in Dockerfile.executor rather than the main image.
    """
    dockerfile = Path("Dockerfile.executor").read_text()

    assert "@fission-ai/openspec@1.4.1" in dockerfile
    assert "npm install -g" in dockerfile


def test_main_dockerfile_does_not_install_local_testmu_mcp() -> None:
    """TestMu MCP is remote HTTP — do not bake a stdio MCP binary into the image."""
    dockerfile = Path("Dockerfile").read_text()

    assert "mcp-server" not in dockerfile


def test_main_dockerfile_does_not_download_spacy_model_at_build() -> None:
    """spaCy model is pinned in pyproject.toml — avoid spacy.io rate limits at build."""
    dockerfile = Path("Dockerfile").read_text()
    pyproject = Path("pyproject.toml").read_text()

    assert "spacy download" not in dockerfile
    assert "en_core_web_lg-3.8.0" in pyproject
