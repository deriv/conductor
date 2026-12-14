"""Service for sending and managing Slack messages."""

import base64
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any

import httpx
from slack_sdk import WebClient

from src.logging import get_logger

logger = get_logger(__name__)


def _compress_image_for_adk_payload(
    image_bytes: bytes,
    mime_type: str,
    file_id: str,
) -> tuple[bytes, str] | None:
    """Downscale/re-encode an oversized image before base64-inlining.

    The ADK server caps ``/run_sse`` request bodies
    (``settings.ADK_RUN_SSE_MAX_BODY_BYTES``) and base64 inflates payloads by
    ~4/3, so raw multi-MB images are rejected with HTTP 413 and the whole
    query fails. Anything above ``SLACK_IMAGE_COMPRESS_TARGET_BYTES`` is
    compressed to JPEG (max side ``SLACK_IMAGE_COMPRESS_MAX_DIMENSION_PX``)
    first; smaller images pass through untouched (preserving e.g. PNG/GIF).

    Returns ``(bytes, mime_type)`` or ``None`` when the image cannot be
    compressed enough — discarding one image is preferable to failing the
    entire user query with a 413.
    """
    if len(image_bytes) <= settings.SLACK_IMAGE_COMPRESS_TARGET_BYTES:
        return image_bytes, mime_type
    try:
        from src.browser.image_compression import (  # noqa: PLC0415
            normalize_browser_screenshot,
        )

        compressed, new_mime = normalize_browser_screenshot(
            image_bytes,
            max_side=settings.SLACK_IMAGE_COMPRESS_MAX_DIMENSION_PX,
            max_bytes=settings.SLACK_IMAGE_COMPRESS_TARGET_BYTES,
        )
        logger.info(
            "Compressed image file_id=%s: %d bytes (%s) -> %d bytes (%s)",
            file_id,
            len(image_bytes),
            mime_type,
            len(compressed),
            new_mime,
        )
        return compressed, new_mime
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "Failed to compress image file_id=%s (%d bytes, %s); discarding image",
            file_id,
            len(image_bytes),
            mime_type,
            error=e,
        )
        return None


from ..formatters import (
    BlockFormatter,
    bound_bare_urls,
    format_text_for_slack,
)
from ..settings import settings
from .pdf_extraction import extract_pdf_content

# Characters buffered before an in-progress text flush is triggered.
_TEXT_FLUSH_SIZE = 200

# Maximum size of ``markdown_text`` accepted by ``chat.stopStream`` /
# ``chat.appendStream``. Slack returns ``msg_too_long`` above this threshold;
# the documented hard cap is ~12000 chars, so 11000 leaves a safety margin for
# any trailing text added during the final flush.
_MAX_STREAM_MARKDOWN_LEN = 11000

# ``chat.startStream``'s ``recipient_user_id`` must match Slack's
# ``^[UW][A-Z0-9]{2,}$`` (echoed in ``invalid_arguments``). Invalid values
# (``B…`` bot ids, ``A…`` app ids, ``"unknown"``, etc.) are replaced with
# ``bot_user_id`` (the app's own U-prefixed identity) so the *same* stream →
# stopStream → Block Kit path runs for every sender. Channel streams also
# require a non-empty recipient (``missing_recipient_user_id`` otherwise).
_VALID_RECIPIENT_USER_ID_RE = re.compile(r"^[UW][A-Z0-9]{2,}$")

# Fallback text shown when a run ends with no text at all, keyed by the
# ``error_category`` the ADK server attaches to an ``AGENT_RUN_FAILED`` SSE
# frame (see ``adk_server.py``'s ``_categorize_run_exception``). Distinct
# copy per category so users aren't told "output token limit" for failures
# that were actually a provider-side rejection or outage.
_EMPTY_RESPONSE_MESSAGES: dict[str, str] = {
    "context_length": (
        "No response from agent — the conversation grew too large for the "
        "model's context window and the request was rejected. Try starting "
        "a new thread, or ask for a smaller change."
    ),
    "provider_rejected": (
        "No response from agent — the model provider rejected the request. "
        "This isn't a token-limit issue; try again, or rephrase your request."
    ),
    "provider_unavailable": (
        "No response from agent — the model provider was temporarily "
        "unavailable. Please try again in a moment."
    ),
    "timeout": (
        "The agent run hit the wall-clock time limit and was stopped. "
        "Work already committed (branches, commits, PR updates) is kept — "
        "ask me to continue from the last step."
    ),
}
# Used both when no error frame was seen at all (genuinely empty/thought-only
# run) and when the error category is unrecognized.
_DEFAULT_EMPTY_RESPONSE_MESSAGE = (
    "No response from agent — the model returned no visible text. "
    "Try again, or ask for a smaller change."
)


def _build_empty_response_message(error_info: dict[str, Any] | None) -> str:
    """Pick the fallback text for an empty stream based on *error_info*.

    ``error_info`` is the ``AGENT_RUN_FAILED`` SSE frame (or ``None`` if the
    run simply ended without producing text, e.g. a thought-only turn).
    """
    category = (error_info or {}).get("error_category")
    return _EMPTY_RESPONSE_MESSAGES.get(category, _DEFAULT_EMPTY_RESPONSE_MESSAGE)


def _truncate_text_with_note(text: str, max_bytes: int, reason: str) -> str:
    """Truncate *text* to at most *max_bytes* UTF-8 bytes, appending a note.

    Used when large PDF text can't be staged to Supabase (unconfigured or
    unreachable) — truncating keeps the inline payload safely small instead of
    inlining the full multi-megabyte extraction and risking a 413 from the
    ADK server.
    """
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    truncated = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return (
        f"{truncated}\n\n[TRUNCATED: {reason} — original was "
        f"{len(encoded):,} bytes; showing only the first {max_bytes:,} bytes.]"
    )


def _split_for_stream(content: str, limit: int) -> tuple[str, str]:
    """Split *content* into a stream-safe head and an overflow tail.

    Prefers to break on a paragraph or line boundary near *limit* so the head
    sent to ``chat.stopStream`` doesn't slice through the middle of a code
    block or table row when possible.
    """
    if len(content) <= limit:
        return content, ""
    # Search backwards from the limit for a clean break point.
    window_start = max(0, limit - 500)
    candidate = content.rfind("\n\n", window_start, limit)
    if candidate == -1:
        candidate = content.rfind("\n", window_start, limit)
    if candidate == -1:
        candidate = limit
    head = content[:candidate].rstrip()
    tail = content[candidate:].lstrip("\n")
    if not head:
        # Defensive: never return an empty head, which would break stopStream.
        return content[:limit], content[limit:]
    return head, tail


def _stream_markdown_and_rich_blocks(
    content: str, formatter: BlockFormatter
) -> tuple[str, list[dict[str, Any]]]:
    """Split agent content into stream markdown + Block Kit rich blocks.

    Tables stay in ``markdown_text`` so Slack's native stream renderer keeps
    GFM tables (including links). Images/dividers still go out as Block Kit on
    ``chat.stopStream(blocks=…)``. Native ``table`` blocks are reserved for the
    ``chat.postMessage`` fallback (via ``BlockFormatter``), where there is no
    stream markdown renderer.
    """
    blocks = formatter.optimize_blocks(formatter.create_blocks_from_text(content))
    # ponytail: skip table blocks on the stream path — native markdown_text
    # already renders them; attaching Block Kit tables would double-render and
    # historically stripped cell links (raw_text). Upgrade path if Slack's
    # stream renderer ever drops GFM tables: re-attach table blocks and keep
    # rich_text link cells in formatters/tables.py.
    rich = [b for b in blocks if b.get("type") not in ("section", "table")]
    return content, rich


@dataclass
class ImageContent:
    """Holds downloaded image data ready to send to the ADK agent."""

    mime_type: str
    data_base64: str  # base64-encoded bytes


@dataclass
class TextFileContent:
    """Holds downloaded text file data ready to send to the ADK agent."""

    filename: str
    content: str  # UTF-8 decoded text


@dataclass
class LargeFileReference:
    """Reference to a large file staged in Supabase Storage.

    Returned instead of ``TextFileContent`` when the downloaded file exceeds
    ``SLACK_LARGE_FILE_THRESHOLD_BYTES``.  The full content is stored in the
    private ``SLACK_UPLOAD_BUCKET``; only the opaque object key is injected
    into the agent context.
    """

    filename: str
    object_path: str  # Supabase Storage object key in SLACK_UPLOAD_BUCKET
    file_size: int  # bytes
    mimetype: str
    total_lines: int  # estimated line / row count


@dataclass
class StagedImageRef:
    """Reference to a PDF-extracted image staged in Supabase Storage."""

    object_path: str
    mime_type: str
    description: str  # e.g. "page 5 (rendered, chart-heavy)"


@dataclass
class PdfContent:
    """Holds extracted PDF content ready to send to the ADK agent.

    Combines the text layer with any visual content (embedded raster images
    and low-res renders of visually-heavy pages).

    For small text, ``text`` is populated and ``text_ref`` is None.
    For large text, ``text`` is empty and ``text_ref`` points at the staged
    blob the agent must page through via ``read_staged_file``.

    For few images, ``images`` is populated and ``staged_images`` is empty.
    For many images, ``images`` is empty and ``staged_images`` lists
    Supabase object keys the agent must fetch via ``get_pdf_image``.
    """

    filename: str
    text: str = ""  # full text layer when small enough to inline
    images: list[ImageContent] = field(default_factory=list)
    text_ref: LargeFileReference | None = None
    staged_images: list[StagedImageRef] = field(default_factory=list)


class SlackStreamingSession:
    """Stateful wrapper for a single Slack streaming message session.

    One path for every sender: ``chat.startStream`` → ``chat.appendStream`` /
    ``chat.stopStream`` (markdown prose + ``BlockFormatter`` rich blocks), with
    ``chat.postMessage`` Block Kit fallback if streaming fails. Invalid
    ``recipient_user_id`` values are normalized to ``bot_user_id`` up front so
    Slack accepts the stream; after that humans and bots share this code.

    Usage::

        session = SlackStreamingSession(
            client, channel, thread_ts, task_description="…"
        )
        session.append_text("Running Playwright suite…")
        session.stop()
    """

    def __init__(
        self,
        client: WebClient,
        channel: str,
        thread_ts: str,
        task_description: str = "",
        recipient_team_id: str = "",
        recipient_user_id: str = "",
        bot_user_id: str = "",
    ) -> None:
        self._client = client
        self._channel = channel
        self._thread_ts = thread_ts
        self._task_desc = task_description
        self._recipient_team_id = recipient_team_id
        if recipient_user_id and not _VALID_RECIPIENT_USER_ID_RE.match(
            recipient_user_id
        ):
            # Normalize so startStream uses the same path as human U/W ids.
            fallback = (
                bot_user_id
                if bot_user_id and _VALID_RECIPIENT_USER_ID_RE.match(bot_user_id)
                else ""
            )
            logger.info(
                "slackstream_substituting_invalid_recipient_user_id",
                recipient_user_id=recipient_user_id,
                fallback_bot_user_id=fallback,
            )
            recipient_user_id = fallback
        self._recipient_user_id = recipient_user_id
        self._formatter: BlockFormatter = BlockFormatter()
        self._stream_ts: str | None = None
        self._text_buffer: str = ""
        # Cumulative text for chat_stopStream / postMessage fallback.
        # _text_buffer is flushed (cleared) during live streaming;
        # _full_text retains everything so stopStream gets the complete content.
        self._full_text: str = ""
        self._started = False
        self._stopped = False
        self._restored = False

    # ── public ────────────────────────────────────────────────────────────────

    @property
    def reply_ts(self) -> str | None:
        """The Slack ``ts`` of the streamed reply message, or ``None`` before ``stop()``."""
        return self._stream_ts

    def append_text(self, text: str) -> None:
        """Buffer markdown text; auto-flushes when the buffer exceeds the threshold."""
        self._text_buffer += text
        self._full_text += text
        logger.debug(
            f"[SlackStream] append_text called: len={len(text)}, "
            f"buffer={len(self._text_buffer)}, full={len(self._full_text)}, "
            f"started={self._started}"
        )
        if len(self._text_buffer) >= _TEXT_FLUSH_SIZE:
            self._flush_text()

    def restore(self, stream_ts: str, full_text: str = "") -> None:
        """Continue an existing Slack stream after a bot-pod swap.

        ``chat.appendStream`` may reject a ``ts`` from another process; the
        first failed flush falls back to a new stream in the same thread.
        """
        self._stream_ts = stream_ts
        self._full_text = full_text
        self._started = True
        self._restored = True

    def stop(
        self,
        markdown_text: str | None = None,
        error_info: dict[str, Any] | None = None,
    ) -> None:
        """Finalise the stream.

        Attempts to use the Slack streaming API (startStream → stopStream) for
        typewriter animation and markdown rendering, attaching Block Kit rich
        blocks (tables/images) from ``BlockFormatter``. Falls back to
        ``chat_postMessage`` when streaming is unavailable or fails.

        Args:
            markdown_text: Final text to append before finalising.
            error_info: The ``AGENT_RUN_FAILED`` SSE frame dict, if the caller's
                event loop observed one for this run. Used to pick an accurate
                fallback message when ``markdown_text`` and everything
                streamed so far amount to no text at all — see
                ``_build_empty_response_message``.

        """
        if self._stopped:
            return
        if markdown_text:
            self._text_buffer += markdown_text
            self._full_text += markdown_text
        logger.info(
            f"[SlackStream] stop called: started={self._started}, "
            f"buffer_len={len(self._text_buffer)}, full_len={len(self._full_text)}, "
            f"full_text_preview={self._full_text[:80]!r}"
        )
        content = bound_bare_urls(
            self._full_text or _build_empty_response_message(error_info)
        )
        stream_text, rich_blocks = _stream_markdown_and_rich_blocks(
            content, self._formatter
        )
        # Slack rejects ``markdown_text`` above ~12000 chars on chat.stopStream
        # with ``msg_too_long``. Send only the head to the stream and hand the
        # tail off to chunked thread messages so the user still sees everything.
        head_content, tail_content = _split_for_stream(
            stream_text, _MAX_STREAM_MARKDOWN_LEN
        )
        # stopStream allows up to 50 blocks; overflow rich blocks (images etc.)
        # go out via follow-up posts. Tables stay in markdown_text, not blocks.
        stream_blocks = rich_blocks[: BlockFormatter.MAX_BLOCKS]
        overflow_blocks = rich_blocks[BlockFormatter.MAX_BLOCKS :]
        stream_success = False
        try:
            # Open the stream now if nothing called append_text() during the
            # loop — this ensures we always get the animation + markdown render.
            self._ensure_started()
            stop_kwargs: dict[str, Any] = {
                "channel": self._channel,
                "ts": self._stream_ts,
                "markdown_text": head_content or None,
            }
            if stream_blocks:
                stop_kwargs["blocks"] = stream_blocks
            self._client.chat_stopStream(**stop_kwargs)
            stream_success = True
        except Exception:
            # Last-resort fallback: the streaming API is unavailable (tests,
            # sandbox environments, DMs, etc.) so post a formatted message instead.
            logger.exception(
                "[SlackStream] chat_stopStream failed; falling back to postMessage"
            )

        # If streaming failed at any point, fall back to formatted postMessage,
        # routing through the chunked path so oversized table/text blocks are
        # split into multiple thread messages instead of being rejected with
        # ``invalid_blocks`` / ``aggregate_table_characters``.
        if not stream_success:
            try:
                self._post_chunked(content)
                logger.info(
                    "slackstream_successfully_posted_message_via_chunked_fallback"
                )
            except Exception as e:
                logger.error("slackstream_failed_to_post_message_via_fallback", error=e)
        else:
            overflow = tail_content
            if overflow_blocks:
                # Rare: >50 rich blocks — post leftovers as follow-up messages.
                try:
                    for i, block in enumerate(overflow_blocks, start=1):
                        label = block.get("type", "content")
                        self._client.chat_postMessage(
                            channel=self._channel,
                            thread_ts=self._thread_ts,
                            text=f"({label} continued {i})",
                            blocks=[block],
                            mrkdwn=True,
                        )
                except Exception as e:
                    logger.error("slackstream_failed_to_post_overflow_blocks", error=e)
            if overflow:
                try:
                    self._post_chunked(overflow)
                    logger.info(
                        "[SlackStream] Posted %d-char overflow tail as follow-up messages",
                        len(overflow),
                    )
                except Exception as e:
                    logger.error("slackstream_failed_to_post_overflow_tail", error=e)

        self._stopped = True
        self._text_buffer = ""
        self._full_text = ""

    # ── internals ─────────────────────────────────────────────────────────────

    def _ensure_started(self) -> None:
        """Open the Slack stream on first use, attaching an optional task section."""
        if self._started:
            return
        logger.info(
            f"[SlackStream] chat_startStream: channel={self._channel}, "
            f"thread_ts={self._thread_ts}, "
            f"recipient_team={self._recipient_team_id!r}, "
            f"recipient_user={self._recipient_user_id!r}"
        )
        initial_blocks: list[dict[str, Any]] = []
        if self._task_desc:
            initial_blocks.append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"*Task:* {self._task_desc}",
                    },
                }
            )
        resp = self._client.chat_startStream(
            channel=self._channel,
            thread_ts=self._thread_ts,
            blocks=initial_blocks if initial_blocks else None,
            recipient_team_id=self._recipient_team_id or None,
            recipient_user_id=self._recipient_user_id or None,
        )
        self._stream_ts = str(resp["ts"])
        self._started = True
        logger.info("slackstream_stream_started_ts", stream_ts=self._stream_ts)

    def _post_chunked(self, content: str) -> None:
        """Post *content* into the thread using Block Kit with table/length chunking.

        Mirrors :meth:`SlackMessageService.send_chunked_message` so the
        streaming fallback (and overflow tail) cannot exceed Slack's per-block
        limits even for very large agent responses containing wide tables.
        """
        blocks = self._formatter.create_blocks_from_text(content)
        optimized_blocks = self._formatter.optimize_blocks(blocks)
        fallback_text = format_text_for_slack(content)
        block_chunks = self._formatter.chunk_blocks(optimized_blocks)
        total = len(block_chunks)
        for i, chunk in enumerate(block_chunks):
            chunk_text = fallback_text if i == 0 else f"(continued {i + 1}/{total})"
            resp = self._client.chat_postMessage(
                channel=self._channel,
                thread_ts=self._thread_ts,
                text=chunk_text,
                blocks=chunk,
                mrkdwn=True,
            )
            # Capture ts from the first chunk so stamp_reply / feedback still work
            # on the postMessage fallback path. SlackResponse is dict-like but
            # not a dict subclass — use .get() directly.
            if i == 0 and not self._stream_ts:
                try:
                    ts = resp.get("ts")
                except AttributeError:
                    ts = None
                if ts:
                    self._stream_ts = str(ts)

    def _flush_text(self) -> None:
        """Flush the in-memory text buffer via chat.appendStream."""
        if not self._text_buffer:
            return
        logger.debug(
            "slackstream_flush_text_flushing_chars", len=len(self._text_buffer)
        )
        self._ensure_started()
        try:
            self._client.chat_appendStream(
                channel=self._channel,
                ts=self._stream_ts,
                markdown_text=self._text_buffer,
            )
        except Exception:
            if not self._restored:
                raise
            logger.warning(
                "slackstream_restored_append_failed_opening_new_stream",
                stream_ts=self._stream_ts,
            )
            self._restored = False
            self._started = False
            self._stream_ts = None
            self._ensure_started()
            self._client.chat_appendStream(
                channel=self._channel,
                ts=self._stream_ts,
                markdown_text=self._text_buffer,
            )
        self._text_buffer = ""


class SlackMessageService:
    """Service for sending and managing Slack messages with Block Kit formatting."""

    def __init__(
        self,
        client: WebClient,
        formatter: BlockFormatter | None = None,
        internal_service_token: str = "",  # nosec B107
    ) -> None:
        """Initialize the message service.

        Args:
            client: Slack WebClient instance
            formatter: BlockFormatter instance (creates new one if None)
            internal_service_token: Shared secret sent as ``X-Internal-Service-Token``
                on every ADK-server HTTP request.  Must match
                ``ADK_INTERNAL_SERVICE_TOKEN`` on the server side so that
                ``/browser-media/`` downloads bypass the CF-Authorization check.

        """
        self.client = client
        self.formatter = formatter or BlockFormatter()
        # Shared HTTP client for image downloads — reused across calls to avoid
        # creating a new connection pool for every file (mirrors the pattern used
        # in ADKClient).  Include the internal service token so the ADK server's
        # auth middleware grants access to /browser-media/ paths without a CF JWT.
        _default_headers = {}
        if internal_service_token:
            _default_headers["X-Internal-Service-Token"] = internal_service_token
        self._http_client = httpx.Client(timeout=30.0, headers=_default_headers)

    def close(self) -> None:
        """Close the shared HTTP client and release its connection pool."""
        self._http_client.close()

    def __enter__(self) -> "SlackMessageService":
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.close()

    def send_message(
        self,
        text: str,
        channel: str,
        thread_ts: str | None = None,
        blocks: list[dict[str, Any]] | None = None,
    ) -> dict:
        """Send a message to Slack.

        Args:
            text: The message text (used as fallback)
            channel: The channel ID to send to
            thread_ts: Optional thread timestamp to reply in
            blocks: Optional pre-formatted blocks (if None, creates from text)

        Returns:
            The Slack API response

        """
        if blocks is None:
            blocks = self.formatter.create_blocks_from_text(text)
            fallback_text = format_text_for_slack(text)
        else:
            fallback_text = text

        return self.client.chat_postMessage(
            channel=channel,
            thread_ts=thread_ts,
            text=fallback_text,
            blocks=blocks,
            mrkdwn=True,
        )

    def send_chunked_message(
        self,
        text: str,
        channel: str,
        thread_ts: str | None = None,
        blocks: list[dict[str, Any]] | None = None,
    ) -> list[dict]:
        """Send a message with automatic chunking if needed.

        Args:
            text: The message text (used as fallback)
            channel: The channel ID to send to
            thread_ts: Optional thread timestamp to reply in
            blocks: Optional pre-formatted blocks (if None, creates from text)

        Returns:
            List of Slack API responses (one per chunk)

        """
        if blocks is None:
            blocks = self.formatter.create_blocks_from_text(text)
            fallback_text = format_text_for_slack(text)
        else:
            fallback_text = text

        # Optimize blocks to reduce count
        optimized_blocks = self.formatter.optimize_blocks(blocks)

        # Check if we need to chunk
        table_count = sum(
            1 for block in optimized_blocks if block.get("type") == "table"
        )
        needs_chunking = (
            len(optimized_blocks) > self.formatter.MAX_BLOCKS or table_count > 1
        )

        responses = []

        if needs_chunking:
            if len(optimized_blocks) > self.formatter.MAX_BLOCKS:
                logger.warning(
                    "Response has %d blocks (limit: %d). Splitting.",
                    len(optimized_blocks),
                    self.formatter.MAX_BLOCKS,
                )
            if table_count > 1:
                logger.info("response_has_tables_splitting", table_count=table_count)

            block_chunks = self.formatter.chunk_blocks(optimized_blocks)
            for i, chunk in enumerate(block_chunks):
                chunk_text = (
                    fallback_text
                    if i == 0
                    else f"(continued {i + 1}/{len(block_chunks)})"
                )
                response = self.client.chat_postMessage(
                    channel=channel,
                    thread_ts=thread_ts,
                    text=chunk_text,
                    blocks=chunk,
                    mrkdwn=True,
                )
                responses.append(response)
        else:
            response = self.client.chat_postMessage(
                channel=channel,
                thread_ts=thread_ts,
                text=fallback_text,
                blocks=optimized_blocks,
                mrkdwn=True,
            )
            responses.append(response)

        return responses

    def get_image_content(self, file_id: str) -> ImageContent | None:
        """Download an image file from Slack by file ID.

        Uses the Slack files.info API to obtain the private download URL, then
        downloads the image with the bot token.  Only allowlisted MIME types are
        accepted; files that exceed the configured size limit are rejected.

        Args:
            file_id: The Slack file ID (e.g. "F1234567890").

        Returns:
            An ImageContent dataclass with mime_type and base64-encoded data,
            or None if the file cannot be fetched or is not an allowed image type.

        """
        try:
            file_info_response = self.client.files_info(file=file_id)
        except Exception as e:
            logger.warning(
                "failed_to_call_files_info_for_file_id", file_id=file_id, error=e
            )
            return None

        file_obj = file_info_response.get("file", {})
        mime_type: str = file_obj.get("mimetype", "")
        file_size: int = file_obj.get("size", 0)

        # Security: only allow explicitly allowlisted image MIME types
        allowed_mimes: list[str] = settings.SLACK_IMAGE_ALLOWED_MIME_TYPES
        if mime_type not in allowed_mimes:
            logger.info(
                "Skipping file_id=%s: MIME type '%s' is not in allowlist %s",
                file_id,
                mime_type,
                allowed_mimes,
            )
            return None

        # Security: reject files that exceed the configured size limit
        if file_size > settings.SLACK_IMAGE_MAX_SIZE_BYTES:
            logger.warning(
                "Skipping file_id=%s: size %d bytes exceeds limit %d bytes",
                file_id,
                file_size,
                settings.SLACK_IMAGE_MAX_SIZE_BYTES,
            )
            return None

        # Prefer the download URL over the regular private URL to avoid redirects
        download_url: str = file_obj.get(
            "url_private_download", file_obj.get("url_private", "")
        )
        if not download_url:
            logger.warning("no_download_url_found_for_file_id", file_id=file_id)
            return None

        # Security: validate that the URL is a Slack-hosted URL
        if not download_url.startswith("https://files.slack.com/"):
            logger.warning(
                "Rejecting non-Slack download URL for file_id=%s: %s",
                file_id,
                download_url,
            )
            return None

        bot_token: str = settings.SLACK_BOT_TOKEN
        try:
            response = self._http_client.get(
                download_url,
                headers={"Authorization": f"Bearer {bot_token}"},
                follow_redirects=True,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            logger.warning(
                "HTTP error downloading file_id=%s: status=%d",
                file_id,
                e.response.status_code,
            )
            return None
        except Exception as e:
            logger.warning("failed_to_download_file_id", file_id=file_id, error=e)
            return None

        image_bytes = response.content
        actual_size = len(image_bytes)

        # Re-check size against actual downloaded bytes (defence in depth)
        if actual_size > settings.SLACK_IMAGE_MAX_SIZE_BYTES:
            logger.warning(
                "Downloaded image for file_id=%s (%d bytes) exceeds limit %d bytes; discarding",
                file_id,
                actual_size,
                settings.SLACK_IMAGE_MAX_SIZE_BYTES,
            )
            return None

        # Compress oversized images so the base64 payload stays under the ADK
        # server's /run_sse body limit (otherwise the query fails with 413).
        compressed = _compress_image_for_adk_payload(image_bytes, mime_type, file_id)
        if compressed is None:
            return None
        image_bytes, mime_type = compressed
        actual_size = len(image_bytes)

        logger.info(
            "Successfully downloaded image file_id=%s mime_type=%s size=%d bytes",
            file_id,
            mime_type,
            actual_size,
        )
        return ImageContent(
            mime_type=mime_type,
            data_base64=base64.b64encode(image_bytes).decode("ascii"),
        )

    def get_text_file_content(
        self,
        file_id: str,
        thread_ts: str = "",
    ) -> TextFileContent | LargeFileReference | None:
        """Download a text-based file from Slack by file ID.

        Uses the Slack files.info API to obtain the private download URL, then
        downloads the file with the bot token.  Only allowlisted MIME types or
        Slack filetypes are accepted.

        Small files (≤ ``SLACK_LARGE_FILE_THRESHOLD_BYTES``) are returned as a
        :class:`TextFileContent` with the full decoded content.

        Large files (between ``SLACK_LARGE_FILE_THRESHOLD_BYTES`` and
        ``SLACK_LARGE_FILE_MAX_SIZE_BYTES``) are staged in the private Supabase
        Storage bucket and returned as a :class:`LargeFileReference`.  Only an
        opaque object key is injected into the agent context; the agent must use
        ``read_staged_file`` to retrieve the content in batches.

        Files larger than ``SLACK_LARGE_FILE_MAX_SIZE_BYTES`` are rejected.

        Args:
            file_id:   The Slack file ID (e.g. "F1234567890").
            thread_ts: Slack thread timestamp used to scope the Supabase
                       Storage object key.  Pass the current thread_ts so
                       uploads are grouped by conversation.

        Returns:
            ``TextFileContent``, ``LargeFileReference``, or ``None`` if the
            file cannot be fetched, is not an allowed type, or is too large.

        """
        try:
            file_info_response = self.client.files_info(file=file_id)
        except Exception as e:
            logger.warning("Failed to call files.info for file_id=%s: %s", file_id, e)
            return None

        file_obj = file_info_response.get("file", {})
        mime_type: str = file_obj.get("mimetype", "")
        filetype: str = file_obj.get("filetype", "")
        file_size: int = file_obj.get("size", 0)
        filename: str = file_obj.get("name", file_id)

        allowed_mimes: list[str] = settings.SLACK_TEXT_FILE_ALLOWED_MIME_TYPES
        allowed_filetypes: list[str] = settings.SLACK_TEXT_FILE_ALLOWED_FILETYPES

        # Accept if MIME matches, or if MIME is absent but filetype is recognised
        mime_ok = mime_type and mime_type in allowed_mimes
        filetype_ok = not mime_type and filetype in allowed_filetypes
        if not mime_ok and not filetype_ok:
            logger.debug(
                "Skipping file_id=%s: MIME type '%s' / filetype '%s' not in allowlist",
                file_id,
                mime_type,
                filetype,
            )
            return None

        # Reject files that exceed the absolute maximum download size.
        if file_size > settings.SLACK_LARGE_FILE_MAX_SIZE_BYTES:
            logger.warning(
                "Rejecting file_id=%s: size %d bytes exceeds hard limit %d bytes",
                file_id,
                file_size,
                settings.SLACK_LARGE_FILE_MAX_SIZE_BYTES,
            )
            return None

        download_url: str = file_obj.get(
            "url_private_download", file_obj.get("url_private", "")
        )
        if not download_url:
            logger.warning("No download URL found for file_id=%s", file_id)
            return None

        # Security: validate that the URL is a Slack-hosted URL
        if not download_url.startswith("https://files.slack.com/"):
            logger.warning(
                "Rejecting non-Slack download URL for file_id=%s: %s",
                file_id,
                download_url,
            )
            return None

        bot_token: str = settings.SLACK_BOT_TOKEN
        try:
            response = self._http_client.get(
                download_url,
                headers={"Authorization": f"Bearer {bot_token}"},
                follow_redirects=True,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            logger.warning(
                "HTTP error downloading file_id=%s: status=%d",
                file_id,
                e.response.status_code,
            )
            return None
        except Exception as e:
            logger.warning("Failed to download file_id=%s: %s", file_id, e)
            return None

        raw_bytes = response.content
        actual_size = len(raw_bytes)

        # Large file path: stage in Supabase Storage and return a reference.
        if actual_size > settings.SLACK_LARGE_FILE_THRESHOLD_BYTES:
            return self._stage_large_file(
                file_id=file_id,
                filename=filename,
                raw_bytes=raw_bytes,
                mime_type=mime_type or filetype,
                thread_ts=thread_ts,
            )

        # Small file path: decode and return the full content (original behaviour).
        content = raw_bytes.decode("utf-8", errors="replace")
        logger.info(
            "Successfully downloaded text file_id=%s filename=%s mime_type=%s size=%d bytes",
            file_id,
            filename,
            mime_type or filetype,
            actual_size,
        )
        return TextFileContent(filename=filename, content=content)

    def _stage_large_file(
        self,
        *,
        file_id: str,
        filename: str,
        raw_bytes: bytes,
        mime_type: str,
        thread_ts: str,
    ) -> LargeFileReference | None:
        """Upload large file bytes to Supabase Storage and return a reference.

        Estimates the row/line count from the raw bytes before uploading so the
        agent context part can show a useful size hint.

        Returns ``None`` on upload failure so the caller can skip the file
        gracefully.
        """
        from src.tools.slack_upload_storage import (  # noqa: PLC0415
            make_object_path,
            upload_slack_file,
        )

        # Estimate line count: count newlines in the decoded content.
        try:
            text_preview = raw_bytes.decode("utf-8", errors="replace")
            total_lines = max(0, text_preview.count("\n"))
        except Exception:
            total_lines = 0

        object_path = make_object_path(thread_ts or file_id, filename)

        try:
            upload_slack_file(
                object_path=object_path,
                data=raw_bytes,
                content_type=mime_type or "application/octet-stream",
            )
        except Exception as exc:
            logger.error(
                "Failed to stage large file_id=%s to Supabase Storage: %s",
                file_id,
                exc,
            )
            return None

        logger.info(
            "Large file staged: file_id=%s filename=%s size=%d bytes object_path=%s",
            file_id,
            filename,
            len(raw_bytes),
            object_path,
        )
        return LargeFileReference(
            filename=filename,
            object_path=object_path,
            file_size=len(raw_bytes),
            mimetype=mime_type,
            total_lines=total_lines,
        )

    def get_pdf_content(self, file_id: str, thread_ts: str = "") -> PdfContent | None:
        """Download and extract content from a PDF file shared in Slack.

        Extracts the full text layer from all pages, pulls out embedded raster
        images above the configured minimum size, and renders visually-heavy
        pages (low text density or many vector drawing paths) as low-res PNG
        images so the agent can understand charts and diagrams.

        Large extracted text is staged in Supabase Storage (same path as large
        text/CSV uploads) and returned via ``text_ref``.  When the image count
        exceeds ``SLACK_PDF_MAX_IMAGES``, every image is staged and returned via
        ``staged_images`` instead of being base64-inlined — no image is dropped.

        Args:
            file_id: The Slack file ID (e.g. "F1234567890").
            thread_ts: Slack thread timestamp used to scope Supabase object keys.

        Returns:
            A PdfContent dataclass with text and images, or None on failure.

        """
        try:
            file_info_response = self.client.files_info(file=file_id)
        except Exception as e:
            logger.warning("Failed to call files.info for file_id=%s: %s", file_id, e)
            return None

        file_obj = file_info_response.get("file", {})
        file_size: int = file_obj.get("size", 0)
        filename: str = file_obj.get("name", file_id)

        if file_size > settings.SLACK_PDF_MAX_SIZE_BYTES:
            logger.warning(
                "Skipping PDF file_id=%s: size %d bytes exceeds limit %d bytes",
                file_id,
                file_size,
                settings.SLACK_PDF_MAX_SIZE_BYTES,
            )
            return None

        download_url: str = file_obj.get(
            "url_private_download", file_obj.get("url_private", "")
        )
        if not download_url:
            logger.warning("No download URL found for PDF file_id=%s", file_id)
            return None

        if not download_url.startswith("https://files.slack.com/"):
            logger.warning(
                "Rejecting non-Slack download URL for PDF file_id=%s: %s",
                file_id,
                download_url,
            )
            return None

        bot_token: str = settings.SLACK_BOT_TOKEN
        try:
            response = self._http_client.get(
                download_url,
                headers={"Authorization": f"Bearer {bot_token}"},
                follow_redirects=True,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            logger.warning(
                "HTTP error downloading PDF file_id=%s: status=%d",
                file_id,
                e.response.status_code,
            )
            return None
        except Exception as e:
            logger.warning("Failed to download PDF file_id=%s: %s", file_id, e)
            return None

        raw_bytes = response.content
        actual_size = len(raw_bytes)

        if actual_size > settings.SLACK_PDF_MAX_SIZE_BYTES:
            logger.warning(
                "Downloaded PDF file_id=%s (%d bytes) exceeds limit %d bytes; discarding",
                file_id,
                actual_size,
                settings.SLACK_PDF_MAX_SIZE_BYTES,
            )
            return None

        try:
            text, image_candidates = extract_pdf_content(raw_bytes)
        except Exception as e:
            logger.warning("Failed to extract PDF file_id=%s: %s", file_id, e)
            return None

        # 4. Text delivery: stage when over the large-file threshold
        text_ref: LargeFileReference | None = None
        inline_text = text
        text_bytes = text.encode("utf-8") if text else b""
        supabase_configured = bool(
            settings.CORE_AUTOMATION_SUPABASE_URL
            and settings.CORE_AUTOMATION_SUPABASE_API_KEY
        )
        if text and len(text_bytes) > settings.SLACK_LARGE_FILE_THRESHOLD_BYTES:
            if not supabase_configured:
                logger.warning(
                    "Supabase not configured (CORE_AUTOMATION_SUPABASE_URL/"
                    "CORE_AUTOMATION_SUPABASE_API_KEY unset); "
                    "truncating %d-byte PDF text for file_id=%s instead of staging it",
                    len(text_bytes),
                    file_id,
                )
                inline_text = _truncate_text_with_note(
                    text,
                    settings.SLACK_LARGE_FILE_THRESHOLD_BYTES,
                    "Supabase is not configured, so large PDF text could not be staged",
                )
            else:
                staged = self._stage_large_file(
                    file_id=file_id,
                    filename=f"{filename}.txt",
                    raw_bytes=text_bytes,
                    mime_type="text/plain",
                    thread_ts=thread_ts,
                )
                if staged is not None:
                    text_ref = staged
                    inline_text = ""
                else:
                    logger.warning(
                        "Failed to stage PDF text for file_id=%s; truncating "
                        "instead of inlining the full extraction",
                        file_id,
                    )
                    inline_text = _truncate_text_with_note(
                        text,
                        settings.SLACK_LARGE_FILE_THRESHOLD_BYTES,
                        "staging PDF text to Supabase Storage failed",
                    )

        # 5. Image delivery: inline when few, stage when many
        images: list[ImageContent] = []
        staged_images: list[StagedImageRef] = []
        if len(image_candidates) <= settings.SLACK_PDF_MAX_IMAGES:
            for mime, img_bytes, _desc in image_candidates:
                images.append(
                    ImageContent(
                        mime_type=mime,
                        data_base64=base64.b64encode(img_bytes).decode("ascii"),
                    )
                )
        elif not supabase_configured:
            logger.warning(
                "Supabase not configured (CORE_AUTOMATION_SUPABASE_URL/"
                "CORE_AUTOMATION_SUPABASE_API_KEY unset); "
                "dropping %d PDF image(s) for file_id=%s that would otherwise be staged",
                len(image_candidates),
                file_id,
            )
        else:
            from src.tools.slack_upload_storage import (  # noqa: PLC0415
                make_object_path,
                upload_slack_file,
            )

            ext_map = {
                "image/png": "png",
                "image/jpeg": "jpg",
                "image/jpg": "jpg",
                "image/gif": "gif",
                "image/webp": "webp",
            }

            def _stage_one(i: int, mime: str, img_bytes: bytes) -> str:
                ext = ext_map.get(mime, "bin")
                object_path = make_object_path(
                    thread_ts or file_id, f"{filename}_img{i}.{ext}"
                )
                upload_slack_file(
                    object_path=object_path,
                    data=img_bytes,
                    content_type=mime,
                )
                return object_path

            # Each upload is an independent HTTP call to Supabase Storage, so
            # sequential staging is pure I/O wait — a PDF with hundreds of
            # images could block the whole pipeline for minutes. Running them
            # concurrently (bounded, not one-thread-per-image) turns that
            # into roughly (count / concurrency) upload round-trips.
            max_workers = min(
                settings.SLACK_PDF_IMAGE_STAGE_CONCURRENCY, len(image_candidates)
            )
            staged_by_index: list[StagedImageRef | None] = [None] * len(
                image_candidates
            )
            errors: list[tuple[int, Exception]] = []
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                future_to_index = {
                    pool.submit(_stage_one, i, mime, img_bytes): i
                    for i, (mime, img_bytes, _desc) in enumerate(image_candidates)
                }
                for future in as_completed(future_to_index):
                    i = future_to_index[future]
                    try:
                        object_path = future.result()
                    except Exception as exc:
                        errors.append((i, exc))
                        continue
                    mime, _img_bytes, desc = image_candidates[i]
                    staged_by_index[i] = StagedImageRef(
                        object_path=object_path,
                        mime_type=mime,
                        description=desc,
                    )

            staged_images = [ref for ref in staged_by_index if ref is not None]
            if errors:
                first_index, first_exc = errors[0]
                logger.warning(
                    "Failed to stage %d of %d PDF image(s) for file_id=%s "
                    "(first failure at image %d, likely invalid/expired "
                    "CORE_AUTOMATION_SUPABASE_API_KEY): %s",
                    len(errors),
                    len(image_candidates),
                    file_id,
                    first_index,
                    first_exc,
                )

        logger.info(
            "Extracted PDF file_id=%s filename=%s: %d chars text%s, "
            "%d inline image(s), %d staged image(s)",
            file_id,
            filename,
            len(text),
            " (staged)" if text_ref else "",
            len(images),
            len(staged_images),
        )
        return PdfContent(
            filename=filename,
            text=inline_text,
            images=images,
            text_ref=text_ref,
            staged_images=staged_images,
        )

    def download_and_upload_screenshot(
        self,
        channel: str,
        thread_ts: str | None,
        screenshot_url_path: str,
        adk_base_url: str,
        title: str = "Screenshot",
        description: str = "",
        page_url: str = "",
    ) -> dict | None:
        """Download a screenshot from the ADK server and upload it to Slack.

        The ADK server exposes browser media files under ``/browser-media``.
        This method fetches the file over the internal network and uploads it
        to the Slack thread using ``files_upload_v2``, so the image appears
        inline without ever embedding raw bytes in the SSE stream.

        Args:
            channel: The Slack channel ID.
            thread_ts: Thread timestamp to post the image into (optional).
            screenshot_url_path: URL path returned by the browser tool, e.g.
                ``"/browser-media/browser/1234_abcd.jpg"``.
            adk_base_url: Base URL of the ADK server (e.g. ``"http://adk-server:8000"``).
            title: Optional display title shown above the image in Slack.
            description: Optional description posted as a comment with the image.
            page_url: Optional browser page URL at the time the screenshot was taken.
                If provided, it is appended to the comment as a clickable link.

        Returns:
            The Slack API response dict, or ``None`` on failure.

        """
        full_url = adk_base_url.strip().rstrip("/") + screenshot_url_path.strip()
        filename = screenshot_url_path.rsplit("/", 1)[-1].split("?", 1)[0]

        try:
            response = self._http_client.get(full_url)
            response.raise_for_status()
            image_bytes = response.content
        except Exception as e:
            logger.warning(
                "Failed to download screenshot from ADK server url=%s: %s",
                full_url,
                e,
            )
            return None

        comment_parts: list[str] = []
        if description:
            comment_parts.append(description)
        if page_url and (
            page_url.startswith("http://") or page_url.startswith("https://")
        ):
            comment_parts.append(f"<{page_url}|{page_url}>")
        initial_comment = "\n".join(comment_parts) if comment_parts else None

        try:
            result = self.client.files_upload_v2(
                channel=channel,
                thread_ts=thread_ts,
                content=image_bytes,
                filename=filename,
                title=title,
                initial_comment=initial_comment,
            )
            logger.info(
                "Uploaded screenshot '%s' to channel=%s thread_ts=%s",
                filename,
                channel,
                thread_ts,
            )
            return result
        except Exception as e:
            logger.warning("failed_to_upload_screenshot_to_slack", error=e)
            return None

    def delete_message(self, channel: str, ts: str) -> None:
        """Delete a message from Slack.

        Args:
            channel: The channel ID
            ts: The message timestamp

        """
        try:
            self.client.chat_delete(channel=channel, ts=ts)
        except Exception as e:
            logger.debug("could_not_delete_message", error=e)

    def send_stop_button(self, channel: str, thread_ts: str) -> str | None:
        """Post a Block Kit message with a Stop button into the given thread.

        The button's ``value`` is set to ``thread_ts`` so that the
        ``block_actions`` handler can identify which run to cancel.

        Args:
            channel: The channel ID.
            thread_ts: The thread timestamp — also used as the button value.

        Returns:
            The ``ts`` of the posted message (needed to delete it later), or
            ``None`` if the post failed.

        """
        blocks = [
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Stop", "emoji": False},
                        "style": "danger",
                        "action_id": "stop_agent",
                        "value": thread_ts,
                    }
                ],
            }
        ]
        try:
            response = self.client.chat_postMessage(
                channel=channel,
                thread_ts=thread_ts,
                text="Agent is running — click Stop to cancel.",
                blocks=blocks,
            )
            return response.get("ts")
        except Exception as e:
            logger.warning("failed_to_post_stop_button", error=e)
            return None

    def send_feedback_buttons(
        self,
        channel: str,
        thread_ts: str,
        metadata: dict[str, Any] | None = None,
    ) -> str | None:
        """Post a feedback controls message at the end of an agent reply thread.

        Uses Slack's ``context_actions`` + ``feedback_buttons`` block so users
        can rate the quality of the agent response.  The returned ``ts`` can be
        passed to :meth:`update_message` later (e.g. to replace the buttons
        with a "recorded" acknowledgement after a click).

        Args:
            channel: The channel ID.
            thread_ts: The thread timestamp to reply into.
            metadata: Optional dict encoded into each button's ``value`` field
                so the action handler can correlate feedback with the run.
                Silently truncated if the serialised form exceeds Slack's
                2000-char limit.

        Returns:
            The ``ts`` of the posted message, or ``None`` if the post failed.

        """
        import json

        base_meta = dict(metadata or {})

        def _make_value(rating: str) -> str:
            """Encode rating + correlation metadata into a button value string.

            Each button carries its own rating so the action handler only needs
            to read ``action.value`` — no inference from ``action_id`` needed.
            Truncates to Slack's 2000-char limit by dropping optional fields.
            """
            payload = {**base_meta, "rating": rating}
            serialised = json.dumps(payload)
            if len(serialised) <= 2000:
                return serialised
            # Trim to the minimum needed to correlate the feedback.
            return json.dumps(
                {
                    "rating": rating,
                    "channel": base_meta.get("channel", ""),
                    "thread_ts": thread_ts,
                }
            )

        blocks = [
            {
                "type": "context_actions",
                "elements": [
                    {
                        "type": "feedback_buttons",
                        "action_id": "feedback",
                        "positive_button": {
                            "text": {"type": "plain_text", "text": "Good Response"},
                            "value": _make_value("positive"),
                            "accessibility_label": "Mark this response as good",
                        },
                        "negative_button": {
                            "text": {"type": "plain_text", "text": "Bad Response"},
                            "value": _make_value("negative"),
                            "accessibility_label": "Mark this response as bad",
                        },
                    }
                ],
            }
        ]
        try:
            response = self.client.chat_postMessage(
                channel=channel,
                thread_ts=thread_ts,
                text="Was this response helpful?",
                blocks=blocks,
            )
            return response.get("ts")
        except Exception as e:
            logger.warning("failed_to_post_feedback_buttons", error=e)
            return None

    def send_confirmation_buttons(
        self,
        channel: str,
        thread_ts: str,
        metadata: dict[str, Any] | None = None,
    ) -> str | None:
        """Post a Confirm / Cancel button block at the end of an agent reply.

        When the orchestrator agent asks the user for confirmation with
        "Yes" / "Confirm" (plain text), this method appends interactive block
        buttons so the user can click instead of typing.

        Args:
            channel: The channel ID.
            thread_ts: The thread timestamp to reply into.
            metadata: Optional dict encoded into each button's ``value`` field
                so the action handler can correlate the click with the thread.
                Silently truncated if the serialised form exceeds Slack's
                2000-char limit.

        Returns:
            The ``ts`` of the posted message, or ``None`` if the post failed.

        """
        base_meta = dict(metadata or {})

        def _make_value(decision: str) -> str:
            """Encode decision + correlation metadata into a button value."""
            payload = {**base_meta, "decision": decision}
            serialised = json.dumps(payload)
            if len(serialised) <= 2000:
                return serialised
            # Trim to the minimum needed to correlate the click.
            return json.dumps(
                {
                    "decision": decision,
                    "channel_id": base_meta.get("channel_id", ""),
                    "thread_ts": thread_ts,
                }
            )

        blocks = [
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": "Confirm",
                            "emoji": True,
                        },
                        "style": "primary",
                        "action_id": "orchestrator_confirm",
                        "value": _make_value("confirm"),
                    },
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": "Cancel",
                            "emoji": True,
                        },
                        "style": "danger",
                        "action_id": "orchestrator_cancel",
                        "value": _make_value("cancel"),
                    },
                ],
            }
        ]
        try:
            response = self.client.chat_postMessage(
                channel=channel,
                thread_ts=thread_ts,
                text="Please confirm or cancel to proceed.",
                blocks=blocks,
            )
            return response.get("ts")
        except Exception as e:
            logger.warning("failed_to_post_confirmation_buttons", error=e)
            return None

    def update_message(
        self,
        channel: str,
        ts: str,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
    ) -> dict:
        """Update an existing message.

        Args:
            channel: The channel ID
            ts: The message timestamp to update
            text: The new message text
            blocks: Optional new blocks

        Returns:
            The Slack API response

        """
        return self.client.chat_update(
            channel=channel,
            ts=ts,
            text=text,
            blocks=blocks,
        )

    def create_streaming_session(
        self,
        channel: str,
        thread_ts: str,
        task_description: str = "",
        recipient_team_id: str = "",
        recipient_user_id: str = "",
        bot_user_id: str = "",
    ) -> SlackStreamingSession:
        """Create a new streaming session for real-time agent output.

        Args:
            channel: The Slack channel ID.
            thread_ts: Thread timestamp to post the streaming message into.
            task_description: Optional short description of the current task,
                displayed as a section block when the stream opens.
            recipient_team_id: The workspace/team ID of the recipient. Required
                by ``chat.startStream`` when streaming to channels.
            recipient_user_id: The Slack user ID of the recipient. Required by
                ``chat.startStream`` when streaming to channels.
            bot_user_id: The app's own U-prefixed workspace user ID (from
                ``auth.test``). Used only to normalize invalid
                ``recipient_user_id`` values so the shared streaming path can
                open; does not change reply formatting.

        Returns:
            A ``SlackStreamingSession`` ready to receive task updates and text.

        """
        return SlackStreamingSession(
            self.client,
            channel,
            thread_ts,
            task_description=task_description,
            recipient_team_id=recipient_team_id,
            recipient_user_id=recipient_user_id,
            bot_user_id=bot_user_id,
        )

    def send_chart_block(
        self,
        channel: str,
        thread_ts: str,
        block: dict[str, Any],
        title: str = "Chart",
    ) -> str | None:
        """Post a native Slack ``data_visualization`` chart into the thread.

        One chart per message (Slack allows at most 2 per message; posting
        one keeps isolation the same as table blocks). Invalid payloads are
        refused so we never forward an arbitrary tool-response dict.

        Args:
            channel: The Slack channel ID.
            thread_ts: Thread timestamp to post into.
            block: A ``data_visualization`` Block Kit payload.
            title: Fallback notification text (also used if the block title
                is missing).

        Returns:
            The ``ts`` of the posted message, or ``None`` if the post failed
            or *block* was not a data visualization payload.

        """
        chart = block.get("chart") if isinstance(block, dict) else None
        if not (
            isinstance(block, dict)
            and block.get("type") == "data_visualization"
            and isinstance(chart, dict)
            and chart.get("type") in {"pie", "bar", "area", "line"}
            and isinstance(block.get("title"), str)
        ):
            logger.warning("refusing_invalid_chart_block")
            return None
        fallback = title.strip() or block["title"] or "Chart"
        try:
            response = self.client.chat_postMessage(
                channel=channel,
                thread_ts=thread_ts,
                text=fallback,
                blocks=[block],
            )
            return response.get("ts")
        except Exception as e:
            logger.warning("failed_to_post_chart_block", error=e)
            return None

    def send_card_block(
        self,
        channel: str,
        thread_ts: str,
        block: dict[str, Any],
        title: str = "Card",
    ) -> str | None:
        """Post a native Slack ``card`` into the thread.

        One card per message. Invalid payloads are refused so we never
        forward an arbitrary tool-response dict. Session-scoped button
        values (confirm/cancel) are hydrated here if the
        tool left them empty.

        Args:
            channel: The Slack channel ID.
            thread_ts: Thread timestamp to post into.
            block: A ``card`` Block Kit payload.
            title: Fallback notification text.

        Returns:
            The ``ts`` of the posted message, or ``None`` if the post failed
            or *block* was not a valid card payload.

        """
        from src.tools.card_tool import (  # noqa: PLC0415
            hydrate_card_actions,
            is_valid_card_block,
        )

        if not is_valid_card_block(block):
            logger.warning("refusing_invalid_card_block")
            return None
        payload = hydrate_card_actions(
            dict(block), channel_id=channel, thread_ts=thread_ts
        )
        fallback = (title or "").strip() or "Card"
        try:
            response = self.client.chat_postMessage(
                channel=channel,
                thread_ts=thread_ts,
                text=fallback,
                blocks=[payload],
            )
            return response.get("ts")
        except Exception as e:
            logger.warning("failed_to_post_card_block", error=e)
            return None

    def send_plan_block(
        self,
        channel: str,
        thread_ts: str,
        plan_tasks: list[dict[str, Any]],
        title: str = "Steps completed",
    ) -> str | None:
        """Post an official Block Kit plan block summarising the agent's steps.

        The plan block is posted as a separate ``chat.postMessage`` in the
        thread so it is always visible regardless of streaming state.

        Args:
            channel: The Slack channel ID.
            thread_ts: Thread timestamp to post into.
            plan_tasks: List of task dicts built during the SSE loop.  Each
                dict must contain at minimum ``task_id``, ``title``, and
                ``status``; ``output`` (rich_text) is optional.
            title: Plain-text title displayed above the task list.

        Returns:
            The ``ts`` of the posted message, or ``None`` if *plan_tasks* was
            empty, no message was sent, or the Slack call failed.  The plan
            block is a progress nicety — a Slack-side failure (rate limit,
            transient empty-body edge response, etc.) is logged and degraded,
            never raised into the run loop.

        """
        if not plan_tasks:
            return None
        try:
            resp = self.client.chat_postMessage(
                channel=channel,
                thread_ts=thread_ts,
                text=title,
                blocks=[
                    {
                        "type": "plan",
                        "title": title,
                        "tasks": plan_tasks,
                    }
                ],
            )
        except Exception as e:
            logger.warning(
                "slack_plan_block_post_failed", channel=channel, error=str(e)
            )
            return None
        return str(resp["ts"])

    def update_plan_block(
        self,
        channel: str,
        ts: str,
        plan_tasks: list[dict[str, Any]],
        title: str = "Steps completed",
    ) -> None:
        """Update an existing plan block message in place.

        Calls ``chat.update`` with the same Block Kit plan payload structure
        used by :meth:`send_plan_block`.  Intended for real-time updates
        during the SSE loop.

        Slack API failures are logged and swallowed: the plan block only
        visualises progress, so a transient ``chat.update`` failure (rate
        limit, Slack edge returning an empty-body HTTP 200 that slack_sdk
        reports as "Received a response in a non-JSON format", etc.) must
        never abort the agent run it decorates.

        Args:
            channel: The Slack channel ID.
            ts: Timestamp of the message to update (returned by
                :meth:`send_plan_block`).
            plan_tasks: Updated task list.
            title: Plain-text title displayed above the task list.

        """
        try:
            if plan_tasks:
                self.client.chat_update(
                    channel=channel,
                    ts=ts,
                    text=title,
                    blocks=[
                        {
                            "type": "plan",
                            "title": title,
                            "tasks": plan_tasks,
                        }
                    ],
                )
            else:
                # No tasks remain (e.g. the only task was the final reply and was
                # removed before this call).  Update the fallback text so the plan
                # block title reflects completion rather than staying on "Working...".
                self.client.chat_update(channel=channel, ts=ts, text=title)
        except Exception as e:
            logger.warning(
                "slack_plan_block_update_failed",
                channel=channel,
                ts=ts,
                error=str(e),
            )

    def set_suggested_prompts(
        self,
        channel_id: str,
        thread_ts: str,
        prompts: list[dict[str, str] | str],
        title: str | None = None,
    ) -> None:
        """Set suggested prompts for a Slack assistant thread.

        Uses the native ``assistant_threads_setSuggestedPrompts`` SDK method
        to display 1-4 clickable prompt suggestions in the thread UI.

        Args:
            channel_id: The channel ID containing the thread
            thread_ts: The thread timestamp
            prompts: List of 1-4 prompt dicts ``{"title": "...", "message": "..."}``
                or plain strings (auto-expanded to title == message)
            title: Optional title for the prompts section

        """
        MAX_PROMPT_LENGTH = 75
        formatted: list[dict[str, str]] = []
        for prompt in prompts:
            if isinstance(prompt, str):
                formatted.append(
                    {
                        "title": prompt[:MAX_PROMPT_LENGTH],
                        "message": prompt[:MAX_PROMPT_LENGTH],
                    }
                )
            else:
                formatted.append(
                    {
                        "title": prompt.get("title", "")[:MAX_PROMPT_LENGTH],
                        "message": prompt.get("message", prompt.get("title", ""))[
                            :MAX_PROMPT_LENGTH
                        ],
                    }
                )

        try:
            self.client.assistant_threads_setSuggestedPrompts(
                channel_id=channel_id,
                thread_ts=thread_ts,
                prompts=formatted,
                title=title,
            )
            logger.debug(
                "set_suggested_prompts_for_channel_thread",
                channel_id=channel_id,
                thread_ts=thread_ts,
            )
        except Exception as e:
            logger.warning(
                f"Failed to set suggested prompts for channel {channel_id}: {e}",
                exc_info=True,
            )

    def set_thread_title(self, channel_id: str, thread_ts: str, title: str) -> None:
        """Set a title for a Slack assistant thread.

        Uses the native ``assistant_threads_setTitle`` SDK method.

        Args:
            channel_id: The channel ID containing the thread
            thread_ts: The thread timestamp
            title: Title to set (max 80 chars, auto-truncated)

        """
        MAX_TITLE_LENGTH = 80
        truncated_title = (
            title[:MAX_TITLE_LENGTH] if len(title) > MAX_TITLE_LENGTH else title
        )

        try:
            self.client.assistant_threads_setTitle(
                channel_id=channel_id,
                thread_ts=thread_ts,
                title=truncated_title,
            )
            logger.debug(
                "set_thread_title_for_channel_thread",
                channel_id=channel_id,
                thread_ts=thread_ts,
                title=title,
            )
        except Exception as e:
            logger.warning(
                f"Failed to set thread title for channel {channel_id}: {e}",
                exc_info=True,
            )
