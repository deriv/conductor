"""Exercise real profile construction without opening external tool sessions."""

from unittest.mock import patch


def test_profiles_keep_independent_analysts_and_model_configuration():
    with patch(
        "discovery_agent.tools.tool_manager.build_testmu_mcp_toolset",
        return_value=None,
    ):
        from discovery_agent.agent import (
            agent,
            build_ci_explore_agent,
            build_ci_verify_agent,
        )

        profiles = [agent, build_ci_explore_agent(), build_ci_verify_agent()]
    analysts = [profile.sub_agents[0] for profile in profiles]
    assert "return_analysis_to_ci_parent" not in {
        callback.__name__ for callback in analysts[0].after_model_callback
    }
    for analyst in analysts[1:]:
        assert "return_analysis_to_ci_parent" in {
            callback.__name__ for callback in analyst.after_model_callback
        }
    assert len({id(analyst) for analyst in analysts}) == 3
    for profile, analyst in zip(profiles, analysts, strict=True):
        assert analyst.parent_agent is profile
        assert analyst.name == analysts[0].name
        assert profile.model.model == profiles[0].model.model
        assert analyst.model == analysts[0].model
        assert "inject_credentials_into_context" in {
            callback.__name__ for callback in profile.before_model_callback
        }
