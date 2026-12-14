"""Local Figma tools backed by the Figma REST API, authenticated with a PAT.

Background
----------
Figma's *remote* MCP server (``https://mcp.figma.com/mcp``) now requires an
OAuth flow for most clients — a bare ``Authorization: Bearer <PAT>`` header is
no longer sufficient to use it as a drop-in MCP toolset. Rather than run an
OAuth dance for a headless backend agent, these tools call Figma's public
REST API (``https://api.figma.com``) directly using a Personal Access Token
(PAT) via the ``X-Figma-Token`` header — the same ``FIGMA_ACCESS_TOKEN``
setting used previously, just sent to a different endpoint.

Scope / limitations
--------------------
The Figma REST API is **read-mostly** (write access is limited to comments,
variables, and dev resources — see
https://developers.figma.com/docs/rest-api/). The remote Figma MCP tool list
also includes several tools backed by Figma's internal write/AI
infrastructure that has no public REST equivalent, so they are intentionally
**not** implemented here:

* ``create_new_file``, ``use_figma``, ``generate_diagram``,
  ``generate_figma_design``, ``upload_assets`` — file creation/mutation.
* ``get_libraries``, ``search_design_system`` — design-system search index.
* ``get_figjam``, ``get_motion_context`` — FigJam / animation-specific APIs.
* ``list_shader_effects``/``get_shader_effect``/``list_shader_fills``/
  ``get_shader_fill`` — personal shader library, no REST endpoint.
* ``get_context_for_code_connect``, ``get_code_connect_suggestions``,
  ``send_code_connect_mappings`` — Figma's Code Connect matcher/publisher.

What *is* implemented, using the public REST API:

* ``figma_whoami`` — ``GET /v1/me``
* ``figma_get_metadata`` — sparse outline via ``GET /v1/files/:key`` (pages)
  or ``GET /v1/files/:key/nodes`` (subtree)
* ``figma_get_design_context`` — simplified layout/style JSON for a node,
  meant to be handed to the coder/model to translate into code
* ``figma_get_variable_defs`` — ``GET /v1/files/:key/variables/local``, with a
  raw-style fallback when that endpoint isn't available for the file's plan
* ``figma_get_screenshot`` — single-node PNG render
  (``GET /v1/images/:key``)
* ``figma_download_assets`` — batch export (any format) plus raw image fills
  (``GET /v1/files/:key/images``)
* ``figma_add_code_connect_map`` / ``figma_get_code_connect_map`` — a local
  node-id → codebase-component mapping (see ponytail note below; this is
  *not* Figma's own Code Connect feature, just the same "improve
  design-to-code quality" idea implemented locally).
* ``figma_get_components`` — COMPONENT / COMPONENT_SET / INSTANCE inventory
* ``figma_get_dom_tree`` — role-annotated tree for live-DOM comparison
* ``figma_get_flow`` — prototype interaction graph (or position-inferred steps)
* ``figma_diff_dom`` — text/structure alignment score vs. a browser snapshot
* ``figma_diff_screenshot`` — pixel-level visual diff vs. a live screenshot
* ``figma_diff_styles`` — exact computed-style property diffs vs. live CSS
"""

from __future__ import annotations

import base64
import difflib
import io
import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import numpy as np
from PIL import Image

from src.config.settings import settings
from src.logging import get_logger
from src.tools.visual_diff_common import (
    _LINE_HEIGHT_RATIO_TOLERANCE,
    _PX_TOLERANCE,
    pixel_diff,
)
from src.tools.visual_diff_common import (
    avg_color_hex as _avg_color_hex,
)
from src.tools.visual_diff_common import (
    colors_close as _colors_close,
)
from src.tools.visual_diff_common import (
    correlate_geometry as _correlate_geometry,
)
from src.tools.visual_diff_common import (
    hex_to_rgb as _hex_to_rgb,
)
from src.tools.visual_diff_common import (
    normalize_box as _normalize_box,
)
from src.tools.visual_diff_common import (
    parse_border_radius as _parse_border_radius,
)
from src.tools.visual_diff_common import (
    parse_box_shadows as _parse_box_shadows,
)
from src.tools.visual_diff_common import (
    parse_css_color as _parse_css_color,
)
from src.tools.visual_diff_common import (
    parse_font_weight as _parse_font_weight,
)
from src.tools.visual_diff_common import (
    parse_px as _parse_px,
)
from src.tools.visual_diff_common import (
    rgb_distance as _rgb_distance,
)
from src.tools.visual_diff_common import (
    strip_ellipsis as _strip_ellipsis,
)
from src.tools.visual_diff_common import (
    validate_tmp_path as _validate_tmp_path,
)

logger = get_logger(__name__)

_FIGMA_API_BASE = "https://api.figma.com"
_FIGMA_URL_RE = re.compile(
    r"figma\.com/(?:file|design|proto|slides|board)/([a-zA-Z0-9]+)"
)
_DEFAULT_TIMEOUT = 20.0
# Figma's REST API returns 429 with a low per-minute budget shared across every
# tool call in a design-to-code session (metadata, screenshots, variables,
# components, ...) — bursts of calls routinely exhaust it. Retry with backoff
# (honoring Retry-After when present) instead of surfacing the 429 straight to
# the calling agent, which otherwise aborts the whole tool call on the first hit.
# The budget window is per-minute, so the backoff floor/cap below are sized in
# tens of seconds — the previous 1s/2s/4s/8s schedule kept re-hitting a budget
# that hadn't refreshed yet and gave up (~15s total) well before it did.
_MAX_RETRIES = 6
_RETRYABLE_STATUS_CODES = {429, 502, 503, 504}
_MIN_RETRY_DELAY_SECONDS = 3.0
_MAX_RETRY_DELAY_SECONDS = 30.0


def _headers() -> dict[str, str]:
    token = (settings.FIGMA_ACCESS_TOKEN or "").strip()
    if not token:
        raise ValueError(
            "FIGMA_ACCESS_TOKEN is not configured. Generate a Figma personal "
            "access token (Figma → Settings → Security → Personal access "
            "tokens) and set FIGMA_ACCESS_TOKEN."
        )
    return {"X-Figma-Token": token}


def _get(
    path: str, params: dict | None = None, timeout: float = _DEFAULT_TIMEOUT
) -> dict:
    url = f"{_FIGMA_API_BASE}{path}"
    response = None
    for attempt in range(_MAX_RETRIES + 1):
        response = httpx.get(url, headers=_headers(), params=params, timeout=timeout)
        if (
            response.status_code not in _RETRYABLE_STATUS_CODES
            or attempt == _MAX_RETRIES
        ):
            break
        retry_after = response.headers.get("Retry-After")
        default_delay = _MIN_RETRY_DELAY_SECONDS * (2.0**attempt)
        try:
            delay = float(retry_after) if retry_after else default_delay
        except (TypeError, ValueError):
            delay = default_delay
        delay = min(delay, _MAX_RETRY_DELAY_SECONDS)
        logger.warning(
            "figma_api_rate_limited_retrying",
            status_code=response.status_code,
            attempt=attempt + 1,
            max_attempts=_MAX_RETRIES + 1,
            delay_seconds=delay,
            path=path,
        )
        time.sleep(delay)
    response.raise_for_status()
    return response.json()


_NODE_ID_DASH_RE = re.compile(r"^\d+-\d+$")


def _normalize_node_id(node_id: str | None) -> str | None:
    """Normalize a node id to Figma's canonical colon form (``"12-34"`` -> ``"12:34"``).

    Figma's own share links encode node ids with a dash (see
    ``parse_figma_reference``), so a node id copied straight out of a URL and
    passed directly as the ``node_id`` argument — rather than left embedded in
    ``file_key`` for ``parse_figma_reference`` to convert — would otherwise hit
    the REST API in dash form and be rejected as "not found". Normalize on
    every direct-``node_id`` entry point so callers never have to notice or
    retry.
    """
    if node_id and ":" not in node_id and _NODE_ID_DASH_RE.match(node_id):
        return node_id.replace("-", ":", 1)
    return node_id


def parse_figma_reference(reference: str) -> tuple[str, str | None]:
    """Parse a Figma file key and optional node id out of a URL or raw key.

    Accepts either a bare file key (``"abc123"``) or a full Figma URL, e.g.
    ``https://www.figma.com/design/abc123/My-File?node-id=12-34``. Figma
    encodes the node id in share links with a dash in place of the colon
    (``12-34`` == node id ``"12:34"``); both dash and already-decoded colon
    forms are handled.
    """
    reference = reference.strip()
    match = _FIGMA_URL_RE.search(reference)
    if not match:
        return reference, None

    file_key = match.group(1)
    query = parse_qs(urlparse(reference).query)
    raw_node_id = (query.get("node-id") or [None])[0]
    if not raw_node_id:
        return file_key, None
    return file_key, _normalize_node_id(raw_node_id)


def figma_whoami() -> dict:
    """Return the identity of the Figma account behind FIGMA_ACCESS_TOKEN.

    Call this first to confirm the configured personal access token is valid
    before attempting other Figma tool calls.

    Returns:
        Dict with the account's Figma user id, email, and handle.

    """
    data = _get("/v1/me")
    return {
        "id": data.get("id"),
        "email": data.get("email"),
        "handle": data.get("handle"),
        "img_url": data.get("img_url"),
    }


def _build_outline(node: dict) -> dict:
    outline: dict = {
        "id": node.get("id"),
        "name": node.get("name"),
        "type": node.get("type"),
    }
    box = node.get("absoluteBoundingBox")
    if box:
        outline["x"] = box.get("x")
        outline["y"] = box.get("y")
        outline["width"] = box.get("width")
        outline["height"] = box.get("height")
    children = node.get("children")
    if children:
        outline["children"] = [_build_outline(child) for child in children]
    return outline


def figma_get_metadata(file_key: str, node_id: str | None = None) -> dict:
    """Return a sparse outline (id/name/type/position/size) of a Figma node.

    Call this before ``figma_get_design_context`` on large designs to decide
    which child node to drill into, instead of pulling full styling for a
    huge subtree up front.

    Args:
        file_key: A Figma file key, or a full Figma file/design URL.
        node_id:  Node id to outline (e.g. ``"12:34"``). If omitted (and not
                  present in ``file_key`` as a URL), returns the file's
                  top-level pages instead so you can pick one to drill into.

    Returns:
        Dict with either ``pages`` (top-level page id/name list) or
        ``outline`` (the node subtree outline).

    """
    file_key, parsed_node_id = parse_figma_reference(file_key)
    node_id = _normalize_node_id(node_id) or parsed_node_id

    if node_id is None:
        data = _get(f"/v1/files/{file_key}", params={"depth": 1})
        pages = data.get("document", {}).get("children", [])
        return {
            "file_key": file_key,
            "name": data.get("name"),
            "pages": [
                {
                    "id": page.get("id"),
                    "name": page.get("name"),
                    "type": page.get("type"),
                }
                for page in pages
            ],
        }

    data = _get(f"/v1/files/{file_key}/nodes", params={"ids": node_id})
    entry = (data.get("nodes") or {}).get(node_id)
    if entry is None:
        available = list((data.get("nodes") or {}).keys())
        raise ValueError(
            f"Node {node_id!r} not found in file {file_key!r}. Available: {available}"
        )
    return {
        "file_key": file_key,
        "node_id": node_id,
        "outline": _build_outline(entry.get("document", {})),
    }


def _rgba_to_hex(color: dict, fallback_opacity: float = 1.0) -> str:
    r = round(color.get("r", 0) * 255)
    g = round(color.get("g", 0) * 255)
    b = round(color.get("b", 0) * 255)
    a = round(color.get("a", fallback_opacity) * 255)
    hex_color = f"#{r:02x}{g:02x}{b:02x}"
    return hex_color if a >= 255 else f"{hex_color}{a:02x}"


def _simplify_paint(paint: dict) -> dict:
    simplified: dict = {"type": paint.get("type")}
    paint_type = paint.get("type")
    if paint_type == "SOLID":
        simplified["color"] = _rgba_to_hex(
            paint.get("color", {}), paint.get("opacity", 1.0)
        )
    elif paint_type in {
        "GRADIENT_LINEAR",
        "GRADIENT_RADIAL",
        "GRADIENT_ANGULAR",
        "GRADIENT_DIAMOND",
    }:
        simplified["stops"] = [
            {
                "position": stop.get("position"),
                "color": _rgba_to_hex(stop.get("color", {})),
            }
            for stop in paint.get("gradientStops", [])
        ]
    elif paint_type == "IMAGE":
        simplified["imageRef"] = paint.get("imageRef")
    bound_variables = paint.get("boundVariables")
    if bound_variables:
        simplified["boundVariables"] = list(bound_variables.keys())
    return simplified


def _simplify_node_for_code(node: dict, depth: int = 0, max_depth: int = 12) -> dict:
    simplified: dict = {
        "id": node.get("id"),
        "name": node.get("name"),
        "type": node.get("type"),
    }
    if node.get("visible") is False:
        simplified["visible"] = False

    box = node.get("absoluteBoundingBox")
    if box:
        simplified["box"] = {k: box.get(k) for k in ("x", "y", "width", "height")}

    if node.get("layoutMode"):
        simplified["layout"] = {
            "mode": node.get("layoutMode"),
            "primaryAxisAlign": node.get("primaryAxisAlignItems"),
            "counterAxisAlign": node.get("counterAxisAlignItems"),
            "itemSpacing": node.get("itemSpacing"),
            "padding": {
                "top": node.get("paddingTop"),
                "right": node.get("paddingRight"),
                "bottom": node.get("paddingBottom"),
                "left": node.get("paddingLeft"),
            },
        }

    for sizing_key in ("layoutSizingHorizontal", "layoutSizingVertical"):
        if node.get(sizing_key):
            simplified[sizing_key] = node.get(sizing_key)
    if node.get("layoutGrow") not in (None, 0):
        simplified["layoutGrow"] = node.get("layoutGrow")
    if node.get("layoutAlign") not in (None, "INHERIT"):
        simplified["layoutAlign"] = node.get("layoutAlign")
    constraints = node.get("constraints")
    if constraints:
        simplified["constraints"] = {
            "horizontal": constraints.get("horizontal"),
            "vertical": constraints.get("vertical"),
        }

    if node.get("cornerRadius") is not None:
        simplified["cornerRadius"] = node.get("cornerRadius")
    if node.get("rectangleCornerRadii"):
        simplified["rectangleCornerRadii"] = node.get("rectangleCornerRadii")

    fills = [p for p in (node.get("fills") or []) if p.get("visible", True)]
    if fills:
        simplified["fills"] = [_simplify_paint(p) for p in fills]

    strokes = [p for p in (node.get("strokes") or []) if p.get("visible", True)]
    if strokes:
        simplified["strokes"] = [_simplify_paint(p) for p in strokes]
        if node.get("strokeWeight") is not None:
            simplified["strokeWeight"] = node.get("strokeWeight")

    effects = [e for e in (node.get("effects") or []) if e.get("visible", True)]
    if effects:
        simplified_effects = []
        for e in effects:
            entry = {
                "type": e.get("type"),
                "radius": e.get("radius"),
                "offset": e.get("offset"),
            }
            if e.get("color"):
                entry["color"] = _rgba_to_hex(e.get("color", {}), e.get("opacity", 1.0))
            if e.get("spread") is not None:
                entry["spread"] = e.get("spread")
            simplified_effects.append(entry)
        simplified["effects"] = simplified_effects

    opacity = node.get("opacity")
    if opacity is not None and opacity != 1:
        simplified["opacity"] = opacity

    if node.get("type") == "TEXT":
        simplified["characters"] = node.get("characters")
        style = node.get("style") or {}
        simplified["textStyle"] = {
            "fontFamily": style.get("fontFamily"),
            "fontWeight": style.get("fontWeight"),
            "fontSize": style.get("fontSize"),
            "lineHeightPx": style.get("lineHeightPx"),
            "letterSpacing": style.get("letterSpacing"),
            "textAlignHorizontal": style.get("textAlignHorizontal"),
        }

    style_refs = node.get("styles")
    if style_refs:
        simplified["styleRefs"] = style_refs

    children = node.get("children")
    if not children:
        return simplified
    if depth < max_depth:
        simplified["children"] = [
            _simplify_node_for_code(child, depth + 1, max_depth) for child in children
        ]
    else:
        simplified["childrenTruncated"] = len(children)
    return simplified


def figma_get_design_context(
    file_key: str, node_id: str | None = None, max_depth: int = 12
) -> dict:
    """Return simplified layout/style/text data for a Figma node subtree.

    ALWAYS call this before writing layout code for a Figma frame/component —
    it returns the node's auto-layout, fills, strokes, effects, corner radius,
    and (for text nodes) typography/characters, so code follows the actual
    design instead of being guessed from a screenshot alone. Translate the
    returned structure into the target framework/styling system yourself
    (React+Tailwind, plain CSS, etc.) — this tool returns structured design
    data, not generated code.

    Args:
        file_key: A Figma file key, or a full Figma file/design URL.
        node_id:  Node id to inspect (e.g. ``"12:34"``). Optional if
                  ``file_key`` is a URL containing ``?node-id=...``.
        max_depth: Maximum recursion depth into children before truncating
                   (default 12; raise for very deeply nested components).

    Returns:
        Dict with ``file_key``, ``node_id``, and the simplified ``node`` tree.

    """
    file_key, parsed_node_id = parse_figma_reference(file_key)
    node_id = _normalize_node_id(node_id) or parsed_node_id
    if not node_id:
        raise ValueError(
            "node_id is required — pass a node id, or a Figma URL containing ?node-id=..."
        )

    data = _get(f"/v1/files/{file_key}/nodes", params={"ids": node_id})
    entry = (data.get("nodes") or {}).get(node_id)
    if entry is None:
        raise ValueError(f"Node {node_id!r} not found in file {file_key!r}.")

    return {
        "file_key": file_key,
        "node_id": node_id,
        "node": _simplify_node_for_code(entry.get("document", {}), max_depth=max_depth),
    }


def _collect_bound_variable_ids(node: dict) -> set[str]:
    ids: set[str] = set()

    def _walk(current: dict) -> None:
        bound = current.get("boundVariables")
        if isinstance(bound, dict):
            for value in bound.values():
                items = value if isinstance(value, list) else [value]
                for item in items:
                    if isinstance(item, dict) and item.get("id"):
                        ids.add(item["id"])
        for child in current.get("children", []) or []:
            _walk(child)

    _walk(node)
    return ids


def _fallback_raw_styles(file_key: str, node_id: str | None, reason: str) -> dict:
    note = (
        "Figma Variables API is unavailable for this file's plan/seat "
        f"({reason}). Returning raw literal style values from the node tree "
        "instead of named variables."
    )
    if not node_id:
        return {"file_key": file_key, "node_id": None, "variables": [], "note": note}

    data = _get(f"/v1/files/{file_key}/nodes", params={"ids": node_id})
    document = (data.get("nodes") or {}).get(node_id, {}).get("document", {})
    raw_styles: list[dict] = []

    def _walk(node: dict) -> None:
        for paint in node.get("fills") or []:
            if paint.get("visible", True):
                raw_styles.append(
                    {"node": node.get("name"), "kind": "fill", **_simplify_paint(paint)}
                )
        if node.get("type") == "TEXT":
            style = node.get("style") or {}
            raw_styles.append(
                {
                    "node": node.get("name"),
                    "kind": "text",
                    "fontFamily": style.get("fontFamily"),
                    "fontSize": style.get("fontSize"),
                    "fontWeight": style.get("fontWeight"),
                }
            )
        for child in node.get("children", []) or []:
            _walk(child)

    _walk(document)
    return {
        "file_key": file_key,
        "node_id": node_id,
        "variables": [],
        "rawStyles": raw_styles,
        "note": note,
    }


def figma_get_variable_defs(file_key: str, node_id: str | None = None) -> dict:
    """Return the Figma variables (design tokens) used by a file or node.

    Call this to resolve color/spacing/typography *variables* (not just their
    literal values) referenced by a design, so generated code can reuse the
    same design-token names instead of hardcoding colors.

    Note: ``GET /v1/files/:key/variables/local`` requires a Dev or Full seat
    on a Professional/Organization/Enterprise plan. When unavailable, this
    falls back to literal fill/typography values pulled straight from the
    node tree (see the returned ``note``/``rawStyles`` fields).

    Args:
        file_key: A Figma file key, or a full Figma file/design URL.
        node_id:  Optional node id to scope results to variables actually
                  bound within that subtree. Omit to return every variable
                  defined in the file.

    Returns:
        Dict with ``variables`` (id, name, type, collection, valuesByMode),
        or the raw-style fallback shape described above.

    """
    file_key, parsed_node_id = parse_figma_reference(file_key)
    node_id = _normalize_node_id(node_id) or parsed_node_id

    try:
        variables_data = _get(f"/v1/files/{file_key}/variables/local")
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (403, 404):
            return _fallback_raw_styles(file_key, node_id, reason=str(exc))
        raise

    meta = variables_data.get("meta", {})
    variables = meta.get("variables", {})
    collections = meta.get("variableCollections", {})

    bound_ids: set[str] | None = None
    if node_id:
        node_data = _get(f"/v1/files/{file_key}/nodes", params={"ids": node_id})
        document = (node_data.get("nodes") or {}).get(node_id, {}).get("document", {})
        bound_ids = _collect_bound_variable_ids(document)

    results = []
    for var_id, variable in variables.items():
        if bound_ids is not None and var_id not in bound_ids:
            continue
        collection = collections.get(variable.get("variableCollectionId"), {})
        results.append(
            {
                "id": var_id,
                "name": variable.get("name"),
                "type": variable.get("resolvedType"),
                "collection": collection.get("name"),
                "valuesByMode": variable.get("valuesByMode"),
            }
        )

    return {"file_key": file_key, "node_id": node_id, "variables": results}


def figma_get_screenshot(
    file_key: str,
    node_id: str | None = None,
    scale: float = 2.0,
    inline_base64: bool = True,
) -> dict:
    """Render a single Figma node as a PNG for visual inspection.

    Use this to see what a design looks like before writing/verifying code
    against it. Use ``figma_download_assets`` instead when you need multiple
    nodes, a non-PNG format, or the original uploaded source images.

    Args:
        file_key: A Figma file key, or a full Figma file/design URL.
        node_id:  Node id to render (e.g. ``"12:34"``). Optional if
                  ``file_key`` is a URL containing ``?node-id=...``.
        scale:    Export scale, 0.01–4x (default 2x).
        inline_base64: When ``True`` (default), also downloads the render and
                       returns it as base64 PNG data. Set ``False`` to only
                       get the temporary URL (it expires after ~30 days).

    Returns:
        Dict with ``url`` and, when requested, ``base64_png``.

    """
    file_key, parsed_node_id = parse_figma_reference(file_key)
    node_id = _normalize_node_id(node_id) or parsed_node_id
    if not node_id:
        raise ValueError("node_id is required to render a screenshot.")

    data = _get(
        f"/v1/images/{file_key}",
        params={"ids": node_id, "format": "png", "scale": scale},
    )
    if data.get("err"):
        raise ValueError(f"Figma image render failed: {data['err']}")
    url = (data.get("images") or {}).get(node_id)
    if not url:
        raise ValueError(f"No render returned for node {node_id!r}.")

    result: dict = {"file_key": file_key, "node_id": node_id, "url": url}
    if inline_base64:
        image_response = httpx.get(url, timeout=30.0)
        image_response.raise_for_status()
        result["base64_png"] = base64.b64encode(image_response.content).decode()
    return result


_VALID_EXPORT_FORMATS = {"png", "jpg", "svg", "pdf"}


def figma_download_assets(
    file_key: str,
    node_ids: list[str] | str,
    export_format: str = "png",
    scale: float = 1.0,
    include_raw_images: bool = True,
) -> dict:
    """Export up to 20 Figma nodes as assets, plus their original source images.

    Use this (rather than ``figma_get_screenshot``) when delivering an asset
    to the user, exporting in a specific format, or transferring images
    between files (download raw images here, then re-upload via whatever
    write path the target surface supports — this toolset has no
    ``upload_assets`` equivalent since the REST API has no such endpoint).

    Args:
        file_key: A Figma file key, or a full Figma file/design URL.
        node_ids: Up to 20 node ids to export, as a list or comma-separated
                  string. Falls back to the node id parsed from ``file_key``
                  (if it was a URL) when omitted.
        export_format: One of ``png``, ``jpg``, ``svg``, ``pdf``.
        scale: Export scale, 0.01–4x. Ignored for ``svg``/``pdf``.
        include_raw_images: When ``True`` (default), also fetches the map of
                            original uploaded image fills for the whole file
                            (``GET /v1/files/:key/images``) — the REST API
                            cannot scope this to a specific node subtree.

    Returns:
        Dict with ``exports`` (node id → temporary render URL) and, when
        requested, ``raw_images`` (image ref → temporary source URL).

    """
    file_key, parsed_node_id = parse_figma_reference(file_key)
    ids: list[str] = [
        normalized
        for n in (node_ids.split(",") if isinstance(node_ids, str) else node_ids)
        if n and n.strip() and (normalized := _normalize_node_id(n.strip()))
    ]
    if not ids and parsed_node_id:
        ids = [parsed_node_id]
    if not ids:
        raise ValueError("node_ids is required (list or comma-separated string).")
    if len(ids) > 20:
        raise ValueError(
            "At most 20 node ids per call (matches Figma's download_assets limit)."
        )

    export_format = export_format.lower()
    if export_format not in _VALID_EXPORT_FORMATS:
        raise ValueError(
            f"export_format must be one of {sorted(_VALID_EXPORT_FORMATS)}."
        )

    params: dict = {"ids": ",".join(ids), "format": export_format}
    if export_format in {"png", "jpg"}:
        params["scale"] = scale

    data = _get(f"/v1/images/{file_key}", params=params)
    if data.get("err"):
        raise ValueError(f"Figma image export failed: {data['err']}")

    result: dict = {"file_key": file_key, "exports": data.get("images") or {}}

    if include_raw_images:
        try:
            fills = _get(f"/v1/files/{file_key}/images")
            result["raw_images"] = (fills.get("meta") or {}).get("images") or {}
        except httpx.HTTPStatusError as exc:
            result["raw_images_error"] = str(exc)

    return result


# ---------------------------------------------------------------------------
# Local Code Connect mapping (node id -> codebase component)
# ---------------------------------------------------------------------------
#
# ponytail: persisted as a single JSON file under settings.TEMP_PATH
# (per-pod /tmp) rather than a database — fine for a single agent
# session/sandbox lifetime, but it does NOT survive pod restarts or get
# shared across pods. If mappings need to persist across sessions/pods,
# swap this for a Supabase table the way service_repo_registry_tools.py
# does for service→repo mappings.


def _code_connect_store_path() -> Path:
    return Path(settings.TEMP_PATH) / "figma_code_connect_map.json"


def _load_code_connect_store() -> dict:
    path = _code_connect_store_path()
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("figma_code_connect_store_read_failed", error=str(exc))
        return {}


def _save_code_connect_store(store: dict) -> None:
    path = _code_connect_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(store, indent=2))


def figma_add_code_connect_map(
    file_key: str,
    node_id: str,
    component_name: str,
    source: str,
    framework: str = "React",
    notes: str | None = None,
) -> dict:
    """Map a Figma node id to its corresponding component in the codebase.

    Call this once you've confirmed which codebase component implements a
    Figma component/instance, so later ``figma_get_design_context`` /
    ``figma_get_code_connect_map`` calls for the same node can point straight
    at the right component instead of the coder re-guessing which component
    to use every time.

    Args:
        file_key: A Figma file key, or a full Figma file/design URL.
        node_id: The Figma node id being mapped (e.g. ``"12:34"``).
        component_name: Name of the component in the codebase, e.g.
                        ``"Button"``.
        source: Where that component lives — a file path or URL, e.g.
               ``"src/components/ui/Button.tsx"``.
        framework: Framework label, e.g. ``"React"``, ``"SwiftUI"``.
        notes: Optional free-text context (variant, prop mapping, etc.).

    Returns:
        Dict with the persisted mapping.

    """
    file_key, _ = parse_figma_reference(file_key)
    node_id = _normalize_node_id(node_id) or node_id
    store = _load_code_connect_store()
    file_map = store.setdefault(file_key, {})
    file_map[node_id] = {
        "componentName": component_name,
        "source": source,
        "framework": framework,
        "notes": notes,
    }
    _save_code_connect_store(store)
    return {"file_key": file_key, "node_id": node_id, "mapping": file_map[node_id]}


def figma_get_code_connect_map(file_key: str, node_id: str | None = None) -> dict:
    """Retrieve previously-saved Figma node → codebase component mappings.

    Call this before generating code for a node that might already have a
    confirmed mapping from a prior ``figma_add_code_connect_map`` call.

    Args:
        file_key: A Figma file key, or a full Figma file/design URL.
        node_id: Optional single node id to look up. Omit to return every
                 mapping saved for the file.

    Returns:
        Dict with either ``mapping`` (single node, may be ``None`` if unset)
        or ``mappings`` (all node id → mapping entries for the file).

    """
    file_key, parsed_node_id = parse_figma_reference(file_key)
    node_id = _normalize_node_id(node_id) or parsed_node_id
    store = _load_code_connect_store()
    file_map = store.get(file_key, {})
    if node_id:
        return {
            "file_key": file_key,
            "node_id": node_id,
            "mapping": file_map.get(node_id),
        }
    return {"file_key": file_key, "mappings": file_map}


# ---------------------------------------------------------------------------
# Components / DOM tree / flow / diffs
# ---------------------------------------------------------------------------

_COMPONENT_PROP_KEY_RE = re.compile(r"#.+$")
_LIVE_SNAPSHOT_TEXT_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')
_GRADIENT_STOP_RE = re.compile(
    r"(rgba?\([^)]+\)|#[0-9a-fA-F]{3,8})(?:\s+([\d.]+)%)?",
    re.IGNORECASE,
)
_HEADING_FONT_SIZE = 20.0
_FUZZY_TEXT_THRESHOLD = 0.8
_ELEMENT_DIFF_RATIO_THRESHOLD = 0.10


def _box_from_node(node: dict) -> dict | None:
    box = node.get("absoluteBoundingBox") or node.get("box")
    if not box:
        return None
    return {k: box.get(k) for k in ("x", "y", "width", "height")}


def _simplify_component_properties(props: dict | None) -> dict:
    if not props:
        return {}
    simplified: dict = {}
    for raw_key, value in props.items():
        key = _COMPONENT_PROP_KEY_RE.sub("", raw_key)
        if not isinstance(value, dict):
            simplified[key] = value
            continue
        prop_type = value.get("type")
        if prop_type == "SLOT":
            simplified[key] = {"type": "SLOT"}
        else:
            simplified[key] = value.get("value")
    return simplified


def _fetch_node_document(file_key: str, node_id: str) -> dict:
    data = _get(f"/v1/files/{file_key}/nodes", params={"ids": node_id})
    entry = (data.get("nodes") or {}).get(node_id)
    if entry is None:
        raise ValueError(f"Node {node_id!r} not found in file {file_key!r}.")
    return entry.get("document", {})


def _batch_resolve_node_names(file_key: str, node_ids: list[str]) -> dict[str, str]:
    names: dict[str, str] = {}
    if not node_ids:
        return names
    chunk_size = 100
    for i in range(0, len(node_ids), chunk_size):
        chunk = node_ids[i : i + chunk_size]
        data = _get(f"/v1/files/{file_key}/nodes", params={"ids": ",".join(chunk)})
        for nid, entry in (data.get("nodes") or {}).items():
            doc = (entry or {}).get("document") or {}
            if doc.get("name"):
                names[nid] = doc["name"]
    return names


def figma_get_components(file_key: str, node_id: str | None = None) -> dict:
    """Return every COMPONENT / COMPONENT_SET / INSTANCE in a node subtree.

    Use this before writing UI code to see which named design-system
    components and variants a layout uses, so each can map to a codebase
    component (via ``figma_add_code_connect_map``) instead of being guessed
    from a raw style tree.

    Args:
        file_key: A Figma file key, or a full Figma file/design URL.
        node_id:  Node id to walk (e.g. ``"12:34"``). Optional if
                  ``file_key`` is a URL containing ``?node-id=...``.

    Returns:
        Dict with ``file_key``, ``node_id``, and ``components`` (flat list).

    """
    file_key, parsed_node_id = parse_figma_reference(file_key)
    node_id = _normalize_node_id(node_id) or parsed_node_id
    if not node_id:
        raise ValueError(
            "node_id is required — pass a node id, or a Figma URL containing ?node-id=..."
        )

    document = _fetch_node_document(file_key, node_id)
    results: list[dict] = []
    seen_ids: set[str] = set()
    unresolved_component_ids: set[str] = set()
    name_by_id: dict[str, str] = {}

    def _walk(node: dict) -> None:
        nid = node.get("id")
        ntype = node.get("type")
        if nid:
            name_by_id[nid] = node.get("name") or ""
            seen_ids.add(nid)
        if ntype in {"COMPONENT", "COMPONENT_SET", "INSTANCE"}:
            entry: dict = {
                "id": nid,
                "name": node.get("name"),
                "type": ntype,
            }
            box = _box_from_node(node)
            if box:
                entry["box"] = box
            if ntype == "INSTANCE":
                component_id = node.get("componentId")
                entry["componentId"] = component_id
                entry["properties"] = _simplify_component_properties(
                    node.get("componentProperties")
                )
                if component_id and component_id not in seen_ids:
                    unresolved_component_ids.add(component_id)
            results.append(entry)
        for child in node.get("children") or []:
            _walk(child)

    _walk(document)
    resolved_names = _batch_resolve_node_names(
        file_key, sorted(unresolved_component_ids - set(name_by_id))
    )
    name_by_id.update(resolved_names)
    for entry in results:
        if entry.get("type") == "INSTANCE" and entry.get("componentId"):
            entry["componentName"] = name_by_id.get(entry["componentId"])

    return {"file_key": file_key, "node_id": node_id, "components": results}


def _infer_dom_role(node: dict, component_name: str | None = None) -> str:
    ntype = node.get("type")
    if ntype == "TEXT":
        style = node.get("style") or {}
        font_size = style.get("fontSize") or 0
        return "heading" if font_size >= _HEADING_FONT_SIZE else "text"
    fills = [p for p in (node.get("fills") or []) if p.get("visible", True)]
    if any(p.get("type") == "IMAGE" for p in fills):
        return "image"
    name_haystack = " ".join(
        filter(None, [node.get("name") or "", component_name or ""])
    ).lower()
    if any(token in name_haystack for token in ("button", "btn", "cta")):
        return "button"
    if any(
        token in name_haystack
        for token in ("input", "text field", "textfield", "textarea")
    ):
        return "input"
    if "icon" in name_haystack:
        return "icon"
    layout_mode = node.get("layoutMode")
    if layout_mode == "HORIZONTAL":
        return "row"
    if layout_mode == "VERTICAL":
        return "column"
    if ntype in {"FRAME", "GROUP", "SECTION", "COMPONENT", "INSTANCE", "COMPONENT_SET"}:
        return "container"
    return (ntype or "unknown").lower()


def _build_dom_tree_node(
    node: dict,
    depth: int,
    max_depth: int,
    component_names: dict[str, str],
) -> dict:
    component_name = None
    if node.get("type") == "INSTANCE" and node.get("componentId"):
        component_name = component_names.get(node["componentId"])
    role = _infer_dom_role(node, component_name)
    out: dict = {
        "id": node.get("id"),
        "name": node.get("name"),
        "type": node.get("type"),
        "role": role,
    }
    box = _box_from_node(node)
    if box:
        out["box"] = box
    if node.get("type") == "TEXT":
        out["characters"] = node.get("characters")
    if component_name:
        out["componentName"] = component_name
    children = [
        child
        for child in (node.get("children") or [])
        if child.get("visible") is not False and child.get("opacity", 1) != 0
    ]
    if children and depth < max_depth:
        # Document order — matches reading order for auto-layout frames, but
        # manually-positioned frames are not guaranteed to be in reading order.
        out["children"] = [
            _build_dom_tree_node(child, depth + 1, max_depth, component_names)
            for child in children
        ]
    elif children:
        out["childrenTruncated"] = len(children)
    return out


def figma_get_dom_tree(
    file_key: str,
    node_id: str | None = None,
    max_depth: int = 12,
) -> dict:
    """Return a role-annotated tree shaped for comparison against a live DOM.

    Unlike ``figma_get_design_context`` (style-focused, for writing code), this
    is comparison-focused: roles like heading/text/button/row/column so agents
    can spot missing sections, wrong copy, or wrong element order against
    ``browser_tool``'s snapshot output.

    Args:
        file_key: A Figma file key, or a full Figma file/design URL.
        node_id:  Node id to walk. Optional if ``file_key`` is a URL with
                  ``?node-id=...``.
        max_depth: Maximum recursion depth (default 12).

    Returns:
        Dict with ``file_key``, ``node_id``, and ``tree``.

    """
    file_key, parsed_node_id = parse_figma_reference(file_key)
    node_id = _normalize_node_id(node_id) or parsed_node_id
    if not node_id:
        raise ValueError(
            "node_id is required — pass a node id, or a Figma URL containing ?node-id=..."
        )

    document = _fetch_node_document(file_key, node_id)
    component_ids: set[str] = set()

    def _collect_ids(n: dict) -> None:
        if n.get("visible") is False or n.get("opacity", 1) == 0:
            return
        if n.get("type") == "INSTANCE" and n.get("componentId"):
            component_ids.add(n["componentId"])
        for child in n.get("children") or []:
            _collect_ids(child)

    _collect_ids(document)
    component_names = _batch_resolve_node_names(file_key, sorted(component_ids))
    return {
        "file_key": file_key,
        "node_id": node_id,
        "tree": _build_dom_tree_node(document, 0, max_depth, component_names),
    }


def _collect_interaction_edges(
    node: dict, name_by_id: dict[str, str], edges: list[dict]
) -> None:
    nid = node.get("id")
    if nid:
        name_by_id[nid] = node.get("name") or ""
    for interaction in node.get("interactions") or []:
        trigger = (interaction.get("trigger") or {}).get("type")
        for action in interaction.get("actions") or []:
            if action.get("type") != "NODE":
                continue
            dest = action.get("destinationId")
            if not dest:
                continue
            edges.append(
                {
                    "from": nid,
                    "fromName": node.get("name"),
                    "to": dest,
                    "toName": None,
                    "trigger": trigger,
                    "navigation": action.get("navigation"),
                }
            )
    for child in node.get("children") or []:
        _collect_interaction_edges(child, name_by_id, edges)


def figma_get_flow(file_key: str, node_id: str | None = None) -> dict:
    """Return the multi-screen flow for a design (prototype or inferred).

    When prototyping connections exist, returns an explicit graph of
    ``startingPoints`` + ``edges``. Otherwise falls back to ordering the
    node's direct children left-to-right / top-to-bottom by bounding box
    (``inferred: true``) — useful when a multi-step feature is laid out as
    sibling frames but has no wired prototype.

    Args:
        file_key: A Figma file key, or a full Figma file/design URL.
        node_id:  Node id to inspect. Optional if ``file_key`` is a URL with
                  ``?node-id=...``.

    Returns:
        Explicit flow graph, or an inferred ``steps`` list.

    """
    file_key, parsed_node_id = parse_figma_reference(file_key)
    node_id = _normalize_node_id(node_id) or parsed_node_id
    if not node_id:
        raise ValueError(
            "node_id is required — pass a node id, or a Figma URL containing ?node-id=..."
        )

    document = _fetch_node_document(file_key, node_id)
    name_by_id: dict[str, str] = {}
    edges: list[dict] = []
    _collect_interaction_edges(document, name_by_id, edges)

    starting_points: list[dict] = []
    for sp in document.get("flowStartingPoints") or []:
        starting_points.append(
            {
                "nodeId": sp.get("nodeId") or sp.get("id"),
                "name": sp.get("name") or name_by_id.get(sp.get("nodeId") or "", ""),
            }
        )
    if document.get("prototypeStartNodeID"):
        start_id = document["prototypeStartNodeID"]
        if not any(s.get("nodeId") == start_id for s in starting_points):
            starting_points.append(
                {"nodeId": start_id, "name": name_by_id.get(start_id, "")}
            )

    if starting_points or edges:
        for edge in edges:
            edge["toName"] = name_by_id.get(edge["to"])
        return {
            "file_key": file_key,
            "node_id": node_id,
            "inferred": False,
            "startingPoints": starting_points,
            "edges": edges,
        }

    children = document.get("children") or []
    steps = []
    for child in children:
        box = _box_from_node(child) or {"x": 0, "y": 0, "width": 0, "height": 0}
        steps.append(
            {
                "nodeId": child.get("id"),
                "name": child.get("name"),
                "box": box,
                "_sort": (box.get("y") or 0, box.get("x") or 0),
            }
        )
    steps.sort(key=lambda s: s.pop("_sort"))
    return {
        "file_key": file_key,
        "node_id": node_id,
        "inferred": True,
        "note": (
            "No prototype interactions found; steps ordered left-to-right / "
            "top-to-bottom by absoluteBoundingBox (position-based, not an "
            "explicit prototype connection)."
        ),
        "steps": steps,
    }


def _flatten_dom_text(tree: dict, out: list[str]) -> None:
    role = tree.get("role")
    chars = tree.get("characters")
    if chars and role in {"text", "heading"}:
        out.append(chars)
    elif chars and tree.get("type") == "TEXT":
        out.append(chars)
    for child in tree.get("children") or []:
        _flatten_dom_text(child, out)


def _extract_live_snapshot_texts(live_dom_text: str) -> list[str]:
    return [m.group(1) for m in _LIVE_SNAPSHOT_TEXT_RE.finditer(live_dom_text)]


def figma_diff_dom(
    file_key: str,
    node_id: str,
    live_dom_text: str,
    max_depth: int = 12,
) -> dict:
    """Score text/structure alignment between a Figma tree and a live snapshot.

    Pass the string returned by ``browser_tool``'s ``snapshot`` action
    (``parsed`` format: lines like ``role "quoted text" [ref=eN]``). This
    module does not import ``browser_tool`` — call it separately and pass the
    text in.

    Returns ``score`` (0–1), ``missing_in_live``, ``extra_in_live``, and text
    counts. Heuristic text/order-based only — use ``figma_diff_screenshot``
    for pixel-level visual diffing.
    """
    file_key, parsed_node_id = parse_figma_reference(file_key)
    node_id = _normalize_node_id(node_id) or parsed_node_id
    if not node_id:
        raise ValueError("node_id is required.")

    tree_result = figma_get_dom_tree(file_key, node_id=node_id, max_depth=max_depth)
    figma_texts: list[str] = []
    _flatten_dom_text(tree_result["tree"], figma_texts)
    live_texts = _extract_live_snapshot_texts(live_dom_text or "")

    matcher = difflib.SequenceMatcher(a=figma_texts, b=live_texts, autojunk=False)
    missing: list[str] = []
    extra: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in {"delete", "replace"}:
            missing.extend(figma_texts[i1:i2])
        if tag in {"insert", "replace"}:
            extra.extend(live_texts[j1:j2])

    score = matcher.ratio() if figma_texts and live_texts else 0.0
    return {
        "file_key": file_key,
        "node_id": node_id,
        "score": score,
        "missing_in_live": missing,
        "extra_in_live": extra,
        "figma_text_count": len(figma_texts),
        "live_text_count": len(live_texts),
    }


def _walk_style_candidates(
    node: dict, out: list[dict], parent_id: str | None = None
) -> None:
    if node.get("visible") is False or node.get("opacity", 1) == 0:
        return
    ntype = node.get("type")
    fills = [paint for paint in (node.get("fills") or []) if paint.get("visible", True)]
    strokes = [
        paint for paint in (node.get("strokes") or []) if paint.get("visible", True)
    ]
    effects = [
        effect for effect in (node.get("effects") or []) if effect.get("visible", True)
    ]
    has_visual = bool(
        fills or strokes or effects or node.get("cornerRadius") is not None
    )
    is_text = ntype == "TEXT"
    is_container = ntype in {
        "FRAME",
        "GROUP",
        "SECTION",
        "INSTANCE",
        "COMPONENT",
        "COMPONENT_SET",
    } and bool(node.get("children"))
    if is_text or has_visual or is_container:
        out.append(
            {
                **node,
                "_parent_id": parent_id,
                "_is_text": is_text,
                "_is_container": is_container,
            }
        )
    nid = node.get("id")
    for child in node.get("children") or []:
        _walk_style_candidates(child, out, parent_id=nid)


def _figma_box_to_image_rect(
    box: dict,
    root_box: dict,
    live_w: int,
    live_h: int,
) -> tuple[int, int, int, int]:
    rw = root_box.get("width") or 1
    rh = root_box.get("height") or 1
    x0 = int(round(((box.get("x") or 0) - (root_box.get("x") or 0)) / rw * live_w))
    y0 = int(round(((box.get("y") or 0) - (root_box.get("y") or 0)) / rh * live_h))
    x1 = int(
        round(
            ((box.get("x") or 0) + (box.get("width") or 0) - (root_box.get("x") or 0))
            / rw
            * live_w
        )
    )
    y1 = int(
        round(
            ((box.get("y") or 0) + (box.get("height") or 0) - (root_box.get("y") or 0))
            / rh
            * live_h
        )
    )
    return max(0, x0), max(0, y0), min(live_w, x1), min(live_h, y1)


def figma_diff_screenshot(
    file_key: str,
    node_id: str,
    live_screenshot_path: str,
    scale: float = 2.0,
    grid_size: int = 8,
    diff_threshold: int = 30,
) -> dict:
    """Pixel-level visual diff between a Figma frame and a live screenshot.

    Obtain ``live_screenshot_path`` via ``browser_tool`` screenshot with
    ``savePath="/tmp/...."`` (must be under ``/tmp/``, no ``..``). Does not
    import ``browser_tool``.

    Returns ``match_score``, ``diff_bbox``, a coarse ``grid`` breakdown, and
    heuristic ``element_mismatches`` attributed via Figma element boxes.
    """
    file_key, parsed_node_id = parse_figma_reference(file_key)
    node_id = _normalize_node_id(node_id) or parsed_node_id
    if not node_id:
        raise ValueError("node_id is required.")
    live_path = _validate_tmp_path(live_screenshot_path, "live_screenshot_path")

    shot = figma_get_screenshot(
        file_key, node_id=node_id, scale=scale, inline_base64=True
    )
    figma_img = Image.open(io.BytesIO(base64.b64decode(shot["base64_png"]))).convert(
        "RGB"
    )
    live_img = Image.open(live_path).convert("RGB")

    diff = pixel_diff(
        figma_img, live_img, grid_size=grid_size, diff_threshold=diff_threshold
    )
    live_w, live_h = diff["width"], diff["height"]
    mask = diff["mask"]
    match_score = diff["match_score"]
    diff_bbox = diff["diff_bbox"]
    grid = diff["grid"]
    flagged = diff["flagged_pixels"]
    # pixel_diff resized the Figma render to the live dimensions internally; do
    # the same here so the per-element colour sampling below indexes both arrays
    # with the same mask coordinates.
    figma_img = figma_img.resize((live_w, live_h), Image.Resampling.LANCZOS)

    design = figma_get_design_context(file_key, node_id=node_id)
    root = design["node"]
    root_box = root.get("box") or {"x": 0, "y": 0, "width": live_w, "height": live_h}
    candidates: list[dict] = []
    _walk_style_candidates(root, candidates)

    figma_arr = np.asarray(figma_img)
    live_arr = np.asarray(live_img)
    element_mismatches = []
    for cand in candidates:
        box = cand.get("box")
        if not box:
            continue
        x0, y0, x1, y1 = _figma_box_to_image_rect(box, root_box, live_w, live_h)
        if x1 <= x0 or y1 <= y0:
            continue
        region_mask = mask[y0:y1, x0:x1]
        if region_mask.size == 0:
            continue
        diff_ratio = float(region_mask.mean())
        if diff_ratio < _ELEMENT_DIFF_RATIO_THRESHOLD:
            continue
        figma_avg = _avg_color_hex(figma_arr[y0:y1, x0:x1])
        live_avg = _avg_color_hex(live_arr[y0:y1, x0:x1])
        color_delta = _rgb_distance(_hex_to_rgb(figma_avg), _hex_to_rgb(live_avg))
        if color_delta > 40:
            likely_cause = "color_mismatch"
        elif diff_ratio > 0.7:
            likely_cause = "missing_or_shifted"
        elif cand.get("type") == "TEXT" and color_delta <= 40:
            likely_cause = "text_or_font_mismatch"
        else:
            likely_cause = "minor_rendering_difference"
        element_mismatches.append(
            {
                "id": cand.get("id"),
                "name": cand.get("name"),
                "type": cand.get("type"),
                "diff_ratio": round(diff_ratio, 4),
                "figma_avg_color": figma_avg,
                "live_avg_color": live_avg,
                "likely_cause": likely_cause,
            }
        )
    element_mismatches.sort(key=lambda e: e["diff_ratio"], reverse=True)
    element_mismatches = element_mismatches[:20]

    return {
        "file_key": file_key,
        "node_id": node_id,
        "match_score": round(match_score, 4),
        "diff_bbox": diff_bbox,
        "flagged_pixels": flagged,
        "grid": grid,
        "element_mismatches": element_mismatches,
        "note": (
            "element_mismatches are heuristic, coordinate-mapping-based "
            "attributions — not a guarantee of the exact CSS rule at fault."
        ),
    }


def _parse_gradient_stops(background_image: str | None) -> list[dict]:
    if not background_image or background_image == "none":
        return []
    stops = []
    for m in _GRADIENT_STOP_RE.finditer(background_image):
        stops.append(
            {
                "color": _parse_css_color(m.group(1)),
                "position": float(m.group(2) or 0) / 100.0,
            }
        )
    return stops


def _solid_fill_hex(node: dict) -> str | None:
    for fill in node.get("fills") or []:
        if fill.get("type") == "SOLID" and fill.get("color"):
            return fill["color"]
    return None


def _gradient_stops_from_node(node: dict) -> list[dict] | None:
    for fill in node.get("fills") or []:
        if fill.get("type", "").startswith("GRADIENT") and fill.get("stops"):
            return fill["stops"]
    return None


def _expected_radii(node: dict) -> tuple[float, float, float, float] | None:
    if node.get("rectangleCornerRadii"):
        r = node["rectangleCornerRadii"]
        if len(r) == 4:
            return tuple(float(x) for x in r)
    if node.get("cornerRadius") is not None:
        v = float(node["cornerRadius"])
        return (v, v, v, v)
    return None


def _figma_shadows(node: dict) -> list[dict]:
    out = []
    for e in node.get("effects") or []:
        if e.get("type") not in {"DROP_SHADOW", "INNER_SHADOW"}:
            continue
        offset = e.get("offset") or {}
        out.append(
            {
                "color": e.get("color"),
                "offsetX": float(offset.get("x") or 0),
                "offsetY": float(offset.get("y") or 0),
                "blur": float(e.get("radius") or 0),
                "spread": float(e.get("spread") or 0),
            }
        )
    return out


def _element_label(node: dict) -> str:
    chars = (node.get("characters") or "").strip()
    if chars:
        return chars[:40] + ("…" if len(chars) > 40 else "")
    return node.get("name") or node.get("id") or "element"


def _diff_styles_for_pair(figma: dict, live: dict, tolerance: dict) -> list[dict]:
    mismatches: list[dict] = []
    label = _element_label(figma)
    styles = live.get("styles") or {}
    px_tol = tolerance.get("px", _PX_TOLERANCE)
    lh_tol = tolerance.get("line_height_ratio", _LINE_HEIGHT_RATIO_TOLERANCE)

    if figma.get("_is_text") or figma.get("type") == "TEXT":
        ts = figma.get("textStyle") or {}
        live_size = _parse_px(styles.get("fontSize"))
        exp_size = ts.get("fontSize")
        if (
            exp_size is not None
            and live_size is not None
            and abs(exp_size - live_size) > px_tol
        ):
            mismatches.append(
                {
                    "element": label,
                    "property": "font-size",
                    "expected": f"{exp_size}px",
                    "actual": styles.get("fontSize"),
                }
            )
        live_weight = _parse_font_weight(styles.get("fontWeight"))
        exp_weight = ts.get("fontWeight")
        if (
            exp_weight is not None
            and live_weight is not None
            and abs(float(exp_weight) - live_weight) > 50
        ):
            mismatches.append(
                {
                    "element": label,
                    "property": "font-weight",
                    "expected": str(exp_weight),
                    "actual": styles.get("fontWeight"),
                }
            )
        live_lh = _parse_px(styles.get("lineHeight"))
        exp_lh = ts.get("lineHeightPx")
        if (
            exp_lh is not None
            and live_lh is not None
            and abs(exp_lh - live_lh) > px_tol
        ):
            ratio_exp = (exp_lh / exp_size) if exp_size else None
            ratio_act = (live_lh / live_size) if live_size else None
            if (
                ratio_exp is None
                or ratio_act is None
                or abs(ratio_exp - ratio_act) > lh_tol
            ):
                mismatches.append(
                    {
                        "element": label,
                        "property": "line-height",
                        "expected": f"{exp_lh}px"
                        + (f" ({ratio_exp:.2f})" if ratio_exp else ""),
                        "actual": f"{live_lh}px"
                        + (f" ({ratio_act:.2f})" if ratio_act else ""),
                    }
                )
        live_ls = _parse_px(styles.get("letterSpacing"))
        exp_ls = ts.get("letterSpacing")
        if (
            exp_ls is not None
            and live_ls is not None
            and abs(float(exp_ls) - live_ls) > px_tol
        ):
            mismatches.append(
                {
                    "element": label,
                    "property": "letter-spacing",
                    "expected": f"{exp_ls}px",
                    "actual": styles.get("letterSpacing"),
                }
            )
        exp_color = _solid_fill_hex(figma)
        live_color = _parse_css_color(styles.get("color"))
        if exp_color and live_color and not _colors_close(exp_color, live_color):
            mismatches.append(
                {
                    "element": label,
                    "property": "color",
                    "expected": exp_color,
                    "actual": live_color,
                }
            )

    grad_stops = _gradient_stops_from_node(figma)
    if grad_stops:
        live_stops = _parse_gradient_stops(styles.get("backgroundImage"))
        if len(live_stops) != len(grad_stops):
            mismatches.append(
                {
                    "element": label,
                    "property": "background-image",
                    "expected": f"{len(grad_stops)} gradient stops",
                    "actual": f"{len(live_stops)} gradient stops",
                }
            )
        else:
            for i, (exp, act) in enumerate(zip(grad_stops, live_stops)):
                if not _colors_close(exp.get("color"), act.get("color")):
                    mismatches.append(
                        {
                            "element": label,
                            "property": f"background-image[{i}]",
                            "expected": exp.get("color"),
                            "actual": act.get("color"),
                        }
                    )
    else:
        exp_bg = _solid_fill_hex(figma)
        live_bg = _parse_css_color(styles.get("backgroundColor"))
        if exp_bg and live_bg and not _colors_close(exp_bg, live_bg):
            mismatches.append(
                {
                    "element": label,
                    "property": "background-color",
                    "expected": exp_bg,
                    "actual": live_bg,
                }
            )

    exp_radii = _expected_radii(figma)
    live_radii = _parse_border_radius(styles.get("borderRadius"))
    if exp_radii and live_radii:
        for i, (e, a) in enumerate(zip(exp_radii, live_radii)):
            if abs(e - a) > px_tol:
                mismatches.append(
                    {
                        "element": label,
                        "property": "border-radius",
                        "expected": f"{exp_radii[0]}px {exp_radii[1]}px {exp_radii[2]}px {exp_radii[3]}px",
                        "actual": styles.get("borderRadius"),
                    }
                )
                break

    if figma.get("strokeWeight") is not None:
        live_bw = _parse_px(styles.get("borderWidth"))
        if live_bw is not None and abs(float(figma["strokeWeight"]) - live_bw) > px_tol:
            mismatches.append(
                {
                    "element": label,
                    "property": "border-width",
                    "expected": f"{figma['strokeWeight']}px",
                    "actual": styles.get("borderWidth"),
                }
            )
    if figma.get("strokes"):
        exp_bc = (
            figma["strokes"][0].get("color")
            if figma["strokes"][0].get("type") == "SOLID"
            else None
        )
        live_bc = _parse_css_color(styles.get("borderColor"))
        if exp_bc and live_bc and not _colors_close(exp_bc, live_bc):
            mismatches.append(
                {
                    "element": label,
                    "property": "border-color",
                    "expected": exp_bc,
                    "actual": live_bc,
                }
            )

    exp_shadows = _figma_shadows(figma)
    live_shadows = _parse_box_shadows(styles.get("boxShadow"))
    if exp_shadows or live_shadows:
        if len(exp_shadows) != len(live_shadows):
            mismatches.append(
                {
                    "element": label,
                    "property": "box-shadow",
                    "expected": f"{len(exp_shadows)} shadow layers",
                    "actual": f"{len(live_shadows)} shadow layers"
                    if live_shadows
                    else "missing",
                }
            )
        else:
            for i, (exp, act) in enumerate(zip(exp_shadows, live_shadows)):
                if (
                    abs(exp["offsetX"] - act["offsetX"]) > px_tol
                    or abs(exp["offsetY"] - act["offsetY"]) > px_tol
                    or abs(exp["blur"] - act["blur"]) > px_tol
                    or (
                        exp.get("color")
                        and act.get("color")
                        and not _colors_close(exp["color"], act["color"])
                    )
                ):
                    mismatches.append(
                        {
                            "element": label,
                            "property": f"box-shadow[{i}]",
                            "expected": f"{exp['offsetX']}px {exp['offsetY']}px {exp['blur']}px {exp.get('color')}",
                            "actual": f"{act['offsetX']}px {act['offsetY']}px {act['blur']}px {act.get('color')}",
                        }
                    )
    return mismatches


def _renorm_child(child_box: dict, parent_box: dict) -> dict:
    pw = parent_box.get("width") or 1e-9
    ph = parent_box.get("height") or 1e-9
    return {
        "x": (child_box.get("x", 0) - parent_box.get("x", 0)) / pw,
        "y": (child_box.get("y", 0) - parent_box.get("y", 0)) / ph,
        "width": child_box.get("width", 0) / pw,
        "height": child_box.get("height", 0) / ph,
    }


def _live_in_parent(live_box: dict, parent_box: dict) -> bool:
    cx = live_box.get("x", 0) + live_box.get("width", 0) / 2
    cy = live_box.get("y", 0) + live_box.get("height", 0) / 2
    return parent_box.get("x", 0) <= cx <= parent_box.get("x", 0) + parent_box.get(
        "width", 0
    ) and parent_box.get("y", 0) <= cy <= parent_box.get("y", 0) + parent_box.get(
        "height", 0
    )


def figma_diff_styles(
    file_key: str,
    node_id: str,
    live_computed_styles: list[dict] | str,
    tolerance: dict | None = None,
) -> dict:
    """Exact CSS property diffs between Figma design values and live computed styles.

    ``live_computed_styles`` should be the list produced by this evaluate snippet
    (via ``browser_tool act kind=evaluate``)::

        (() => {
          const out = [];
          const vw = document.documentElement.clientWidth;
          const vh = document.documentElement.clientHeight;
          document.querySelectorAll('body *').forEach(el => {
            const rect = el.getBoundingClientRect();
            if (rect.width === 0 || rect.height === 0) return;
            const cs = getComputedStyle(el);
            out.push({
              text: el.children.length === 0 ? (el.textContent || '').trim() : null,
              nodeId: el.getAttribute('data-figma-node-id') || null,
              box: { x: rect.x / vw, y: rect.y / vh, width: rect.width / vw, height: rect.height / vh },
              styles: {
                fontFamily: cs.fontFamily, fontSize: cs.fontSize, fontWeight: cs.fontWeight,
                lineHeight: cs.lineHeight, letterSpacing: cs.letterSpacing, color: cs.color,
                backgroundColor: cs.backgroundColor, backgroundImage: cs.backgroundImage,
                borderRadius: cs.borderRadius, borderWidth: cs.borderWidth,
                borderColor: cs.borderColor, boxShadow: cs.boxShadow,
              },
            });
          });
          return JSON.stringify(out);
        })()

    Correlation tiers: exact ``data-figma-node-id`` → exact text → fuzzy text →
    geometry (mutual-NN + reading-order tie-break + local re-normalization).
    Returns ``match_score`` as the share of correlated elements with no style
    mismatch, plus detailed mismatches and unmatched elements.
    """
    file_key, parsed_node_id = parse_figma_reference(file_key)
    node_id = _normalize_node_id(node_id) or parsed_node_id
    if not node_id:
        raise ValueError("node_id is required.")
    if isinstance(live_computed_styles, str):
        live_computed_styles = json.loads(live_computed_styles)
    if not isinstance(live_computed_styles, list):
        raise ValueError("live_computed_styles must be a list (or JSON list string).")

    tol = tolerance or {}
    design = figma_get_design_context(file_key, node_id=node_id)
    root = design["node"]
    root_box = root.get("box") or {"x": 0, "y": 0, "width": 1, "height": 1}

    candidates: list[dict] = []
    _walk_style_candidates(root, candidates)
    for cand in candidates:
        box = cand.get("box") or {"x": 0, "y": 0, "width": 0, "height": 0}
        cand["box"] = _normalize_box(box, root_box)
        cand["_abs_box"] = box

    live_pool = [dict(e, _idx=i) for i, e in enumerate(live_computed_styles)]
    for entry in live_pool:
        entry.setdefault("box", {"x": 0, "y": 0, "width": 0, "height": 0})

    matched: list[dict] = []
    used_figma: set[str] = set()
    used_live: set[int] = set()

    # Tier 0: exact ID
    live_by_id = {e.get("nodeId"): e for e in live_pool if e.get("nodeId")}
    for cand in candidates:
        cid = cand.get("id")
        if cid and cid in live_by_id and cid not in used_figma:
            live = live_by_id[cid]
            if live["_idx"] in used_live:
                continue
            used_figma.add(cid)
            used_live.add(live["_idx"])
            matched.append(
                {"figma": cand, "live": live, "match_type": "id", "confidence": "high"}
            )

    # Tier 1: exact text
    live_by_text: dict[str, list[dict]] = {}
    for e in live_pool:
        if e["_idx"] in used_live:
            continue
        t = (e.get("text") or "").strip()
        if t:
            live_by_text.setdefault(t, []).append(e)
    for cand in candidates:
        if cand.get("id") in used_figma:
            continue
        if not (cand.get("_is_text") or cand.get("type") == "TEXT"):
            continue
        text = (cand.get("characters") or "").strip()
        if text and text in live_by_text and live_by_text[text]:
            live = live_by_text[text].pop(0)
            used_figma.add(cand["id"])
            used_live.add(live["_idx"])
            matched.append(
                {
                    "figma": cand,
                    "live": live,
                    "match_type": "exact",
                    "confidence": "high",
                }
            )

    # Tier 2: fuzzy text
    rem_text_f = [
        c
        for c in candidates
        if c.get("id") not in used_figma
        and (c.get("_is_text") or c.get("type") == "TEXT")
    ]
    rem_text_l = [
        e
        for e in live_pool
        if e["_idx"] not in used_live and (e.get("text") or "").strip()
    ]
    fuzzy_scores: list[tuple[float, dict, dict]] = []
    for f in rem_text_f:
        ft = _strip_ellipsis((f.get("characters") or "").strip())
        if not ft:
            continue
        for live in rem_text_l:
            lt = _strip_ellipsis((live.get("text") or "").strip())
            if not lt:
                continue
            if ft.startswith(lt) or lt.startswith(ft):
                ratio = 1.0
            else:
                ratio = difflib.SequenceMatcher(None, ft, lt).ratio()
            if ratio >= _FUZZY_TEXT_THRESHOLD:
                fuzzy_scores.append((ratio, f, live))
    fuzzy_scores.sort(key=lambda x: x[0], reverse=True)
    for ratio, f, live in fuzzy_scores:
        if f.get("id") in used_figma or live["_idx"] in used_live:
            continue
        used_figma.add(f["id"])
        used_live.add(live["_idx"])
        matched.append(
            {"figma": f, "live": live, "match_type": "fuzzy", "confidence": "high"}
        )

    # Tier 3: geometry (global, then local re-normalization for container children)
    rem_f = [c for c in candidates if c.get("id") not in used_figma]
    rem_l = [e for e in live_pool if e["_idx"] not in used_live]
    for f, live, conf, tie in _correlate_geometry(rem_f, rem_l):
        if f.get("id") in used_figma or live["_idx"] in used_live:
            continue
        used_figma.add(f["id"])
        used_live.add(live["_idx"])
        entry = {
            "figma": f,
            "live": live,
            "match_type": "geometry",
            "confidence": conf,
        }
        if tie:
            entry["tie_broken_by"] = tie
        matched.append(entry)

    # Local ancestor-relative pass for unmatched children of matched containers
    matched_by_id = {m["figma"]["id"]: m for m in matched}
    still_f = [c for c in candidates if c.get("id") not in used_figma]
    still_l = [e for e in live_pool if e["_idx"] not in used_live]
    local_f: list[dict] = []
    local_l: list[dict] = []
    for child in still_f:
        parent_id = child.get("_parent_id")
        if not parent_id or parent_id not in matched_by_id:
            continue
        parent_match = matched_by_id[parent_id]
        parent_f_box = parent_match["figma"]["box"]
        parent_l_box = parent_match["live"]["box"]
        child = dict(child)
        child["_local_box"] = _renorm_child(child["box"], parent_f_box)
        local_f.append(child)
        # live candidates inside parent
        for live in still_l:
            if live["_idx"] in used_live:
                continue
            if not _live_in_parent(live["box"], parent_l_box):
                continue
            live2 = dict(live)
            live2["_local_box"] = _renorm_child(live["box"], parent_l_box)
            if live2 not in local_l and live2["_idx"] not in {
                x["_idx"] for x in local_l
            }:
                local_l.append(live2)
    if local_f and local_l:
        for f, live, conf, tie in _correlate_geometry(
            local_f, local_l, use_local_boxes=True
        ):
            if f.get("id") in used_figma or live["_idx"] in used_live:
                continue
            used_figma.add(f["id"])
            used_live.add(live["_idx"])
            entry = {
                "figma": f,
                "live": live,
                "match_type": "geometry",
                "confidence": conf,
            }
            if tie:
                entry["tie_broken_by"] = tie
            matched.append(entry)

    mismatches: list[dict] = []
    for m in matched:
        for diff in _diff_styles_for_pair(m["figma"], m["live"], tol):
            diff["figma_id"] = m["figma"].get("id")
            diff["match_type"] = m["match_type"]
            diff["confidence"] = m.get("confidence", "high")
            if m.get("tie_broken_by"):
                diff["tie_broken_by"] = m["tie_broken_by"]
            mismatches.append(diff)

    unmatched_figma = [
        {"id": c.get("id"), "name": c.get("name"), "type": c.get("type")}
        for c in candidates
        if c.get("id") not in used_figma
    ]
    unmatched_live = [
        {"text": e.get("text"), "nodeId": e.get("nodeId"), "box": e.get("box")}
        for e in live_pool
        if e["_idx"] not in used_live
    ]
    mismatched_ids = {item.get("figma_id") for item in mismatches}
    clean_matches = max(0, len(matched) - len(mismatched_ids))
    # A clean match on one easy element must not hide an otherwise-unmatched
    # Figma frame. Extra live wrappers are handled by DOM/screenshot evidence,
    # while every Figma visual candidate must be represented here.
    match_score = clean_matches / len(candidates) if candidates else 0.0
    figma_coverage = len(matched) / len(candidates) if candidates else 0.0

    return {
        "file_key": file_key,
        "node_id": node_id,
        "match_score": round(match_score, 4),
        "matched_count": len(matched),
        "figma_element_count": len(candidates),
        "live_element_count": len(live_pool),
        "figma_coverage": round(figma_coverage, 4),
        "mismatches": mismatches,
        "unmatched_figma_elements": unmatched_figma,
        "unmatched_live_elements": unmatched_live,
    }


_ALL_FIGMA_TOOLS = [
    figma_whoami,
    figma_get_metadata,
    figma_get_design_context,
    figma_get_variable_defs,
    figma_get_screenshot,
    figma_download_assets,
    figma_get_code_connect_map,
    figma_add_code_connect_map,
    figma_get_components,
    figma_get_dom_tree,
    figma_get_flow,
    figma_diff_dom,
    figma_diff_screenshot,
    figma_diff_styles,
]


def build_figma_tools(tool_filter: list[str] | None = None) -> list:
    """Return the local Figma FunctionTools, or ``[]`` when unconfigured.

    Args:
        tool_filter: Optional allowlist of Figma tool function names (e.g.
            ``["figma_get_design_context", "figma_get_screenshot"]``). When
            provided, only those tools are returned. Prefer the
            settings-driven ``FIGMA_TOOLS`` CSV when wiring agents.

    Returns:
        List of Figma tool callables, or ``[]`` when ``FIGMA_ACCESS_TOKEN``
        is unset so agents boot cleanly without Figma.

    """
    token = (settings.FIGMA_ACCESS_TOKEN or "").strip()
    if not token:
        logger.info("figma_tools_disabled_figma_access_token_not_set")
        return []
    if tool_filter is None:
        return list(_ALL_FIGMA_TOOLS)
    allowed = set(tool_filter)
    return [tool for tool in _ALL_FIGMA_TOOLS if tool.__name__ in allowed]
