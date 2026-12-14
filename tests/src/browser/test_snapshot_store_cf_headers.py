"""Regression test: SnapshotStore's embeddings must carry Cloudflare Access
service-token headers, otherwise every embedding call is blocked with a CF
403 when OPENAI_BASE_URL points at a Cloudflare-protected LiteLLM gateway.
"""

from src.browser.snapshot_store import SnapshotStore
from src.config.settings import settings


def test_snapshot_store_embeddings_include_cloudflare_headers(monkeypatch) -> None:
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(settings, "LITELLM_CF_CLIENT_ID", "test-client-id")
    monkeypatch.setattr(settings, "LITELLM_CF_CLIENT_SECRET", "test-client-secret")

    store = SnapshotStore()

    assert store._embeddings.default_headers == {
        "CF-Access-Client-Id": "test-client-id",
        "CF-Access-Client-Secret": "test-client-secret",
    }
