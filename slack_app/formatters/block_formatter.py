"""Block Kit formatter for Slack messages."""

import re
from typing import Any

import httpx

from src.logging import get_logger

from .markdown import format_text_for_slack
from .tables import convert_markdown_table_to_slack_table_block

logger = get_logger(__name__)


# Shared with SlackStreamingSession so stream markdown stripping cannot drift
# from the BlockFormatter table splitter.
MARKDOWN_TABLE_PATTERN = (
    r"((?:(?:^|\n)\|.+?\|\s*\n\|[-:| ]+\|\s*\n(?:\|.+?\|\s*(?:\n|$))+))"
)
MARKDOWN_TABLE_RE = re.compile(MARKDOWN_TABLE_PATTERN)


class BlockFormatter:
    """Formats text into Slack Block Kit blocks with support for markdown, tables, and images."""

    # Slack API limits
    MAX_TEXT_LENGTH = 3000
    MAX_BLOCKS = 50
    TABLE_PATTERN = MARKDOWN_TABLE_PATTERN

    def __init__(self) -> None:
        """Initialize the BlockFormatter."""
        pass

    def is_valid_image_url(self, url: str) -> bool:
        """Check if a URL is a valid, publicly accessible image.

        Uses a HEAD request for efficiency.

        Args:
            url: The URL to validate

        Returns:
            True if the URL points to a valid image, False otherwise

        """
        try:
            # Prevent trying to access localhost or private IP ranges
            if "localhost" in url or "127.0.0.1" in url:
                return False

            with httpx.Client(timeout=5.0, follow_redirects=True) as client:
                response = client.head(url)
                response.raise_for_status()
                content_type = response.headers.get("content-type", "").lower()
                if content_type.startswith("image/"):
                    return True
        except Exception as e:
            logger.warning("image_url_validation_failed_for", url=url, error=e)
            return False
        return False

    def _handle_image_section(self, section: str, blocks: list) -> bool:
        """Handle a section that might contain an image.

        Args:
            section: The text section to check for images
            blocks: The list of blocks to append to if an image is found

        Returns:
            True if an image was handled, False otherwise

        """
        # Check for Markdown images
        image_match = re.search(r"!\[([^\]]*)\]\(([^)]+)\)", section)
        if image_match:
            image_url = image_match.group(2)
            alt_text = image_match.group(1) or "Image"
            if self.is_valid_image_url(image_url):
                blocks.append(
                    {
                        "type": "image",
                        "title": {
                            "type": "plain_text",
                            "text": alt_text,
                            "emoji": True,
                        },
                        "image_url": image_url,
                        "alt_text": alt_text,
                    }
                )
            else:
                blocks.append(
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": f"<{image_url}|{alt_text or 'Click to view image'}>",
                        },
                    }
                )
            return True

        # Check for plain image URLs
        url_match = re.search(
            r"^(https?://\S+\.(?:jpg|jpeg|png|gif|webp))$",
            section.strip(),
            re.IGNORECASE,
        )
        if url_match:
            image_url = url_match.group(1)
            if self.is_valid_image_url(image_url):
                blocks.append(
                    {
                        "type": "image",
                        "title": {"type": "plain_text", "text": "Image", "emoji": True},
                        "image_url": image_url,
                        "alt_text": "Image",
                    }
                )
            else:
                blocks.append(
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": f"<{image_url}|Click to view image>",
                        },
                    }
                )
            return True

        return False

    def _handle_text_section(self, section: str, blocks: list) -> None:
        """Handle a regular text section.

        Args:
            section: The text section to format
            blocks: The list of blocks to append to

        """
        formatted_section = format_text_for_slack(section)
        if len(formatted_section) > self.MAX_TEXT_LENGTH:
            # Split long text into chunks
            chunks = re.split(r"([.!?]\s+|\n)", formatted_section)
            current_chunk = ""
            for chunk in chunks:
                if len(current_chunk) + len(chunk) > self.MAX_TEXT_LENGTH:
                    if current_chunk:
                        blocks.append(
                            {
                                "type": "section",
                                "text": {
                                    "type": "mrkdwn",
                                    "text": current_chunk.strip(),
                                },
                            }
                        )
                    current_chunk = chunk
                else:
                    current_chunk += chunk
            if current_chunk:
                blocks.append(
                    {
                        "type": "section",
                        "text": {"type": "mrkdwn", "text": current_chunk.strip()},
                    }
                )
        else:
            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": formatted_section},
                }
            )

    def create_blocks_from_text(self, text: str) -> list[dict[str, Any]]:
        """Parse text and create Block Kit blocks.

        Args:
            text: The text to convert to blocks

        Returns:
            List of Block Kit blocks

        """
        blocks = []

        # Step 1: Extract code blocks first to protect them from splitting
        code_block_pattern = r"(```[\s\S]+?```)"
        code_blocks = {}
        code_counter = 0

        def replace_code_block(match: re.Match) -> str:
            nonlocal code_counter
            placeholder = f"__CODE_BLOCK_{code_counter}__"
            code_blocks[placeholder] = match.group(0)
            code_counter += 1
            return placeholder

        # Replace code blocks with placeholders
        text_with_placeholders = re.sub(code_block_pattern, replace_code_block, text)

        # Step 2: Extract tables
        text_parts = re.split(MARKDOWN_TABLE_PATTERN, text_with_placeholders)

        for text_part in text_parts:
            if not text_part.strip():
                continue

            if re.match(r"^\s*\|", text_part):
                if table_blocks := convert_markdown_table_to_slack_table_block(
                    text_part
                ):
                    blocks.extend(table_blocks)
                    continue

            # Step 3: Split by double newlines, but keep code block sections intact
            text_with_markers = re.sub(
                r"\n\s*([-*]{3,})\s*\n", "\n\n<HR_DIVIDER>\n\n", text_part
            )

            # Split by double newlines, but merge sections that contain code block placeholders
            raw_sections = re.split(r"(?:\r\n|\n){2,}", text_with_markers)

            # Merge sections that contain code block placeholders to keep them together
            merged_sections = []
            current_merged = ""

            for raw_section in raw_sections:
                if not raw_section.strip():
                    continue

                # Check if this section is a horizontal rule divider
                if raw_section.strip() == "<HR_DIVIDER>":
                    # Flush any pending merged section
                    if current_merged:
                        merged_sections.append(current_merged.strip())
                        current_merged = ""
                    # Add the divider as its own section
                    merged_sections.append("<HR_DIVIDER>")
                    continue

                # Check if this section contains a code block placeholder
                has_code_block = any(
                    placeholder in raw_section for placeholder in code_blocks.keys()
                )

                if has_code_block:
                    # Merge with previous section if exists, then add this section
                    if current_merged:
                        merged_sections.append(current_merged.strip())
                        current_merged = ""
                    # Keep code block section as one unit (don't split it)
                    merged_sections.append(raw_section.strip())
                elif current_merged:
                    # Regular text section - merge with previous
                    current_merged += "\n\n" + raw_section
                else:
                    # Start new merged section
                    current_merged = raw_section

            # Add any remaining merged section
            if current_merged.strip():
                merged_sections.append(current_merged.strip())

            # Process each merged section
            for merged_section in merged_sections:
                if not merged_section.strip():
                    continue
                if merged_section.strip() == "<HR_DIVIDER>":
                    blocks.append({"type": "divider"})
                    continue

                # Restore code blocks in the section
                processed_section = merged_section
                for placeholder, code_block in code_blocks.items():
                    if placeholder in processed_section:
                        processed_section = processed_section.replace(
                            placeholder, code_block
                        )

                if self._handle_image_section(processed_section, blocks):
                    continue
                self._handle_text_section(processed_section, blocks)

        return blocks

    def optimize_blocks(self, blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Optimize blocks by combining consecutive text sections to reduce block count.

        Slack has a 50 block limit per message. This function combines consecutive
        section blocks with mrkdwn text to reduce the total count.

        Args:
            blocks: List of Block Kit blocks

        Returns:
            Optimized list of blocks

        """
        if not blocks:
            return blocks

        optimized = []
        pending_text_parts = []

        for block in blocks:
            # If this is a text section, accumulate it
            if (
                block.get("type") == "section"
                and block.get("text", {}).get("type") == "mrkdwn"
            ):
                text_content = block["text"]["text"]
                pending_text_parts.append(text_content)
            else:
                # Flush any pending text sections as a combined block
                if pending_text_parts:
                    combined_text = "\n\n".join(pending_text_parts)
                    # Respect Slack's 3000 char limit per block
                    if len(combined_text) <= self.MAX_TEXT_LENGTH:
                        optimized.append(
                            {
                                "type": "section",
                                "text": {"type": "mrkdwn", "text": combined_text},
                            }
                        )
                    else:
                        # If combined text is too long, add them separately
                        for text_part in pending_text_parts:
                            optimized.append(
                                {
                                    "type": "section",
                                    "text": {"type": "mrkdwn", "text": text_part},
                                }
                            )
                    pending_text_parts = []

                # Add the non-text block (image, divider, etc.)
                optimized.append(block)

        # Flush any remaining text
        if pending_text_parts:
            combined_text = "\n\n".join(pending_text_parts)
            if len(combined_text) <= self.MAX_TEXT_LENGTH:
                optimized.append(
                    {
                        "type": "section",
                        "text": {"type": "mrkdwn", "text": combined_text},
                    }
                )
            else:
                for text_part in pending_text_parts:
                    optimized.append(
                        {
                            "type": "section",
                            "text": {"type": "mrkdwn", "text": text_part},
                        }
                    )

        return optimized

    def chunk_blocks(
        self, blocks: list[dict[str, Any]], max_blocks: int | None = None
    ) -> list[list[dict[str, Any]]]:
        """Split blocks into chunks with strict table isolation.

        Strategy:
        - Each table or data_visualization chart gets its own dedicated message
        - Text/images before a table are grouped together
        - Text/images after a table are grouped together
        - Multiple tables = multiple separate messages

        Args:
            blocks: List of Block Kit blocks
            max_blocks: Maximum blocks per chunk (defaults to MAX_BLOCKS)

        Returns:
            List of block chunks, each table in its own chunk

        """
        if max_blocks is None:
            max_blocks = self.MAX_BLOCKS

        chunks = []
        current_chunk = []

        for block in blocks:
            is_isolated = block.get("type") in (
                "table",
                "data_visualization",
                "card",
            )

            if is_isolated:
                # Flush any pending non-table blocks
                if current_chunk:
                    chunks.append(current_chunk)
                    current_chunk = []

                # Isolated table / chart gets its own dedicated chunk
                chunks.append([block])

            else:
                # Regular block (text, image, divider, etc.)
                current_chunk.append(block)

                # If we hit the 50 block limit, flush
                if len(current_chunk) >= max_blocks:
                    chunks.append(current_chunk)
                    current_chunk = []

        # Flush any remaining blocks
        if current_chunk:
            chunks.append(current_chunk)

        return chunks if chunks else [blocks]
