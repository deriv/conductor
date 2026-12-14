"""Extract PDF text and visuals using permissively licensed PDFium.

PDFium is not thread-safe, including when separate documents are involved.
Serialize native calls; uploads can still run concurrently after extraction.
"""

from __future__ import annotations

import hashlib
import io
import threading

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from src.logging import get_logger

logger = get_logger(__name__)
_PDFIUM_LOCK = threading.Lock()
_MIN_IMAGE_SIZE_PX = 150
_TEXT_DENSITY_THRESHOLD = 100
_VECTOR_DRAWING_THRESHOLD = 50


def _png_bytes(image) -> bytes:
    with io.BytesIO() as output:
        image.save(output, format="PNG")
        return output.getvalue()


def extract_pdf_content(raw_bytes: bytes) -> tuple[str, list[tuple[str, bytes, str]]]:
    """Return all page text, embedded images, and sparse/vector page renders."""
    page_texts: list[str] = []
    images: list[tuple[str, bytes, str]] = []
    renders: list[tuple[str, bytes, str]] = []
    seen_images: set[bytes] = set()
    with _PDFIUM_LOCK, pdfium.PdfDocument(raw_bytes) as document:
        for index in range(len(document)):
            page = document[index]
            try:
                text_page = page.get_textpage()
                try:
                    text = text_page.get_text_bounded().strip()
                finally:
                    text_page.close()
                if text:
                    page_texts.append(text)
                paths = 0
                for obj in page.get_objects():
                    if obj.type == pdfium_c.FPDF_PAGEOBJ_PATH:
                        paths += 1
                    if obj.type != pdfium_c.FPDF_PAGEOBJ_IMAGE:
                        continue
                    bitmap = None
                    try:
                        width, height = obj.get_px_size()
                        if min(width, height) < _MIN_IMAGE_SIZE_PX:
                            continue
                        # Preserve JPEG streams rather than expanding compact
                        # photographs into much larger inline PNG payloads.
                        data = b""
                        mime = "image/png"
                        if "DCTDecode" in obj.get_filters():
                            candidate = bytes(obj.get_data(decode_simple=True))
                            if candidate.startswith(b"\xff\xd8"):
                                data, mime = candidate, "image/jpeg"
                        if not data:
                            bitmap = obj.get_bitmap(render=True)
                            with bitmap.to_pil() as image:
                                data = _png_bytes(image)
                        digest = hashlib.sha256(data).digest()
                        if digest not in seen_images:
                            seen_images.add(digest)
                            images.append(
                                (
                                    mime,
                                    data,
                                    f"page {index + 1} (embedded image)",
                                )
                            )
                    except Exception as exc:
                        logger.warning(
                            "Failed to extract image on PDF page %d: %s", index + 1, exc
                        )
                    finally:
                        if bitmap is not None:
                            bitmap.close()
                sparse = len(text) < _TEXT_DENSITY_THRESHOLD
                if sparse or paths > _VECTOR_DRAWING_THRESHOLD:
                    bitmap = None
                    try:
                        bitmap = page.render(scale=1)
                        with bitmap.to_pil() as image:
                            data = _png_bytes(image)
                        reason = (
                            "sparse text / scanned"
                            if sparse
                            else "vector-heavy / chart"
                        )
                        renders.append(
                            (
                                "image/png",
                                data,
                                f"page {index + 1} (rendered, {reason})",
                            )
                        )
                    except Exception as exc:
                        logger.warning(
                            "Failed to render PDF page %d: %s", index + 1, exc
                        )
                    finally:
                        if bitmap is not None:
                            bitmap.close()
            finally:
                page.close()
    return "\n\n---\n\n".join(page_texts), images + renders
