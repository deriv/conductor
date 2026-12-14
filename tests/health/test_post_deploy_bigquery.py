"""Tests for the BigQuery post-deploy health probe.

The probe must build its ``bigquery.Client`` via
:func:`src.gcp.bigquery_auth.resolve_bigquery_credentials`, not the bare
``bigquery.Client(project=...)`` call that fails when
``GOOGLE_APPLICATION_CREDENTIALS`` points at a missing path.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from src.health import post_deploy


def test_check_bigquery_uses_shared_credential_resolver() -> None:
    mock_creds = MagicMock(name="resolved-creds")
    mock_client = MagicMock()
    mock_client.list_datasets.return_value = []

    with (
        patch.object(post_deploy.settings, "BIGQUERY_PROJECT_ID", "your-gcp-project"),
        patch.object(
            post_deploy, "resolve_bigquery_credentials", return_value=mock_creds
        ) as resolve,
        patch.object(
            post_deploy.bigquery, "Client", return_value=mock_client
        ) as client_cls,
    ):
        result = post_deploy.check_bigquery()

    assert result["ok"] is True  # nosec
    resolve.assert_called_once()
    client_cls.assert_called_once_with(
        project="your-gcp-project", credentials=mock_creds
    )
    mock_client.close.assert_called_once()


def test_check_bigquery_is_skipped_when_project_id_unset() -> None:
    with patch.object(post_deploy.settings, "BIGQUERY_PROJECT_ID", ""):
        result = post_deploy.check_bigquery()

    assert result["ok"] is True  # nosec
    assert result["detail"] == post_deploy.SKIPPED_DETAIL  # nosec
