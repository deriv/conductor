"""Exercise real PDF parsing, image extraction, and rendering without mocks."""

from __future__ import annotations

import io
import zlib
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image

from slack_app.services.pdf_extraction import extract_pdf_content


def make_pdf(
    texts: list[str], *, image: bool = False, paths: int = 0, jpeg: bool = False
) -> bytes:
    """Build a small valid PDF with text, shared raster data, and vector paths."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    image_ref = None
    if image:
        pixels = zlib.compress(bytes([220, 30, 50]) * 200 * 200)
        image_filter = b"FlateDecode"
        if jpeg:
            with (
                Image.new("RGB", (200, 200), (220, 30, 50)) as raster,
                io.BytesIO() as output,
            ):
                raster.save(output, format="JPEG")
                pixels = output.getvalue()
            image_filter = b"DCTDecode"
        objects.append(
            b"<< /Type /XObject /Subtype /Image /Width 200 /Height 200 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /"
            + image_filter
            + b" /Length "
            + str(len(pixels)).encode()
            + b" >>\nstream\n"
            + pixels
            + b"\nendstream"
        )
        image_ref = len(objects)
    page_refs = []
    for text in texts:
        commands = [b"BT /F1 12 Tf 32 730 Td"]
        for offset in range(0, len(text), 60):
            line = (
                text[offset : offset + 60]
                .replace("\\", "\\\\")
                .replace("(", "\\(")
                .replace(")", "\\)")
            )
            commands.append(f"({line}) Tj 0 -16 Td".encode())
        commands.append(b"ET")
        if image_ref:
            commands.append(b"q 200 0 0 200 32 100 cm /Im1 Do Q")
        for index in range(paths):
            commands.append(f"{index + 30} 50 m {index + 30} 90 l S".encode())
        stream = b"\n".join(commands)
        stream_ref = len(objects) + 1
        objects.append(
            b"<< /Length "
            + str(len(stream)).encode()
            + b" >>\nstream\n"
            + stream
            + b"\nendstream"
        )
        resources = "/Font << /F1 3 0 R >>"
        if image_ref:
            resources += f" /XObject << /Im1 {image_ref} 0 R >>"
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << {resources} >> /Contents {stream_ref} 0 R >>".encode()
        )
        page_refs.append(len(objects))
    kids = " ".join(f"{ref} 0 R" for ref in page_refs)
    objects[1] = f"<< /Type /Pages /Count {len(page_refs)} /Kids [{kids}] >>".encode()
    result = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(result))
        result.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(result)
    result.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        result.extend(f"{offset:010d} 00000 n \n".encode())
    result.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(result)


def test_text_order_and_dense_pages_do_not_render() -> None:
    text, images = extract_pdf_content(
        make_pdf(["First page " * 12, "Second page " * 12])
    )
    assert text.index("First page") < text.index("Second page")
    assert "\n\n---\n\n" in text
    assert images == []


def test_sparse_page_renders_a_real_png() -> None:
    text, images = extract_pdf_content(make_pdf(["Scan"]))
    assert text == "Scan"
    assert len(images) == 1
    with Image.open(io.BytesIO(images[0][1])) as image:
        assert image.format == "PNG"
        assert image.size == (612, 792)


def test_shared_embedded_image_is_extracted_once() -> None:
    _, images = extract_pdf_content(make_pdf(["Text " * 30] * 2, image=True))
    assert len(images) == 1
    assert "embedded image" in images[0][2]
    with Image.open(io.BytesIO(images[0][1])) as image:
        assert image.size == (200, 200)
        assert image.convert("RGB").getpixel((50, 50)) == (220, 30, 50)


def test_vector_chart_is_rendered_despite_dense_text() -> None:
    _, images = extract_pdf_content(make_pdf(["Text " * 30], paths=51))
    assert len(images) == 1
    assert "vector-heavy" in images[0][2]


def test_embedded_jpeg_remains_compact_jpeg() -> None:
    _, images = extract_pdf_content(make_pdf(["Text " * 30], image=True, jpeg=True))
    assert len(images) == 1
    assert images[0][0] == "image/jpeg"
    assert images[0][1].startswith(b"\xff\xd8")
    with Image.open(io.BytesIO(images[0][1])) as image:
        assert image.size == (200, 200)


def test_native_extraction_is_safe_for_concurrent_slack_uploads() -> None:
    data = make_pdf(["Concurrent extraction"])
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(extract_pdf_content, [data] * 8))
    assert all(
        text == "Concurrent extraction" and len(images) == 1 for text, images in results
    )


def test_invalid_pdf_is_rejected() -> None:
    with pytest.raises(Exception, match="(?i)(pdf|document|data)"):
        extract_pdf_content(b"not a PDF")
