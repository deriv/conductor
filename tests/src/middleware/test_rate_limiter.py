"""Rate-limit key derivation must not trust client-supplied forwarding headers."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from src.middleware.rate_limiter import _key_func


def _request(headers: dict[str, str], email: str | None = None) -> MagicMock:
    req = MagicMock()
    req.headers = headers
    req.state = SimpleNamespace(user_email=email) if email else SimpleNamespace()
    req.client = SimpleNamespace(host="10.0.0.5")
    return req


def test_authenticated_requests_key_on_email() -> None:
    assert _key_func(_request({}, email="a@example.com")) == "a@example.com"


def test_forged_x_forwarded_for_is_ignored() -> None:
    req = _request({"X-Forwarded-For": "1.2.3.4, 10.0.0.1"})
    assert _key_func(req) == "10.0.0.5"
