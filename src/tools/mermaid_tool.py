"""Utilities for rendering Mermaid diagrams as PNG images via the mermaid.ink API."""

import base64
import re

import httpx

from src.logging import get_logger

logger = get_logger(__name__)

_MERMAID_BLOCK_RE = re.compile(r"```mermaid\s*([\s\S]*?)\s*```", re.MULTILINE)

# Public endpoint — no API key required.
_MERMAID_INK_BASE = "https://mermaid.ink/img"

# Professional theme injected into every diagram that does not already carry
# a %%{init: ...}%% directive.
_MERMAID_INIT_DIRECTIVE = (
    "%%{init: {"
    "'theme': 'base', "
    "'themeVariables': {"
    "'primaryColor': '#fee2e2', "
    "'primaryTextColor': '#7f1d1d', "
    "'primaryBorderColor': '#FE434F', "
    "'lineColor': '#64748b', "
    "'secondaryColor': '#dcfce7', "
    "'tertiaryColor': '#fef9c3', "
    "'background': '#ffffff', "
    "'mainBkg': '#fee2e2', "
    "'nodeBorder': '#FE434F', "
    "'clusterBkg': '#fff5f5', "
    "'clusterBorder': '#fca5a5', "
    "'titleColor': '#7f1d1d', "
    "'edgeLabelBackground': '#f8fafc', "
    "'fontFamily': 'Helvetica, Arial, sans-serif', "
    "'fontSize': '14px', "
    "'actorBkg': '#fee2e2', "
    "'actorBorder': '#FE434F', "
    "'actorTextColor': '#7f1d1d', "
    "'activationBkgColor': '#fff5f5', "
    "'activationBorderColor': '#FE434F', "
    "'noteBkgColor': '#fef9c3', "
    "'noteTextColor': '#713f12', "
    "'noteBorderColor': '#f59e0b', "
    "'xyChart': {"
    "'backgroundColor': '#ffffff', "
    "'plotColorPalette': '#FE434F,#10b981,#f59e0b,#3b82f6,#8b5cf6,#06b6d4,#f97316'"
    "}"
    "}}}%%"
)

# Matches Mermaid node labels wrapped in double-quotes so we can fix literal
# \n escape sequences that the LLM writes but Mermaid does not interpret as
# real newlines.  The replacement uses <br/> which Mermaid flowchart and
# graph nodes do render as a real line break.
_QUOTED_LABEL_RE = re.compile(r'"([^"]*)"')


def _preprocess_diagram(diagram_code: str) -> str:
    r"""Preprocess a Mermaid diagram for improved visual quality.

    1. Injects ``_MERMAID_INIT_DIRECTIVE`` unless a ``%%{init: ...}%%``
       directive is already present.
    2. Converts literal ``\\n`` inside double-quoted node labels to ``<br/>``
       so multi-line flowchart labels render correctly.
    """
    code = diagram_code.strip()

    if "%%{init" not in code:
        code = _MERMAID_INIT_DIRECTIVE + "\n" + code

    def _fix_newlines(match: re.Match) -> str:  # noqa: ANN401
        fixed = match.group(1).replace("\\n", "<br/>")
        return f'"{fixed}"'

    code = _QUOTED_LABEL_RE.sub(_fix_newlines, code)
    return code


def render_mermaid_to_png(diagram_code: str, timeout: float = 15.0) -> bytes | None:
    """Render a Mermaid diagram to PNG bytes using the mermaid.ink public API.

    Args:
        diagram_code: Raw Mermaid diagram definition (without the ```mermaid fence).
        timeout: HTTP request timeout in seconds.

    Returns:
        PNG image bytes on success, or ``None`` if rendering fails.

    """
    if not diagram_code or not diagram_code.strip():
        logger.warning("mermaid.render.skip", reason="empty diagram_code")
        return None

    processed = _preprocess_diagram(diagram_code)

    logger.info("mermaid.render.start", diagram_length=len(diagram_code.strip()))

    # mermaid.ink expects the diagram base64url-encoded (no padding required).
    encoded = base64.urlsafe_b64encode(processed.encode()).decode()

    # bgColor=ffffff — white background. width=900 caps raster size so PDF
    # layout (WeasyPrint) does not receive huge intrinsic dimensions.
    url = f"{_MERMAID_INK_BASE}/{encoded}?bgColor=ffffff&width=900"

    try:
        response = httpx.get(url, timeout=timeout, follow_redirects=True)
        response.raise_for_status()
        content_type = response.headers.get("content-type", "")
        if "image" not in content_type:
            logger.warning("mermaid.render.bad_content_type", content_type=content_type)
            return None
        png = response.content
        logger.info("mermaid.render.success", size_bytes=len(png))
        return png
    except httpx.HTTPStatusError as exc:
        logger.error(
            "mermaid.render.http_error",
            status_code=exc.response.status_code,
            error=str(exc),
        )
    except httpx.RequestError as exc:
        logger.error("mermaid.render.network_error", error=str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.error("mermaid.render.error", error=str(exc))

    return None


def extract_mermaid_blocks(text: str) -> tuple[list[dict], str]:
    """Extract all Mermaid diagram blocks from *text*.

    Each block is replaced in the cleaned text with an italicised placeholder so
    the surrounding prose still reads naturally and users understand a diagram
    will follow.

    Args:
        text: The full markdown text that may contain one or more
              ` ```mermaid ... ``` ` fenced blocks.

    Returns:
        A 2-tuple ``(blocks, cleaned_text)`` where:

        - ``blocks`` is a list of dicts, each with keys:
            - ``"index"`` (int, 0-based position among extracted blocks)
            - ``"code"``  (str, raw diagram definition without fences)
        - ``cleaned_text`` is the original text with each Mermaid fence replaced
          by ``_[Diagram rendered below]_``.

    """
    blocks: list[dict] = []

    def _replace(match: re.Match) -> str:  # noqa: ANN401
        diagram_code = match.group(1).strip()
        if diagram_code:
            blocks.append({"index": len(blocks), "code": diagram_code})
        return "_[Diagram rendered below]_"

    cleaned = _MERMAID_BLOCK_RE.sub(_replace, text)
    return blocks, cleaned
