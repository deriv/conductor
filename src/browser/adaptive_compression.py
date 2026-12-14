"""Adaptive compression based on context availability.

This module implements context-aware image compression that adjusts
compression aggressiveness based on remaining context window space.

Key features:
- Dynamic quality adjustment based on context usage
- Screenshot count tracking
- Three compression tiers (standard, moderate, aggressive)
"""

from src.logging import get_logger

from .image_compression import (
    DEFAULT_BROWSER_SCREENSHOT_MAX_BYTES,
    normalize_browser_screenshot,
)

logger = get_logger(__name__)


class CompressionTier:
    """Compression tier definitions."""

    # Standard tier - high quality (for low context usage)
    STANDARD = {
        "max_side": 2000,
        "max_bytes": DEFAULT_BROWSER_SCREENSHOT_MAX_BYTES,
        "name": "standard",
    }

    # Moderate tier - balanced (for medium context usage)
    MODERATE = {
        "max_side": 1600,
        "max_bytes": int(DEFAULT_BROWSER_SCREENSHOT_MAX_BYTES * 0.6),  # 3MB
        "name": "moderate",
    }

    # Aggressive tier - maximum compression (for high context usage)
    AGGRESSIVE = {
        "max_side": 1200,
        "max_bytes": int(DEFAULT_BROWSER_SCREENSHOT_MAX_BYTES * 0.4),  # 2MB
        "name": "aggressive",
    }


def calculate_context_usage(context_remaining: int, context_limit: int) -> float:
    """Calculate context usage as a ratio (0.0 to 1.0).

    Args:
        context_remaining: Remaining tokens in context window
        context_limit: Total context window size

    Returns:
        Usage ratio (0.0 = empty, 1.0 = full)

    """
    if context_limit <= 0:
        return 1.0

    usage = 1.0 - (context_remaining / context_limit)
    return max(0.0, min(1.0, usage))  # Clamp to [0, 1]


def select_compression_tier(
    context_usage: float,
    screenshot_count: int = 0,
    force_tier: str | None = None,
) -> dict:
    """Select appropriate compression tier based on context state.

    Args:
        context_usage: Context usage ratio (0.0 to 1.0)
        screenshot_count: Number of screenshots already in context
        force_tier: Force specific tier ("standard", "moderate", "aggressive")

    Returns:
        Compression tier configuration dict

    """
    if force_tier:
        tiers = {
            "standard": CompressionTier.STANDARD,
            "moderate": CompressionTier.MODERATE,
            "aggressive": CompressionTier.AGGRESSIVE,
        }
        return tiers.get(force_tier, CompressionTier.STANDARD)

    # Aggressive compression triggers
    if context_usage > 0.85 or screenshot_count > 8:
        return CompressionTier.AGGRESSIVE

    # Moderate compression triggers
    if context_usage > 0.65 or screenshot_count > 4:
        return CompressionTier.MODERATE

    # Standard compression (default)
    return CompressionTier.STANDARD


def adaptive_compress(
    image_bytes: bytes,
    context_remaining: int,
    context_limit: int,
    screenshot_count: int = 0,
    force_tier: str | None = None,
) -> tuple[bytes, str, str]:
    """Compress image with adaptive strategy based on context state.

    Automatically adjusts compression aggressiveness based on:
    - Remaining context window space
    - Number of screenshots already in context
    - Manual tier override (optional)

    Args:
        image_bytes: Raw image bytes to compress
        context_remaining: Remaining tokens in context window
        context_limit: Total context window size in tokens
        screenshot_count: Number of screenshots already in context
        force_tier: Force specific tier ("standard", "moderate", "aggressive")

    Returns:
        Tuple of (compressed_bytes, content_type, tier_name)

    Example:
        >>> compressed, mime, tier = adaptive_compress(
        ...     image_bytes,
        ...     context_remaining=50000,
        ...     context_limit=200000,
        ...     screenshot_count=2,
        ... )
        >>> print(f"Used {tier} compression: {len(compressed)} bytes")
        Used moderate compression: 2500000 bytes

    """
    # Calculate context usage
    usage = calculate_context_usage(context_remaining, context_limit)

    # Select appropriate tier
    tier = select_compression_tier(usage, screenshot_count, force_tier)

    # Log decision
    logger.info(
        f"Adaptive compression: context={usage:.1%}, "
        f"screenshots={screenshot_count}, tier={tier['name']}"
    )

    # Apply compression with tier settings
    compressed_bytes, content_type = normalize_browser_screenshot(
        image_bytes,
        max_side=tier["max_side"],
        max_bytes=tier["max_bytes"],
    )

    return compressed_bytes, content_type, tier["name"]


def estimate_screenshot_capacity(
    context_remaining: int,
    average_screenshot_tokens: int = 8000,
    reserve_tokens: int = 10000,
) -> int:
    """Estimate how many more screenshots can fit in context.

    Args:
        context_remaining: Remaining tokens in context window
        average_screenshot_tokens: Average tokens per screenshot (default: 8000)
        reserve_tokens: Tokens to reserve for responses (default: 10000)

    Returns:
        Estimated number of screenshots that can fit

    """
    available = max(0, context_remaining - reserve_tokens)
    capacity = available // average_screenshot_tokens
    return max(0, capacity)


def should_use_aggressive_compression(
    context_remaining: int,
    context_limit: int,
    screenshot_count: int = 0,
) -> bool:
    """Check if aggressive compression should be used.

    Args:
        context_remaining: Remaining tokens in context window
        context_limit: Total context window size
        screenshot_count: Number of screenshots already in context

    Returns:
        True if aggressive compression is recommended

    """
    usage = calculate_context_usage(context_remaining, context_limit)
    tier = select_compression_tier(usage, screenshot_count)
    return tier["name"] == "aggressive"


def get_compression_recommendations(
    context_remaining: int,
    context_limit: int,
    screenshot_count: int = 0,
) -> dict:
    """Get compression recommendations and context analysis.

    Args:
        context_remaining: Remaining tokens in context window
        context_limit: Total context window size
        screenshot_count: Number of screenshots already in context

    Returns:
        Dict with recommendations and analysis

    Example:
        >>> info = get_compression_recommendations(50000, 200000, 3)
        >>> print(info["tier"])
        moderate
        >>> print(info["capacity"])
        5

    """
    usage = calculate_context_usage(context_remaining, context_limit)
    tier = select_compression_tier(usage, screenshot_count)
    capacity = estimate_screenshot_capacity(context_remaining)

    return {
        "context_usage": usage,
        "context_remaining": context_remaining,
        "context_limit": context_limit,
        "screenshot_count": screenshot_count,
        "tier": tier["name"],
        "tier_max_side": tier["max_side"],
        "tier_max_bytes": tier["max_bytes"],
        "estimated_capacity": capacity,
        "recommendations": _generate_recommendations(usage, screenshot_count, capacity),
    }


def _generate_recommendations(
    usage: float, screenshot_count: int, capacity: int
) -> list[str]:
    """Generate user-friendly recommendations."""
    recs = []

    if usage > 0.9:
        recs.append("⚠️ Context nearly full - consider starting a new conversation")
    elif usage > 0.7:
        recs.append("⚠️ Context usage high - minimize screenshot usage")

    if screenshot_count > 5:
        recs.append("📸 Many screenshots in context - consider text summaries")

    if capacity < 2:
        recs.append(f"🔴 Low capacity - only ~{capacity} screenshot(s) remaining")
    elif capacity < 5:
        recs.append(f"🟡 Moderate capacity - ~{capacity} screenshot(s) remaining")

    if not recs:
        recs.append("✅ Context healthy - standard compression active")

    return recs
