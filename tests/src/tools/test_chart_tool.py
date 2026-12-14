"""Tests for Slack-native chart payloads from generate_and_send_chart."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.tools.chart_tool import (
    build_slack_data_visualization_block,
    generate_and_send_chart,
)


def _bar_block(**overrides):
    kwargs = {
        "chart_type": "bar",
        "title": "Orders",
        "x_labels": ["North", "South"],
        "y_values": [10.0, 20.0],
        "x_axis_label": "Region",
        "y_axis_label": "Orders",
    }
    kwargs.update(overrides)
    return build_slack_data_visualization_block(**kwargs)


class TestBuildSlackDataVisualizationBlock:
    def test_bar_payload_shape(self) -> None:
        block = _bar_block()
        assert block is not None
        assert block["type"] == "data_visualization"
        assert block["title"] == "Orders"
        chart = block["chart"]
        assert chart["type"] == "bar"
        assert chart["axis_config"]["categories"] == ["North", "South"]
        assert chart["axis_config"]["x_label"] == "Region"
        assert chart["axis_config"]["y_label"] == "Orders"
        series = chart["series"][0]
        assert series["name"] == "Orders"
        assert series["data"] == [
            {"label": "North", "value": 10.0},
            {"label": "South", "value": 20.0},
        ]

    def test_barh_maps_to_vertical_bar(self) -> None:
        block = _bar_block(chart_type="barh")
        assert block is not None
        assert block["chart"]["type"] == "bar"

    def test_line_and_area_types(self) -> None:
        line = _bar_block(chart_type="line")
        area = _bar_block(chart_type="area")
        assert line is not None and area is not None
        assert line["chart"]["type"] == "line"
        assert area["chart"]["type"] == "area"

    def test_pie_drops_non_positive_and_caps_slices(self) -> None:
        labels = [f"s{i}" for i in range(15)]
        values = [float(i) for i in range(15)]  # includes 0
        block = build_slack_data_visualization_block(
            chart_type="pie",
            title="Share",
            x_labels=labels,
            y_values=values,
        )
        assert block is not None
        segments = block["chart"]["segments"]
        assert block["chart"]["type"] == "pie"
        assert len(segments) == 12
        assert all(seg["value"] > 0 for seg in segments)
        assert segments[0]["value"] == 14.0  # largest first

    def test_pie_all_non_positive_returns_none(self) -> None:
        block = build_slack_data_visualization_block(
            chart_type="pie",
            title="Empty",
            x_labels=["a", "b"],
            y_values=[0.0, -1.0],
        )
        assert block is None

    def test_scatter_returns_none(self) -> None:
        assert (
            build_slack_data_visualization_block(
                chart_type="scatter",
                title="Pts",
                x_labels=["a"],
                y_values=[1.0],
            )
            is None
        )

    def test_truncates_points_and_labels(self) -> None:
        labels = [f"category-name-that-is-way-too-long-{i}" for i in range(25)]
        values = [float(i) for i in range(25)]
        block = _bar_block(x_labels=labels, y_values=values)
        assert block is not None
        categories = block["chart"]["axis_config"]["categories"]
        assert len(categories) == 20
        assert all(len(label) <= 20 for label in categories)
        assert len(block["title"]) <= 50

    def test_duplicate_clipped_labels_are_unique(self) -> None:
        block = _bar_block(
            x_labels=[
                "abcdefghijklmnopqrstuvwxyz-one",
                "abcdefghijklmnopqrstuvwxyz-two",
            ],
            y_values=[1.0, 2.0],
        )
        assert block is not None
        categories = block["chart"]["axis_config"]["categories"]
        assert len(set(categories)) == 2
        data_labels = [point["label"] for point in block["chart"]["series"][0]["data"]]
        assert data_labels == categories


class TestGenerateAndSendChartNative:
    def test_bar_returns_native_block_without_url(self) -> None:
        result = generate_and_send_chart(
            chart_type="bar",
            title="Orders",
            x_labels=["A", "B"],
            y_values=[1.0, 2.0],
            y_axis_label="Count",
        )
        assert result["_pending_chart_block"]["type"] == "data_visualization"
        assert "_pending_chart_url" not in result
        assert "_pending_chart_skip_slack" not in result
        assert "native chart" in result["result"]

    def test_pdf_path_skips_native_block(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setattr("src.tools.chart_tool.settings.SLACK_BOT_TOKEN", "x" * 20)
        monkeypatch.setattr(
            "src.tools.chart_tool.settings.BROWSER_MEDIA_PATH", str(tmp_path)
        )
        result = generate_and_send_chart(
            chart_type="bar",
            title="Orders",
            x_labels=["A", "B"],
            y_values=[1.0, 2.0],
            post_to_slack=False,
        )
        assert "_pending_chart_block" not in result
        assert result.get("_pending_chart_skip_slack") is True
        assert result["_pending_chart_marker"].startswith("<!-- CHART:")
