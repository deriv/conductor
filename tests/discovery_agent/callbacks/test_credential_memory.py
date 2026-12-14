"""Security tests for persistent credential injection and output handling."""

from unittest.mock import AsyncMock

import pytest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from discovery_agent.callbacks import credential_memory


def test_credentials_block_hides_password_values() -> None:
    block = credential_memory._build_credentials_block(
        {
            "test_client_email": "client@example.com",
            "test_client_password": "example-secret-value",
        }
    )

    assert "client@example.com" in block
    assert "example-secret-value" not in block
    assert "credential_key='test_client_password'" in block


@pytest.mark.asyncio
async def test_after_model_redacts_stored_password_from_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        credential_memory,
        "_get_credentials_direct",
        lambda: {"test_client_password": "example-secret-value"},
    )
    response = LlmResponse(
        content=types.Content(
            role="model",
            parts=[types.Part(text="Using example-secret-value now")],
        )
    )

    result = await credential_memory.extract_and_save_credentials(AsyncMock(), response)

    assert result is None
    assert response.content.parts[0].text == "Using [REDACTED_STORED_CREDENTIAL] now"


@pytest.mark.asyncio
async def test_after_model_redacts_case_changed_stored_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        credential_memory,
        "_get_credentials_direct",
        lambda: {"test_client_password": "Example-Secret-Value"},
    )
    response = LlmResponse(
        content=types.Content(
            role="model",
            parts=[types.Part(text="Using example-secret-value now")],
        )
    )

    result = await credential_memory.extract_and_save_credentials(AsyncMock(), response)

    assert result is None
    assert response.content.parts[0].text == "Using [REDACTED_STORED_CREDENTIAL] now"


@pytest.mark.asyncio
async def test_after_model_redacts_legacy_short_password_without_corrupting_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        credential_memory,
        "_get_credentials_direct",
        lambda: {"test_client_password": "ab"},
    )
    response = LlmResponse(
        content=types.Content(
            role="model",
            parts=[types.Part(text="About the acceptance; password=ab")],
        )
    )

    await credential_memory.extract_and_save_credentials(AsyncMock(), response)

    assert response.content.parts[0].text == (
        "About the acceptance; password=[REDACTED_STORED_CREDENTIAL]"
    )


@pytest.mark.asyncio
async def test_after_model_redacts_stored_password_from_function_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        credential_memory,
        "_get_credentials_direct",
        lambda: {"test_client_password": "example-secret-value"},
    )
    response = LlmResponse(
        content=types.Content(
            role="model",
            parts=[
                types.Part(
                    function_call=types.FunctionCall(
                        name="mobile_tool",
                        args={
                            "text": "example-secret-value",
                            "nested": ["prefix-example-secret-value-suffix"],
                        },
                    )
                )
            ],
        )
    )

    result = await credential_memory.extract_and_save_credentials(AsyncMock(), response)

    assert result is None
    assert response.content.parts[0].function_call.args == {
        "text": "[REDACTED_STORED_CREDENTIAL]",
        "nested": ["prefix-[REDACTED_STORED_CREDENTIAL]-suffix"],
    }


@pytest.mark.asyncio
async def test_after_model_redacts_stored_password_from_code_parts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        credential_memory,
        "_get_credentials_direct",
        lambda: {"test_client_password": "example-secret-value"},
    )
    response = LlmResponse(
        content=types.Content(
            role="model",
            parts=[
                types.Part(
                    executable_code=types.ExecutableCode(
                        language="PYTHON",
                        code="password = 'example-secret-value'",
                    ),
                    code_execution_result=types.CodeExecutionResult(
                        outcome="OUTCOME_OK",
                        output="logged example-secret-value",
                    ),
                )
            ],
        )
    )

    result = await credential_memory.extract_and_save_credentials(AsyncMock(), response)

    assert result is None
    part = response.content.parts[0]
    assert part.executable_code.code == "password = '[REDACTED_STORED_CREDENTIAL]'"
    assert part.code_execution_result.output == ("logged [REDACTED_STORED_CREDENTIAL]")


def test_redaction_bounds_deep_model_generated_payloads() -> None:
    payload: dict[str, object] = {"value": "example-secret-value"}
    for _ in range(70):
        payload = {"nested": payload}

    redacted = credential_memory._redact_secret_values(
        payload,
        ["example-secret-value"],
    )

    assert credential_memory._REDACTION_DEPTH_MARKER in str(redacted)
    assert "example-secret-value" not in str(redacted)


@pytest.mark.asyncio
async def test_existing_password_save_marker_is_saved_then_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved: list[dict[str, str]] = []

    def mutate_credentials(mutate):
        credentials = {"test_client_password": "old-secret"}
        result = mutate(credentials)
        saved.append(credentials.copy())
        return result

    monkeypatch.setattr(
        credential_memory,
        "_get_credentials_direct",
        lambda: {"test_client_password": "old-secret"},
    )
    monkeypatch.setattr(
        credential_memory,
        "_mutate_credentials_direct",
        mutate_credentials,
    )
    response = LlmResponse(
        content=types.Content(
            role="model",
            parts=[
                types.Part(
                    text="[SAVE_CREDENTIAL test_client_password=old-secret] Updated."
                )
            ],
        )
    )

    await credential_memory.extract_and_save_credentials(AsyncMock(), response)

    assert saved == [{"test_client_password": "old-secret"}]
    assert response.content.parts[0].text == "Updated."


@pytest.mark.asyncio
async def test_short_password_save_marker_is_removed_but_not_saved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mutated = False

    def mutate_credentials(_mutate):
        nonlocal mutated
        mutated = True

    monkeypatch.setattr(credential_memory, "_get_credentials_direct", dict)
    monkeypatch.setattr(
        credential_memory,
        "_mutate_credentials_direct",
        mutate_credentials,
    )
    response = LlmResponse(
        content=types.Content(
            role="model",
            parts=[types.Part(text="[SAVE_CREDENTIAL client_password=short] Saved.")],
        )
    )

    await credential_memory.extract_and_save_credentials(AsyncMock(), response)

    assert mutated is False
    assert response.content.parts[0].text == "Saved."
