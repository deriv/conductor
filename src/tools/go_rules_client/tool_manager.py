"""Tool manager for project-scoped GoRules agent tools."""

from src.logging import get_logger
from src.tools.go_rules_client.client import GoRulesClient
from src.tools.go_rules_client.utils.diff_analyzer import format_diff_as_string

logger = get_logger(__name__)


class GoRulesProjectAgent:
    """Agent toolset bound to a specific GoRules project."""

    def __init__(self, project_id: str) -> None:
        """Initialize the agent tools with a specific project ID.

        Args:
            project_id: GoRules project ID required to scope all tools.

        """
        if not project_id:
            logger.error("no_project_id_provided_for_gorules_agent_tools")
            raise ValueError("project_id is required for GoRules agent tools")

        self.project_id = project_id
        self.client = GoRulesClient()

        logger.info(
            "creating_gorules_tools_bound_to_project", project_id=self.project_id
        )

    def list_releases(
        self,
        page: int = 1,
        per_page: int = 10,
        search: str | None = None,
        status: str | None = None,
    ) -> dict:
        """List releases for the bound GoRules project.

        Args:
            page: Page number.
            per_page: Results per page.
            search: Optional search term.
            status: Optional status filter.

        Returns:
            Release list response as a dictionary.

        """
        response = self.client.list_releases(
            project_id=self.project_id,
            page=page,
            per_page=per_page,
            search=search,
            status=status,
        )
        return response.model_dump(mode="json")

    def get_release(
        self,
        release_id: str,
        previous_release_id: str | None = None,
    ) -> dict:
        """Get a release by ID.

        Args:
            release_id: Release ID.
            previous_release_id: Optional previous release ID for diff context.

        Returns:
            Release details as a dictionary.

        """
        response = self.client.get_release(
            project_id=self.project_id,
            release_id=release_id,
            previous_release_id=previous_release_id,
        )
        return response.model_dump(mode="json")

    def compare_releases(
        self,
        release_id: str,
        previous_release_id: str,
    ) -> dict:
        """Compare two releases by release IDs.

        Args:
            release_id: Newer release ID.
            previous_release_id: Older release ID.

        Returns:
            Compared release details as a dictionary.

        """
        response = self.client.compare_releases(
            project_id=self.project_id,
            release_id=release_id,
            previous_release_id=previous_release_id,
        )
        return response.model_dump(mode="json")

    def get_release_diff(
        self,
        release_version: int,
        previous_version: int | None = None,
    ) -> str:
        """Get a formatted git-style diff for a release version.

        Args:
            release_version: Target release version.
            previous_version: Optional version to compare against. If omitted,
                compares against the immediately previous version.

        Returns:
            Formatted git-style diff as a string.

        """
        diff = self.client.get_release_diff(
            project_id=self.project_id,
            release_version=release_version,
            previous_version=previous_version,
        )
        return format_diff_as_string(diff)

    def list_environments(self) -> list[dict]:
        """List environments for the bound GoRules project.

        Returns:
            List of environment details as dictionaries.

        """
        response = self.client.list_environments(project_id=self.project_id)
        return [
            environment.model_dump(mode="json", exclude={"access_token"})
            for environment in response
        ]

    def get_tools(self) -> list:
        """Return the list of callable tools bound to this project.

        Returns:
            List of project-scoped tool callables.

        """
        agent_tools = [
            self.list_releases,
            self.get_release,
            self.compare_releases,
            self.get_release_diff,
            self.list_environments,
        ]

        try:
            tool_names = [tool.__name__ for tool in agent_tools]
            logger.info(
                "registering_gorules_tools", len=len(tool_names), tool_names=tool_names
            )
            logger.info(
                "all_gorules_tools_are_permanently_bound_to", project_id=self.project_id
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("could_not_log_gorules_tool_names", error=exc)

        return agent_tools


def get_agent_tools(project_id: str) -> list:
    """Return project-scoped GoRules tools for an agent.

    Args:
        project_id: GoRules project ID required to scope all tools.

    Returns:
        List of project-bound tool functions.

    """
    return GoRulesProjectAgent(project_id=project_id).get_tools()
