from typing import Any

import requests

from src.config.settings import settings
from src.tools.go_rules_client.models import (
    Environment,
    ProjectListResponse,
    ReleaseDetail,
    ReleaseListResponse,
)


class GoRulesClient:
    """Client for interacting with GoRules API."""

    def __init__(self) -> None:
        self.base_url = "https://rules.your-org.cloud/api"
        self._session = requests.Session()
        self._session.headers.update({"Authorization": settings.GO_RULES_PAT})

    def list_projects(self, page: int = 1, per_page: int = 10) -> ProjectListResponse:
        """Retrieve a paginated list of projects.

        Args:
            page: Current page number (default: 1)
            per_page: Number of items per page (default: 10)

        Returns:
            ProjectListResponse: Response containing projects list and pagination metadata

        """
        url = f"{self.base_url}/projects"
        params = {"page": page, "perPage": per_page}

        response = self._session.get(url, params=params)
        response.raise_for_status()
        return ProjectListResponse(**response.json())

    def list_releases(
        self,
        project_id: str,
        page: int = 1,
        per_page: int = 10,
        search: str | None = None,
        status: str | None = None,
    ) -> ReleaseListResponse:
        """Retrieve a paginated list of releases for a project.

        Args:
            project_id: Project unique identifier (UUID)
            page: Current page number (default: 1)
            per_page: Number of items per page (default: 10)
            search: Search query to filter releases by version or name
            status: Filter releases by status (draft, published, completed, or None)

        Returns:
            ReleaseListResponse: Response containing releases list and pagination metadata

        """
        url = f"{self.base_url}/projects/{project_id}/releases"
        params: dict[str, str | int] = {"page": page, "perPage": per_page}

        if search:
            params["search"] = search
        if status:
            params["status"] = status

        response = self._session.get(url, params=params)
        response.raise_for_status()
        return ReleaseListResponse(**response.json())

    def get_release(
        self,
        project_id: str,
        release_id: str,
        previous_release_id: str | None = None,
    ) -> ReleaseDetail:
        """Retrieve a single release by ID with optional diff information.

        Args:
            project_id: Project unique identifier (UUID)
            release_id: Release unique identifier (UUID)
            previous_release_id: Previous release ID for computing file diffs (optional)

        Returns:
            ReleaseDetail: Release details including files, creator info, and change requests

        """
        url = f"{self.base_url}/projects/{project_id}/releases/{release_id}"
        params: dict[str, str] = {}

        if previous_release_id:
            params["previousReleaseId"] = previous_release_id

        response = self._session.get(url, params=params)
        response.raise_for_status()
        return ReleaseDetail(**response.json())

    def list_environments(self, project_id: str) -> list[Environment]:
        """Retrieve all environments for a project.

        Args:
            project_id: Project unique identifier (UUID)

        Returns:
            list[Environment]: List of environments with their deployment status and releases

        """
        url = f"{self.base_url}/projects/{project_id}/environments"

        response = self._session.get(url)
        response.raise_for_status()
        data = response.json()
        return [Environment(**env) for env in data]

    def compare_releases(
        self, project_id: str, release_id: str, previous_release_id: str
    ) -> ReleaseDetail:
        """Compare two releases and get diff information.

        This is a convenience method that calls get_release with the previousReleaseId
        parameter to compute file diffs between two releases.

        Args:
            project_id: Project unique identifier (UUID)
            release_id: Release unique identifier (UUID) - the newer release
            previous_release_id: Previous release ID to compare against

        Returns:
            ReleaseDetail: Release details with diff information in each file's diffStatus
                          (diffStatus can be: "added", "modified", "removed", or None)

        """
        return self.get_release(
            project_id=project_id,
            release_id=release_id,
            previous_release_id=previous_release_id,
        )

    def get_release_file(self, project_id: str, release_id: str, file_id: str) -> dict:
        """Retrieve a single file from a release including its content.

        Args:
            project_id: Project unique identifier (UUID)
            release_id: Release unique identifier (UUID)
            file_id: File unique identifier (UUID)

        Returns:
            dict: File data including 'content' field with the actual file content

        """
        url = f"{self.base_url}/projects/{project_id}/releases/{release_id}/files/{file_id}"

        response = self._session.get(url)
        response.raise_for_status()
        return response.json()

    def get_file_diff(
        self, project_id: str, release_id: str, file_id: str, previous_file_id: str
    ) -> tuple[dict, dict]:
        """Get the content of two versions of a file for comparison.

        Args:
            project_id: Project unique identifier (UUID)
            release_id: Release unique identifier (UUID) - the newer release
            file_id: File unique identifier (UUID) in the newer release
            previous_file_id: File unique identifier (UUID) in the previous release

        Returns:
            tuple[dict, dict]: (newer_file_content, older_file_content)

        """
        # Get the newer version (we need to find which release it belongs to)
        newer_file = self.get_release_file(project_id, release_id, file_id)

        # Get the older version - we need the previous release ID
        # The file object should have previousReleaseId
        previous_release_id = newer_file.get("previousReleaseId")

        if not previous_release_id or not previous_file_id:
            return newer_file, {}

        older_file = self.get_release_file(
            project_id, previous_release_id, previous_file_id
        )

        return newer_file, older_file

    def get_release_diff(
        self,
        project_id: str,
        release_version: int,
        previous_version: int | None = None,
    ) -> dict[str, Any]:
        """Get comprehensive diff for a release version.

        Args:
            project_id: Project unique identifier (UUID)
            release_version: The release version to analyze
            previous_version: Specific version to compare with (optional)

        Returns:
            dict with summary, added_files, modified_files, removed_files, etc.

        """
        from src.tools.go_rules_client.utils.diff_analyzer import analyze_file_diff

        compare_version = previous_version if previous_version else release_version - 1

        # Fetch release pages once and index them by version
        releases_by_version = {}
        for page in range(1, 10):
            releases = self.list_releases(
                project_id=project_id, page=page, per_page=100
            )
            for release in releases.results:
                if release.version is not None:
                    releases_by_version[release.version] = release

            if (
                release_version in releases_by_version
                and compare_version in releases_by_version
            ):
                break

            if len(releases.results) < 100:
                break

        target_release = releases_by_version.get(release_version)
        if not target_release:
            raise ValueError(f"Release version {release_version} not found")

        compare_release = releases_by_version.get(compare_version)
        if not compare_release:
            raise ValueError(f"Release version {compare_version} not found")

        # Get comparison
        comparison = self.compare_releases(
            project_id=project_id,
            release_id=target_release.id,
            previous_release_id=compare_release.id,
        )

        # Categorize files
        added_files = [f for f in comparison.files if f.diff_status == "added"]
        removed_files = [f for f in comparison.files if f.diff_status == "removed"]
        modified_files = [f for f in comparison.files if f.diff_status == "modified"]
        unchanged_files = [
            f
            for f in comparison.files
            if f.diff_status == "unchanged" or not f.diff_status
        ]

        # Analyze modified files
        modified_files_with_diff = []
        for file in modified_files:
            file_analysis = analyze_file_diff(
                self,
                project_id,
                file,
                target_release.id,
                compare_release.id,
                include_unified_diff=True,
            )
            modified_files_with_diff.append(file_analysis)

        return {
            "summary": {
                "total_files": len(comparison.files),
                "added": len(added_files),
                "modified": len(modified_files),
                "removed": len(removed_files),
                "unchanged": len(unchanged_files),
            },
            "release_info": {
                "target_version": release_version,
                "target_release_id": target_release.id,
                "compare_version": compare_release.version,
                "compare_release_id": compare_release.id,
                "project_id": project_id,
            },
            "added_files": [
                {"path": f.path, "name": f.name, "content_hash": f.content_hash}
                for f in added_files
            ],
            "removed_files": [{"path": f.path, "name": f.name} for f in removed_files],
            "modified_files": modified_files_with_diff,
            "unchanged_files": [
                {"path": f.path, "name": f.name} for f in unchanged_files
            ],
        }


if __name__ == "__main__":
    client = GoRulesClient()

    # List projects
    projects = client.list_projects(page=1, per_page=10)

    for i, project in enumerate(projects.results[:3], 1):
        pass

    # Example: List releases for Core & Brand Business Rules (6th project)
    if len(projects.results) >= 6:
        project = projects.results[5]  # 6th project (index 5)
        releases = client.list_releases(project_id=project.id, page=1, per_page=5)

        for release in releases.results:
            version = release.semantic_version or release.version or "N/A"
            name = release.name
            status = release.status
            created_at = release.created_at
            if name:
                pass
            else:
                pass

        # Example: List environments (staging, production, etc.)
        environments = client.list_environments(project_id=project.id)

        for env in environments:
            if env.release:
                deployed_version = (
                    env.release.semantic_version or env.release.version or "N/A"
                )
                deployed_status = env.release.status
            else:
                pass

        # Example: Get detailed information for a specific release
        if releases.results:
            release = releases.results[0]
            release_details = client.get_release(
                project_id=project.id, release_id=release.id
            )

            version = (
                release_details.semantic_version or release_details.version or "N/A"
            )
            name = release_details.name
            status = release_details.status
            created_by = (
                release_details.created_by.email
                if release_details.created_by
                else "Unknown"
            )
            created_at = release_details.created_at
            files_count = len(release_details.files)

            if name:
                pass

            if release_details.files:
                for file in release_details.files[:5]:
                    pass
