"""Tests for the issue_extraction_agent sub-agent (invoked as an AgentTool by bughunt_agent)."""


def test_issue_extraction_agent_builds_with_expected_name() -> None:
    """issue_extraction_agent should build with the prompt's agent_name."""
    from bughunt_agent.agents.issue_extraction_agent import issue_extraction_agent

    assert issue_extraction_agent is not None
    assert issue_extraction_agent.name == "bughunt_issue_extractor"


def test_issue_extraction_agent_has_output_schema_issue_list() -> None:
    """The extractor must reply with IssueList — a Pydantic model LiteLLM accepts.

    Bare ``list[Issue]`` is a GenericAlias and LiteLLM rejects it
    (``Unsupported response_schema type``), falling back to free-form JSON that
    truncates on large threads.
    """
    from bughunt_agent.agents.issue_extraction_agent import issue_extraction_agent
    from bughunt_agent.schemas.issue import IssueList

    assert issue_extraction_agent.output_schema is IssueList


def test_issue_extraction_agent_has_no_tools() -> None:
    """ADK disables all tool use once output_schema is set ("agent can ONLY
    reply and CANNOT use any tools"); this agent must never be given tools,
    since it would silently be unable to call them."""
    from bughunt_agent.agents.issue_extraction_agent import issue_extraction_agent

    assert not issue_extraction_agent.tools


def test_issue_extraction_agent_cannot_transfer() -> None:
    """The extractor is only ever invoked as a tool, so it must not carry
    handback/transfer instructions meant for routable agents."""
    from bughunt_agent.agents.issue_extraction_agent import issue_extraction_agent

    assert "transfer_to_agent" not in issue_extraction_agent.instruction.lower()


def test_issue_extraction_orchestrator_is_registered_not_raw_agent_tool() -> None:
    """The parent agent should call the transcript-id orchestration tool, not
    directly relay raw transcript text to the extractor AgentTool."""
    from google.adk.tools.agent_tool import AgentTool

    from bughunt_agent.tools.issue_extraction import extract_bughunt_issues
    from bughunt_agent.tools.tool_manager import get_agent_tools

    tools = get_agent_tools()
    agent_tools = [t for t in tools if isinstance(t, AgentTool)]
    assert not any(t.agent.name == "bughunt_issue_extractor" for t in agent_tools)
    assert extract_bughunt_issues in tools


def test_issue_schema_matches_expected_fields() -> None:
    """Issue must expose every field from the bughunt issue schema spec."""
    from bughunt_agent.schemas.issue import Issue

    expected_fields = {
        "bug_name",
        "bug_domain",
        "category",
        "description",
        "assigned_to",
        "suggested_assignee",
        "suggestion_reasoning",
        "status",
        "confidence",
        "source",
        "labels",
        "priority",
    }
    assert expected_fields <= set(Issue.model_fields)


def test_issue_source_requires_timestamp_and_sender() -> None:
    """IssueSource must carry both fields needed to trace an issue back to the dump."""
    from bughunt_agent.schemas.issue import IssueSource

    source = IssueSource(
        timestamp="2026-01-15T10:30:00Z",
        sender="@jane (<@U0000000066>, jane@example.com)",
    )
    assert source.timestamp == "2026-01-15T10:30:00Z"
    assert "jane@example.com" in source.sender


def test_issue_source_carries_slack_message_channel_thread_pointers() -> None:
    """The Slack pointers (message, channel, thread) added to the dump must be
    representable on the source so each issue points back to the exact message."""
    from bughunt_agent.schemas.issue import IssueSource

    source = IssueSource(
        timestamp="2026-07-06T12:18:08Z",
        sender="@alice (<@U0000000070>, alice@example.com)",
        channel_id="C0000000050",
        message_ts="1783406288.000400",
        thread_ts="1783406283.000300",
    )
    assert source.channel_id == "C0000000050"
    assert source.message_ts == "1783406288.000400"
    assert source.thread_ts == "1783406283.000300"


def test_issue_source_slack_pointers_are_optional() -> None:
    """A top-level message with no thread (or an old dump) must still validate:
    the pointers default to empty/None rather than being required."""
    from bughunt_agent.schemas.issue import IssueSource

    source = IssueSource(timestamp="2026-07-06T12:13:13Z", sender="@alice")
    assert source.channel_id == ""
    assert source.message_ts == ""
    assert source.thread_ts is None
    assert source.permalink == ""
    assert source.deep_link == ""


def test_issue_source_carries_one_click_links() -> None:
    """Both the https permalink and the native slack:// deep link (one-click
    evidence) must round-trip on the source so they can be embedded in GitHub
    issues / the Slack pickup list."""
    from bughunt_agent.schemas.issue import IssueSource

    permalink = (
        "https://your-workspace.slack.com/archives/C0000000050/p1783405993456700"
    )
    deep_link = (
        "slack://channel?team=T00000060&id=C0000000050&message=1783405993.456700"
    )
    source = IssueSource(
        timestamp="2026-07-06T12:13:13Z",
        sender="@alice",
        permalink=permalink,
        deep_link=deep_link,
    )
    assert source.permalink == permalink
    assert source.deep_link == deep_link
