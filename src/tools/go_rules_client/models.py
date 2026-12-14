"""Pydantic models for GoRules API responses."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

# --- Pagination Models ---


class PaginationMetadata(BaseModel):
    """Pagination metadata for list responses."""

    current: int = Field(..., description="Current page number")
    from_: int = Field(..., alias="from", description="Starting item number")
    to: int = Field(..., description="Ending item number")
    total: int = Field(..., description="Total number of items")
    page_size: int = Field(..., alias="pageSize", description="Items per page")


# --- Project Models ---


class ProjectMember(BaseModel):
    """Project member information."""

    id: str = Field(..., description="Member ID")
    owner: bool = Field(..., description="Whether the member is an owner")
    user_id: str = Field(..., alias="userId", description="User ID")
    project_id: str = Field(..., alias="projectId", description="Project ID")
    created_at: datetime = Field(
        ..., alias="createdAt", description="Creation timestamp"
    )
    updated_at: datetime = Field(..., alias="updatedAt", description="Update timestamp")


class Project(BaseModel):
    """Project information."""

    id: str = Field(..., description="Project unique identifier")
    name: str = Field(..., description="Project name")
    key: str = Field(..., description="Project key")
    protected: bool = Field(..., description="Whether the project is protected")
    organisation_id: str = Field(
        ..., alias="organisationId", description="Organisation ID"
    )
    decisions_approval_mode: str | None = Field(
        None, alias="decisionsApprovalMode", description="Decisions approval mode"
    )
    releases_approval_mode: str | None = Field(
        None, alias="releasesApprovalMode", description="Releases approval mode"
    )
    created_at: datetime = Field(
        ..., alias="createdAt", description="Creation timestamp"
    )
    updated_at: datetime = Field(..., alias="updatedAt", description="Update timestamp")
    deleted_at: datetime | None = Field(
        None, alias="deletedAt", description="Deletion timestamp"
    )
    members: list[ProjectMember] | None = Field(
        None, description="List of project members"
    )


class ProjectListResponse(BaseModel):
    """Response for list projects endpoint."""

    results: list[Project] = Field(..., description="List of projects")
    paginate: PaginationMetadata = Field(..., description="Pagination metadata")


# --- Release Models ---


class ChangeRequestEnvironment(BaseModel):
    """Environment information in a change request."""

    id: str = Field(..., description="Environment ID")
    name: str = Field(..., description="Environment name")


class ChangeRequest(BaseModel):
    """Change request information."""

    id: str = Field(..., description="Change request ID")
    status: str = Field(..., description="Change request status")
    environment: ChangeRequestEnvironment | None = Field(
        None, description="Associated environment"
    )


class ReleaseBase(BaseModel):
    """Base release information shared across responses."""

    id: str = Field(..., description="Release unique identifier")
    created_at: datetime = Field(
        ..., alias="createdAt", description="Creation timestamp"
    )
    project_id: str = Field(..., alias="projectId", description="Project ID")
    deleted_at: datetime | None = Field(
        None, alias="deletedAt", description="Deletion timestamp"
    )
    name: str | None = Field(None, description="Release name")
    description: str | None = Field(None, description="Release description")
    version: int | None = Field(None, description="Legacy numeric version")
    semantic_version: str | None = Field(
        None, alias="semanticVersion", description="Semantic version (e.g., 1.0.0)"
    )
    status: str | None = Field(
        None, description="Release status (draft, published, completed)"
    )
    created_by_id: str | None = Field(
        None, alias="createdById", description="ID of user who created the release"
    )
    commit_id: str | None = Field(
        None, alias="commitId", description="Associated commit ID"
    )
    meta: dict[str, Any] | None = Field(None, description="Release storage metadata")


class Release(ReleaseBase):
    """Release information from list endpoint."""

    change_requests: list[ChangeRequest] = Field(
        default_factory=list,
        alias="changeRequests",
        description="Pending change requests",
    )


class ReleaseListResponse(BaseModel):
    """Response for list releases endpoint."""

    results: list[Release] = Field(..., description="List of releases")
    paginate: PaginationMetadata = Field(..., description="Pagination metadata")


# --- Release Detail Models ---


class ReleaseFile(BaseModel):
    """File information in a release."""

    id: str = Field(..., description="File unique identifier")
    created_at: datetime = Field(
        ..., alias="createdAt", description="Creation timestamp"
    )
    content_type: str = Field(..., alias="contentType", description="Content type")
    name: str = Field(..., description="File name")
    path: str = Field(..., description="File path")
    version_id: str = Field(..., alias="versionId", description="Version ID")
    release_id: str = Field(..., alias="releaseId", description="Release ID")
    content_hash: str = Field(..., alias="contentHash", description="Content hash")
    diff_status: str | None = Field(
        None, alias="diffStatus", description="Diff status (added, modified, removed)"
    )
    previous_release_id: str | None = Field(
        None, alias="previousReleaseId", description="Previous release ID"
    )
    previous_id: str | None = Field(
        None, alias="previousId", description="Previous file ID"
    )


class ReleaseCreator(BaseModel):
    """User who created the release."""

    id: str = Field(..., description="User ID")
    email: str = Field(..., description="User email")
    first_name: str | None = Field(None, alias="firstName", description="First name")
    last_name: str | None = Field(None, alias="lastName", description="Last name")
    type: str | None = Field(None, description="User type")
    status: str | None = Field(None, description="User status")


class ReleaseDetail(ReleaseBase):
    """Detailed release information from get release endpoint."""

    files: list[ReleaseFile] = Field(
        default_factory=list, description="List of files in the release"
    )
    created_by: ReleaseCreator | None = Field(
        None, alias="createdBy", description="User who created the release"
    )
    change_requests: list[ChangeRequest] = Field(
        default_factory=list,
        alias="changeRequests",
        description="Pending change requests",
    )


# --- Environment Models ---


class ApprovalGroup(BaseModel):
    """Approval group information."""

    id: str = Field(..., description="Group ID")
    name: str = Field(..., description="Group name")
    project_id: str = Field(..., alias="projectId", description="Project ID")
    description: str | None = Field(None, description="Group description")
    role_id: str | None = Field(None, alias="roleId", description="Role ID")


class DeployedRelease(BaseModel):
    """Currently deployed release information in an environment."""

    id: str = Field(..., description="Release ID")
    name: str | None = Field(None, description="Release name")
    status: str = Field(..., description="Release status")
    created_at: datetime = Field(
        ..., alias="createdAt", description="Creation timestamp"
    )
    version: int | None = Field(None, description="Numeric version")
    semantic_version: str | None = Field(
        None, alias="semanticVersion", description="Semantic version"
    )


class Deployment(BaseModel):
    """Deployment configuration."""

    id: str = Field(..., description="Deployment ID")
    name: str = Field(..., description="Deployment name")
    provider: str = Field(..., description="Deployment provider")
    organisation_id: str = Field(
        ..., alias="organisationId", description="Organisation ID"
    )
    created_at: datetime = Field(
        ..., alias="createdAt", description="Creation timestamp"
    )
    updated_at: datetime = Field(..., alias="updatedAt", description="Update timestamp")
    description: str | None = Field(None, description="Deployment description")
    configuration: dict[str, Any] = Field(
        default_factory=dict, description="Deployment configuration"
    )
    deleted_at: datetime | None = Field(
        None, alias="deletedAt", description="Deletion timestamp"
    )


class EnvironmentProject(BaseModel):
    """Project information in environment response."""

    id: str = Field(..., description="Project ID")
    name: str = Field(..., description="Project name")
    key: str = Field(..., description="Project key")


class EnvironmentReviewer(BaseModel):
    """Reviewer information."""

    id: str = Field(..., description="Reviewer ID")


class EnvironmentChangeRequest(BaseModel):
    """Change request in environment."""

    id: str = Field(..., description="Change request ID")
    type: str = Field(..., description="Change request type")
    status: str = Field(..., description="Change request status")
    created_at: datetime = Field(
        ..., alias="createdAt", description="Creation timestamp"
    )


class Environment(BaseModel):
    """Environment information."""

    id: str = Field(..., description="Environment unique identifier")
    name: str = Field(..., description="Environment name")
    type: str = Field(..., description="Environment type (brms or deployment)")
    project_id: str = Field(..., alias="projectId", description="Project ID")
    required_reviewers: bool = Field(
        ..., alias="requiredReviewers", description="Whether reviewers are required"
    )
    add_to_workflow: bool = Field(
        ..., alias="addToWorkflow", description="Whether part of deployment workflow"
    )
    approval_groups: list[ApprovalGroup] = Field(
        default_factory=list,
        alias="approvalGroups",
        description="Groups that can approve deployments",
    )
    approval_mode: str = Field(
        ..., alias="approvalMode", description="Approval mode for deployments"
    )
    created_at: datetime = Field(
        ..., alias="createdAt", description="Creation timestamp"
    )
    updated_at: datetime = Field(..., alias="updatedAt", description="Update timestamp")
    access_token: str | None = Field(
        None, alias="accessToken", description="Access token"
    )
    key: str | None = Field(None, description="Unique key for BRMS environments")
    release: DeployedRelease | None = Field(
        None, description="Currently deployed release"
    )
    release_id: str | None = Field(
        None, alias="releaseId", description="ID of currently deployed release"
    )
    deployment_id: str | None = Field(
        None, alias="deploymentId", description="Associated deployment ID"
    )
    deployment: Deployment | None = Field(None, description="Deployment configuration")
    project: EnvironmentProject | None = Field(None, description="Project information")
    reviewers: list[EnvironmentReviewer] = Field(
        default_factory=list, description="Assigned reviewers"
    )
    workflow_order: int | None = Field(
        None, alias="workflowOrder", description="Order in deployment workflow"
    )
    change_requests: list[EnvironmentChangeRequest] = Field(
        default_factory=list,
        alias="changeRequests",
        description="Pending change requests",
    )
    deleted_at: datetime | None = Field(
        None, alias="deletedAt", description="Deletion timestamp"
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict, description="Additional metadata"
    )
