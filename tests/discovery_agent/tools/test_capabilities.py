from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from discovery_agent.tools.capabilities import (
    DiscoveryCapabilities,
    enable_discovery_capabilities,
)


@pytest.mark.asyncio
async def test_expansion_changes_tools_within_invocation_without_cross_session_leak():
    def specialist() -> str:
        """A specialist capability."""
        return "ok"

    factory = Mock(return_value=specialist)
    tools = DiscoveryCapabilities([], [factory])
    first = SimpleNamespace(state={}, invocation_id="one")
    second = SimpleNamespace(state={}, invocation_id="two")
    assert [t.name for t in await tools.get_tools_with_prefix(first)] == [
        "enable_discovery_capabilities"
    ]
    factory.assert_not_called()
    enable_discovery_capabilities(first)
    assert "specialist" in {t.name for t in await tools.get_tools_with_prefix(first)}
    assert "specialist" not in {
        t.name for t in await tools.get_tools_with_prefix(second)
    }
    factory.assert_called_once()
