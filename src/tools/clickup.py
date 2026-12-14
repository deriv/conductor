"""Tool for fetching ClickUp task descriptions via the ClickUp REST API v2."""

import re

import httpx

from src.config.settings import settings


def fetch_clickup_task_description(clickup_url: str) -> dict:
    """Fetch the description of a ClickUp task given its URL.

    Use this tool BEFORE routing a request to any sub-agent when the user
    provides a ClickUp task URL. The returned description and task name will
    help you understand the nature of the work and determine which sub-agent
    to delegate to.

    Supports any ClickUp task URL format, e.g.:
      https://app.clickup.com/t/{taskId}
      https://app.clickup.com/t/{workspaceId}/{customTaskId}  e.g. /t/12345678/TASK-42
      https://app.clickup.com/12345/v/li/789/t/{taskId}

    Args:
        clickup_url: The full URL of the ClickUp task.

    Returns:
        A dict with task_id, task_name, and description (exact raw text from ClickUp).
        Present the description field to the user exactly as returned — do not
        paraphrase, summarize, reformat, or omit any content including URLs or links.

    """
    if not settings.CLICKUP_API_TOKEN:
        raise ValueError(
            "CLICKUP_API_TOKEN is not configured. "
            "Set it via ClickUp Settings → Apps → API Token."
        )

    headers = {
        "Authorization": settings.CLICKUP_API_TOKEN,
        "Content-Type": "application/json",
    }

    # Custom task ID: /t/{workspaceId}/{customTaskId} e.g. /t/12345678/TASK-42
    match = re.search(r"/t/(\d+)/([A-Z0-9]+-\d+)", clickup_url)
    if match:
        workspace_id = match.group(1)
        task_id = match.group(2)
        url = (
            f"https://api.clickup.com/api/v2/task/{task_id}"
            f"?custom_task_ids=true&team_id={workspace_id}"
        )
    else:
        # Simple task ID (numeric or alphanumeric): /t/{taskId}
        match = re.search(r"/t/([a-zA-Z0-9]+)(?:[?#]|$)", clickup_url)
        if not match:
            raise ValueError(f"Could not extract task ID from URL: {clickup_url}")
        task_id = match.group(1)
        url = f"https://api.clickup.com/api/v2/task/{task_id}"

    response = httpx.get(url, headers=headers, timeout=10)
    response.raise_for_status()
    data = response.json()

    return {
        "task_id": data.get("custom_id") or data.get("id", ""),
        "task_name": data.get("name", ""),
        "description": data.get("description") or "",
    }
