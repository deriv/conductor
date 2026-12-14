"""Tests for deterministic bughunt transcript chunking."""

from bughunt_agent.tools.transcript_chunker import chunk_transcript

_TRANSCRIPT = """# Bughunt channel dump
# channel: #qa_bughunt_2_july (C0000000051)
# range: all history

2026-07-02T04:02:06Z  [msg:1782964926.778959] [thread:1782964926.778959] [link:https://example/1] [applink:slack://1]  @dave (<@U1>, dave@example.com): clicking on US dollar always fails
  [Image: image.png -> Failed to load checkout]

    ↳ {2026-07-02T04:59:08Z  [msg:1782968348.681239] [thread:1782964926.778959]  @carol (<@U2>, carol@example.com): Yes, we will fix the error message and provide CTA to fill in the missing info.}

2026-07-02T03:02:54Z  [msg:1782961374.517729] [thread:1782961374.517729] [link:https://example/2]  @dave (<@U1>, dave@example.com): that website doesn't load
  [Image: image.png -> Server Not Found]

    ↳ {2026-07-02T15:56:22Z  [msg:1783007782.480209] [thread:1782961374.517729]  @erin (<@U3>, erin@example.com): The legacy service is migrating to V2, so this should be resolved in a few days.}

2026-07-02T03:53:14Z  [msg:1782964394.199899] [thread:1782964394.199899] [link:https://example/3]  @dave (<@U1>, dave@example.com): that 404 page was after I clicked on this
  [Image: image.png -> Continue verification 404]

    ↳ {2026-07-02T06:00:00Z  [msg:1782970000.000000] [thread:1782964394.199899]  @dev (<@U4>, dev@example.com): fixed on production and verified.}
"""


def test_chunker_keeps_threads_with_replies_together() -> None:
    result = chunk_transcript(
        _TRANSCRIPT,
        channel_header="Channel: #qa_bughunt_2_july (C0000000051)",
        chunk_token_budget=130,
    )

    assert len(result.chunks) >= 2
    for chunk in result.chunks:
        assert chunk.startswith("Channel: #qa_bughunt_2_july (C0000000051)")
        if "1782964926.778959" in chunk:
            assert "1782968348.681239" in chunk
        if "1782961374.517729" in chunk:
            assert "1783007782.480209" in chunk


def test_chunker_builds_message_and_thread_index() -> None:
    result = chunk_transcript(_TRANSCRIPT, chunk_token_budget=8_000)

    assert result.index.has_message("1782964926.778959")
    assert result.index.has_message("1782968348.681239")
    assert result.index.message_to_thread["1782968348.681239"] == "1782964926.778959"
    assert any(
        "will fix the error message" in line
        for line in result.index.thread_lines["1782964926.778959"]
    )


def test_chunker_emits_single_oversized_thread_whole(monkeypatch) -> None:
    from bughunt_agent.tools import transcript_chunker

    # Force every transcript unit to look oversized relative to the small budget.
    monkeypatch.setattr(transcript_chunker, "_count_tokens", lambda text: 100)

    result = chunk_transcript(_TRANSCRIPT, chunk_token_budget=50)

    assert len(result.units) == 3
    assert len(result.chunks) == 3
    assert "1782964926.778959" in result.chunks[0]
    assert "1782968348.681239" in result.chunks[0]


def test_chunker_derives_channel_header_from_dump_header() -> None:
    result = chunk_transcript(_TRANSCRIPT, chunk_token_budget=8_000)

    assert result.chunks
    assert result.chunks[0].startswith("Channel: #qa_bughunt_2_july (C0000000051)")
