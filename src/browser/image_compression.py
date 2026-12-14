"""Image compression utilities for preventing context overflow.

This module implements OpenClaw's image compression strategy to prevent
screenshots and images from consuming too much context window space.

Based on OpenClaw's normalizeBrowserScreenshot in src/browser/screenshot.ts
and resizeToJpeg in src/media/image-ops.ts.

Key features:
- Automatic resizing to max dimensions (2000px default)
- Progressive JPEG quality reduction (85, 75, 65, 55, 45, 35)
- Dimension grid (2000, 1800, 1600, 1400, 1200, 1000, 800px)
- Target file size enforcement (5MB default)
- Maintains aspect ratio
- Converts RGBA to RGB (white background)
"""

import base64
import io

from PIL import Image

from src.logging import get_logger

logger = get_logger(__name__)

# OpenClaw default constants (matching src/browser/screenshot.ts)
DEFAULT_BROWSER_SCREENSHOT_MAX_SIDE = 2000
DEFAULT_BROWSER_SCREENSHOT_MAX_BYTES = 5 * 1024 * 1024  # 5MB

# Aliases for backward compatibility
MAX_IMAGE_DIMENSION_PX = DEFAULT_BROWSER_SCREENSHOT_MAX_SIDE
MAX_IMAGE_BYTES = DEFAULT_BROWSER_SCREENSHOT_MAX_BYTES
IMAGE_CHAR_ESTIMATE = 8_000  # Approximate token cost per image


class ImageCompressionError(Exception):
    """Raised when image cannot be compressed to target size."""

    pass


def estimate_image_tokens(base64_data: str) -> int:
    """Estimate token count for a base64-encoded image.

    Args:
        base64_data: Base64-encoded image data

    Returns:
        Estimated token count

    """
    # Calculate approximate size in chars (base64 is ~4/3 of original)
    char_count = len(base64_data)
    # Use conservative estimate
    return IMAGE_CHAR_ESTIMATE + (char_count // 4)


def infer_mime_from_base64(base64_data: str) -> str | None:
    """Infer MIME type from base64 data signature.

    Args:
        base64_data: Base64-encoded image data

    Returns:
        Inferred MIME type or None

    """
    trimmed = base64_data.strip()
    if not trimmed:
        return None

    if trimmed.startswith("/9j/"):
        return "image/jpeg"
    elif trimmed.startswith("iVBOR"):
        return "image/png"
    elif trimmed.startswith("R0lGOD"):
        return "image/gif"
    elif trimmed.startswith("UklGR"):
        return "image/webp"

    return None


def normalize_browser_screenshot(
    buffer: bytes,
    max_side: int = DEFAULT_BROWSER_SCREENSHOT_MAX_SIDE,
    max_bytes: int = DEFAULT_BROWSER_SCREENSHOT_MAX_BYTES,
) -> tuple[bytes, str]:
    """Normalize browser screenshot matching OpenClaw implementation.

    Direct port of OpenClaw's normalizeBrowserScreenshot from
    src/browser/screenshot.ts.

    Progressive compression strategy:
    1. Check if already within limits
    2. Generate dimension grid from max_side down to 800px
    3. For each dimension, try quality levels (85, 75, 65, 55, 45, 35)
    4. Return first result that fits within max_bytes
    5. Track smallest result and throw error if none fit

    Args:
        buffer: Image bytes
        max_side: Maximum dimension (width or height)
        max_bytes: Maximum file size in bytes

    Returns:
        Tuple of (compressed_buffer, content_type)

    Raises:
        ImageCompressionError: If image cannot be compressed to target size

    """
    max_side = max(1, round(max_side))
    max_bytes = max(1, round(max_bytes))

    # Open image and get dimensions
    try:
        img = Image.open(io.BytesIO(buffer))
    except Exception as e:
        logger.error("failed_to_open_image", error=e)
        raise ImageCompressionError(f"Cannot open image: {e}") from e

    width, height = img.size
    max_dim = max(width, height)

    # Check if already within limits - but still need to convert to JPEG if not already
    if len(buffer) <= max_bytes and (
        max_dim == 0 or (width <= max_side and height <= max_side)
    ):
        # Check if already JPEG
        if buffer[:2] == b"\xff\xd8":
            return buffer, "image/jpeg"
        # Otherwise compress to JPEG with high quality
        buffer_out = io.BytesIO()
        if img.mode in ("RGBA", "LA", "P"):
            rgb_img = Image.new("RGB", img.size, (255, 255, 255))
            if img.mode == "P":
                img = img.convert("RGBA")
            if img.mode in ("RGBA", "LA"):
                rgb_img.paste(img, mask=img.split()[-1])
            else:
                rgb_img.paste(img)
            img = rgb_img
        img.save(buffer_out, format="JPEG", quality=95, optimize=True)
        return buffer_out.getvalue(), "image/jpeg"

    # Quality levels (matching OpenClaw)
    qualities = [85, 75, 65, 55, 45, 35]

    # Build dimension grid (matching OpenClaw's sideGrid logic)
    side_start = min(max_side, max_dim) if max_dim > 0 else max_side
    side_grid_raw = [side_start, 1800, 1600, 1400, 1200, 1000, 800]

    # Filter: keep only values <= max_side, remove duplicates, sort descending
    side_grid = sorted({v for v in side_grid_raw if 0 < v <= max_side}, reverse=True)

    smallest: tuple[bytes, int] | None = None

    for side in side_grid:
        # Calculate new dimensions maintaining aspect ratio
        if width > height:
            new_width = min(side, width)
            new_height = int(height * (new_width / width))
        else:
            new_height = min(side, height)
            new_width = int(width * (new_height / height))

        # Resize image using high-quality LANCZOS resampling
        resized = img.resize((new_width, new_height), Image.Resampling.LANCZOS)

        for quality in qualities:
            # Convert RGBA/LA/P to RGB (white background)
            if resized.mode in ("RGBA", "LA", "P"):
                rgb_img = Image.new("RGB", resized.size, (255, 255, 255))
                if resized.mode == "P":
                    resized = resized.convert("RGBA")
                if resized.mode in ("RGBA", "LA"):
                    rgb_img.paste(resized, mask=resized.split()[-1])
                else:
                    rgb_img.paste(resized)
                resized = rgb_img

            # Compress to JPEG
            buffer_out = io.BytesIO()
            resized.save(buffer_out, format="JPEG", quality=quality, optimize=True)
            out_bytes = buffer_out.getvalue()
            out_size = len(out_bytes)

            # Track smallest
            if smallest is None or out_size < smallest[1]:
                smallest = (out_bytes, out_size)

            # Return first that fits
            if out_size <= max_bytes:
                logger.info(
                    f"Screenshot compressed successfully: "
                    f"{len(buffer) / 1024:.1f}KB → {out_size / 1024:.1f}KB, "
                    f"{width}x{height} → {new_width}x{new_height}, "
                    f"quality={quality}"
                )
                return out_bytes, "image/jpeg"

    # Could not compress to target
    best = smallest[0] if smallest else buffer
    max_mb = max_bytes / (1024 * 1024)
    got_mb = len(best) / (1024 * 1024)
    raise ImageCompressionError(
        f"Browser screenshot could not be reduced below {max_mb:.0f}MB (got {got_mb:.2f}MB)"
    )


def resize_image_if_needed(
    base64_data: str,
    mime_type: str,
    max_dimension_px: int = MAX_IMAGE_DIMENSION_PX,
    max_bytes: int = MAX_IMAGE_BYTES,
    label: str | None = None,
) -> tuple[str, str, bool, int | None, int | None]:
    """Resize and compress image if it exceeds limits.

    Legacy interface that wraps normalize_browser_screenshot.

    This implements OpenClaw's progressive compression strategy:
    1. Try multiple dimension targets (2000, 1800, 1600, 1400, 1200, 1000, 800px)
    2. For each dimension, try quality levels (85, 75, 65, 55, 45, 35)
    3. Return first result that fits within max_bytes
    4. Throw error if unable to compress sufficiently

    Args:
        base64_data: Base64-encoded image data
        mime_type: Current MIME type
        max_dimension_px: Maximum dimension (width or height)
        max_bytes: Maximum file size in bytes
        label: Label for logging purposes

    Returns:
        Tuple of (base64_data, mime_type, resized, width, height)

    Raises:
        ImageCompressionError: If image cannot be compressed to target size

    """
    # Decode image
    image_bytes = base64.b64decode(base64_data)
    original_size = len(image_bytes)

    # Get original dimensions for logging
    try:
        img = Image.open(io.BytesIO(image_bytes))
        width, height = img.size
    except Exception as e:
        logger.error("failed_to_open_image", error=e)
        raise ImageCompressionError(f"Cannot open image: {e}") from e

    # Check if already within limits - but still normalize to JPEG
    if (
        original_size <= max_bytes
        and width <= max_dimension_px
        and height <= max_dimension_px
    ):
        # Still need to normalize through the function for format consistency
        compressed_bytes, content_type = normalize_browser_screenshot(
            image_bytes, max_side=max_dimension_px, max_bytes=max_bytes
        )
        compressed_img = Image.open(io.BytesIO(compressed_bytes))
        new_width, new_height = compressed_img.size
        result_base64 = base64.b64encode(compressed_bytes).decode("utf-8")
        return result_base64, content_type, False, new_width, new_height

    # Log compression attempt
    if label:
        logger.info(
            f"Compressing {label}: {original_size / 1024:.1f}KB, "
            f"{width}x{height} → max {max_dimension_px}px, {max_bytes / 1024:.1f}KB"
        )

    # Use normalize_browser_screenshot for compression
    compressed_bytes, content_type = normalize_browser_screenshot(
        image_bytes, max_side=max_dimension_px, max_bytes=max_bytes
    )

    # Get new dimensions
    compressed_img = Image.open(io.BytesIO(compressed_bytes))
    new_width, new_height = compressed_img.size

    # Encode back to base64
    result_base64 = base64.b64encode(compressed_bytes).decode("utf-8")

    return result_base64, content_type, True, new_width, new_height


def compress_screenshot_base64(
    base64_data: str,
    mime_type: str | None = None,
    label: str = "screenshot",
    max_dimension_px: int = MAX_IMAGE_DIMENSION_PX,
    max_bytes: int = MAX_IMAGE_BYTES,
) -> tuple[str, str]:
    """Compress a screenshot for inclusion in context.

    Args:
        base64_data: Base64-encoded screenshot data
        mime_type: MIME type (inferred if None)
        label: Label for logging
        max_dimension_px: Maximum dimension
        max_bytes: Maximum file size

    Returns:
        Tuple of (compressed_base64, mime_type)

    Raises:
        ImageCompressionError: If compression fails

    """
    # Infer MIME type if not provided
    if not mime_type:
        mime_type = infer_mime_from_base64(base64_data) or "image/png"

    # Resize if needed
    compressed_base64, final_mime, resized, width, height = resize_image_if_needed(
        base64_data=base64_data,
        mime_type=mime_type,
        max_dimension_px=max_dimension_px,
        max_bytes=max_bytes,
        label=label,
    )

    return compressed_base64, final_mime


def create_image_summary(
    base64_data: str,
    mime_type: str,
    extra_text: str | None = None,
) -> str:
    """Create a text summary of an image instead of embedding it.

    This helps avoid context overflow by returning metadata instead of
    the full image. The image is still available in tool result details
    for UI display.

    Args:
        base64_data: Base64-encoded image data
        mime_type: Image MIME type
        extra_text: Optional additional text to include

    Returns:
        Text summary string

    """
    # Calculate size
    image_size_bytes = len(base64_data) * 3 / 4  # base64 to bytes
    image_size_kb = image_size_bytes / 1024

    # Create summary
    summary = (
        f"📸 Screenshot captured successfully ({image_size_kb:.1f} KB, {mime_type})"
    )

    if extra_text:
        summary = f"{extra_text}\n\n{summary}"

    return summary
