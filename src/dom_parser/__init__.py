"""DOM parser pipeline — extract readable content from raw HTML.

The pipeline sanitises HTML (hidden-element removal), runs Mozilla
Readability for article extraction, and falls back to a regex-based
HTML-to-Markdown converter.  A final pass strips invisible Unicode
characters to guard against prompt injection.

Typical usage::

    from src.dom_parser import extract_readable_content

    markdown = extract_readable_content(raw_html, url=page_url)
"""

from .utils import (
    ExtractMode,
    extract_page_tree,
    extract_readable_content,
    html_to_markdown,
    markdown_to_text,
)
from .visibility import sanitize_html, strip_hidden_elements, strip_invisible_unicode

__all__ = [
    "extract_page_tree",
    "extract_readable_content",
    "html_to_markdown",
    "markdown_to_text",
    "sanitize_html",
    "strip_hidden_elements",
    "strip_invisible_unicode",
    "ExtractMode",
]
