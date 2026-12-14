"""Compare a built page against a captured reference — no Figma required.

Background
----------
``figma_diff_screenshot`` / ``figma_diff_styles`` can only score a build against a
*Figma* frame: both take ``file_key`` + ``node_id`` and fetch from the Figma API. When
the design target is a real website (a reference site being matched or cloned), there
was no way to score fidelity, so "compare the rendered app against the reference
screenshots" was an eyeball judgement.

These two tools close that gap using the same primitives as the Figma path
(``src.tools.visual_diff_common``):

* ``compare_screenshots`` — pixel diff between two saved PNGs.
* ``compare_computed_styles`` — CSS property diff between two ``live_computed_styles``
  dumps, i.e. the same ``browser_tool`` evaluate payload on both sides.

Both are symmetric: whichever page you call "baseline" is just the one you are trying
to match.
"""

from __future__ import annotations

import json
from typing import Any

from PIL import Image

from src.logging import get_logger
from src.tools.visual_diff_common import (
    colors_close,
    correlate_geometry,
    parse_border_radius,
    parse_box_shadows,
    parse_css_color,
    parse_font_weight,
    parse_px,
    pixel_diff,
    strip_ellipsis,
    validate_tmp_path,
)

logger = get_logger(__name__)

_DEFAULT_TOLERANCE = {
    "px": 1.0,
    "color_rgb": 12.0,
    "line_height_ratio": 0.02,
    # Boxes in a live_computed_styles dump are viewport fractions, so this is
    # "1 % of the viewport" rather than a pixel count.
    "box": 0.01,
}
_MAX_REPORTED_MISMATCHES = 100
_PX_PROPS = ("fontSize", "letterSpacing", "borderWidth")
_COLOR_PROPS = ("color", "backgroundColor", "borderColor")
_BOX_DIMS = ("x", "y", "width", "height")


def compare_screenshots(
    baseline_path: str,
    candidate_path: str,
    grid_size: int = 8,
    diff_threshold: int = 30,
) -> dict:
    """Pixel-level visual diff between two saved screenshots.

    Use this to score a rebuilt page against a screenshot of the page it is meant to
    match — e.g. a reference capture in an OpenSpec change folder versus the running
    app. Save both with ``browser_tool`` ``screenshot`` + ``savePath`` (under ``/tmp/``)
    first. ``baseline`` is resized to the candidate's dimensions before comparing, so
    differing viewport scales do not by themselves count as a mismatch.

    Args:
        baseline_path: PNG/JPEG to match against (the reference capture).
        candidate_path: PNG/JPEG of what was actually built.
        grid_size: Grid resolution for the coarse per-region breakdown (default 8 → an
                   8x8 grid), useful for locating *where* the pages diverge.
        diff_threshold: Per-channel value difference before a pixel counts as different
                        (default 30). Raise it to ignore antialiasing/compression noise.

    Returns:
        Dict with ``match_score`` (1.0 = identical), ``diff_bbox`` (None when
        identical), ``grid`` (cells with a non-zero ``diff_ratio``),
        ``flagged_pixels``, and the compared ``width``/``height``.

    """
    baseline = validate_tmp_path(baseline_path, "baseline_path")
    candidate = validate_tmp_path(candidate_path, "candidate_path")

    with Image.open(baseline) as baseline_img, Image.open(candidate) as candidate_img:
        diff = pixel_diff(
            baseline_img,
            candidate_img,
            grid_size=grid_size,
            diff_threshold=diff_threshold,
        )

    match_score = round(diff["match_score"], 4)
    logger.info(
        "screenshots_compared",
        baseline=baseline_path,
        candidate=candidate_path,
        match_score=match_score,
    )
    return {
        "baseline_path": baseline_path,
        "candidate_path": candidate_path,
        "match_score": match_score,
        "diff_bbox": diff["diff_bbox"],
        "grid": diff["grid"],
        "flagged_pixels": diff["flagged_pixels"],
        "width": diff["width"],
        "height": diff["height"],
        # The raw boolean mask is deliberately dropped — it is a full-resolution
        # array, useless in a tool result and large enough to matter.
    }


def _as_items(value: list[dict] | str, label: str) -> list[dict]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, ValueError) as exc:
            raise ValueError(f"{label} is not valid JSON: {exc}") from exc
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list (or a JSON list string).")
    items: list[dict] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        box = entry.get("box") or {}
        items.append(
            {
                "text": (entry.get("text") or "").strip(),
                "box": box if isinstance(box, dict) else {},
                "styles": entry.get("styles") or {},
                # correlate_geometry compares text-ness across the two pools.
                "_is_text": bool((entry.get("text") or "").strip()),
            }
        )
    return items


def _text_key(item: dict) -> str:
    return strip_ellipsis(item["text"]).casefold()


def _pair_by_text(
    baseline: list[dict], candidate: list[dict]
) -> tuple[list[tuple[dict, dict, str]], list[dict], list[dict]]:
    """Pair items with identical text, in document order. Returns pairs + leftovers."""
    buckets: dict[str, list[dict]] = {}
    for item in candidate:
        if item["text"]:
            buckets.setdefault(_text_key(item), []).append(item)

    pairs: list[tuple[dict, dict, str]] = []
    unmatched_baseline: list[dict] = []
    for item in baseline:
        bucket = buckets.get(_text_key(item)) if item["text"] else None
        if bucket:
            pairs.append((item, bucket.pop(0), "exact_text"))
        else:
            unmatched_baseline.append(item)

    matched_candidates = {id(c) for _, c, _ in pairs}
    unmatched_candidate = [c for c in candidate if id(c) not in matched_candidates]
    return pairs, unmatched_baseline, unmatched_candidate


def _diff_font_family(baseline: str | None, candidate: str | None) -> bool:
    """True when the *effective* font differs (first family, quotes/case ignored)."""

    def first(value: str | None) -> str:
        if not value:
            return ""
        return value.split(",")[0].strip().strip("\"'").casefold()

    return first(baseline) != first(candidate)


def _line_height_mismatch(
    baseline: dict, candidate: dict, ratio_tol: float, px_tol: float
) -> bool:
    b_lh, c_lh = (
        parse_px(baseline.get("lineHeight")),
        parse_px(candidate.get("lineHeight")),
    )
    if b_lh is None or c_lh is None:
        return False
    b_fs, c_fs = parse_px(baseline.get("fontSize")), parse_px(candidate.get("fontSize"))
    if b_fs and c_fs and b_fs > 0 and c_fs > 0:
        # Compare the ratio, so a proportional font-size change is not double
        # reported as a line-height bug too.
        return abs((b_lh / b_fs) - (c_lh / c_fs)) > ratio_tol
    return abs(b_lh - c_lh) > px_tol


def _style_mismatches(baseline: dict, candidate: dict, tolerance: dict) -> list[dict]:
    """Every differing CSS property between two computed-style dicts."""
    px_tol = tolerance["px"]
    color_tol = tolerance["color_rgb"]
    out: list[dict] = []

    def report(prop: str) -> None:
        out.append(
            {
                "property": prop,
                "baseline": baseline.get(prop),
                "candidate": candidate.get(prop),
            }
        )

    if _diff_font_family(baseline.get("fontFamily"), candidate.get("fontFamily")):
        report("fontFamily")

    for prop in _PX_PROPS:
        b, c = parse_px(baseline.get(prop)), parse_px(candidate.get(prop))
        if b is not None and c is not None and abs(b - c) > px_tol:
            report(prop)

    b_w, c_w = (
        parse_font_weight(baseline.get("fontWeight")),
        parse_font_weight(candidate.get("fontWeight")),
    )
    if b_w is not None and c_w is not None and b_w != c_w:
        report("fontWeight")

    if _line_height_mismatch(
        baseline, candidate, tolerance["line_height_ratio"], px_tol
    ):
        report("lineHeight")

    for prop in _COLOR_PROPS:
        b_color = parse_css_color(baseline.get(prop))
        c_color = parse_css_color(candidate.get(prop))
        if not colors_close(b_color, c_color, color_tol):
            report(prop)

    b_radius = parse_border_radius(baseline.get("borderRadius"))
    c_radius = parse_border_radius(candidate.get("borderRadius"))
    if b_radius and c_radius:
        if any(abs(b - c) > px_tol for b, c in zip(b_radius, c_radius, strict=False)):
            report("borderRadius")
    elif bool(b_radius) != bool(c_radius):
        report("borderRadius")

    b_shadows = parse_box_shadows(baseline.get("boxShadow"))
    c_shadows = parse_box_shadows(candidate.get("boxShadow"))
    if len(b_shadows) != len(c_shadows):
        report("boxShadow")
    else:
        for b_layer, c_layer in zip(b_shadows, c_shadows, strict=False):
            offsets_differ = any(
                abs(b_layer[k] - c_layer[k]) > px_tol
                for k in ("offsetX", "offsetY", "blur", "spread")
            )
            if offsets_differ or not colors_close(
                b_layer["color"], c_layer["color"], color_tol
            ):
                report("boxShadow")
                break

    # Only presence is compared: the same image served from a rewritten local
    # path is not a design mismatch, a missing background is.
    if bool(_background_image(baseline)) != bool(_background_image(candidate)):
        report("backgroundImage")

    return out


def _background_image(styles: dict) -> str:
    value = (styles.get("backgroundImage") or "").strip()
    return "" if value in {"", "none"} else value


def _box_mismatch(baseline: dict, candidate: dict, tol: float) -> dict | None:
    diffs = {
        dim: round(abs((baseline.get(dim) or 0) - (candidate.get(dim) or 0)), 4)
        for dim in _BOX_DIMS
    }
    worst = max(diffs.values()) if diffs else 0.0
    if worst <= tol:
        return None
    return {
        "property": "box",
        "baseline": {d: baseline.get(d) for d in _BOX_DIMS},
        "candidate": {d: candidate.get(d) for d in _BOX_DIMS},
        "max_delta": worst,
    }


def compare_computed_styles(
    baseline: list[dict] | str,
    candidate: list[dict] | str,
    tolerance: dict | None = None,
) -> dict:
    """CSS property diff between two ``live_computed_styles`` dumps.

    Use this to check a rebuilt page against a computed-style capture of the page it is
    meant to match: it reports the exact properties that differ (font, size, weight,
    colours, radius, shadow, geometry) instead of a single pixel score, so the fix is
    actionable. Capture both sides with the same ``browser_tool`` evaluate snippet —
    pass ``savePath`` so a real page's dump is not truncated — then read the two files
    and pass their contents here.

    Each entry must look like ``{"text": str|null, "box": {x, y, width, height},
    "styles": {...}}`` with ``box`` values as viewport fractions, which is what the
    documented snippet produces. Elements are correlated by exact text first, then by
    geometry (mutual nearest-neighbour), the same way the Figma style diff does it.
    Leftover same-size elements are finally paired in reading order and marked
    ``confidence: "low"`` — treat those mismatches as weak evidence, since two
    unrelated elements can end up paired that way.

    Args:
        baseline: Dump of the page being matched (list or JSON list string).
        candidate: Dump of the page that was built.
        tolerance: Optional overrides for ``px`` (default 1.0), ``color_rgb`` (12.0),
                   ``line_height_ratio`` (0.02), and ``box`` (0.01 = 1 % of viewport).

    Returns:
        Dict with ``match_score`` (share of correlated elements with no differing
        property), ``correlated``, ``mismatches`` (per element: its ``text``,
        correlation ``confidence``, and the differing ``properties``),
        ``unmatched_baseline``/``unmatched_candidate`` counts, and
        ``mismatch_summary`` — a per-property count, which is usually the fastest read
        (e.g. ``{"fontFamily": 42}`` means one wrong font, not 42 separate bugs).

    """
    tol = {**_DEFAULT_TOLERANCE, **(tolerance or {})}
    baseline_items = _as_items(baseline, "baseline")
    candidate_items = _as_items(candidate, "candidate")
    if not baseline_items or not candidate_items:
        raise ValueError("baseline and candidate must each contain at least one entry.")

    pairs, rest_baseline, rest_candidate = _pair_by_text(
        baseline_items, candidate_items
    )
    # correlate_geometry yields (baseline, candidate, confidence, tie_broken_by);
    # the tie-break reason is not surfaced here.
    for b_item, c_item, confidence, _tie_broken_by in correlate_geometry(
        rest_baseline, rest_candidate
    ):
        pairs.append((b_item, c_item, confidence))

    mismatches: list[dict] = []
    summary: dict[str, int] = {}
    clean = 0

    for b_item, c_item, confidence in pairs:
        properties = _style_mismatches(b_item["styles"], c_item["styles"], tol)
        box_diff = _box_mismatch(b_item["box"], c_item["box"], tol["box"])
        if box_diff:
            properties.append(box_diff)
        if not properties:
            clean += 1
            continue
        for entry in properties:
            summary[entry["property"]] = summary.get(entry["property"], 0) + 1
        mismatches.append(
            {
                "text": b_item["text"] or None,
                "confidence": confidence,
                "box": b_item["box"],
                "properties": properties,
            }
        )

    matched_baseline = {id(b) for b, _c, _conf in pairs}
    matched_candidate = {id(c) for _b, c, _conf in pairs}
    correlated = len(pairs)
    match_score = round(clean / correlated, 4) if correlated else 0.0

    # Worst first: the elements with the most differing properties are where a
    # rebuild diverged most from the reference.
    mismatches.sort(key=lambda m: len(m["properties"]), reverse=True)
    truncated = len(mismatches) > _MAX_REPORTED_MISMATCHES

    logger.info(
        "computed_styles_compared",
        correlated=correlated,
        clean=clean,
        match_score=match_score,
    )
    result: dict[str, Any] = {
        "match_score": match_score,
        "correlated": correlated,
        "clean": clean,
        "mismatch_summary": dict(
            sorted(summary.items(), key=lambda kv: kv[1], reverse=True)
        ),
        "mismatches": mismatches[:_MAX_REPORTED_MISMATCHES],
        "mismatches_truncated": truncated,
        "unmatched_baseline": len(
            [b for b in baseline_items if id(b) not in matched_baseline]
        ),
        "unmatched_candidate": len(
            [c for c in candidate_items if id(c) not in matched_candidate]
        ),
    }
    return result


_ALL_VISUAL_DIFF_TOOLS = [compare_screenshots, compare_computed_styles]


def build_visual_diff_tools(tool_filter: list[str] | None = None) -> list:
    """Return the visual-diff tools, optionally filtered by name."""
    if tool_filter is None:
        return list(_ALL_VISUAL_DIFF_TOOLS)
    wanted = set(tool_filter)
    return [tool for tool in _ALL_VISUAL_DIFF_TOOLS if tool.__name__ in wanted]
