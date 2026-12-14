"""Tests for stored-password references in browser act requests."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.browser.browser_tool import (
    _normalize_act_request_kind,
    _resolve_act_credential,
    create_browser_tool,
)


@pytest.mark.parametrize("alias", ["actionType", "actType", "type"])
def test_normalize_act_request_kind_supports_nested_aliases(alias: str) -> None:
    request = {alias: "type", "credentialKey": "partner_password"}

    normalized = _normalize_act_request_kind(request)

    assert request == {
        alias: "type",
        "credentialKey": "partner_password",
    }
    assert normalized == {
        "kind": "type",
        "credentialKey": "partner_password",
    }


def test_normalize_act_request_kind_accepts_matching_aliases() -> None:
    request = {
        "kind": "type",
        "actionType": "type",
        "type": "type",
        "ref": "e7",
    }

    assert _normalize_act_request_kind(request) == {
        "kind": "type",
        "ref": "e7",
    }


def test_normalize_act_request_kind_rejects_conflicting_aliases() -> None:
    with pytest.raises(ValueError, match="Conflicting act kind aliases"):
        _normalize_act_request_kind(
            {"kind": "click", "actionType": "type", "ref": "e7"}
        )


@pytest.mark.asyncio
def test_resolve_act_credential_copies_request_and_resolves_password() -> None:
    resolver = MagicMock(return_value="stored-password-value")
    request = {
        "kind": "type",
        "ref": "e7",
        "credentialKey": "partner_password",
    }

    resolved = _resolve_act_credential(request, resolver)

    assert request["credentialKey"] == "partner_password"
    assert resolved == {
        "kind": "type",
        "ref": "e7",
        "text": "stored-password-value",
    }
    resolver.assert_called_once_with("partner_password")


@pytest.mark.asyncio
def test_resolve_act_credential_rejects_ambiguous_text_source() -> None:
    resolver = MagicMock(return_value="stored-password-value")

    with pytest.raises(ValueError, match="either text or credentialKey"):
        _resolve_act_credential(
            {
                "kind": "type",
                "credentialKey": "partner_password",
                "text": "plain-text-value",
            },
            resolver,
        )

    resolver.assert_not_called()


@pytest.mark.asyncio
def test_resolve_act_credential_rejects_missing_password() -> None:
    resolver = MagicMock(return_value=None)

    with pytest.raises(ValueError, match="No stored test-account password"):
        _resolve_act_credential(
            {
                "kind": "type",
                "credentialKey": "partner_password",
            },
            resolver,
        )


@pytest.mark.asyncio
def test_browser_tool_returns_safe_credential_error() -> None:
    resolver = MagicMock(return_value=None)
    tool = create_browser_tool(credential_resolver=resolver)

    result = tool(
        SimpleNamespace(invocation_id="credential-error-test"),
        {
            "action": "act",
            "kind": "type",
            "ref": "e7",
            "credentialKey": "partner_password",
        },
    )

    payload = json.loads(result["content"][0]["text"])
    assert payload == {
        "ok": False,
        "error": "credential_resolution_error",
        "message": "No stored test-account password exists for that credential key.",
    }
    assert "partner_password" not in str(result)


@pytest.mark.asyncio
def test_browser_tool_rejects_conflicting_flat_kind_aliases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    act = MagicMock()
    monkeypatch.setattr("src.browser.browser_tool.BrowserClient.act", act)
    tool = create_browser_tool()

    result = tool(
        SimpleNamespace(invocation_id="ambiguous-act-test"),
        {
            "action": "act",
            "kind": "click",
            "actionType": "type",
            "ref": "e7",
        },
    )

    assert result["error"] == "ValueError"
    assert "Conflicting act kind aliases" in result["content"][0]["text"]
    act.assert_not_called()


@pytest.mark.asyncio
def test_browser_tool_returns_safe_error_when_resolver_raises() -> None:
    resolver = MagicMock(side_effect=OSError("internal credential-store detail"))
    tool = create_browser_tool(credential_resolver=resolver)

    result = tool(
        SimpleNamespace(invocation_id="credential-error-test"),
        {
            "action": "act",
            "kind": "type",
            "ref": "e7",
            "credentialKey": "partner_password",
        },
    )

    payload = json.loads(result["content"][0]["text"])
    assert payload == {
        "ok": False,
        "error": "credential_resolution_error",
        "message": "Stored test-account password could not be resolved.",
    }
    assert "internal credential-store detail" not in str(result)
