"""Tests for the non-Figma reference-vs-built comparison tools."""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from PIL import Image

from src.tools.visual_diff_tools import compare_computed_styles, compare_screenshots

_BG = (10, 20, 30)


@pytest.fixture
def tmp_dir() -> Iterator[Path]:
    """A scratch directory literally under ``/tmp``.

    ``compare_screenshots`` only accepts ``/tmp/`` paths (matching browser_tool's
    ``savePath`` and ``figma_diff_screenshot``), and pytest's own ``tmp_path`` is
    not under ``/tmp`` on macOS — it resolves to ``/private/var/folders/...``.
    """
    path = Path(tempfile.mkdtemp(dir="/tmp"))  # nosec B108
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _solid(path: str, size: tuple[int, int] = (64, 64), color=_BG) -> str:
    Image.new("RGB", size, color).save(path)
    return path


def _tmp_png(tmp_dir: Path, name: str) -> str:
    return str(tmp_dir / name)


# ---------------------------------------------------------------------------
# compare_screenshots
# ---------------------------------------------------------------------------


def test_compare_screenshots_identical_scores_one(tmp_dir: Path) -> None:
    a = _solid(_tmp_png(tmp_dir, "a.png"))
    b = _solid(_tmp_png(tmp_dir, "b.png"))

    result = compare_screenshots(a, b)

    assert result["match_score"] == 1.0
    assert result["diff_bbox"] is None
    assert result["grid"] == []
    assert result["flagged_pixels"] == 0
    assert (result["width"], result["height"]) == (64, 64)


def test_compare_screenshots_locates_changed_quadrant(tmp_dir: Path) -> None:
    baseline = _solid(_tmp_png(tmp_dir, "base.png"))
    img = Image.new("RGB", (64, 64), _BG)
    for x in range(32, 64):
        for y in range(32, 64):
            img.putpixel((x, y), (200, 200, 200))
    candidate = _tmp_png(tmp_dir, "cand.png")
    img.save(candidate)

    result = compare_screenshots(baseline, candidate, grid_size=2)

    # Exactly one of four quadrants differs.
    assert result["match_score"] == 0.75
    assert result["diff_bbox"] == {"x": 32, "y": 32, "width": 32, "height": 32}
    assert result["grid"] == [{"gx": 1, "gy": 1, "diff_ratio": 1.0}]


def test_compare_screenshots_resizes_baseline_to_candidate(tmp_dir: Path) -> None:
    """A different capture scale must not by itself count as a mismatch."""
    baseline = _solid(_tmp_png(tmp_dir, "big.png"), size=(128, 128))
    candidate = _solid(_tmp_png(tmp_dir, "small.png"), size=(64, 64))

    result = compare_screenshots(baseline, candidate)

    assert result["match_score"] == 1.0
    assert (result["width"], result["height"]) == (64, 64)


def test_compare_screenshots_threshold_ignores_small_deltas(tmp_dir: Path) -> None:
    baseline = _solid(_tmp_png(tmp_dir, "x.png"))
    candidate = _solid(_tmp_png(tmp_dir, "y.png"), color=(15, 25, 35))

    assert (
        compare_screenshots(baseline, candidate, diff_threshold=30)["match_score"]
        == 1.0
    )
    assert (
        compare_screenshots(baseline, candidate, diff_threshold=1)["match_score"] == 0.0
    )


def test_compare_screenshots_rejects_path_outside_tmp(tmp_dir: Path) -> None:
    candidate = _solid(_tmp_png(tmp_dir, "c.png"))

    with pytest.raises(ValueError, match="baseline_path"):
        compare_screenshots("/etc/hosts", candidate)


def test_compare_screenshots_rejects_missing_candidate(tmp_dir: Path) -> None:
    baseline = _solid(_tmp_png(tmp_dir, "b.png"))

    with pytest.raises(ValueError, match="candidate_path does not exist"):
        compare_screenshots(baseline, _tmp_png(tmp_dir, "nope.png"))


# ---------------------------------------------------------------------------
# compare_computed_styles
# ---------------------------------------------------------------------------


def _element(text: str, x: float, y: float, **styles) -> dict:
    base = {
        "fontFamily": '"Inter", sans-serif',
        "fontSize": "16px",
        "fontWeight": "400",
        "lineHeight": "24px",
        "color": "rgb(0, 0, 0)",
    }
    base.update(styles)
    return {
        "text": text,
        "box": {"x": x, "y": y, "width": 0.2, "height": 0.05},
        "styles": base,
    }


def test_compare_computed_styles_identical_dumps_score_one() -> None:
    dump = [_element("Sign up", 0.1, 0.1), _element("Log in", 0.4, 0.1)]

    result = compare_computed_styles(dump, dump)

    assert result["match_score"] == 1.0
    assert result["correlated"] == 2
    assert result["mismatches"] == []
    assert result["mismatch_summary"] == {}


def test_compare_computed_styles_normalises_equivalent_values() -> None:
    baseline = [_element("Log in", 0.4, 0.1, color="rgb(0, 0, 0)", fontFamily="Inter")]
    candidate = [_element("Log in", 0.4, 0.1, color="#000000", fontFamily='"Inter"')]

    result = compare_computed_styles(baseline, candidate)

    # Same colour in a different notation, same family with quotes — not bugs.
    assert result["match_score"] == 1.0


def test_compare_computed_styles_reports_each_differing_property() -> None:
    baseline = [
        _element(
            "Sign up",
            0.1,
            0.1,
            backgroundColor="rgb(255, 68, 79)",
            borderRadius="14px",
            fontWeight="700",
        )
    ]
    candidate = [
        _element(
            "Sign up",
            0.1,
            0.1,
            fontFamily="Arial",
            fontSize="18px",
            backgroundColor="rgb(0, 200, 0)",
            borderRadius="4px",
            fontWeight="400",
        )
    ]

    result = compare_computed_styles(baseline, candidate)

    assert result["match_score"] == 0.0
    assert set(result["mismatch_summary"]) == {
        "fontFamily",
        "fontSize",
        "backgroundColor",
        "borderRadius",
        "fontWeight",
        # 24px at 16px is 1.5x; 24px at 18px is 1.33x — a real ratio change,
        # unlike the proportional case below.
        "lineHeight",
    }
    mismatch = result["mismatches"][0]
    assert mismatch["text"] == "Sign up"
    assert mismatch["confidence"] == "exact_text"
    by_prop = {p["property"]: p for p in mismatch["properties"]}
    assert by_prop["fontSize"]["baseline"] == "16px"
    assert by_prop["fontSize"]["candidate"] == "18px"


def test_compare_computed_styles_ignores_proportional_line_height() -> None:
    """A scaled font-size must not also be reported as a line-height bug."""
    baseline = [_element("Hi", 0.1, 0.1, fontSize="16px", lineHeight="24px")]
    candidate = [_element("Hi", 0.1, 0.1, fontSize="18px", lineHeight="27px")]

    result = compare_computed_styles(baseline, candidate)

    assert set(result["mismatch_summary"]) == {"fontSize"}


def test_compare_computed_styles_tolerances_are_configurable() -> None:
    baseline = [_element("Hi", 0.1, 0.1, fontSize="16px", lineHeight=None)]
    candidate = [_element("Hi", 0.1, 0.1, fontSize="16.5px", lineHeight=None)]

    assert compare_computed_styles(baseline, candidate)["match_score"] == 1.0
    strict = compare_computed_styles(baseline, candidate, tolerance={"px": 0.1})
    assert strict["mismatch_summary"] == {"fontSize": 1}


def test_compare_computed_styles_flags_moved_element() -> None:
    baseline = [_element("Hi", 0.1, 0.1)]
    candidate = [_element("Hi", 0.1, 0.5)]

    result = compare_computed_styles(baseline, candidate)

    box_diff = next(
        p for p in result["mismatches"][0]["properties"] if p["property"] == "box"
    )
    assert box_diff["max_delta"] == pytest.approx(0.4)


def test_compare_computed_styles_flags_missing_background_image() -> None:
    baseline = [_element("", 0.1, 0.1, backgroundImage='url("https://x/hero.png")')]
    candidate = [_element("", 0.1, 0.1, backgroundImage="none")]

    result = compare_computed_styles(baseline, candidate)

    assert result["mismatch_summary"] == {"backgroundImage": 1}


def test_compare_computed_styles_ignores_rewritten_background_url() -> None:
    """Only presence is compared — a local path for the same image is not a bug."""
    baseline = [_element("", 0.1, 0.1, backgroundImage='url("https://cdn/hero.png")')]
    candidate = [_element("", 0.1, 0.1, backgroundImage='url("/assets/hero.png")')]

    assert compare_computed_styles(baseline, candidate)["match_score"] == 1.0


def test_compare_computed_styles_counts_unmatched_elements() -> None:
    """Size-incompatible elements stay unmatched rather than being forced together."""
    baseline = [_element("Only here", 0.1, 0.1)]
    candidate = [_element("Something else", 0.9, 0.9)]
    candidate[0]["box"]["width"] = 0.9  # 4.5x the baseline width

    result = compare_computed_styles(baseline, candidate)

    assert result["unmatched_baseline"] == 1
    assert result["unmatched_candidate"] == 1
    assert result["correlated"] == 0
    assert result["match_score"] == 0.0


def test_compare_computed_styles_marks_reading_order_pairs_low_confidence() -> None:
    """Distant same-size text still pairs, but is labelled so it can be discounted.

    This is the shared reading-order fallback in ``correlate_geometry`` (the same
    one the Figma style diff relies on), not a clone-specific heuristic.
    """
    baseline = [_element("Only here", 0.1, 0.1)]
    candidate = [_element("Something else", 0.9, 0.9)]

    result = compare_computed_styles(baseline, candidate)

    assert result["correlated"] == 1
    assert result["mismatches"][0]["confidence"] == "low"


def test_compare_computed_styles_accepts_json_strings() -> None:
    import json

    dump = [_element("Hi", 0.1, 0.1)]

    result = compare_computed_styles(json.dumps(dump), json.dumps(dump))

    assert result["match_score"] == 1.0


def test_compare_computed_styles_rejects_bad_input() -> None:
    with pytest.raises(ValueError, match="baseline is not valid JSON"):
        compare_computed_styles("{not json", [])
    with pytest.raises(ValueError, match="candidate must be a list"):
        compare_computed_styles([_element("Hi", 0.1, 0.1)], {"a": 1})
    with pytest.raises(ValueError, match="at least one entry"):
        compare_computed_styles([], [])
