"""Provider-agnostic visual/CSS diff primitives.

Extracted verbatim from ``figma_tools`` so the same comparison machinery can back
a non-Figma baseline — e.g. diffing a rebuilt page against a capture of the
reference site it was cloned from (see ``visual_diff_tools``). ``figma_tools``
imports these back under its original private names, so its behaviour is
unchanged.

Nothing here knows about Figma: boxes are plain ``{x, y, width, height}`` dicts,
colours/lengths are CSS strings, and images are PIL images.
"""

from __future__ import annotations

import math
import re
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops

_RGB_RE = re.compile(
    r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)",
    re.IGNORECASE,
)
_SHADOW_LAYER_RE = re.compile(
    r"(rgba?\([^)]+\)|#[0-9a-fA-F]{3,8})"
    r"\s+(-?[\d.]+px)\s+(-?[\d.]+px)\s+(-?[\d.]+px)"
    r"(?:\s+(-?[\d.]+px))?",
    re.IGNORECASE,
)
_PX_RE = re.compile(r"^(-?[\d.]+)px$", re.IGNORECASE)
_IOU_THRESHOLD = 0.5
_SIZE_RATIO_MAX = 3.0
_COLOR_RGB_TOLERANCE = 12.0
_PX_TOLERANCE = 1.0
_LINE_HEIGHT_RATIO_TOLERANCE = 0.02


def validate_tmp_path(path: str, label: str = "path") -> Path:
    """Resolve *path*, requiring an existing file under ``/tmp/``.

    *label* names the offending argument in the error message, so each caller
    can report its own parameter name.
    """
    if not path or not path.startswith("/tmp/"):  # nosec B108 — allowlist boundary
        raise ValueError(f"{label} must be an absolute path under /tmp/.")
    if ".." in path:
        raise ValueError(f"{label} must not contain '..'.")
    resolved = Path(path)
    if not resolved.is_file():
        raise ValueError(f"{label} does not exist: {path}")
    return resolved


def rgb_distance(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def hex_to_rgb(hex_color: str) -> tuple[float, float, float]:
    h = hex_color.lstrip("#")
    if len(h) >= 6:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    return (0.0, 0.0, 0.0)


def avg_color_hex(arr: np.ndarray) -> str:
    if arr.size == 0:
        return "#000000"
    mean = arr.reshape(-1, arr.shape[-1]).mean(axis=0)
    r, g, b = (int(round(c)) for c in mean[:3])
    return f"#{r:02x}{g:02x}{b:02x}"


def parse_px(value: str | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, int | float):
        return float(value)
    m = _PX_RE.match(str(value).strip())
    if m:
        return float(m.group(1))
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_font_weight(value: str | None) -> float | None:
    if value is None:
        return None
    mapping = {"normal": 400, "bold": 700, "lighter": 300, "bolder": 700}
    s = str(value).strip().lower()
    if s in mapping:
        return float(mapping[s])
    try:
        return float(s)
    except ValueError:
        return None


def parse_css_color(value: str | None) -> str | None:
    if not value or value in {"transparent", "none", "rgba(0, 0, 0, 0)"}:
        return None
    m = _RGB_RE.search(value)
    if not m:
        if value.startswith("#"):
            return value.lower()
        return None
    r, g, b = (round(float(m.group(i))) for i in (1, 2, 3))
    a = m.group(4)
    hex_color = f"#{r:02x}{g:02x}{b:02x}"
    if a is not None and float(a) < 1:
        hex_color += f"{round(float(a) * 255):02x}"
    return hex_color


def parse_border_radius(value: str | None) -> tuple[float, float, float, float] | None:
    if not value:
        return None
    parts = value.replace("/", " ").split()
    nums = [parse_px(p) for p in parts if parse_px(p) is not None]
    if not nums:
        return None
    if len(nums) == 1:
        return (nums[0], nums[0], nums[0], nums[0])
    if len(nums) == 2:
        return (nums[0], nums[1], nums[0], nums[1])
    if len(nums) == 3:
        return (nums[0], nums[1], nums[2], nums[1])
    return (nums[0], nums[1], nums[2], nums[3])


def parse_box_shadows(value: str | None) -> list[dict]:
    if not value or value.strip() == "none":
        return []
    layers = []
    for m in _SHADOW_LAYER_RE.finditer(value):
        layers.append(
            {
                "color": parse_css_color(m.group(1)),
                "offsetX": parse_px(m.group(2)) or 0.0,
                "offsetY": parse_px(m.group(3)) or 0.0,
                "blur": parse_px(m.group(4)) or 0.0,
                "spread": parse_px(m.group(5)) or 0.0,
            }
        )
    return layers


def colors_close(
    a: str | None, b: str | None, tol: float = _COLOR_RGB_TOLERANCE
) -> bool:
    if a is None and b is None:
        return True
    if not a or not b:
        return False
    return rgb_distance(hex_to_rgb(a), hex_to_rgb(b)) <= tol


def strip_ellipsis(text: str) -> str:
    return text.rstrip().rstrip(".…").rstrip(".")


def normalize_box(box: dict, root_box: dict) -> dict:
    rw = root_box.get("width") or 1.0
    rh = root_box.get("height") or 1.0
    return {
        "x": ((box.get("x") or 0) - (root_box.get("x") or 0)) / rw,
        "y": ((box.get("y") or 0) - (root_box.get("y") or 0)) / rh,
        "width": (box.get("width") or 0) / rw,
        "height": (box.get("height") or 0) / rh,
    }


def box_iou(a: dict, b: dict) -> float:
    ax0, ay0 = a.get("x", 0), a.get("y", 0)
    ax1, ay1 = ax0 + a.get("width", 0), ay0 + a.get("height", 0)
    bx0, by0 = b.get("x", 0), b.get("y", 0)
    bx1, by1 = bx0 + b.get("width", 0), by0 + b.get("height", 0)
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    iw, ih = max(0.0, ix1 - ix0), max(0.0, iy1 - iy0)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    union = (
        a.get("width", 0) * a.get("height", 0)
        + b.get("width", 0) * b.get("height", 0)
        - inter
    )
    return inter / union if union > 0 else 0.0


def hybrid_text_score(a: dict, b: dict) -> float:
    """Position-weighted score tolerant of translation-driven size changes."""
    dx = a.get("x", 0) - b.get("x", 0)
    dy = a.get("y", 0) - b.get("y", 0)
    dist = math.sqrt(dx * dx + dy * dy)
    pos_score = max(0.0, 1.0 - dist / 0.5)
    aw, ah = max(a.get("width", 0), 1e-9), max(a.get("height", 0), 1e-9)
    bw, bh = max(b.get("width", 0), 1e-9), max(b.get("height", 0), 1e-9)
    size_score = min(aw, bw) / max(aw, bw) * 0.5 + min(ah, bh) / max(ah, bh) * 0.5
    return 0.8 * pos_score + 0.2 * size_score


def size_compatible(a: dict, b: dict) -> bool:
    for dim in ("width", "height"):
        av, bv = a.get(dim, 0) or 0, b.get(dim, 0) or 0
        if av <= 0 or bv <= 0:
            continue
        if max(av, bv) / min(av, bv) > _SIZE_RATIO_MAX:
            return False
    return True


def correlate_geometry(
    figma_items: list[dict],
    live_items: list[dict],
    *,
    use_local_boxes: bool = False,
) -> list[tuple[dict, dict, str, str | None]]:
    """Mutual-NN + reading-order tie-break. Returns (figma, live, confidence, tie_broken_by)."""
    pairs: list[tuple[dict, dict, str, str | None]] = []

    def _box(item: dict) -> dict:
        return (
            item.get("_local_box")
            if use_local_boxes and item.get("_local_box")
            else item["box"]
        )

    def _score(f: dict, live: dict) -> float:
        fb, lb = _box(f), _box(live)
        if f.get("_is_text") or f.get("type") == "TEXT":
            return hybrid_text_score(fb, lb)
        return box_iou(fb, lb)

    def _compatible(f: dict, live: dict) -> bool:
        f_is_text = bool(f.get("_is_text") or f.get("type") == "TEXT")
        live_text = (live.get("text") or "").strip()
        if f_is_text and not live_text:
            return False
        if (not f_is_text) and live_text:
            return False
        return size_compatible(_box(f), _box(live))

    f_pool = list(figma_items)
    l_pool = list(live_items)
    matched_f: set[int] = set()
    matched_l: set[int] = set()

    progress = True
    while progress:
        progress = False
        best_for_f: dict[int, tuple[float, int]] = {}
        best_for_l: dict[int, tuple[float, int]] = {}
        for fi, f in enumerate(f_pool):
            if fi in matched_f:
                continue
            for li, live in enumerate(l_pool):
                if li in matched_l:
                    continue
                if not _compatible(f, live):
                    continue
                s = _score(f, live)
                if s < _IOU_THRESHOLD:
                    continue
                if fi not in best_for_f or s > best_for_f[fi][0]:
                    best_for_f[fi] = (s, li)
                if li not in best_for_l or s > best_for_l[li][0]:
                    best_for_l[li] = (s, fi)
        for fi, (_s, li) in best_for_f.items():
            if (
                best_for_l.get(li, (None, None))[1] == fi
                and fi not in matched_f
                and li not in matched_l
            ):
                pairs.append((f_pool[fi], l_pool[li], "high", None))
                matched_f.add(fi)
                matched_l.add(li)
                progress = True

    # Reading-order tie-break for remaining size-compatible siblings
    rem_f = [f_pool[i] for i in range(len(f_pool)) if i not in matched_f]
    rem_l = [l_pool[i] for i in range(len(l_pool)) if i not in matched_l]
    if rem_f and rem_l:
        rem_f.sort(key=lambda x: (_box(x).get("y", 0), _box(x).get("x", 0)))
        rem_l.sort(key=lambda x: (_box(x).get("y", 0), _box(x).get("x", 0)))
        used_l: set[int] = set()
        for f in rem_f:
            for li, live in enumerate(rem_l):
                if li in used_l:
                    continue
                if not _compatible(f, live):
                    continue
                pairs.append((f, live, "low", "reading_order"))
                used_l.add(li)
                break

    return pairs


def pixel_diff(
    baseline: Image.Image,
    candidate: Image.Image,
    *,
    grid_size: int = 8,
    diff_threshold: int = 30,
) -> dict:
    """Compare two images pixel-wise, resizing *baseline* to *candidate*'s size.

    Returns ``match_score`` (1.0 = identical), ``diff_bbox`` (None when
    identical), a coarse ``grid`` of differing cells, ``flagged_pixels``, the
    candidate's ``width``/``height``, and the boolean ``mask`` array for callers
    that want to attribute differences to specific element boxes.
    """
    candidate_rgb = candidate.convert("RGB")
    width, height = candidate_rgb.size
    baseline_rgb = baseline.convert("RGB").resize(
        (width, height), Image.Resampling.LANCZOS
    )

    diff = ImageChops.difference(baseline_rgb, candidate_rgb)
    diff_arr = np.asarray(diff, dtype=np.int16)
    mask = diff_arr.max(axis=2) > diff_threshold
    total = mask.size
    flagged = int(mask.sum())
    match_score = 1.0 - (flagged / total if total else 0.0)

    diff_bbox = None
    if flagged:
        ys, xs = np.where(mask)
        diff_bbox = {
            "x": int(xs.min()),
            "y": int(ys.min()),
            "width": int(xs.max() - xs.min() + 1),
            "height": int(ys.max() - ys.min() + 1),
        }

    grid = []
    cell_w = max(1, width // grid_size)
    cell_h = max(1, height // grid_size)
    for gy in range(grid_size):
        for gx in range(grid_size):
            x0, y0 = gx * cell_w, gy * cell_h
            x1, y1 = min(width, x0 + cell_w), min(height, y0 + cell_h)
            cell = mask[y0:y1, x0:x1]
            if cell.size == 0:
                continue
            ratio = float(cell.mean())
            if ratio > 0:
                grid.append({"gx": gx, "gy": gy, "diff_ratio": round(ratio, 4)})

    return {
        "match_score": match_score,
        "diff_bbox": diff_bbox,
        "grid": grid,
        "flagged_pixels": flagged,
        "width": width,
        "height": height,
        "mask": mask,
    }
