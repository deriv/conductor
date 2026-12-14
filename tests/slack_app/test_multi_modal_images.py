"""Tests for multi-modal image support in the Slack bot."""

import base64
from unittest.mock import MagicMock, patch

from slack_app.clients.adk_client import ADKClient
from slack_app.handlers.event_handler import SlackEventHandler
from slack_app.services.message_service import ImageContent, SlackMessageService

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

SAMPLE_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32  # fake PNG header
SAMPLE_PNG_B64 = base64.b64encode(SAMPLE_PNG_BYTES).decode("ascii")

ALLOWED_MIMES = ["image/png", "image/jpeg", "image/gif", "image/webp"]


def _make_slack_client(files_info_response: dict | None = None) -> MagicMock:
    """Return a mocked Slack WebClient."""
    client = MagicMock()
    if files_info_response is not None:
        client.files_info.return_value = files_info_response
    return client


def _image_service(slack_client: MagicMock) -> SlackMessageService:
    """Create a SlackMessageService with a mocked internal HTTP client."""
    service = SlackMessageService(client=slack_client)
    # Replace the shared HTTP client with a MagicMock so no real connections are made
    service._http_client = MagicMock()
    return service


def _make_event_handler(message_service: SlackMessageService) -> SlackEventHandler:
    """Create a SlackEventHandler with minimal mocked dependencies."""
    return SlackEventHandler(
        message_service=message_service,
        status_service=MagicMock(),
        adk_client=MagicMock(),
        authorization_service=None,
        bot_user_id="U_BOT",
    )


# ---------------------------------------------------------------------------
# SlackMessageService.get_image_content
# ---------------------------------------------------------------------------


class TestGetImageContent:
    """Unit tests for SlackMessageService.get_image_content."""

    def _files_info_payload(
        self,
        mime_type: str = "image/png",
        size: int = 1024,
        url: str = "https://files.slack.com/files-pri/T-F/image.png",
    ) -> dict:
        return {
            "ok": True,
            "file": {
                "id": "F123",
                "mimetype": mime_type,
                "size": size,
                "url_private_download": url,
            },
        }

    def test_returns_image_content_on_success(self) -> None:
        """Happy path: valid PNG image is downloaded and returned."""
        slack_client = _make_slack_client(
            files_info_response=self._files_info_payload()
        )
        service = _image_service(slack_client)

        # Configure the shared HTTP client mock
        mock_response = MagicMock()
        mock_response.content = SAMPLE_PNG_BYTES
        mock_response.raise_for_status = MagicMock()
        service._http_client.get.return_value = mock_response

        with patch("slack_app.services.message_service.settings") as mock_settings:
            mock_settings.SLACK_IMAGE_ALLOWED_MIME_TYPES = ALLOWED_MIMES
            mock_settings.SLACK_IMAGE_MAX_SIZE_BYTES = 5_242_880
            mock_settings.SLACK_IMAGE_COMPRESS_TARGET_BYTES = 700_000
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test-token"  # nosec

            result = service.get_image_content("F123")

        assert result is not None  # nosec
        assert result.mime_type == "image/png"  # nosec
        assert result.data_base64 == SAMPLE_PNG_B64  # nosec
        # Verify the shared client was used (not a newly created one)
        service._http_client.get.assert_called_once()
        call_kwargs = service._http_client.get.call_args
        assert "Authorization" in call_kwargs.kwargs.get("headers", {})  # nosec

    def test_rejects_disallowed_mime_type(self) -> None:
        """Files with non-image MIME types should be rejected without downloading."""
        slack_client = _make_slack_client(
            files_info_response=self._files_info_payload(mime_type="application/pdf")
        )
        service = _image_service(slack_client)

        with patch("slack_app.services.message_service.settings") as mock_settings:
            mock_settings.SLACK_IMAGE_ALLOWED_MIME_TYPES = ALLOWED_MIMES
            mock_settings.SLACK_IMAGE_MAX_SIZE_BYTES = 5_242_880

            result = service.get_image_content("F123")

        assert result is None  # nosec
        service._http_client.get.assert_not_called()

    def test_rejects_oversized_file(self) -> None:
        """Files exceeding the size limit should be rejected without downloading."""
        slack_client = _make_slack_client(
            files_info_response=self._files_info_payload(size=10_000_000)
        )
        service = _image_service(slack_client)

        with patch("slack_app.services.message_service.settings") as mock_settings:
            mock_settings.SLACK_IMAGE_ALLOWED_MIME_TYPES = ["image/png"]
            mock_settings.SLACK_IMAGE_MAX_SIZE_BYTES = 5_242_880

            result = service.get_image_content("F123")

        assert result is None  # nosec
        service._http_client.get.assert_not_called()

    def test_rejects_non_slack_url(self) -> None:
        """Download URLs not starting with https://files.slack.com/ are rejected."""
        slack_client = _make_slack_client(
            files_info_response=self._files_info_payload(
                url="https://evil.example.com/image.png"
            )
        )
        service = _image_service(slack_client)

        with patch("slack_app.services.message_service.settings") as mock_settings:
            mock_settings.SLACK_IMAGE_ALLOWED_MIME_TYPES = ["image/png"]
            mock_settings.SLACK_IMAGE_MAX_SIZE_BYTES = 5_242_880

            result = service.get_image_content("F123")

        assert result is None  # nosec
        service._http_client.get.assert_not_called()

    def test_returns_none_when_files_info_raises(self) -> None:
        """When the Slack API call fails, None is returned gracefully."""
        slack_client = MagicMock()
        slack_client.files_info.side_effect = Exception("Slack API error")
        service = _image_service(slack_client)

        result = service.get_image_content("F123")

        assert result is None  # nosec
        service._http_client.get.assert_not_called()


# ---------------------------------------------------------------------------
# SlackEventHandler._collect_candidate_file_objs  (no I/O)
# ---------------------------------------------------------------------------


class TestCollectCandidateFileObjs:
    """Tests for the metadata-only file collection helper."""

    def _handler(self) -> SlackEventHandler:
        service = _image_service(_make_slack_client())
        return _make_event_handler(service)

    def test_collects_files_from_event_top_level(self) -> None:
        """Files listed in event['files'] are collected."""
        handler = self._handler()
        event = {
            "files": [
                {"id": "F1", "mimetype": "image/png"},
                {"id": "F2", "mimetype": "image/jpeg"},
            ]
        }
        with patch("slack_app.handlers.event_handler.settings") as mock_settings:
            mock_settings.SLACK_IMAGE_ALLOWED_MIME_TYPES = ALLOWED_MIMES
            mock_settings.SLACK_IMAGE_MAX_COUNT = 5

            result = handler._collect_candidate_file_objs(event, [])

        assert [f["id"] for f in result] == ["F1", "F2"]  # nosec

    def test_collects_files_from_attachments(self) -> None:
        """Files nested inside attachment['files'] are also collected."""
        handler = self._handler()
        attachments = [{"files": [{"id": "FA1", "mimetype": "image/gif"}]}]

        with patch("slack_app.handlers.event_handler.settings") as mock_settings:
            mock_settings.SLACK_IMAGE_ALLOWED_MIME_TYPES = ALLOWED_MIMES
            mock_settings.SLACK_IMAGE_MAX_COUNT = 5

            result = handler._collect_candidate_file_objs({}, attachments)

        assert len(result) == 1  # nosec
        assert result[0]["id"] == "FA1"  # nosec

    def test_deduplicates_by_file_id(self) -> None:
        """A file that appears both in event['files'] and attachments is included once."""
        handler = self._handler()
        event = {"files": [{"id": "F_DUPE", "mimetype": "image/png"}]}
        attachments = [{"files": [{"id": "F_DUPE", "mimetype": "image/png"}]}]

        with patch("slack_app.handlers.event_handler.settings") as mock_settings:
            mock_settings.SLACK_IMAGE_ALLOWED_MIME_TYPES = ALLOWED_MIMES
            mock_settings.SLACK_IMAGE_MAX_COUNT = 5

            result = handler._collect_candidate_file_objs(event, attachments)

        assert len(result) == 1  # nosec

    def test_filters_disallowed_mime_types(self) -> None:
        """Files with disallowed MIME types are excluded before any download."""
        handler = self._handler()
        event = {
            "files": [
                {"id": "F_PDF", "mimetype": "application/pdf"},
                {"id": "F_PNG", "mimetype": "image/png"},
            ]
        }

        with patch("slack_app.handlers.event_handler.settings") as mock_settings:
            mock_settings.SLACK_IMAGE_ALLOWED_MIME_TYPES = ALLOWED_MIMES
            mock_settings.SLACK_IMAGE_MAX_COUNT = 5

            result = handler._collect_candidate_file_objs(event, [])

        assert len(result) == 1  # nosec
        assert result[0]["id"] == "F_PNG"  # nosec

    def test_caps_at_max_count(self) -> None:
        """No more than SLACK_IMAGE_MAX_COUNT files are returned."""
        handler = self._handler()
        event = {"files": [{"id": f"F{i}", "mimetype": "image/png"} for i in range(10)]}

        with patch("slack_app.handlers.event_handler.settings") as mock_settings:
            mock_settings.SLACK_IMAGE_ALLOWED_MIME_TYPES = ALLOWED_MIMES
            mock_settings.SLACK_IMAGE_MAX_COUNT = 3

            result = handler._collect_candidate_file_objs(event, [])

        assert len(result) == 3  # nosec


# ---------------------------------------------------------------------------
# SlackEventHandler._download_image_parts  (I/O mocked)
# ---------------------------------------------------------------------------


class TestDownloadImageParts:
    """Tests for the download helper that produces ADK inline_data parts."""

    def test_returns_inline_data_parts_for_valid_images(self) -> None:
        """Valid candidate files produce correctly shaped inline_data parts."""
        slack_client = _make_slack_client()
        service = _image_service(slack_client)
        # Mock get_image_content on the service directly
        service.get_image_content = MagicMock(  # type: ignore[method-assign]
            return_value=ImageContent(mime_type="image/png", data_base64=SAMPLE_PNG_B64)
        )
        handler = _make_event_handler(service)

        candidate_file_objs = [{"id": "F1", "mimetype": "image/png"}]
        result = handler._download_image_parts(candidate_file_objs)

        assert len(result) == 1  # nosec
        assert result[0] == {
            "inline_data": {"mime_type": "image/png", "data": SAMPLE_PNG_B64}
        }  # nosec

    def test_skips_files_where_download_fails(self) -> None:
        """If get_image_content returns None, that file is omitted from results."""
        slack_client = _make_slack_client()
        service = _image_service(slack_client)
        service.get_image_content = MagicMock(return_value=None)  # type: ignore[method-assign]
        handler = _make_event_handler(service)

        result = handler._download_image_parts(
            [{"id": "F_BAD", "mimetype": "image/png"}]
        )

        assert result == []  # nosec

    def test_returns_empty_list_for_empty_candidates(self) -> None:
        """An empty candidate list returns an empty parts list."""
        service = _image_service(_make_slack_client())
        handler = _make_event_handler(service)

        result = handler._download_image_parts([])

        assert result == []  # nosec

    def test_skips_objects_with_no_id(self) -> None:
        """File objects without an 'id' key are silently skipped."""
        service = _image_service(_make_slack_client())
        service.get_image_content = MagicMock()  # type: ignore[method-assign]
        handler = _make_event_handler(service)

        result = handler._download_image_parts([{"mimetype": "image/png"}])

        assert result == []  # nosec
        service.get_image_content.assert_not_called()


# ---------------------------------------------------------------------------
# ADKClient.run_agent_stream with message_parts
# ---------------------------------------------------------------------------


class TestADKClientMessageParts:
    """Unit tests for ADKClient.run_agent_stream multi-part payload construction."""

    def _make_client(self) -> ADKClient:
        return ADKClient(
            base_url="http://localhost:8000",
            app_name="slack_orchestrator",
            internal_service_token="test-internal-token",  # nosec B106
        )

    def _capture_payload(self, client: ADKClient, **kwargs) -> dict:
        """Call run_agent_stream and capture the JSON payload that would be sent."""
        captured: dict = {}

        class FakeResponse:
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *args):
                pass

            def raise_for_status(self_inner) -> None:
                pass

            def iter_lines(self_inner):
                return iter([])

        def fake_stream(method, url, json=None, **kw):  # noqa: ARG001
            captured.update(json or {})
            return FakeResponse()

        with patch.object(client._stream_client, "stream", side_effect=fake_stream):
            list(client.run_agent_stream("hello", "u1", "s1", **kwargs))
        return captured

    def test_default_single_text_part(self) -> None:
        """Without message_parts, only a single text part is sent."""
        client = self._make_client()
        payload = self._capture_payload(client)

        parts = payload["newMessage"]["parts"]
        assert len(parts) == 1  # nosec
        assert parts[0] == {"text": "hello"}  # nosec

    def test_message_parts_override_query(self) -> None:
        """When message_parts is supplied, it is used verbatim."""
        client = self._make_client()
        custom_parts = [
            {"text": "What is in this image?"},
            {"inline_data": {"mime_type": "image/png", "data": SAMPLE_PNG_B64}},
        ]
        payload = self._capture_payload(client, message_parts=custom_parts)

        parts = payload["newMessage"]["parts"]
        assert len(parts) == 2  # nosec
        assert parts[0] == {"text": "What is in this image?"}  # nosec
        assert parts[1]["inline_data"]["mime_type"] == "image/png"  # nosec
        assert parts[1]["inline_data"]["data"] == SAMPLE_PNG_B64  # nosec

    def test_empty_message_parts_falls_back_to_query(self) -> None:
        """An empty message_parts list falls back to a single text part."""
        client = self._make_client()
        payload = self._capture_payload(client, message_parts=[])

        parts = payload["newMessage"]["parts"]
        assert len(parts) == 1  # nosec
        assert parts[0] == {"text": "hello"}  # nosec


# ---------------------------------------------------------------------------
# ADK server inline_data base64 decoding (unit-level logic)
# ---------------------------------------------------------------------------


class TestADKServerInlineDataDecoding:
    """Verify that the server-side base64 → bytes decoding logic works correctly."""

    def test_base64_string_is_decoded_to_bytes(self) -> None:
        """A base64-encoded string in inline_data.data must be decoded to bytes."""
        from google.genai import types

        inline = {"mime_type": "image/png", "data": SAMPLE_PNG_B64}

        # Replicate the decoding logic from adk_server.py
        if isinstance(inline.get("data"), str):
            inline["data"] = base64.b64decode(inline["data"])

        blob = types.Blob(**inline)
        assert blob.data == SAMPLE_PNG_BYTES  # nosec
        assert blob.mime_type == "image/png"  # nosec

    def test_bytes_data_is_passed_through_unchanged(self) -> None:
        """If data is already bytes, it passes through without modification."""
        from google.genai import types

        inline = {"mime_type": "image/png", "data": SAMPLE_PNG_BYTES}

        if isinstance(inline.get("data"), str):
            inline["data"] = base64.b64decode(inline["data"])

        blob = types.Blob(**inline)
        assert blob.data == SAMPLE_PNG_BYTES  # nosec

    def test_malformed_base64_does_not_propagate_exception(self) -> None:
        """A corrupt base64 string must not crash the caller (skip-and-warn pattern)."""
        skipped = False
        inline = {"mime_type": "image/png", "data": "!!!not-valid-base64!!!"}

        try:
            if isinstance(inline.get("data"), str):
                try:
                    inline["data"] = base64.b64decode(inline["data"])
                except Exception:
                    skipped = True
                    # In the server this is a `continue`; here we just set a flag
        except Exception:  # noqa: BLE001 # nosec
            pass  # Should never reach here

        assert skipped, (
            "Malformed base64 should have been caught by the inner try/except"
        )  # nosec


# ---------------------------------------------------------------------------
# Bot-side image compression (regression: HTTP 413 from /run_sse when a user
# attaches an image — the raw base64 payload exceeded the ADK body limit)
# ---------------------------------------------------------------------------


def _real_noise_png_bytes(width: int = 1000, height: int = 1000) -> bytes:
    """Build a real PNG that exceeds the default compression target.

    Random noise compresses poorly, so a 1000x1000 RGB PNG lands at ~3 MB:
    under the 5 MB hard download cap but well over the 700 KB compression
    target — exactly the range that used to trigger the /run_sse 413.
    """
    import io
    import os

    from PIL import Image

    img = Image.frombytes("RGB", (width, height), os.urandom(width * height * 3))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestImageCompressionForAdkPayload:
    """Oversized images must be compressed before base64-inlining."""

    def test_small_images_pass_through_untouched(self) -> None:
        """Images under the target are returned as-is (mime preserved)."""
        from slack_app.services.message_service import _compress_image_for_adk_payload

        with patch("slack_app.services.message_service.settings") as mock_settings:
            mock_settings.SLACK_IMAGE_COMPRESS_TARGET_BYTES = 700_000

            result = _compress_image_for_adk_payload(
                SAMPLE_PNG_BYTES, "image/png", "F123"
            )

        assert result == (SAMPLE_PNG_BYTES, "image/png")  # nosec

    def test_oversized_image_is_compressed_to_jpeg(self) -> None:
        """A multi-MB PNG must come back under the target as JPEG."""
        from slack_app.services.message_service import _compress_image_for_adk_payload

        big_png = _real_noise_png_bytes()
        assert len(big_png) > 700_000  # nosec  # sanity: really over target

        with patch("slack_app.services.message_service.settings") as mock_settings:
            mock_settings.SLACK_IMAGE_COMPRESS_TARGET_BYTES = 700_000
            mock_settings.SLACK_IMAGE_COMPRESS_MAX_DIMENSION_PX = 1568

            result = _compress_image_for_adk_payload(big_png, "image/png", "F123")

        assert result is not None  # nosec
        compressed, mime = result
        assert mime == "image/jpeg"  # nosec
        assert len(compressed) <= 700_000  # nosec

    def test_compression_failure_discards_image(self) -> None:
        """If compression cannot reach the target, drop the image (return None)
        rather than letting the whole query fail with a 413."""
        from slack_app.services.message_service import _compress_image_for_adk_payload

        big_png = _real_noise_png_bytes()

        with (
            patch("slack_app.services.message_service.settings") as mock_settings,
            patch(
                "src.browser.image_compression.normalize_browser_screenshot",
                side_effect=ValueError("cannot compress"),
            ),
        ):
            mock_settings.SLACK_IMAGE_COMPRESS_TARGET_BYTES = 700_000
            mock_settings.SLACK_IMAGE_COMPRESS_MAX_DIMENSION_PX = 1568

            result = _compress_image_for_adk_payload(big_png, "image/png", "F123")

        assert result is None  # nosec

    def test_get_image_content_compresses_large_download(self) -> None:
        """End-to-end: a large downloaded image is compressed, not 413'd."""
        big_png = _real_noise_png_bytes()
        slack_client = _make_slack_client(
            files_info_response={
                "ok": True,
                "file": {
                    "id": "F123",
                    "mimetype": "image/png",
                    "size": len(big_png),
                    "url_private_download": "https://files.slack.com/files-pri/T-F/x.png",
                },
            }
        )
        service = _image_service(slack_client)
        mock_response = MagicMock()
        mock_response.content = big_png
        mock_response.raise_for_status = MagicMock()
        service._http_client.get.return_value = mock_response

        with patch("slack_app.services.message_service.settings") as mock_settings:
            mock_settings.SLACK_IMAGE_ALLOWED_MIME_TYPES = ALLOWED_MIMES
            mock_settings.SLACK_IMAGE_MAX_SIZE_BYTES = 5_242_880
            mock_settings.SLACK_IMAGE_COMPRESS_TARGET_BYTES = 700_000
            mock_settings.SLACK_IMAGE_COMPRESS_MAX_DIMENSION_PX = 1568
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test-token"  # nosec

            result = service.get_image_content("F123")

        assert result is not None  # nosec
        assert result.mime_type == "image/jpeg"  # nosec
        decoded = base64.b64decode(result.data_base64)
        assert len(decoded) <= 700_000  # nosec

    def test_get_image_content_keeps_small_download_as_is(self) -> None:
        """Small downloads keep their original bytes and MIME type."""
        slack_client = _make_slack_client(
            files_info_response={
                "ok": True,
                "file": {
                    "id": "F123",
                    "mimetype": "image/png",
                    "size": len(SAMPLE_PNG_BYTES),
                    "url_private_download": "https://files.slack.com/files-pri/T-F/x.png",
                },
            }
        )
        service = _image_service(slack_client)
        mock_response = MagicMock()
        mock_response.content = SAMPLE_PNG_BYTES
        mock_response.raise_for_status = MagicMock()
        service._http_client.get.return_value = mock_response

        with patch("slack_app.services.message_service.settings") as mock_settings:
            mock_settings.SLACK_IMAGE_ALLOWED_MIME_TYPES = ALLOWED_MIMES
            mock_settings.SLACK_IMAGE_MAX_SIZE_BYTES = 5_242_880
            mock_settings.SLACK_IMAGE_COMPRESS_TARGET_BYTES = 700_000
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test-token"  # nosec

            result = service.get_image_content("F123")

        assert result is not None  # nosec
        assert result.mime_type == "image/png"  # nosec
        assert result.data_base64 == SAMPLE_PNG_B64  # nosec
