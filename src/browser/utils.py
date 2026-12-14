"""Utility functions for browser tool."""

import re
import shutil
from pathlib import Path
from typing import Any, TypeVar

T = TypeVar("T")

# Top-level action names the model often invents; rewrite to ``act`` + ``kind``.
_ACT_KIND_ACTION_ALIASES = frozenset(
    {
        "click",
        "type",
        "scroll",
        "select",
        "evaluate",
        "back",
        "forward",
        "reload",
        "press",
        "wait",
        "fill",
        "hover",
        "drag",
    }
)

# These names have appeared in live agent calls.  They describe existing
# browser-tool capabilities but are not canonical action names, so accepting
# them here prevents an avoidable round trip ending in ``Unknown action``.
_ACTION_ALIASES: dict[str, tuple[str, str | None]] = {
    "list_tabs": ("tabs", None),
    "network_requests": ("network", None),
    "html": ("snapshot", "html_body"),
    "html_body": ("snapshot", "html_body"),
    "content": ("snapshot", "parsed"),
}


# Snapshot refs look like e12 / e5.f3 — not aria labels like: button "Orders" [collapsed]
_SNAPSHOT_REF_RE = re.compile(r"^[A-Za-z]*\d+(?:\.[A-Za-z]*\d+)*$")
_SIMPLE_SELECTOR_RE = re.compile(r"^[a-zA-Z][\w-]*(\s+[a-zA-Z][\w-]*)*$")
_TARGET_URL_ALIASES = (
    "url",
    "target_url",
    "href",
    "startUrl",
    "start_url",
    "pageUrl",
    "page_url",
)


def looks_like_snapshot_ref(ref: str) -> bool:
    """True if ``ref`` is a snapshot token (e.g. e12), not a role/name label."""
    s = ref.strip()
    if not s or any(ch in s for ch in (" ", '"', "'", "[", "]")):
        return False
    return bool(_SNAPSHOT_REF_RE.match(s))


def looks_like_css_selector(value: str) -> bool:
    """True if ``value`` looks like a CSS/Playwright selector, not an aria label."""
    s = value.strip()
    if not s or looks_like_snapshot_ref(s):
        return False
    if any(tok in s for tok in (":has-text", ":has(", ">>", "nth=", "text=")):
        return True
    if any(ch in s for ch in ("#", ".", ">", ",")):
        return True
    if "[" in s and "]" in s and '"' not in s:
        return True
    return bool(_SIMPLE_SELECTOR_RE.match(s))


def normalize_browser_tool_params(params: dict[str, Any]) -> dict[str, Any]:
    """Normalize common LLM arg mistakes before action dispatch.

    - ``url`` / ``startUrl`` / … → ``targetUrl`` (open / navigate)
    - top-level ``action=click|type|…`` → ``action=act`` + ``kind=…``
    - CSS-like ``ref`` → ``element`` when not a snapshot token
    """
    out = dict(params)

    if not out.get("targetUrl"):
        for alias in _TARGET_URL_ALIASES:
            raw = out.get(alias)
            if isinstance(raw, str) and raw.strip():
                out["targetUrl"] = raw.strip()
                break

    action = out.get("action")
    if isinstance(action, str):
        action_key = action.strip()
        action_alias = _ACTION_ALIASES.get(action_key)
        if action_alias:
            out["action"] = action_alias[0]
            if action_alias[1] and not out.get("snapshotMode"):
                out["snapshotMode"] = action_alias[1]
            action_key = action_alias[0]
        if action_key in _ACT_KIND_ACTION_ALIASES:
            out["action"] = "act"
            kind_present = bool(out.get("kind"))
            request = out.get("request")
            if isinstance(request, dict) and request.get("kind"):
                kind_present = True
            if not kind_present:
                out["kind"] = action_key

    ref = out.get("ref")
    if (
        isinstance(ref, str)
        and ref.strip()
        and not looks_like_snapshot_ref(ref)
        and looks_like_css_selector(ref)
    ):
        if not out.get("element"):
            out["element"] = ref.strip()
        out.pop("ref", None)

    return out


def read_string_param(
    params: dict[str, Any],
    key: str,
    required: bool = False,
    trim: bool = True,
    label: str | None = None,
    allow_empty: bool = False,
) -> str | None:
    """Read string parameter from params dict.

    Args:
        params: Parameters dictionary
        key: Parameter key
        required: Whether parameter is required
        trim: Whether to trim whitespace
        label: Label for error messages (defaults to key)
        allow_empty: Whether to allow empty strings

    Returns:
        String value or None

    Raises:
        ValueError: If required parameter is missing or empty

    """
    param_label = label or key
    raw = params.get(key)

    if not isinstance(raw, str):
        if required:
            raise ValueError(f"{param_label} required")
        return None

    value = raw.strip() if trim else raw

    if not value and not allow_empty:
        if required:
            raise ValueError(f"{param_label} required")
        return None

    return value


def read_number_param(
    params: dict[str, Any],
    key: str,
    required: bool = False,
    label: str | None = None,
    integer: bool = False,
) -> float | None:
    """Read number parameter from params dict.

    Args:
        params: Parameters dictionary
        key: Parameter key
        required: Whether parameter is required
        label: Label for error messages (defaults to key)
        integer: Whether to return integer value

    Returns:
        Number value or None

    Raises:
        ValueError: If required parameter is missing

    """
    param_label = label or key
    raw = params.get(key)
    value: float | None = None

    if isinstance(raw, int | float) and not isinstance(raw, bool):
        if isinstance(raw, float) and raw != raw:  # Check for NaN
            pass
        elif isinstance(raw, float) and (raw == float("inf") or raw == float("-inf")):
            pass
        else:
            value = float(raw)
    elif isinstance(raw, str):
        trimmed = raw.strip()
        if trimmed:
            try:
                parsed = float(trimmed)
                if (
                    parsed == parsed
                    and parsed != float("inf")
                    and parsed != float("-inf")
                ):  # Not NaN or Inf
                    value = parsed
            except ValueError:
                pass

    if value is None:
        if required:
            raise ValueError(f"{param_label} required")
        return None

    return int(value) if integer else value


def read_string_array_param(
    params: dict[str, Any],
    key: str,
    required: bool = False,
    label: str | None = None,
) -> list[str] | None:
    """Read string array parameter from params dict.

    Args:
        params: Parameters dictionary
        key: Parameter key
        required: Whether parameter is required
        label: Label for error messages (defaults to key)

    Returns:
        List of strings or None

    Raises:
        ValueError: If required parameter is missing or empty

    """
    param_label = label or key
    raw = params.get(key)

    if isinstance(raw, list):
        values = [entry.strip() for entry in raw if isinstance(entry, str)]
        values = [v for v in values if v]  # Filter empty strings

        if not values:
            if required:
                raise ValueError(f"{param_label} required")
            return None
        return values

    if isinstance(raw, str):
        value = raw.strip()
        if not value:
            if required:
                raise ValueError(f"{param_label} required")
            return None
        return [value]

    if required:
        raise ValueError(f"{param_label} required")
    return None


def read_boolean_param(
    params: dict[str, Any],
    key: str,
) -> bool | None:
    """Read boolean parameter from params dict.

    Args:
        params: Parameters dictionary
        key: Parameter key

    Returns:
        Boolean value or None

    """
    raw = params.get(key)
    if isinstance(raw, bool):
        return raw
    return None


def sanitize_filename(filename: str, max_length: int = 200) -> str:
    """Sanitize a filename to be safe for filesystem use.

    Args:
        filename: The desired filename
        max_length: Maximum filename length (default: 200)

    Returns:
        Sanitized filename safe for filesystem use

    Example:
        >>> sanitize_filename("Homepage | Example.com")
        "homepage-example-com"
        >>> sanitize_filename("User Profile (2024)")
        "user-profile-2024"

    """
    # Convert to lowercase
    safe_name = filename.lower()

    # Replace spaces and common separators with hyphens
    safe_name = re.sub(r"[\s_|/\\]+", "-", safe_name)

    # Remove characters that aren't alphanumeric, hyphens, or dots
    safe_name = re.sub(r"[^a-z0-9\-\.]", "", safe_name)

    # Replace multiple consecutive hyphens with single hyphen
    safe_name = re.sub(r"-+", "-", safe_name)

    # Remove leading/trailing hyphens and dots
    safe_name = safe_name.strip("-.")

    # If empty after sanitization, use default
    if not safe_name:
        safe_name = "screenshot"

    # Truncate if too long
    if len(safe_name) > max_length:
        safe_name = safe_name[:max_length].rstrip("-.")

    return safe_name


def rename_screenshot(
    original_path: str,
    new_name: str,
    keep_timestamp: bool = True,
    overwrite: bool = False,
) -> str:
    """Rename a screenshot file with a more descriptive name.

    Args:
        original_path: Path to the original screenshot file
        new_name: New descriptive name (without extension)
        keep_timestamp: Whether to keep timestamp prefix (default: True)
        overwrite: Whether to overwrite if target exists (default: False)

    Returns:
        Path to the renamed file

    Raises:
        FileNotFoundError: If original file doesn't exist
        FileExistsError: If target file exists and overwrite=False

    Example:
        >>> rename_screenshot(
        ...     "./browser-media/browser/1707645280000_a3b4c5d6.png",
        ...     "Homepage Example.com",
        ...     keep_timestamp=True,
        ... )
        "./browser-media/browser/1707645280000_homepage-example-com.png"

    """
    original = Path(original_path)

    # Verify original exists
    if not original.exists():
        raise FileNotFoundError(f"Screenshot not found: {original_path}")

    # Sanitize the new name
    safe_name = sanitize_filename(new_name)

    # Get extension from original
    extension = original.suffix

    # Build new filename
    if keep_timestamp:
        # Extract timestamp from original filename (format: timestamp_uuid.ext)
        original_stem = original.stem
        parts = original_stem.split("_", 1)
        if len(parts) == 2 and parts[0].isdigit():
            timestamp = parts[0]
            new_filename = f"{timestamp}_{safe_name}{extension}"
        else:
            # No timestamp found, just use the safe name
            new_filename = f"{safe_name}{extension}"
    else:
        new_filename = f"{safe_name}{extension}"

    # Build new path in same directory
    new_path = original.parent / new_filename

    # Check if target already exists
    if new_path.exists() and not overwrite:
        if new_path == original:
            # Same file, no need to rename
            return str(new_path)
        raise FileExistsError(
            f"Target file already exists: {new_path}\nUse overwrite=True to replace it."
        )

    # Rename the file
    shutil.move(str(original), str(new_path))

    return str(new_path)


def get_screenshot_info(screenshot_path: str) -> dict[str, Any]:
    """Get information about a screenshot file.

    Args:
        screenshot_path: Path to the screenshot file

    Returns:
        Dictionary with screenshot information

    Raises:
        FileNotFoundError: If screenshot doesn't exist

    Example:
        >>> info = get_screenshot_info(
        ...     "./browser-media/browser/1707645280000_a3b4c5d6.png"
        ... )
        >>> info["size_kb"]
        847.3

    """
    path = Path(screenshot_path)

    if not path.exists():
        raise FileNotFoundError(f"Screenshot not found: {screenshot_path}")

    stats = path.stat()

    return {
        "path": str(path),
        "filename": path.name,
        "directory": str(path.parent),
        "extension": path.suffix,
        "size_bytes": stats.st_size,
        "size_kb": round(stats.st_size / 1024, 2),
        "size_mb": round(stats.st_size / (1024 * 1024), 2),
        "created": stats.st_ctime,
        "modified": stats.st_mtime,
    }
