"""Tool registration for the bughunt agent."""

import pathlib

from discovery_agent.tools.github import upload_screenshot_to_github
from src.logging import get_logger
from src.tools.async_offload import offload_sync_tool
from src.tools.bundles import build_combined_skill_toolset, github_issue_bundle
from src.tools.current_date import get_current_date
from src.tools.session_workspace_files import (
    list_workspace_dir,
    read_workspace_file,
)
from src.tools.slack_thread_tool import fetch_slack_thread
from src.tools.slack_toolkit import (
    slack_archive_channel,
    slack_list_my_channels,
    slack_read_channel,
    slack_search_channels,
    slack_search_usergroups,
    slack_search_users,
    slack_send_message,
)

from .github_issue import create_github_issue
from .issue_extraction import extract_bughunt_issues
from .slack_dump import describe_channel_images, fetch_channel_dump, save_slack_image
from .storage import (
    get_bughunt_transcript,
    list_bughunt_tasks,
    read_bughunt_issues,
)

logger = get_logger(__name__)

_SKILLS_DIR = (
    pathlib.Path(__file__).resolve().parent.parent.parent / "src" / "agents" / "skills"
)
_SKILL_NAMES = [
    "bughunt-pickup-list",
    "bughunt-pickup-consolidation",
    "bughunt-bug-classification",
    "bughunt-file-github-issue",
]


def get_agent_tools() -> list:
    """Return the tools available to the bughunt agent."""
    tools = [
        build_combined_skill_toolset((_SKILLS_DIR, _SKILL_NAMES)),
        # Slack dump + workspace files hit code-executor HTTP.
        offload_sync_tool(fetch_channel_dump),
        offload_sync_tool(describe_channel_images),
        offload_sync_tool(save_slack_image),
        get_bughunt_transcript,
        list_bughunt_tasks,
        get_current_date,
        extract_bughunt_issues,
        read_bughunt_issues,
        offload_sync_tool(read_workspace_file),
        offload_sync_tool(list_workspace_dir),
        *github_issue_bundle(
            create_github_issue=create_github_issue,
            extras=[upload_screenshot_to_github],
        ),
        # Consolidation needs to find the day's bughunt channels by name and
        # resolve mention targets; fetch_channel_dump only accepts ids/URLs.
        slack_search_channels,
        # Authoritative list of what the bot can actually reach. Lets
        # consolidation enumerate the day's hunt channels directly, and lets it
        # distinguish "bot not invited" from "channel does not exist".
        slack_list_my_channels,
        slack_read_channel,
        # slack_read_channel returns top-level messages only, annotated with a
        # reply count. Consolidation's fallback path (no end-of-run pickup list
        # in the channel) reads individual bug posts, whose priority, owner, and
        # done-status live in the thread — so it needs the thread fetcher the
        # slack_read_channel docstring points at. Preferred over
        # fetch_channel_dump here: that writes a stored transcript, which is more
        # machinery than a read-only fan-in wants.
        fetch_slack_thread,
        slack_search_users,
        slack_search_usergroups,
        slack_send_message,
        # Consolidation archives each source channel once its issues have
        # been folded into the destination pickup list.
        slack_archive_channel,
    ]
    logger.info("bughunt_agent_tools_registered", count=len(tools))
    return tools
