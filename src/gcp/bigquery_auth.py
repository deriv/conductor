"""Shared BigQuery credential resolution.

Every BigQuery client in this codebase (health checks) must resolve credentials
the same way. A deployment may run with no key file mounted.

Authentication resolution (first match wins):

1. ``GOOGLE_APPLICATION_CREDENTIALS_JSON`` -- inline service-account JSON
   (local-testing bypass when ambient credentials are unavailable).
2. ``GOOGLE_APPLICATION_CREDENTIALS`` -- path to a key file, if the file
   exists.
3. Application Default Credentials.

If ``GOOGLE_APPLICATION_CREDENTIALS`` points at a missing path, that env var
is ignored so ADC can fall through to the metadata server. Without this
fallback, ``bigquery.Client()`` raises instead of using ambient credentials,
because ``google.auth.default()`` treats a configured-but-missing key path as
a hard failure rather than a signal to try the metadata server.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import google.auth
from google.auth.credentials import Credentials
from google.oauth2 import service_account

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)

# BigQuery read + job-user scopes used when constructing explicit credentials.
BIGQUERY_SCOPES = (
    "https://www.googleapis.com/auth/bigquery",
    "https://www.googleapis.com/auth/cloud-platform",
)


def _credentials_json_payload() -> str:
    """Return inline SA JSON from env or Settings (local-testing bypass)."""
    raw = (os.environ.get("GOOGLE_APPLICATION_CREDENTIALS_JSON") or "").strip()
    if raw:
        return raw
    return (settings.GOOGLE_APPLICATION_CREDENTIALS_JSON or "").strip()


def _credentials_file_path() -> str:
    """Return configured key-file path from env or Settings (may not exist)."""
    raw = (os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") or "").strip()
    if raw:
        return raw
    return (settings.GOOGLE_APPLICATION_CREDENTIALS or "").strip()


def resolve_bigquery_credentials() -> Credentials:
    """Resolve BigQuery credentials: JSON bypass -> key file -> ADC.

    Local testing can set ``GOOGLE_APPLICATION_CREDENTIALS_JSON``
    (inline SA JSON) or ``GOOGLE_APPLICATION_CREDENTIALS`` (path to a key file).
    """
    raw_json = _credentials_json_payload()
    if raw_json:
        try:
            info = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise ValueError(
                "GOOGLE_APPLICATION_CREDENTIALS_JSON is not valid JSON"
            ) from exc
        if not isinstance(info, dict):
            raise ValueError(
                "GOOGLE_APPLICATION_CREDENTIALS_JSON must be a JSON object"
            )
        logger.info("BigQuery auth: using GOOGLE_APPLICATION_CREDENTIALS_JSON")
        return service_account.Credentials.from_service_account_info(
            info, scopes=BIGQUERY_SCOPES
        )

    path = _credentials_file_path()
    if path and Path(path).is_file():
        logger.info("BigQuery auth: using key file at GOOGLE_APPLICATION_CREDENTIALS")
        return service_account.Credentials.from_service_account_file(
            path, scopes=BIGQUERY_SCOPES
        )

    # A configured credentials path that does not exist must not block ADC.
    saved: str | None = None
    if path and not Path(path).is_file():
        saved = os.environ.pop("GOOGLE_APPLICATION_CREDENTIALS", None)
        logger.info(
            "BigQuery auth: ignoring missing GOOGLE_APPLICATION_CREDENTIALS path; "
            "falling back to application default credentials"
        )
    try:
        credentials, _ = google.auth.default(scopes=BIGQUERY_SCOPES)
    finally:
        if saved is not None:
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = saved
    return credentials
