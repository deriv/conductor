"""Regression tests for the shared BigQuery credential resolver.

Covers the three-way resolution order used by BigQuery clients in this
codebase (post-deploy health check):
inline JSON bypass -> key-file path -> Application Default Credentials, with the
missing-key-file-must-not-block-ADC fallback.
"""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock, patch

import pytest

from src.gcp import bigquery_auth as mod


def test_resolve_credentials_prefers_inline_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """GOOGLE_APPLICATION_CREDENTIALS_JSON wins over a key-file path (local bypass)."""
    key_file = tmp_path / "other.json"
    key_file.write_text('{"type":"service_account","project_id":"file-proj"}')
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(key_file))
    monkeypatch.setenv(
        "GOOGLE_APPLICATION_CREDENTIALS_JSON",
        json.dumps(
            {
                "type": "service_account",
                "project_id": "json-proj",
                "private_key_id": "x",
                "private_key": (
                    "-----BEGIN RSA PRIVATE KEY-----\n"
                    "MIIEoQIBAAKCAQEAu1SU1LUlrwIRjri0x58L\n"
                    "-----END RSA PRIVATE KEY-----\n"
                ),
                "client_email": "local@example.iam.gserviceaccount.com",
                "client_id": "1",
                "token_uri": "https://oauth2.googleapis.com/token",
            }
        ),
    )

    mock_creds = MagicMock(name="json-creds")
    with patch.object(
        mod.service_account.Credentials,
        "from_service_account_info",
        return_value=mock_creds,
    ) as from_info:
        creds = mod.resolve_bigquery_credentials()

    assert creds is mock_creds  # nosec
    from_info.assert_called_once()
    info = from_info.call_args.args[0]
    assert info["client_email"] == "local@example.iam.gserviceaccount.com"  # nosec


def test_resolve_credentials_uses_key_file_when_present(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Existing GOOGLE_APPLICATION_CREDENTIALS file is used when JSON is unset."""
    key_file = tmp_path / "sa.json"
    key_file.write_text("{}")
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS_JSON", raising=False)
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(key_file))
    with patch.object(mod.settings, "GOOGLE_APPLICATION_CREDENTIALS_JSON", ""):
        mock_creds = MagicMock(name="file-creds")
        with patch.object(
            mod.service_account.Credentials,
            "from_service_account_file",
            return_value=mock_creds,
        ) as from_file:
            creds = mod.resolve_bigquery_credentials()

    assert creds is mock_creds  # nosec
    from_file.assert_called_once_with(str(key_file), scopes=mod.BIGQUERY_SCOPES)


def test_resolve_credentials_falls_back_to_adc_when_path_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Missing key path must not block Application Default Credentials.

    When ``GOOGLE_APPLICATION_CREDENTIALS`` points at a path with no key
    mounted, this fallback must fire instead of ``google.auth.default()``
    raising on the missing file.
    """
    missing = tmp_path / "missing" / "sa.json"
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS_JSON", raising=False)
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(missing))
    with patch.object(mod.settings, "GOOGLE_APPLICATION_CREDENTIALS_JSON", ""):
        mock_creds = MagicMock(name="adc-creds")
        with patch.object(
            mod.google.auth, "default", return_value=(mock_creds, "proj")
        ) as adc:
            creds = mod.resolve_bigquery_credentials()

    assert creds is mock_creds  # nosec
    adc.assert_called_once_with(scopes=mod.BIGQUERY_SCOPES)
    # Env var restored so other code still sees the ConfigMap default.
    assert os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") == str(missing)  # nosec
