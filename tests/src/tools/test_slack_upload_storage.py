"""Tests for slack_upload_storage's bucket auto-creation and retry logic."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from storage3.exceptions import StorageApiError

from src.tools import slack_upload_storage as sus


class _FakeSettings:
    CORE_AUTOMATION_SUPABASE_URL = "https://example.supabase.co"
    CORE_AUTOMATION_SUPABASE_API_KEY = "fake-key"
    SLACK_UPLOAD_BUCKET = "slack-uploads"


@pytest.fixture(autouse=True)
def _isolate_module_caches():
    """Each test gets a clean client/bucket-verification cache."""
    sus._client_cache.clear()
    sus._bucket_verified.clear()
    yield
    sus._client_cache.clear()
    sus._bucket_verified.clear()


def _make_client(
    *, list_buckets_names: list[str], upload_side_effect=None
) -> MagicMock:
    client = MagicMock()
    client.storage.list_buckets.return_value = [
        SimpleNamespace(name=name) for name in list_buckets_names
    ]
    if upload_side_effect is not None:
        client.storage.from_.return_value.upload.side_effect = upload_side_effect
    return client


def test_is_bucket_not_found_matches_missing_bucket_error() -> None:
    exc = StorageApiError(message="Bucket not found", code="404", status=404)
    assert sus._is_bucket_not_found(exc)  # nosec


def test_is_bucket_not_found_rejects_invalid_jws_error() -> None:
    exc = StorageApiError(message="Invalid Compact JWS", code="403", status=403)
    assert not sus._is_bucket_not_found(exc)  # nosec


def test_upload_retries_after_creating_missing_bucket() -> None:
    """If the upload call itself reports the bucket is missing, create it and retry once."""
    missing_bucket_error = StorageApiError(
        message="Bucket not found", code="404", status=404
    )
    client = _make_client(
        list_buckets_names=["slack-uploads"],  # pre-check says it exists...
        upload_side_effect=[missing_bucket_error, None],  # ...but upload disagrees once
    )

    with (
        patch.object(sus, "settings", _FakeSettings),
        patch.object(sus, "_get_or_create_client", return_value=client),
    ):
        result = sus.upload_slack_file(
            object_path="thread/file.txt", data=b"hello", content_type="text/plain"
        )

    assert result == "thread/file.txt"  # nosec
    assert client.storage.from_.return_value.upload.call_count == 2  # nosec
    client.storage.create_bucket.assert_called_once_with(
        "slack-uploads", options={"public": False}
    )


def test_upload_does_not_retry_on_invalid_credentials() -> None:
    """An auth error (bad/expired key) must propagate, not trigger a bucket-create retry."""
    auth_error = StorageApiError(message="Invalid Compact JWS", code="403", status=403)
    client = _make_client(
        list_buckets_names=["slack-uploads"], upload_side_effect=[auth_error]
    )

    with (
        patch.object(sus, "settings", _FakeSettings),
        patch.object(sus, "_get_or_create_client", return_value=client),
    ):
        with pytest.raises(StorageApiError):
            sus.upload_slack_file(
                object_path="thread/file.txt", data=b"hello", content_type="text/plain"
            )

    client.storage.create_bucket.assert_not_called()
    assert client.storage.from_.return_value.upload.call_count == 1  # nosec
