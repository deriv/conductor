"""Smoke tests for migrated standalone agent modules."""

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))


@pytest.mark.parametrize(
    "module_name",
    ["business_rules.agent", "api_builder.agent", "code_reviewer.agent"],
)
def test_agent_module_exports_factory_built_root_agent(module_name: str) -> None:
    """Each migrated module should delegate construction to the shared factory."""
    sentinel_agent = SimpleNamespace(sub_agents=[])
    original_module = sys.modules.pop(module_name, None)
    # All three agents import the shared ``src.telemetry`` module first.
    patched_modules: dict[str, object] = {"src.telemetry": MagicMock()}

    try:
        with (
            patch.dict(sys.modules, patched_modules),
            patch(
                "src.agents.factory.create_standard_agent", return_value=sentinel_agent
            ),
            patch("src.logging.get_logger", return_value=MagicMock()),
        ):
            module = importlib.import_module(module_name)

        assert module.root_agent is sentinel_agent  # nosec
    finally:
        # Restore the real module so later tests importing it (e.g. via
        # slack_orchestrator's sub-agent wiring) don't see this mocked
        # root_agent left cached in sys.modules. Fresh dotted imports also
        # rebind the submodule attribute on the parent package, so that must
        # be restored too or a stale mock module lingers there.
        package_name = module_name.rsplit(".", 1)[0]
        parent_package = sys.modules.get(package_name)
        attr_name = module_name.rsplit(".", 1)[1]
        if original_module is not None:
            sys.modules[module_name] = original_module
            if parent_package is not None:
                setattr(parent_package, attr_name, original_module)
        else:
            sys.modules.pop(module_name, None)
            if parent_package is not None and hasattr(parent_package, attr_name):
                delattr(parent_package, attr_name)
