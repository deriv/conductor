"""Exercise analyst handoff through ADK without a provider or external tools."""

import pytest
from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types

from src.ci_browser_jobs.poller import _run_turn


class ScriptedModel(BaseLlm):
    model: str = "scripted"
    responses: list[types.Content]

    async def generate_content_async(self, llm_request, stream=False):
        yield LlmResponse(content=self.responses.pop(0))


@pytest.mark.asyncio
async def test_analyst_report_returns_to_ci_parent_and_cleanup_runs():
    from discovery_agent.callbacks.ci_handoff import return_analysis_to_ci_parent

    analyst = LlmAgent(
        name="product_analyst_agent",
        model=ScriptedModel(
            responses=[
                types.Content(
                    role="model",
                    parts=[types.Part(text="Analytics: 18 failed orders.")],
                )
            ]
        ),
        after_model_callback=return_analysis_to_ci_parent,
    )
    completed = []

    def cleanup(callback_context):
        completed.append(callback_context.agent_name)

    parent = LlmAgent(
        name="web_quality_automation_engineer",
        model=ScriptedModel(
            responses=[
                types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            function_call=types.FunctionCall(
                                name="transfer_to_agent",
                                args={"agent_name": analyst.name},
                            )
                        )
                    ],
                ),
                types.Content(
                    role="model",
                    parts=[
                        types.Part(text="private reasoning", thought=True),
                        types.Part(text="Preview verified.\n"),
                        types.Part(
                            text="SPEC-MATCH: COMPLETE\nFEATURE-IMPLEMENTED: YES"
                        ),
                    ],
                ),
            ]
        ),
        sub_agents=[analyst],
        after_agent_callback=cleanup,
    )
    runner = InMemoryRunner(agent=parent, app_name="handoff_test")
    session = await runner.session_service.create_session(
        app_name="handoff_test", user_id="test"
    )
    try:
        report = await _run_turn(
            runner, "test", session.id, "Verify with analytics", workflow="test"
        )
    finally:
        await runner.close()
    assert "SPEC-MATCH: COMPLETE" in report
    assert "Preview verified." in report
    assert "private reasoning" not in report
    assert completed
