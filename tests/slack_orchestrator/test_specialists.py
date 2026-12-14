"""Lazy orchestrator specialists: stubs until transfer, per-run catalog copy."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from slack_orchestrator.specialists import (
    build_stub_sub_agents,
    clone_orchestrator,
    known_specialist_names,
    replace_stub_with_real,
)


def test_known_specialists_include_modify_pr() -> None:
    names = known_specialist_names()
    assert "modify_pr_agent" in names  # nosec
    assert "issue_to_pr_agent" in names  # nosec
    assert "spec_coder_agent" in names  # nosec


@pytest.fixture
def all_services_configured():
    with (
        patch("src.config.agent_availability.is_agent_available", return_value=True),
        patch("src.config.agent_availability.missing_requirement", return_value=None),
        patch("slack_orchestrator.specialists.is_agent_available", return_value=True),
    ):
        yield


def test_build_stub_sub_agents_are_named_shells(all_services_configured) -> None:
    stubs = build_stub_sub_agents(model="unused")
    names = [s.name for s in stubs]
    assert "modify_pr_agent" in names  # nosec
    assert len(names) == len(known_specialist_names())  # nosec


def test_build_stub_sub_agents_skips_unconfigured_specialists() -> None:
    def _available(name: str) -> bool:
        return name != "business_rules_agent"

    with patch(
        "slack_orchestrator.specialists.is_agent_available", side_effect=_available
    ):
        names = [s.name for s in build_stub_sub_agents(model="unused")]

    assert "business_rules_agent" not in names  # nosec
    assert "spec_agent" in names  # nosec


def test_clone_orchestrator_copies_catalog_list() -> None:
    root = SimpleNamespace(_sub_agents=["a"], instruction="orig")
    clone = clone_orchestrator(root, ["b", "c"], "cloned")
    assert clone._sub_agents == ["b", "c"]  # nosec
    clone._sub_agents.append("d")
    assert root._sub_agents == ["a"]  # nosec


def test_clone_orchestrator_keeps_readonly_instruction() -> None:
    class Root:
        def __init__(self) -> None:
            self._sub_agents = ["a"]
            self._instruction = "orig"

        @property
        def instruction(self) -> str:
            return self._instruction

    root = Root()
    clone = clone_orchestrator(root, ["b"], "cloned")
    assert clone._instruction == "cloned"  # nosec
    assert clone.instruction == "cloned"  # nosec
    assert root._instruction == "orig"  # nosec


def test_replace_stub_swaps_canonical_and_parent() -> None:
    fake_real = SimpleNamespace(name="api_agent", parent_agent=None)
    parent = SimpleNamespace(_sub_agents=[SimpleNamespace(name="api_agent")])
    canonical = [SimpleNamespace(name="api_agent")]
    with patch(
        "slack_orchestrator.specialists.materialize_specialist", return_value=fake_real
    ):
        got = replace_stub_with_real(parent, "api_agent", canonical)
    assert got is fake_real  # nosec
    assert canonical[0] is fake_real  # nosec
    assert parent._sub_agents[0] is fake_real  # nosec
    assert fake_real.parent_agent is parent  # nosec


def test_real_adk_lookup_materializes_tools_without_sharing_agent_trees() -> None:
    """ADK 2 resolves the public catalog and each run owns its parent links."""
    from google.adk.agents import Agent

    from src.tools.current_date import get_current_date

    stub = Agent(name="api_agent", model="unused")
    root = Agent(name="engineer_manager", model="unused", sub_agents=[stub])
    real = Agent(name="api_agent", model="unused", tools=[get_current_date])
    first = clone_orchestrator(root, [stub], "first run")
    second = clone_orchestrator(root, [stub], "second run")
    with patch(
        "slack_orchestrator.specialists.materialize_specialist", return_value=real
    ):
        loaded_first = replace_stub_with_real(first, "api_agent", [stub])
        loaded_second = replace_stub_with_real(second, "api_agent", [stub])
    assert first.find_agent("api_agent") is loaded_first
    assert get_current_date in loaded_first.tools
    assert loaded_first.parent_agent is first
    assert loaded_second.parent_agent is second
    assert loaded_first is not loaded_second
    assert real.parent_agent is None
    assert root.find_agent("api_agent") is stub
    assert stub.tools == []


def test_real_roster_maps_authorization_aliases_to_delegatable_names(
    all_services_configured,
) -> None:
    from slack_orchestrator.agent import (
        PROMPT_FILE,
        _extract_agent_display_names,
        _get_authorization_instructions,
        _get_dynamic_instruction_for_user,
    )
    from slack_orchestrator.prompts.load_prompt import load_slack_orchestrator_prompt

    # Rendered with every service configured, so the full roster is present.
    AGENT_INSTRUCTION = load_slack_orchestrator_prompt(PROMPT_FILE).agent_instruction  # noqa: N806

    names = _extract_agent_display_names(AGENT_INSTRUCTION)
    assert names["business_rules"][1] == "business_rules_agent"
    instruction = _get_dynamic_instruction_for_user(
        AGENT_INSTRUCTION, ["business_rules", "slack_orchestrator"], "write"
    )
    assert "`business_rules_agent`" in instruction
    # _get_authorization_instructions reads the module-level instruction, which
    # was rendered at import time with whatever services the test env had.
    with patch("slack_orchestrator.agent.AGENT_INSTRUCTION", AGENT_INSTRUCTION):
        authorization = _get_authorization_instructions(["business_rules"], "write")
    assert "`business_rules_agent`" in authorization
    assert "write access" in authorization
    assert "only help with read-only" not in authorization


@pytest.mark.asyncio
async def test_authorization_uses_real_adk_callback_context() -> None:
    from google.adk.agents import Agent
    from google.adk.agents.callback_context import CallbackContext
    from google.adk.agents.invocation_context import InvocationContext
    from google.adk.models.llm_request import LlmRequest
    from google.adk.sessions import Session

    from slack_orchestrator.callbacks import (
        AgentAuthorizationError,
        authorization_callback,
        clear_authorization_context,
        set_authorization_context,
    )
    from src.adk.callback_context import callback_agent

    agent = Agent(name="business_rules_agent", model="unused")
    session = Session(id="real-sdk-auth", app_name="smoke", user_id="smoke")
    invocation = InvocationContext.model_construct(
        agent=agent, session=session, invocation_id="smoke"
    )
    context = CallbackContext(invocation)
    assert callback_agent(context) is agent
    set_authorization_context(
        ["api_agent"], "smoke@example.com", "read", session_id=session.id
    )
    try:
        with pytest.raises(AgentAuthorizationError):
            await authorization_callback(context, LlmRequest())
    finally:
        clear_authorization_context(session_id=session.id)


@pytest.mark.asyncio
async def test_first_transfer_executes_real_specialist_in_compiled_adk_graph() -> None:
    """A name-only LLM placeholder can pass lookup tests but never run real code."""
    from google.adk.agents import Agent, BaseAgent
    from google.adk.events import Event
    from google.adk.models.base_llm import BaseLlm
    from google.adk.models.llm_response import LlmResponse
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.genai import types

    from slack_orchestrator.specialists import LazySpecialistAgent
    from src.tools.current_date import get_current_date

    class TransferModel(BaseLlm):
        async def generate_content_async(self, llm_request, stream=False):
            yield LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            function_call=types.FunctionCall(
                                name="transfer_to_agent",
                                args={"agent_name": "specialist"},
                            )
                        )
                    ],
                )
            )

    class RealSpecialist(BaseAgent):
        async def _run_async_impl(self, ctx):
            yield Event(
                author=self.name,
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(text="REAL_SPECIALIST:" + get_current_date()["date"])
                    ],
                ),
            )

    root = Agent(
        name="manager",
        model=TransferModel(model="scripted-unit-test"),
        sub_agents=[LazySpecialistAgent(name="specialist")],
    )
    sessions = InMemorySessionService()
    await sessions.create_session(
        app_name="routing", user_id="user", session_id="session"
    )
    runner = Runner(app_name="routing", agent=root, session_service=sessions)
    try:
        with patch(
            "slack_orchestrator.specialists.materialize_specialist",
            return_value=RealSpecialist(name="specialist"),
        ):
            events = [
                event
                async for event in runner.run_async(
                    user_id="user",
                    session_id="session",
                    new_message=types.Content(
                        role="user", parts=[types.Part(text="delegate")]
                    ),
                )
            ]
        assert any(
            part.text == "REAL_SPECIALIST:" + get_current_date()["date"]
            for event in events
            if event.author == "specialist" and event.content
            for part in event.content.parts or []
        )
    finally:
        await runner.close()
