"""Simple test to verify sub-agent filtering logic without full imports."""


def test_core_brain_agent_not_in_orchestrator_sub_agents() -> None:
    """Verify core_brain_agent is absent in the real orchestrator."""
    from slack_orchestrator.agent import root_agent as orchestrator

    sub_agent_names = {a.name for a in orchestrator.sub_agents}
    assert "core_brain_agent" not in sub_agent_names, (  # nosec
        "core_brain_agent must not appear in orchestrator sub_agents"
    )


def test_api_agent_in_orchestrator_sub_agents() -> None:
    """Verify api_agent is present in the real orchestrator."""
    from slack_orchestrator.agent import root_agent as orchestrator

    sub_agent_names = {a.name for a in orchestrator.sub_agents}
    assert "api_agent" in sub_agent_names, (  # nosec
        f"api_agent missing from orchestrator sub_agents; found: {sub_agent_names}"
    )


def test_sub_agent_filtering_logic() -> None:
    """Test the logic for filtering sub-agents based on allowed_agents list."""

    # Simulate the filtering logic from combined_before_model_callback
    def filter_sub_agents(original_sub_agents, allowed_agents, agent_name_map):
        """Filter sub-agents based on allowed agents list."""
        filtered = []
        for sub_agent in original_sub_agents:
            sub_agent_name = sub_agent.get("name")
            if sub_agent_name:
                # Map internal name to authorization name
                auth_agent_name = agent_name_map.get(sub_agent_name, sub_agent_name)
                if auth_agent_name in allowed_agents:
                    filtered.append(sub_agent)
        return filtered

    # Test data
    agent_name_map = {
        "business_rules_agent": "business_rules",
        "business_rules_readonly_agent": "business_read_only",
        "code_review_agent": "code_reviewer",
        "security_review_agent": "security_reviewer",
        "api_builder_agent": "api_builder",
    }

    original_sub_agents = [
        {"name": "business_rules_agent"},
        {"name": "business_rules_readonly_agent"},
        {"name": "code_review_agent"},
        {"name": "security_review_agent"},
        {"name": "api_builder_agent"},
    ]

    # Test 1: Read-only user should only see business_read_only agent
    allowed_agents = ["business_read_only", "slack_orchestrator"]
    filtered = filter_sub_agents(original_sub_agents, allowed_agents, agent_name_map)
    assert len(filtered) == 1  # nosec
    assert filtered[0]["name"] == "business_rules_readonly_agent"  # nosec

    # Test 2: User with no allowed agents should see nothing
    allowed_agents = []
    filtered = filter_sub_agents(original_sub_agents, allowed_agents, agent_name_map)
    assert len(filtered) == 0  # nosec

    # Test 3: User with multiple allowed agents
    allowed_agents = ["business_read_only", "code_reviewer", "slack_orchestrator"]
    filtered = filter_sub_agents(original_sub_agents, allowed_agents, agent_name_map)
    assert len(filtered) == 2  # nosec
    filtered_names = [agent["name"] for agent in filtered]
    assert "business_rules_readonly_agent" in filtered_names  # nosec
    assert "code_review_agent" in filtered_names  # nosec

    # Test 4: User with write access to business_rules
    allowed_agents = ["business_rules", "business_read_only", "slack_orchestrator"]
    filtered = filter_sub_agents(original_sub_agents, allowed_agents, agent_name_map)
    assert len(filtered) == 2  # nosec
    filtered_names = [agent["name"] for agent in filtered]
    assert "business_rules_agent" in filtered_names  # nosec
    assert "business_rules_readonly_agent" in filtered_names  # nosec


if __name__ == "__main__":
    test_sub_agent_filtering_logic()
