"""Crawl documentation from a list of URLs and save it to markdown files."""

import asyncio
import os
from urllib.parse import urlparse

import structlog
from crawl4ai import AsyncWebCrawler
from dotenv import load_dotenv
from openai import AsyncOpenAI

log = structlog.get_logger()

load_dotenv()

client = AsyncOpenAI(
    base_url=os.getenv("OPENAI_BASE_URL", ""),
    api_key=os.getenv("OPENAI_API_KEY", ""),
)


async def clean_with_llm(content: str) -> str:
    """Clean the crawled documentation with an LLM."""
    try:
        model_name = os.getenv(
            "OPENAI_MODEL", "claude-sonnet-5"
        )  # Default to claude-sonnet-5 if not set
        response = await client.chat.completions.create(
            model=model_name,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a technical writer. Your task is to clean up the "
                        "crawled documentation. Remove any irrelevant information, "
                        "such as navigation bars, footers, and other non-essential "
                        "elements. Ensure the final output is clean, readable, and "
                        "well-formatted markdown."
                    ),
                },
                {"role": "user", "content": content},
            ],
        )
        return response.choices[0].message.content or ""
    except Exception as e:
        log.error("Failed to clean with LLM", error=e)
        return content


async def main() -> None:
    """Crawl documentation from a list of URLs and save it to markdown files."""
    # Create an output directory if it doesn't exist
    output_dir = "docs/gorules/documentations"
    os.makedirs(output_dir, exist_ok=True)

    # Read the list of URLs from the markdown file
    with open("scripts/gorules/gorules_documentation_url_list.md") as f:
        lines = [line.strip() for line in f if line.strip()]

    async with AsyncWebCrawler() as crawler:
        for line in lines:
            try:
                # Split the line into directory and URL
                directory, url = line.split(":", 1)

                # Crawl the URL
                result = await crawler.arun(url=url)

                # Generate a filepath from the URL
                parsed_url = urlparse(url)
                path = parsed_url.path.strip("/")

                if path.startswith("docs"):
                    path = path[len("docs") :].strip("/")

                if not path:
                    path = "index"

                path = path.replace("-", "_")
                filename = f"{path}.md"

                # Construct the full path
                file_dir = os.path.join(output_dir, directory)
                filepath = os.path.join(file_dir, filename)

                # Create subdirectory if it doesn't exist
                os.makedirs(os.path.dirname(filepath), exist_ok=True)

                # Save the markdown content to a file
                if result is not None and result.markdown is not None:  # type: ignore
                    cleaned_content = await clean_with_llm(result.markdown)  # type: ignore
                    cleaned_content = cleaned_content.replace("{", r"\{").replace(
                        "}", r"\}"
                    )
                    with open(filepath, "w", encoding="utf-8") as f:
                        f.write(cleaned_content)

                log.info("File saved", url=url, filepath=filepath)

            except Exception as e:
                log.error("Failed to crawl", url=line, error=e)


if __name__ == "__main__":
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ]
    )
    asyncio.run(main())
