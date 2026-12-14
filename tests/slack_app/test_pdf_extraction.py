"""Tests for Slack PDF extraction, staging, and event-handler branching."""

from __future__ import annotations

import base64
from unittest.mock import MagicMock, patch

from slack_app.handlers.event_handler import (
    SlackEventHandler,
    _build_pdf_image_manifest_text,
)
from slack_app.services.message_service import (
    ImageContent,
    LargeFileReference,
    PdfContent,
    SlackMessageService,
    StagedImageRef,
)


def _make_slack_client(files_info_response: dict | None = None) -> MagicMock:
    client = MagicMock()
    if files_info_response is not None:
        client.files_info.return_value = files_info_response
    return client


def _pdf_service(slack_client: MagicMock) -> SlackMessageService:
    service = SlackMessageService(client=slack_client)
    service._http_client = MagicMock()
    return service


def _make_event_handler(message_service: SlackMessageService) -> SlackEventHandler:
    return SlackEventHandler(
        message_service=message_service,
        status_service=MagicMock(),
        adk_client=MagicMock(),
        authorization_service=None,
        bot_user_id="U_BOT",
    )


def _files_info_payload(
    *,
    size: int = 1024,
    url: str = "https://files.slack.com/files-pri/T-F/doc.pdf",
    name: str = "spec.pdf",
) -> dict:
    return {
        "ok": True,
        "file": {
            "id": "F123",
            "name": name,
            "mimetype": "application/pdf",
            "size": size,
            "url_private_download": url,
        },
    }


class TestGetPdfContentSizeCap:
    """Size reject path for get_pdf_content."""

    def test_rejects_oversized_pdf_without_download(self) -> None:
        slack_client = _make_slack_client(
            files_info_response=_files_info_payload(size=60_000_000)
        )
        service = _pdf_service(slack_client)

        with patch("slack_app.services.message_service.settings") as mock_settings:
            mock_settings.SLACK_PDF_MAX_SIZE_BYTES = 52_428_800
            result = service.get_pdf_content("F123")

        assert result is None  # nosec
        service._http_client.get.assert_not_called()


class TestGetPdfContentStaging:
    """Text and image staging thresholds."""

    def test_stages_large_text_and_clears_inline_text(self) -> None:
        slack_client = _make_slack_client(files_info_response=_files_info_payload())
        service = _pdf_service(slack_client)

        mock_response = MagicMock()
        mock_response.content = b"%PDF-1.4 fake"
        mock_response.raise_for_status = MagicMock()
        service._http_client.get.return_value = mock_response

        large_text = "x" * 60_000
        staged_ref = LargeFileReference(
            filename="spec.pdf.txt",
            object_path="ts/abc_spec.pdf.txt",
            file_size=60_000,
            mimetype="text/plain",
            total_lines=1,
        )

        with (
            patch("slack_app.services.message_service.settings") as mock_settings,
            patch(
                "slack_app.services.message_service.extract_pdf_content",
                return_value=(large_text, []),
            ),
            patch.object(
                service, "_stage_large_file", return_value=staged_ref
            ) as stage,
        ):
            mock_settings.SLACK_PDF_MAX_SIZE_BYTES = 52_428_800
            mock_settings.SLACK_LARGE_FILE_THRESHOLD_BYTES = 51_200
            mock_settings.SLACK_PDF_MAX_IMAGES = 10
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"  # nosec

            result = service.get_pdf_content("F123", thread_ts="123.456")

        assert result is not None  # nosec
        assert result.text == ""  # nosec
        assert result.text_ref is staged_ref  # nosec
        stage.assert_called_once()

    def test_small_text_stays_inline(self) -> None:
        slack_client = _make_slack_client(files_info_response=_files_info_payload())
        service = _pdf_service(slack_client)

        mock_response = MagicMock()
        mock_response.content = b"%PDF-1.4 fake"
        mock_response.raise_for_status = MagicMock()
        service._http_client.get.return_value = mock_response

        with (
            patch("slack_app.services.message_service.settings") as mock_settings,
            patch(
                "slack_app.services.message_service.extract_pdf_content",
                return_value=("hello world " * 20, []),
            ),
            patch.object(service, "_stage_large_file") as stage,
        ):
            mock_settings.SLACK_PDF_MAX_SIZE_BYTES = 52_428_800
            mock_settings.SLACK_LARGE_FILE_THRESHOLD_BYTES = 51_200
            mock_settings.SLACK_PDF_MAX_IMAGES = 10
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"  # nosec

            result = service.get_pdf_content("F123")

        assert result is not None  # nosec
        assert "hello world" in result.text  # nosec
        assert result.text_ref is None  # nosec
        assert result.images == []  # nosec
        stage.assert_not_called()

    def test_unconfigured_supabase_truncates_text_instead_of_inlining(self) -> None:
        """CORE_AUTOMATION_SUPABASE_API_KEY unset must never fall back to inlining the full text."""
        slack_client = _make_slack_client(files_info_response=_files_info_payload())
        service = _pdf_service(slack_client)

        mock_response = MagicMock()
        mock_response.content = b"%PDF-1.4 fake"
        mock_response.raise_for_status = MagicMock()
        service._http_client.get.return_value = mock_response

        large_text = "x" * 60_000

        with (
            patch("slack_app.services.message_service.settings") as mock_settings,
            patch(
                "slack_app.services.message_service.extract_pdf_content",
                return_value=(large_text, []),
            ),
            patch.object(service, "_stage_large_file") as stage,
        ):
            mock_settings.SLACK_PDF_MAX_SIZE_BYTES = 52_428_800
            mock_settings.SLACK_LARGE_FILE_THRESHOLD_BYTES = 51_200
            mock_settings.SLACK_PDF_MAX_IMAGES = 10
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"  # nosec
            mock_settings.CORE_AUTOMATION_SUPABASE_URL = "https://example.supabase.co"
            mock_settings.CORE_AUTOMATION_SUPABASE_API_KEY = None  # unconfigured

            result = service.get_pdf_content("F123", thread_ts="123.456")

        assert result is not None  # nosec
        stage.assert_not_called()  # never attempted — Supabase isn't configured
        assert result.text_ref is None  # nosec
        assert len(result.text.encode("utf-8")) <= 51_200 + 500  # nosec — truncated
        assert "TRUNCATED" in result.text  # nosec
        assert len(result.text) < len(large_text)  # nosec

    def test_staging_failure_truncates_instead_of_full_inline_fallback(self) -> None:
        """A staging exception must truncate, not inline the full 14 MB payload."""
        slack_client = _make_slack_client(files_info_response=_files_info_payload())
        service = _pdf_service(slack_client)

        mock_response = MagicMock()
        mock_response.content = b"%PDF-1.4 fake"
        mock_response.raise_for_status = MagicMock()
        service._http_client.get.return_value = mock_response

        large_text = "y" * 60_000

        with (
            patch("slack_app.services.message_service.settings") as mock_settings,
            patch(
                "slack_app.services.message_service.extract_pdf_content",
                return_value=(large_text, []),
            ),
            patch.object(service, "_stage_large_file", return_value=None) as stage,
        ):
            mock_settings.SLACK_PDF_MAX_SIZE_BYTES = 52_428_800
            mock_settings.SLACK_LARGE_FILE_THRESHOLD_BYTES = 51_200
            mock_settings.SLACK_PDF_MAX_IMAGES = 10
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"  # nosec
            mock_settings.CORE_AUTOMATION_SUPABASE_URL = "https://example.supabase.co"
            mock_settings.CORE_AUTOMATION_SUPABASE_API_KEY = "configured-key"  # nosec

            result = service.get_pdf_content("F123", thread_ts="123.456")

        assert result is not None  # nosec
        stage.assert_called_once()  # staging was attempted since it's configured
        assert result.text_ref is None  # nosec
        assert len(result.text.encode("utf-8")) <= 51_200 + 500  # nosec — truncated
        assert "TRUNCATED" in result.text  # nosec

    def test_unconfigured_supabase_drops_images_instead_of_erroring(self) -> None:
        """CORE_AUTOMATION_SUPABASE_API_KEY unset must drop overflow images, not try+fail each one."""
        slack_client = _make_slack_client(files_info_response=_files_info_payload())
        service = _pdf_service(slack_client)

        mock_response = MagicMock()
        mock_response.content = b"%PDF-1.4 fake"
        mock_response.raise_for_status = MagicMock()
        service._http_client.get.return_value = mock_response

        with (
            patch("slack_app.services.message_service.settings") as mock_settings,
            patch(
                "slack_app.services.message_service.extract_pdf_content",
                return_value=(
                    "",
                    [
                        ("image/png", b"png-bytes", f"page {i + 1} (rendered)")
                        for i in range(12)
                    ],
                ),
            ),
            patch("src.tools.slack_upload_storage.upload_slack_file") as upload,
        ):
            mock_settings.SLACK_PDF_MAX_SIZE_BYTES = 52_428_800
            mock_settings.SLACK_LARGE_FILE_THRESHOLD_BYTES = 51_200
            mock_settings.SLACK_PDF_MAX_IMAGES = 10
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"  # nosec
            mock_settings.CORE_AUTOMATION_SUPABASE_URL = ""
            mock_settings.CORE_AUTOMATION_SUPABASE_API_KEY = None  # unconfigured

            result = service.get_pdf_content("F123", thread_ts="1.0")

        assert result is not None  # nosec
        upload.assert_not_called()  # never attempted per-image — no log spam
        assert result.images == []  # nosec
        assert result.staged_images == []  # nosec — dropped, not stuck retrying

    def test_many_images_are_staged_not_dropped(self) -> None:
        slack_client = _make_slack_client(files_info_response=_files_info_payload())
        service = _pdf_service(slack_client)

        mock_response = MagicMock()
        mock_response.content = b"%PDF-1.4 fake"
        mock_response.raise_for_status = MagicMock()
        service._http_client.get.return_value = mock_response

        with (
            patch("slack_app.services.message_service.settings") as mock_settings,
            patch(
                "slack_app.services.message_service.extract_pdf_content",
                return_value=(
                    "",
                    [
                        ("image/png", b"png-bytes", f"page {i + 1} (rendered)")
                        for i in range(12)
                    ],
                ),
            ),
            patch(
                "src.tools.slack_upload_storage.make_object_path",
                side_effect=lambda ts, name: f"{ts}/{name}",
            ),
            patch(
                "src.tools.slack_upload_storage.upload_slack_file",
                side_effect=lambda **kw: kw["object_path"],
            ) as upload,
        ):
            mock_settings.SLACK_PDF_MAX_SIZE_BYTES = 52_428_800
            mock_settings.SLACK_LARGE_FILE_THRESHOLD_BYTES = 51_200
            mock_settings.SLACK_PDF_MAX_IMAGES = 10
            mock_settings.SLACK_PDF_IMAGE_STAGE_CONCURRENCY = 10
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"  # nosec

            result = service.get_pdf_content("F123", thread_ts="1.0")

        assert result is not None  # nosec
        assert result.images == []  # nosec
        assert len(result.staged_images) == 12  # nosec — none dropped
        assert upload.call_count == 12  # nosec
        # Staging runs concurrently (ThreadPoolExecutor), but results must be
        # reassembled in original page order, not completion order.
        assert [ref.object_path for ref in result.staged_images] == [
            f"1.0/spec.pdf_img{i}.png" for i in range(12)
        ]  # nosec

    def test_partial_staging_failure_keeps_successful_uploads(self) -> None:
        """One broken image must not take down uploads that already succeeded."""
        slack_client = _make_slack_client(files_info_response=_files_info_payload())
        service = _pdf_service(slack_client)

        mock_response = MagicMock()
        mock_response.content = b"%PDF-1.4 fake"
        mock_response.raise_for_status = MagicMock()
        service._http_client.get.return_value = mock_response

        def _upload_side_effect(*, object_path: str, **_kw) -> str:
            if "img3" in object_path:
                raise RuntimeError("simulated upload failure")
            return object_path

        with (
            patch("slack_app.services.message_service.settings") as mock_settings,
            patch(
                "slack_app.services.message_service.extract_pdf_content",
                return_value=(
                    "",
                    [
                        ("image/png", b"png-bytes", f"page {i + 1} (rendered)")
                        for i in range(12)
                    ],
                ),
            ),
            patch(
                "src.tools.slack_upload_storage.make_object_path",
                side_effect=lambda ts, name: f"{ts}/{name}",
            ),
            patch(
                "src.tools.slack_upload_storage.upload_slack_file",
                side_effect=_upload_side_effect,
            ),
        ):
            mock_settings.SLACK_PDF_MAX_SIZE_BYTES = 52_428_800
            mock_settings.SLACK_LARGE_FILE_THRESHOLD_BYTES = 51_200
            mock_settings.SLACK_PDF_MAX_IMAGES = 10
            mock_settings.SLACK_PDF_IMAGE_STAGE_CONCURRENCY = 10
            mock_settings.SLACK_BOT_TOKEN = "xoxb-test"  # nosec

            result = service.get_pdf_content("F123", thread_ts="1.0")

        assert result is not None  # nosec
        # Exactly the failed image is missing; every other upload still lands.
        assert len(result.staged_images) == 11  # nosec
        assert all("img3" not in ref.object_path for ref in result.staged_images)  # nosec


class TestDownloadPdfParts:
    """Event-handler branching for inline vs staged PDF content."""

    def test_inline_text_and_images(self) -> None:
        service = _pdf_service(_make_slack_client())
        png_b64 = base64.b64encode(b"png").decode("ascii")
        service.get_pdf_content = MagicMock(  # type: ignore[method-assign]
            return_value=PdfContent(
                filename="a.pdf",
                text="body",
                images=[ImageContent(mime_type="image/png", data_base64=png_b64)],
            )
        )
        handler = _make_event_handler(service)

        text_parts, image_parts = handler._download_pdf_parts(
            [{"id": "F1"}], thread_ts="1.2"
        )

        assert text_parts == [{"text": "[File: a.pdf]\nbody"}]  # nosec
        assert image_parts[0]["inline_data"]["data"] == png_b64  # nosec
        service.get_pdf_content.assert_called_once_with("F1", thread_ts="1.2")

    def test_staged_text_and_image_manifest(self) -> None:
        service = _pdf_service(_make_slack_client())
        text_ref = LargeFileReference(
            filename="a.pdf.txt",
            object_path="ts/a.pdf.txt",
            file_size=100_000,
            mimetype="text/plain",
            total_lines=10,
        )
        staged = [
            StagedImageRef(
                object_path="ts/a_img0.png",
                mime_type="image/png",
                description="page 1 (rendered, sparse text / scanned)",
            )
        ]
        service.get_pdf_content = MagicMock(  # type: ignore[method-assign]
            return_value=PdfContent(
                filename="a.pdf",
                text="",
                text_ref=text_ref,
                staged_images=staged,
            )
        )
        handler = _make_event_handler(service)

        text_parts, image_parts = handler._download_pdf_parts([{"id": "F1"}])

        assert len(text_parts) == 2  # nosec
        assert "Large File: a.pdf.txt" in text_parts[0]["text"]  # nosec
        assert "read_staged_file" in text_parts[0]["text"]  # nosec
        assert "PDF Images: a.pdf" in text_parts[1]["text"]  # nosec
        assert "get_pdf_image" in text_parts[1]["text"]  # nosec
        assert "ts/a_img0.png" in text_parts[1]["text"]  # nosec
        assert image_parts == []  # nosec


class TestPdfImageManifestText:
    def test_lists_object_paths(self) -> None:
        text = _build_pdf_image_manifest_text(
            "report.pdf",
            [
                StagedImageRef(
                    object_path="t/img0.png",
                    mime_type="image/png",
                    description="page 1 (embedded image)",
                )
            ],
        )
        assert "report.pdf" in text  # nosec
        assert 'object_path="t/img0.png"' in text  # nosec
        assert "get_pdf_image" in text  # nosec
