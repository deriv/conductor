"""Detect labels whose target control is missing from the page HTML."""

from __future__ import annotations

from src.logging import get_logger

logger = get_logger(__name__)


def detect_broken_auth_labels_from_html(html: str) -> list[tuple[str, str]]:
    """Find ``label[for]`` targets that are missing from serialized HTML."""
    if not html:
        return []

    try:
        from bs4 import BeautifulSoup
    except ImportError:
        logger.warning("beautifulsoup4_not_installed_auth_health_skipped")
        return []

    soup = BeautifulSoup(html, "html.parser")
    ids_in_doc = {tag.get("id") for tag in soup.find_all(True) if tag.get("id")}

    broken: list[tuple[str, str]] = []
    for label in soup.find_all("label"):
        for_id = (label.get("for") or "").strip()
        if not for_id or for_id in ids_in_doc:
            continue
        text = label.get_text(" ", strip=True)
        broken.append((for_id, text))
    return broken


def format_auth_health_warning(
    broken_labels: list[tuple[str, str]],
    *,
    page_url: str = "",
) -> str:
    """Build a snapshot preamble when a label's control is not in the page."""
    if not broken_labels:
        return ""

    lines = [
        "[AUTH FORM — CONTROL NOT IN THE PAGE]",
        "A label points at a control that is not in the page yet.",
        "Open that control before typing.",
    ]
    if page_url:
        lines.append(f"Page: {page_url}")
    for for_id, label_text in broken_labels:
        lines.append(f'  - missing #{for_id} (label: "{label_text}")')
    return "\n".join(lines)
