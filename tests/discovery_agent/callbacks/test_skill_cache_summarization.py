"""Tests for skill/file cache preservation around context summarization."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from google.adk.models.llm_request import LlmRequest
from google.genai import types

from discovery_agent.callbacks.context_compression import (
    _SKILL_CACHE_SECTION_MARKER,
    _SKILL_CACHE_STATE_KEY,
    _inject_skill_cache_context,
    _strip_cache_sections_from_text,
    _strip_reinjectable_cache_messages,
    _summarise_function_call,
)


def test_strip_cache_sections_from_summary_text() -> None:
    text = (
        "[CONTEXT SUMMARY — completed history only.]\n\n"
        "DONE: Loaded skill 'web-discovery'\n"
        f"\n{_SKILL_CACHE_SECTION_MARKER} "
        "(these skills are ALREADY LOADED)\n"
        "### Skill: web-discovery\n"
        "huge skill body\n"
    )
    stripped = _strip_cache_sections_from_text(text)
    assert _SKILL_CACHE_SECTION_MARKER not in stripped
    assert "DONE: Loaded skill 'web-discovery'" in stripped
    assert "huge skill body" not in stripped


def test_strip_reinjectable_standalone_skill_cache_message() -> None:
    contents = [
        types.Content(
            role="model",
            parts=[types.Part(text="[Skill cache loaded.]")],
        ),
        types.Content(
            role="user",
            parts=[
                types.Part(
                    text=(
                        "[SKILL CACHE — previously loaded skills, follow]\n"
                        f"{_SKILL_CACHE_SECTION_MARKER}\n"
                        "### Skill: testmu-testing\nbody\n"
                    )
                )
            ],
        ),
        types.Content(
            role="user",
            parts=[types.Part(text="keep this user message")],
        ),
    ]
    kept = _strip_reinjectable_cache_messages(contents)
    assert len(kept) == 1
    assert kept[0].parts[0].text == "keep this user message"


def test_inject_skill_cache_always_injects_all_even_if_one_name_present() -> None:
    """Heavy browser exploration often leaves only web-discovery in context text.

    Previously that caused testmu-testing to be skipped.
    """
    summary = types.Content(
        role="user",
        parts=[
            types.Part(
                text=(
                    "[CONTEXT SUMMARY — completed history only.]\n\n"
                    "Explored your-app.com with browser_tool.\n"
                    "Used web-discovery for snapshots.\n"
                )
            )
        ],
    )
    llm_request = LlmRequest(contents=[summary])
    callback_context = MagicMock()
    callback_context.state = {
        _SKILL_CACHE_STATE_KEY: {
            "web-discovery": "WEB DISCOVERY RULES",
            "testmu-testing": "BS HARD RULES realMobile viewport",
        }
    }

    _inject_skill_cache_context(callback_context, llm_request)

    text = llm_request.contents[0].parts[0].text
    assert "### Skill: web-discovery" in text
    assert "### Skill: testmu-testing" in text
    assert "BS HARD RULES realMobile viewport" in text


def test_inject_skill_cache_is_idempotent_same_turn() -> None:
    summary = types.Content(
        role="user",
        parts=[types.Part(text="[CONTEXT SUMMARY — completed history only.]\n\nok")],
    )
    llm_request = LlmRequest(contents=[summary])
    callback_context = MagicMock()
    callback_context.state = {_SKILL_CACHE_STATE_KEY: {"web-discovery": "RULES"}}

    _inject_skill_cache_context(callback_context, llm_request)
    _inject_skill_cache_context(callback_context, llm_request)

    text = llm_request.contents[0].parts[0].text
    assert text.count("### Skill: web-discovery") == 1


def test_browser_open_summary_includes_viewport() -> None:
    fc = SimpleNamespace(
        name="browser_tool",
        args={
            "action": "open",
            "targetUrl": "https://your-app.com",
            "width": 430,
            "height": 932,
        },
    )
    note = _summarise_function_call(fc)
    assert "430x932" in note
    assert "https://your-app.com" in note
