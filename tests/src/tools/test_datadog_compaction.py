"""Unit tests for src.tools.datadog_compaction.

Tests exercise each compactor function with realistic Datadog API response
fixtures and verify edge-case safety (empty payloads, null values, and
unparseable responses must never raise).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import pytest

from src.tools.datadog_compaction import (
    DEFAULT_LOG_TOP_K,
    DEFAULT_METRIC_MAX_POINTS,
    _compact_dashboard_response,
    _compact_logs_response,
    _compact_metric_response,
    _compact_monitors_response,
    _compact_widget,
    _compact_widget_series,
    _downsample_points,
    _log_trend,
    _metric_trend,
    _ms_to_iso,
    _percentile,
    compact_dashboard_response,
    compact_datadog_response,
    compact_widget_response,
)

# ---------------------------------------------------------------------------
# Helper fixtures
# ---------------------------------------------------------------------------


def _make_metric_response(
    metric: str = "trace.web.request",
    scope: str = "service:example-service",
    pointlist: list[list[float]] | None = None,
) -> dict:
    """Build a minimal Datadog Metrics Query API v1 response."""
    if pointlist is None:
        # 10 points: timestamps spaced 5 min apart, values 10–100.
        base_ts = 1748476800000
        interval = 300_000
        pointlist = [[base_ts + i * interval, float(10 + i * 10)] for i in range(10)]
    return {
        "status": "ok",
        "res_type": "time_series",
        "query": f"avg:{metric}{{*}}",
        "series": [
            {
                "metric": metric,
                "scope": scope,
                "aggr": "avg",
                "pointlist": pointlist,
                "start": pointlist[0][0] if pointlist else 0,
                "end": pointlist[-1][0] if pointlist else 0,
                "interval": 300,
            }
        ],
    }


def _make_logs_response(
    messages: list[str], timestamps: list[str] | None = None
) -> dict:
    """Build a minimal Datadog Logs Search API v2 response."""
    entries = []
    for i, msg in enumerate(messages):
        ts = (
            timestamps[i] if timestamps else None
        ) or f"2026-05-22T0{i % 10}:00:00.000Z"
        entries.append(
            {
                "id": f"log-{i}",
                "attributes": {
                    "message": msg,
                    "status": "error",
                    "timestamp": ts,
                    "service": "example-service",
                },
            }
        )
    return {"data": entries, "meta": {}}


def _make_monitors_response(names: list[str]) -> list[dict]:
    """Build a minimal Datadog Monitor list response."""
    monitors = []
    for i, name in enumerate(names):
        monitors.append(
            {
                "id": 10000 + i,
                "name": name,
                "type": "metric alert",
                "query": f"avg(last_5m):p95:trace.web.request{{service:{name}}} > 500",
                "message": "@pagerduty notify the on-call team",
                "creator": {"handle": "user@example.com", "name": "User"},
                "overall_state": "OK",
                "overall_state_modified": "2026-05-26T10:45:00+00:00",
                "options": {
                    "thresholds": {"critical": 500.0, "warning": 300.0},
                    "notify_no_data": True,
                },
                "tags": ["env:core", "team:platform"],
                "restricted_roles": [],
            }
        )
    return monitors


# ---------------------------------------------------------------------------
# _percentile
# ---------------------------------------------------------------------------


class TestPercentile:
    def test_empty_returns_zero(self) -> None:
        assert _percentile([], 50) == 0.0

    def test_single_element(self) -> None:
        assert _percentile([42.0], 50) == 42.0
        assert _percentile([42.0], 99) == 42.0

    def test_p50_of_even_list(self) -> None:
        values = sorted([1.0, 2.0, 3.0, 4.0])
        # nearest-rank: ceil(50/100 * 4) - 1 = index 1 → value 2.0
        assert _percentile(values, 50) == 2.0

    def test_p95_of_ten_elements(self) -> None:
        values = sorted(float(i) for i in range(1, 11))
        # ceil(0.95 * 10) - 1 = 9 → value 10.0
        assert _percentile(values, 95) == 10.0

    def test_p99_of_hundred_elements(self) -> None:
        values = sorted(float(i) for i in range(1, 101))
        # ceil(0.99 * 100) - 1 = 98 → value 99.0
        assert _percentile(values, 99) == 99.0


# ---------------------------------------------------------------------------
# _ms_to_iso
# ---------------------------------------------------------------------------


class TestMsToIso:
    def test_known_timestamp(self) -> None:
        # 1748476800000 ms = 2025-05-29 00:00:00 UTC
        ts_ms = 1748476800000
        iso = _ms_to_iso(ts_ms)
        assert iso.startswith("2025-05-29T")
        assert iso.endswith("Z")

    def test_returns_string_on_invalid(self) -> None:
        result = _ms_to_iso(float("inf"))
        assert isinstance(result, str)


# ---------------------------------------------------------------------------
# _metric_trend
# ---------------------------------------------------------------------------


class TestMetricTrend:
    def test_stable_when_within_10_pct(self) -> None:
        assert _metric_trend(100.0, 105.0) == "stable"
        assert _metric_trend(100.0, 95.0) == "stable"

    def test_degrading_when_second_half_higher(self) -> None:
        assert _metric_trend(100.0, 115.0) == "degrading"

    def test_improving_when_second_half_lower(self) -> None:
        assert _metric_trend(100.0, 80.0) == "improving"

    def test_zero_first_half_returns_stable(self) -> None:
        assert _metric_trend(0.0, 50.0) == "stable"


# ---------------------------------------------------------------------------
# _log_trend
# ---------------------------------------------------------------------------


class TestLogTrend:
    def test_once(self) -> None:
        assert _log_trend(1, 0, 1) == "once"
        assert _log_trend(0, 1, 1) == "once"

    def test_recurring(self) -> None:
        assert _log_trend(5, 5, 10) == "recurring"
        assert _log_trend(3, 4, 7) == "recurring"

    def test_accelerating_ratio(self) -> None:
        assert _log_trend(2, 4, 6) == "accelerating"

    def test_accelerating_zero_first_half(self) -> None:
        assert _log_trend(0, 5, 5) == "accelerating"


# ---------------------------------------------------------------------------
# _compact_metric_response
# ---------------------------------------------------------------------------


class TestCompactMetricResponse:
    def test_removes_pointlist(self) -> None:
        data = _make_metric_response()
        result = _compact_metric_response(data)
        for s in result["series"]:
            assert "pointlist" not in s

    def test_aggregates_present(self) -> None:
        data = _make_metric_response()
        result = _compact_metric_response(data)
        agg = result["series"][0]["aggregates"]
        for key in ("avg", "min", "max", "max_timestamp", "p50", "p95", "p99"):
            assert key in agg, f"Missing key: {key}"

    def test_data_points_sampled(self) -> None:
        data = _make_metric_response()
        result = _compact_metric_response(data)
        assert result["series"][0]["data_points_sampled"] == 10

    def test_max_value_correct(self) -> None:
        data = _make_metric_response()
        result = _compact_metric_response(data)
        # Our fixture has values 10, 20, ..., 100; max should be 100.0
        assert result["series"][0]["aggregates"]["max"] == 100.0

    def test_avg_value_correct(self) -> None:
        data = _make_metric_response()
        result = _compact_metric_response(data)
        # Average of 10, 20, ..., 100 = 550 / 10 = 55.0
        assert result["series"][0]["aggregates"]["avg"] == 55.0

    def test_trend_degrading(self) -> None:
        # First 5 points: values 10–50 (avg 30); last 5 points: values 60–100 (avg 80)
        # 80/30 > 1.1 → degrading
        data = _make_metric_response()
        result = _compact_metric_response(data)
        assert result["series"][0]["trend"] == "degrading"

    def test_trend_improving(self) -> None:
        # Reverse of default fixture: values decreasing over time.
        base_ts = 1748476800000
        interval = 300_000
        pointlist = [[base_ts + i * interval, float(100 - i * 10)] for i in range(10)]
        data = _make_metric_response(pointlist=pointlist)
        result = _compact_metric_response(data)
        assert result["series"][0]["trend"] == "improving"

    def test_trend_stable(self) -> None:
        base_ts = 1748476800000
        interval = 300_000
        # All values equal → no change → stable
        pointlist = [[base_ts + i * interval, 50.0] for i in range(10)]
        data = _make_metric_response(pointlist=pointlist)
        result = _compact_metric_response(data)
        assert result["series"][0]["trend"] == "stable"

    def test_empty_pointlist(self) -> None:
        data = _make_metric_response(pointlist=[])
        result = _compact_metric_response(data)
        assert result["series"][0]["aggregates"] is None
        assert result["series"][0]["data_points_sampled"] == 0

    def test_null_values_in_pointlist_skipped(self) -> None:
        base_ts = 1748476800000
        interval = 300_000
        pointlist = [
            [base_ts, None],  # gap in series
            [base_ts + interval, 50.0],
            [base_ts + 2 * interval, 100.0],
        ]
        data = _make_metric_response(pointlist=pointlist)
        result = _compact_metric_response(data)
        # Only 2 valid points
        assert result["series"][0]["data_points_sampled"] == 2
        assert result["series"][0]["aggregates"]["max"] == 100.0

    def test_non_dict_input_passthrough(self) -> None:
        assert _compact_metric_response("not a dict") == "not a dict"
        assert _compact_metric_response(None) is None

    def test_missing_series_passthrough(self) -> None:
        data = {"status": "ok"}
        result = _compact_metric_response(data)
        assert result == {"status": "ok"}

    def test_top_level_keys_preserved(self) -> None:
        data = _make_metric_response()
        data["query"] = "avg:trace.web.request{*}"
        result = _compact_metric_response(data)
        assert result["query"] == "avg:trace.web.request{*}"
        assert result["status"] == "ok"

    def test_default_drops_pointlist(self) -> None:
        # DEFAULT_METRIC_MAX_POINTS is 0 → aggregates only, no raw points.
        assert DEFAULT_METRIC_MAX_POINTS == 0
        data = _make_metric_response()
        result = _compact_metric_response(data)
        assert "pointlist" not in result["series"][0]
        assert "points_returned" not in result["series"][0]

    def test_max_points_returns_downsampled_pointlist(self) -> None:
        # 100 points, cap at 10 → pointlist present and <= 10.
        base_ts = 1748476800000
        interval = 300_000
        pointlist = [[base_ts + i * interval, float(i)] for i in range(100)]
        data = _make_metric_response(pointlist=pointlist)
        result = _compact_metric_response(data, max_points=10)
        series = result["series"][0]
        assert "pointlist" in series
        assert len(series["pointlist"]) <= 10
        assert series["points_returned"] == len(series["pointlist"])
        # Aggregates are still present alongside the raw points.
        assert series["aggregates"]["max"] == 99.0
        # data_points_sampled reflects the full series, not the downsample.
        assert series["data_points_sampled"] == 100

    def test_max_points_retains_endpoints_and_peak(self) -> None:
        base_ts = 1748476800000
        interval = 300_000
        # Peak (999) sits in the middle, away from the endpoints.
        pointlist = [[base_ts + i * interval, float(i)] for i in range(100)]
        pointlist[50] = [base_ts + 50 * interval, 999.0]
        data = _make_metric_response(pointlist=pointlist)
        result = _compact_metric_response(data, max_points=10)
        pts = result["series"][0]["pointlist"]
        timestamps = [p[0] for p in pts]
        values = [p[1] for p in pts]
        # First and last points retained.
        assert timestamps[0] == base_ts
        assert timestamps[-1] == base_ts + 99 * interval
        # Peak retained.
        assert 999.0 in values

    def test_max_points_larger_than_series_returns_all(self) -> None:
        base_ts = 1748476800000
        interval = 300_000
        pointlist = [[base_ts + i * interval, float(i)] for i in range(5)]
        data = _make_metric_response(pointlist=pointlist)
        result = _compact_metric_response(data, max_points=50)
        assert len(result["series"][0]["pointlist"]) == 5

    def test_max_points_one_returns_peak_only(self) -> None:
        base_ts = 1748476800000
        interval = 300_000
        pointlist = [[base_ts + i * interval, float(i)] for i in range(20)]
        pointlist[7] = [base_ts + 7 * interval, 500.0]
        data = _make_metric_response(pointlist=pointlist)
        result = _compact_metric_response(data, max_points=1)
        pts = result["series"][0]["pointlist"]
        assert len(pts) == 1
        assert pts[0][1] == 500.0

    def test_max_points_empty_series(self) -> None:
        data = _make_metric_response(pointlist=[])
        result = _compact_metric_response(data, max_points=10)
        series = result["series"][0]
        assert series["aggregates"] is None
        assert series["pointlist"] == []
        assert series["points_returned"] == 0


class TestDownsamplePoints:
    def _pts(self, n):
        return [[1000 + i, float(i)] for i in range(n)]

    def test_zero_max_returns_empty(self) -> None:
        assert _downsample_points(self._pts(10), 0, 0) == []

    def test_empty_input_returns_empty(self) -> None:
        assert _downsample_points([], 5, 0) == []

    def test_under_cap_returns_all(self) -> None:
        pts = self._pts(3)
        assert _downsample_points(pts, 10, 2) == pts

    def test_cap_respected(self) -> None:
        pts = self._pts(1000)
        result = _downsample_points(pts, 50, 999)
        assert len(result) <= 50

    def test_one_returns_peak(self) -> None:
        pts = self._pts(10)
        result = _downsample_points(pts, 1, 4)
        assert result == [pts[4]]

    def test_points_stay_time_ordered(self) -> None:
        pts = self._pts(500)
        result = _downsample_points(pts, 20, 250)
        timestamps = [p[0] for p in result]
        assert timestamps == sorted(timestamps)


# ---------------------------------------------------------------------------
# _compact_logs_response
# ---------------------------------------------------------------------------


class TestCompactLogsResponse:
    def test_basic_grouping(self) -> None:
        messages = ["ERROR: timeout"] * 5 + ["ERROR: connection refused"] * 3
        data = _make_logs_response(messages)
        result = _compact_logs_response(data)
        assert result["total_count"] == 8
        sigs = {e["signature"]: e for e in result["top_error_signatures"]}
        assert "ERROR: timeout" in sigs
        assert sigs["ERROR: timeout"]["count"] == 5
        assert "ERROR: connection refused" in sigs
        assert sigs["ERROR: connection refused"]["count"] == 3

    def test_ranked_by_count_descending(self) -> None:
        messages = ["A"] * 3 + ["B"] * 10 + ["C"] * 1
        data = _make_logs_response(messages)
        result = _compact_logs_response(data)
        counts = [e["count"] for e in result["top_error_signatures"]]
        assert counts == sorted(counts, reverse=True)

    def test_pct_of_total_correct(self) -> None:
        messages = ["X"] * 4 + ["Y"] * 6
        data = _make_logs_response(messages)
        result = _compact_logs_response(data)
        sigs = {e["signature"]: e for e in result["top_error_signatures"]}
        assert sigs["X"]["pct_of_total"] == pytest.approx(40.0, rel=1e-2)
        assert sigs["Y"]["pct_of_total"] == pytest.approx(60.0, rel=1e-2)

    def test_top_10_limit_default(self) -> None:
        messages = [f"ERROR type {i}" for i in range(20)]
        data = _make_logs_response(messages)
        result = _compact_logs_response(data)
        assert len(result["top_error_signatures"]) <= DEFAULT_LOG_TOP_K

    def test_custom_top_k_respected(self) -> None:
        messages = [f"ERROR type {i}" for i in range(30)]
        data = _make_logs_response(messages)
        result = _compact_logs_response(data, top_k=20)
        assert len(result["top_error_signatures"]) <= 20

    def test_top_k_one_returns_single_group(self) -> None:
        messages = ["ERR alpha"] * 5 + ["ERR beta"] * 3 + ["ERR gamma"] * 1
        data = _make_logs_response(messages)
        result = _compact_logs_response(data, top_k=1)
        assert len(result["top_error_signatures"]) == 1
        assert result["top_error_signatures"][0]["signature"] == "ERR alpha"

    def test_top_k_larger_than_unique_sigs_returns_all(self) -> None:
        messages = ["A"] * 3 + ["B"] * 2
        data = _make_logs_response(messages)
        result = _compact_logs_response(data, top_k=50)
        assert len(result["top_error_signatures"]) == 2

    def test_trend_once(self) -> None:
        data = _make_logs_response(["ERROR: one-off"])
        result = _compact_logs_response(data)
        assert result["top_error_signatures"][0]["trend"] == "once"

    def test_first_seen_last_seen_present(self) -> None:
        messages = ["ERROR: repeated"] * 4
        timestamps = [
            "2026-05-22T08:00:00.000Z",
            "2026-05-24T12:00:00.000Z",
            "2026-05-26T16:00:00.000Z",
            "2026-05-28T20:00:00.000Z",
        ]
        data = _make_logs_response(messages, timestamps)
        result = _compact_logs_response(data)
        entry = result["top_error_signatures"][0]
        assert entry["first_seen"] == "2026-05-22T08:00:00.000Z"
        assert entry["last_seen"] == "2026-05-28T20:00:00.000Z"

    def test_signature_truncated_at_200_chars(self) -> None:
        long_message = "E" * 300
        data = _make_logs_response([long_message])
        result = _compact_logs_response(data)
        assert len(result["top_error_signatures"][0]["signature"]) == 200

    def test_empty_data_list(self) -> None:
        data = {"data": [], "meta": {}}
        result = _compact_logs_response(data)
        assert result["total_count"] == 0
        assert result["top_error_signatures"] == []

    def test_missing_data_key_passthrough(self) -> None:
        data = {"meta": {}}
        result = _compact_logs_response(data)
        assert result == {"meta": {}}

    def test_non_dict_input_passthrough(self) -> None:
        assert _compact_logs_response("not a dict") == "not a dict"
        assert _compact_logs_response([]) == []

    def test_entries_missing_attributes_handled(self) -> None:
        data = {
            "data": [
                {
                    "id": "a",
                    "attributes": {
                        "message": "good error",
                        "timestamp": "2026-05-22T00:00:00Z",
                    },
                },
                {"id": "b"},  # missing attributes
                {"id": "c", "attributes": None},  # null attributes
            ]
        }
        result = _compact_logs_response(data)
        # Should not raise; processes the valid entry
        assert result["total_count"] == 3
        assert any(
            e["signature"] == "good error" for e in result["top_error_signatures"]
        )


# ---------------------------------------------------------------------------
# _compact_monitors_response
# ---------------------------------------------------------------------------


class TestCompactMonitorsResponse:
    def test_strips_unwanted_fields(self) -> None:
        monitors = _make_monitors_response(["example-service error rate"])
        result = _compact_monitors_response(monitors)
        for monitor in result:
            assert "creator" not in monitor
            assert "message" not in monitor
            assert "tags" not in monitor
            assert "options" not in monitor
            assert "restricted_roles" not in monitor

    def test_retains_required_fields(self) -> None:
        monitors = _make_monitors_response(["example-service error rate"])
        result = _compact_monitors_response(monitors)
        m = result[0]
        assert m["name"] == "example-service error rate"
        assert m["overall_state"] == "OK"
        assert m["overall_state_modified"] == "2026-05-26T10:45:00+00:00"
        assert "query" in m
        assert "thresholds" in m

    def test_promotes_thresholds_from_options(self) -> None:
        monitors = _make_monitors_response(["test monitor"])
        # Our fixture puts thresholds inside options; they should be promoted.
        result = _compact_monitors_response(monitors)
        assert result[0]["thresholds"] == {"critical": 500.0, "warning": 300.0}

    def test_preserves_top_level_thresholds_over_options(self) -> None:
        monitors = _make_monitors_response(["test monitor"])
        monitors[0]["thresholds"] = {"critical": 999.0}
        result = _compact_monitors_response(monitors)
        assert result[0]["thresholds"]["critical"] == 999.0

    def test_handles_monitors_dict_wrapper(self) -> None:
        monitors = _make_monitors_response(["m1", "m2"])
        data = {"monitors": monitors, "metadata": {"total": 2}}
        result = _compact_monitors_response(data)
        assert isinstance(result, list)
        assert len(result) == 2

    def test_multiple_monitors(self) -> None:
        monitors = _make_monitors_response(["alpha", "beta", "gamma"])
        result = _compact_monitors_response(monitors)
        assert len(result) == 3
        names = [m["name"] for m in result]
        assert "alpha" in names and "beta" in names and "gamma" in names

    def test_non_list_non_dict_passthrough(self) -> None:
        assert _compact_monitors_response("not a list") == "not a list"
        assert _compact_monitors_response(42) == 42

    def test_monitor_without_options_handled(self) -> None:
        monitor = {
            "id": 1,
            "name": "simple monitor",
            "overall_state": "OK",
            "overall_state_modified": "2026-05-29T00:00:00Z",
            "query": "avg(last_1m):...",
        }
        result = _compact_monitors_response([monitor])
        assert result[0]["name"] == "simple monitor"
        assert "thresholds" not in result[0]

    def test_non_dict_entries_passed_through_unchanged(self) -> None:
        data = [{"name": "good"}, "bad_entry", None]
        result = _compact_monitors_response(data)
        assert result[1] == "bad_entry"
        assert result[2] is None


# ---------------------------------------------------------------------------
# compact_datadog_response (public entry point)
# ---------------------------------------------------------------------------


class TestCompactDatadogResponse:
    def test_metric_tool_compacted(self) -> None:
        response = json.dumps(_make_metric_response())
        result = compact_datadog_response("get_datadog_metric", response)
        data = json.loads(result)
        for s in data["series"]:
            assert "pointlist" not in s
            assert "aggregates" in s

    def test_logs_tool_compacted(self) -> None:
        messages = ["ERROR: db timeout"] * 10 + ["ERROR: 5xx"] * 5
        response = json.dumps(_make_logs_response(messages))
        result = compact_datadog_response("search_datadog_logs", response)
        data = json.loads(result)
        assert "top_error_signatures" in data
        assert data["total_count"] == 15

    def test_monitors_tool_compacted(self) -> None:
        response = json.dumps(_make_monitors_response(["m1", "m2"]))
        result = compact_datadog_response("search_datadog_monitors", response)
        data = json.loads(result)
        assert isinstance(data, list)
        assert len(data) == 2
        for m in data:
            assert "creator" not in m

    def test_events_tool_passthrough(self) -> None:
        payload = json.dumps({"events": [{"id": "e1", "title": "Deploy"}]})
        result = compact_datadog_response("search_datadog_events", payload)
        assert result == payload

    def test_unknown_tool_passthrough(self) -> None:
        payload = json.dumps({"foo": "bar"})
        result = compact_datadog_response("unknown_tool", payload)
        assert result == payload

    def test_non_json_string_passthrough(self) -> None:
        raw = "plain text, not JSON"
        result = compact_datadog_response("get_datadog_metric", raw)
        assert result == raw

    def test_dict_input_compacted(self) -> None:
        data = _make_metric_response()
        result = compact_datadog_response("get_datadog_metric", data)
        assert isinstance(result, dict)
        for s in result["series"]:
            assert "pointlist" not in s

    def test_list_input_monitors_compacted(self) -> None:
        monitors = _make_monitors_response(["mon"])
        result = compact_datadog_response("search_datadog_monitors", monitors)
        assert isinstance(result, list)
        assert "creator" not in result[0]

    def test_none_response_passthrough(self) -> None:
        result = compact_datadog_response("get_datadog_metric", None)
        assert result is None

    def test_error_string_response_passthrough(self) -> None:
        err = "Error: the query is 9999 characters long …"
        result = compact_datadog_response("get_datadog_metric", err)
        assert result == err

    def test_json_string_result_type_preserved(self) -> None:
        response = json.dumps(_make_metric_response())
        result = compact_datadog_response("get_datadog_metric", response)
        assert isinstance(result, str)

    def test_dict_result_type_preserved(self) -> None:
        data = _make_metric_response()
        result = compact_datadog_response("get_datadog_metric", data)
        assert isinstance(result, dict)

    def test_top_k_forwarded_to_log_compactor(self) -> None:
        messages = [f"ERR {i}" for i in range(25)]
        response = json.dumps(_make_logs_response(messages))
        result_default = json.loads(
            compact_datadog_response("search_datadog_logs", response)
        )
        result_top20 = json.loads(
            compact_datadog_response("search_datadog_logs", response, top_k=20)
        )
        assert len(result_default["top_error_signatures"]) <= DEFAULT_LOG_TOP_K
        assert len(result_top20["top_error_signatures"]) <= 20
        assert len(result_top20["top_error_signatures"]) > len(
            result_default["top_error_signatures"]
        )

    def test_compact_logs_false_returns_raw_logs(self) -> None:
        messages = ["ERROR: db timeout"] * 10
        response = json.dumps(_make_logs_response(messages))
        result = compact_datadog_response(
            "search_datadog_logs", response, compact_logs=False
        )
        # Logs must be returned byte-for-byte unchanged.
        assert result == response
        data = json.loads(result)
        assert "data" in data
        assert len(data["data"]) == 10
        assert "top_error_signatures" not in data

    def test_compact_logs_false_still_compacts_metrics(self) -> None:
        response = json.dumps(_make_metric_response())
        result = compact_datadog_response(
            "get_datadog_metric", response, compact_logs=False
        )
        data = json.loads(result)
        for s in data["series"]:
            assert "pointlist" not in s
            assert "aggregates" in s

    def test_compact_logs_false_still_compacts_monitors(self) -> None:
        response = json.dumps(_make_monitors_response(["m1", "m2"]))
        result = compact_datadog_response(
            "search_datadog_monitors", response, compact_logs=False
        )
        data = json.loads(result)
        assert isinstance(data, list)
        for m in data:
            assert "creator" not in m

    def test_compact_logs_true_is_default(self) -> None:
        messages = ["ERROR: db timeout"] * 10
        response = json.dumps(_make_logs_response(messages))
        result = compact_datadog_response("search_datadog_logs", response)
        data = json.loads(result)
        assert "top_error_signatures" in data
        assert data["total_count"] == 10

    def test_metric_max_points_forwarded(self) -> None:
        base_ts = 1748476800000
        interval = 300_000
        pointlist = [[base_ts + i * interval, float(i)] for i in range(200)]
        response = json.dumps(_make_metric_response(pointlist=pointlist))

        # Default (0) → no raw points.
        result_default = json.loads(
            compact_datadog_response("get_datadog_metric", response)
        )
        assert "pointlist" not in result_default["series"][0]

        # Positive cap → downsampled raw points present and bounded.
        result_capped = json.loads(
            compact_datadog_response(
                "get_datadog_metric", response, metric_max_points=24
            )
        )
        series = result_capped["series"][0]
        assert "pointlist" in series
        assert len(series["pointlist"]) <= 24
        assert "aggregates" in series


# ---------------------------------------------------------------------------
# Helpers for dashboard tests
# ---------------------------------------------------------------------------


def _make_leaf_widget(widget_id: int, title: str, w_type: str = "timeseries") -> dict:
    return {
        "id": widget_id,
        "layout": {"x": 0, "y": 0, "width": 4, "height": 3},
        "definition": {
            "type": w_type,
            "title": title,
            "requests": [
                {
                    "response_format": "timeseries",
                    "queries": [
                        {
                            "name": "query1",
                            "data_source": "metrics",
                            "query": "avg:system.cpu.user{*}",
                            "aggregator": "avg",
                        }
                    ],
                    "formulas": [{"formula": "query1"}],
                    # visual-only keys that must be stripped:
                    "display_type": "line",
                    "style": {"palette": "dog_classic"},
                }
            ],
            "yaxis": {"scale": "linear"},
        },
    }


def _make_group_widget(widget_id: int, title: str, children: list[dict]) -> dict:
    return {
        "id": widget_id,
        "definition": {
            "type": "group",
            "title": title,
            "layout_type": "ordered",
            "widgets": children,
        },
    }


def _make_dashboard_response(
    dash_id: str = "abc-123-xyz",
    title: str = "Example-Services",
    widgets: list[dict] | None = None,
) -> dict:
    return {
        "id": dash_id,
        "title": title,
        "description": "Dashboard description — should be dropped",
        "template_variables": [{"name": "env", "prefix": "env"}],
        "widgets": widgets or [],
    }


# ---------------------------------------------------------------------------
# _compact_widget tests
# ---------------------------------------------------------------------------


class TestCompactWidget:
    def test_leaf_widget_extracts_id_type_title(self) -> None:
        raw = _make_leaf_widget(42, "CPU Usage")
        result = _compact_widget(raw)
        assert result["id"] == 42  # nosec
        assert result["type"] == "timeseries"  # nosec
        assert result["title"] == "CPU Usage"  # nosec

    def test_leaf_widget_has_no_requests_key(self) -> None:
        """Requests are intentionally omitted from the compact index.

        Agents call get_dashboard_widget(dashboard_id, widget_id, from_ts, to_ts)
        to fetch live data — definition resolution is server-side.
        """
        raw = _make_leaf_widget(42, "CPU Usage")
        result = _compact_widget(raw)
        assert "requests" not in result  # nosec

    def test_leaf_widget_has_no_widgets_key(self) -> None:
        result = _compact_widget(_make_leaf_widget(1, "Pods"))
        assert "widgets" not in result  # nosec

    def test_group_widget_includes_children(self) -> None:
        group = _make_group_widget(
            100,
            "Overview",
            [
                _make_leaf_widget(10, "Total Pods"),
                _make_leaf_widget(11, "OOMKills"),
            ],
        )
        result = _compact_widget(group)
        assert result["id"] == 100  # nosec
        assert result["type"] == "group"  # nosec
        assert result["title"] == "Overview"  # nosec
        assert len(result["widgets"]) == 2  # nosec
        child0 = result["widgets"][0]
        child1 = result["widgets"][1]
        assert child0["id"] == 10 and child0["title"] == "Total Pods"  # nosec
        assert child1["id"] == 11 and child1["title"] == "OOMKills"  # nosec

    def test_group_widget_has_no_requests_key(self) -> None:
        group = _make_group_widget(100, "Tab", [_make_leaf_widget(10, "Metric")])
        result = _compact_widget(group)
        assert "requests" not in result  # nosec

    def test_nested_groups_recurse(self) -> None:
        inner = _make_group_widget(
            200, "Inner Section", [_make_leaf_widget(20, "Deep Metric")]
        )
        outer = _make_group_widget(
            100, "Outer Tab", [inner, _make_leaf_widget(21, "Shallow")]
        )
        result = _compact_widget(outer)
        assert len(result["widgets"]) == 2  # nosec
        inner_result = result["widgets"][0]
        assert inner_result["type"] == "group"  # nosec
        assert inner_result["widgets"][0]["id"] == 20  # nosec

    def test_widget_with_text_field_uses_text_as_title(self) -> None:
        widget = {
            "id": 5,
            "definition": {"type": "free_text", "text": "Header Text"},
        }
        result = _compact_widget(widget)
        assert result["title"] == "Header Text"  # nosec

    def test_widget_with_no_title_falls_back_to_untitled(self) -> None:
        widget = {"id": 7, "definition": {"type": "note"}}
        result = _compact_widget(widget)
        assert result["title"] == "Untitled"  # nosec

    def test_widget_with_missing_definition_uses_defaults(self) -> None:
        widget = {"id": 9}
        result = _compact_widget(widget)
        assert result["id"] == 9  # nosec
        assert result["type"] == "unknown"  # nosec
        assert result["title"] == "Untitled"  # nosec

    def test_non_dict_child_inside_group_is_skipped(self) -> None:
        group = {
            "id": 1,
            "definition": {
                "type": "group",
                "title": "Tab",
                "widgets": [
                    _make_leaf_widget(10, "Good Widget"),
                    "not-a-dict",
                    None,
                ],
            },
        }
        result = _compact_widget(group)
        assert len(result["widgets"]) == 1  # nosec
        assert result["widgets"][0]["id"] == 10  # nosec


# ---------------------------------------------------------------------------
# _compact_dashboard_response tests
# ---------------------------------------------------------------------------


class TestCompactDashboardResponse:
    def test_extracts_dashboard_id_and_title(self) -> None:
        raw = _make_dashboard_response("abc-123-xyz", "Example-Services")
        result = _compact_dashboard_response(raw)
        assert result["dashboard_id"] == "abc-123-xyz"  # nosec
        assert result["title"] == "Example-Services"  # nosec

    def test_drops_description_and_template_variables(self) -> None:
        raw = _make_dashboard_response()
        result = _compact_dashboard_response(raw)
        assert "description" not in result  # nosec
        assert "template_variables" not in result  # nosec

    def test_flat_widgets_compacted(self) -> None:
        raw = _make_dashboard_response(
            widgets=[
                _make_leaf_widget(1, "CPU"),
                _make_leaf_widget(2, "Memory"),
            ]
        )
        result = _compact_dashboard_response(raw)
        assert len(result["widgets"]) == 2  # nosec
        w = result["widgets"][0]
        assert w["id"] == 1  # nosec
        assert w["type"] == "timeseries"  # nosec
        assert w["title"] == "CPU"  # nosec
        # Requests are intentionally omitted from the compact index to keep
        # the dashboard payload within the LLM context budget.  Agents use
        # get_dashboard_widget(dashboard_id, widget_id, from_ts, to_ts) for live data.
        assert "requests" not in w  # nosec
        assert "definition" not in w  # nosec
        assert "layout" not in w  # nosec

    def test_group_widgets_with_children(self) -> None:
        raw = _make_dashboard_response(
            widgets=[
                _make_group_widget(
                    10,
                    "Overview",
                    [
                        _make_leaf_widget(11, "Pods"),
                        _make_leaf_widget(12, "OOMKills"),
                    ],
                ),
            ]
        )
        result = _compact_dashboard_response(raw)
        group = result["widgets"][0]
        assert group["type"] == "group"  # nosec
        assert group["title"] == "Overview"  # nosec
        assert len(group["widgets"]) == 2  # nosec

    def test_empty_widgets_list(self) -> None:
        raw = _make_dashboard_response(widgets=[])
        result = _compact_dashboard_response(raw)
        assert result["widgets"] == []  # nosec

    def test_missing_id_and_title_use_empty_string(self) -> None:
        result = _compact_dashboard_response({})
        assert result["dashboard_id"] == ""  # nosec
        assert result["title"] == ""  # nosec
        assert result["widgets"] == []  # nosec


# ---------------------------------------------------------------------------
# compact_dashboard_response (public entry point) tests
# ---------------------------------------------------------------------------


class TestCompactDashboardResponsePublic:
    def _raw_dict(self) -> dict:
        return _make_dashboard_response(
            "abc-123-xyz",
            "Example-Services",
            widgets=[_make_leaf_widget(1, "CPU")],
        )

    def test_dict_input_returns_dict(self) -> None:
        result = compact_dashboard_response(self._raw_dict())
        assert isinstance(result, dict)  # nosec
        assert result["dashboard_id"] == "abc-123-xyz"  # nosec
        assert len(result["widgets"]) == 1  # nosec

    def test_json_string_input_returns_json_string(self) -> None:
        raw = json.dumps(self._raw_dict())
        result = compact_dashboard_response(raw)
        assert isinstance(result, str)  # nosec
        parsed = json.loads(result)
        assert parsed["dashboard_id"] == "abc-123-xyz"  # nosec
        assert len(parsed["widgets"]) == 1  # nosec

    def test_mcp_envelope_content_text_is_unwrapped(self) -> None:
        # Real Datadog MCP shape: structuredContent omitted, dashboard JSON
        # lives in content[].text and uses the "dashboard_id" key.
        dashboard = {
            "dashboard_id": "abc-123-xyz",
            "title": "Example-Services",
            "widgets": [_make_leaf_widget(8342230099809847, "Top Memory by Namespace")],
        }
        envelope = {
            "isError": False,
            "content": [{"type": "text", "text": json.dumps(dashboard)}],
        }
        result = compact_dashboard_response(envelope)
        assert result["dashboard_id"] == "abc-123-xyz"  # nosec
        assert result["title"] == "Example-Services"  # nosec
        assert len(result["widgets"]) == 1  # nosec
        assert result["widgets"][0]["id"] == 8342230099809847  # nosec

    def test_mcp_envelope_structured_content_is_unwrapped(self) -> None:
        dashboard = {
            "dashboard_id": "abc-123",
            "title": "T",
            "widgets": [_make_leaf_widget(1, "CPU")],
        }
        envelope = {"isError": False, "structuredContent": dashboard, "content": []}
        result = compact_dashboard_response(envelope)
        assert result["dashboard_id"] == "abc-123"  # nosec
        assert len(result["widgets"]) == 1  # nosec

    def test_mcp_envelope_nested_dashboard_key_is_unwrapped(self) -> None:
        dashboard = {
            "id": "abc-123-xyz",
            "title": "Example-Services",
            "widgets": [_make_leaf_widget(99, "CPU")],
        }
        envelope = {
            "isError": False,
            "content": [{"type": "text", "text": json.dumps({"dashboard": dashboard})}],
        }
        result = compact_dashboard_response(envelope)
        assert result["dashboard_id"] == "abc-123-xyz"  # nosec
        assert result["widgets"][0]["id"] == 99  # nosec

    def test_non_dict_json_passes_through(self) -> None:
        raw = json.dumps([1, 2, 3])
        result = compact_dashboard_response(raw)
        assert result == raw  # nosec

    def test_non_string_non_dict_passes_through(self) -> None:
        for bad in (None, 42, True, []):
            assert compact_dashboard_response(bad) is bad  # nosec

    def test_unparseable_string_passes_through(self) -> None:
        bad = "not json {"
        assert compact_dashboard_response(bad) == bad  # nosec

    def test_never_raises_on_malformed_input(self) -> None:
        for bad in (None, "", "invalid", 0, [], {}):
            try:
                compact_dashboard_response(bad)
            except Exception as exc:  # noqa: BLE001
                pytest.fail(f"compact_dashboard_response raised on {bad!r}: {exc}")

    def test_real_world_tabs_dashboard(self) -> None:
        """Simulates a dashboard with 8 tabs each containing several widgets."""
        tab_names = [
            "Overview",
            "Cloud SQL",
            "Redis",
            "Service B",
            "Inventory",
            "Plans",
            "Service A",
            "Memorystore",
        ]
        widgets = []
        wid = 100
        for i, tab in enumerate(tab_names):
            children = [_make_leaf_widget(wid + j, f"Metric {j}") for j in range(3)]
            wid += 3
            widgets.append(_make_group_widget(i + 1, tab, children))

        raw = _make_dashboard_response(widgets=widgets)
        result = compact_dashboard_response(raw)
        assert isinstance(result, dict)  # nosec
        assert len(result["widgets"]) == 8  # nosec
        for group in result["widgets"]:
            assert group["type"] == "group"  # nosec
            assert len(group["widgets"]) == 3  # nosec
            for leaf in group["widgets"]:
                assert "id" in leaf  # nosec
                assert "type" in leaf  # nosec
                assert "title" in leaf  # nosec
                # Requests are intentionally omitted — agents use
                # get_dashboard_widget(dashboard_id, widget_id, from_ts, to_ts) instead.
                assert "requests" not in leaf  # nosec
                assert "definition" not in leaf  # nosec
                assert "layout" not in leaf  # nosec


# ---------------------------------------------------------------------------
# Helper builders for widget compaction tests
# ---------------------------------------------------------------------------


def _make_series(
    metric: str = "gcp.cloudsql.database.cpu.utilization",
    tag_set: list[str] | None = None,
    scope: str = "project_id:example-project",
    aggr: str = "avg",
    points: list[tuple[float, float]] | None = None,
) -> dict:
    """Build a realistic Datadog v1 metrics-query series object."""
    if tag_set is None:
        tag_set = ["database_id:example-project:example-project-prod"]
    if points is None:
        # 10 ascending values spread over one minute intervals
        base_ts = 1780886400000.0
        points = [(base_ts + i * 60_000, 0.05 + i * 0.005) for i in range(10)]
    return {
        "aggr": aggr,
        "attributes": {},
        "display_name": metric,
        "end": points[-1][0] if points else 0,
        "expression": f"avg:{metric}{{...}}",
        "interval": 20,
        "length": len(points),
        "metric": metric,
        "pointlist": [[ts, val] for ts, val in points],
        "query_index": 0,
        "scope": scope,
        "start": points[0][0] if points else 0,
        "tag_set": tag_set,
        "unit": [
            {"family": "percentage", "name": "fraction", "scale_factor": 100.0},
            None,
        ],
    }


def _make_query_result(
    query: str = "avg:gcp.cloudsql.database.cpu.utilization{...} by {database_id}",
    series: list[dict] | None = None,
    group_by: list[str] | None = None,
) -> dict:
    """Build a Datadog v1 metrics API query result object."""
    if series is None:
        series = [_make_series()]
    if group_by is None:
        group_by = ["database_id"]
    return {
        "status": "ok",
        "res_type": "time_series",
        "resp_version": 1,
        "query": query,
        "from_date": 1780886387000,
        "to_date": 1780889987000,
        "series": series,
        "values": [],
        "times": [],
        "message": "",
        "group_by": group_by,
    }


def _make_widget_response(
    dashboard_id: str = "abc-123-xyz",
    widget_id: int = 4142992642312529,
    widget_title: str = "CPU Utilization",
    widget_type: str = "timeseries",
    time_from: int = 1780886387,
    time_to: int = 1780889987,
    queries: dict | None = None,
) -> dict:
    """Build a complete get_widget response dict."""
    if queries is None:
        q = "avg:gcp.cloudsql.database.cpu.utilization{...} by {database_id}"
        queries = {q: _make_query_result(query=q)}
    return {
        "dashboard_id": dashboard_id,
        "widget_id": widget_id,
        "widget_title": widget_title,
        "widget_type": widget_type,
        "time_from": time_from,
        "time_to": time_to,
        "queries": queries,
    }


# ---------------------------------------------------------------------------
# TestCompactWidgetSeries
# ---------------------------------------------------------------------------


class TestCompactWidgetSeries:
    """Tests for _compact_widget_series."""

    def test_stats_computed_correctly(self) -> None:
        points = [(1780886400000.0 + i * 60_000, float(i + 1)) for i in range(10)]
        series = _make_series(points=points)
        result = _compact_widget_series(series)

        stats = result["stats"]
        assert stats is not None  # nosec
        assert stats["min"] == 1.0  # nosec
        assert stats["max"] == 10.0  # nosec
        assert abs(stats["avg"] - 5.5) < 0.001  # nosec
        assert stats["p50"] == 5.0  # nosec  (nearest-rank, sorted [1..10])
        assert stats["p95"] == 10.0  # nosec
        assert stats["p99"] == 10.0  # nosec
        assert result["data_points_sampled"] == 10  # nosec

    def test_trend_degrading(self) -> None:
        # Values clearly increase across the window → second half avg > first half avg × 1.1
        points = [(1780886400000.0 + i * 60_000, float(i + 1)) for i in range(10)]
        series = _make_series(points=points)
        result = _compact_widget_series(series)
        assert result["stats"]["trend"] == "degrading"  # nosec

    def test_trend_stable(self) -> None:
        points = [(1780886400000.0 + i * 60_000, 0.07) for i in range(10)]
        series = _make_series(points=points)
        result = _compact_widget_series(series)
        assert result["stats"]["trend"] == "stable"  # nosec

    def test_label_extracted_from_tag_set(self) -> None:
        series = _make_series(
            tag_set=["database_id:example-project:example-project-prod"]
        )
        result = _compact_widget_series(series)
        assert result["label"] == "example-project:example-project-prod"  # nosec

    def test_label_falls_back_to_scope_when_tag_set_empty(self) -> None:
        series = _make_series(tag_set=[], scope="project_id:example-project")
        result = _compact_widget_series(series)
        assert result["label"] == "project_id:example-project"  # nosec

    def test_empty_pointlist_returns_null_stats(self) -> None:
        series = _make_series(points=[])
        result = _compact_widget_series(series)
        assert result["stats"] is None  # nosec
        assert result["data_points_sampled"] == 0  # nosec

    def test_max_points_zero_omits_pointlist(self) -> None:
        points = [(1780886400000.0 + i * 60_000, float(i)) for i in range(20)]
        series = _make_series(points=points)
        result = _compact_widget_series(series, max_points=0)
        assert "pointlist" not in result  # nosec
        assert "points_returned" not in result  # nosec

    def test_max_points_positive_attaches_downsampled_pointlist(self) -> None:
        points = [(1780886400000.0 + i * 60_000, float(i)) for i in range(20)]
        series = _make_series(points=points)
        result = _compact_widget_series(series, max_points=5)
        assert "pointlist" in result  # nosec
        assert len(result["pointlist"]) <= 5  # nosec
        # Peak (value 19) must always be present
        sampled_values = [p[1] for p in result["pointlist"]]
        assert 19.0 in sampled_values  # nosec

    def test_none_values_in_pointlist_filtered(self) -> None:
        points = [
            (1780886400000.0, None),
            (1780886460000.0, 0.07),
            (1780886520000.0, 0.08),
        ]
        series = _make_series(points=points)
        result = _compact_widget_series(series)
        assert result["data_points_sampled"] == 2  # nosec
        assert result["stats"] is not None  # nosec


# ---------------------------------------------------------------------------
# Helpers for widget-toolkit (structuredContent) tests
# ---------------------------------------------------------------------------


def _make_structured_timeseries_widget(
    query: str = (
        "avg:kubernetes.memory.usage{kube_namespace:app-*} by {kube_namespace}"
    ),
    *,
    from_ts: int = 1780904955,
    to_ts: int = 1780908555,
) -> dict:
    times = [1780904960000.0 + i * 20_000 for i in range(5)]
    values = [[100.0 + i, 110.0 + i, 120.0 + i] for i in range(3)]
    return {
        "content": [{"type": "text", "text": "Rendered timeseries..."}],
        "structuredContent": {
            "from_ts": from_ts,
            "to_ts": to_ts,
            "widget_definition": {
                "type": "timeseries",
                "requests": [
                    {
                        "response_format": "timeseries",
                        "queries": [
                            {
                                "name": "query1",
                                "data_source": "metrics",
                                "query": query,
                                "aggregator": "avg",
                            }
                        ],
                        "formulas": [{"formula": "query1"}],
                    }
                ],
            },
            "widget_response": {
                "type": "timeseries_response",
                "data": [
                    {
                        "type": "plain_timeseries_data",
                        "attributes": {
                            "times": times,
                            "values": values,
                            "series": [
                                {
                                    "group_tags": [
                                        "kube_namespace:cluster-aaaa-bbbb-cccc-0001"
                                    ],
                                    "default_label": "avg:kubernetes.memory.usage{kube_namespace:app-*}",
                                },
                                {
                                    "group_tags": ["kube_namespace:kube-system"],
                                    "default_label": "avg:kubernetes.memory.usage{kube_namespace:app-*}",
                                },
                                {
                                    "group_tags": ["kube_namespace:cluster-dddd-eeee"],
                                    "default_label": "avg:kubernetes.memory.usage{kube_namespace:app-*}",
                                },
                            ],
                        },
                    }
                ],
            },
        },
        "isError": False,
    }


def _make_structured_query_value_widget(
    *,
    from_ts: int = 1780990140,
    to_ts: int = 1781076540,
    value: float | None = 13.656891672186427,
) -> dict:
    """Formula-based query_value widget (review-rate shape)."""
    query1 = "count:example.requests{status:review, env:production}.as_count()"
    query2 = "count:example.requests{ env:production}.as_count()"
    formula = "cutoff_min(((query1) / query2) * 100, 0)"
    return {
        "content": [{"type": "text", "text": "Rendered query_value widget."}],
        "structuredContent": {
            "from_ts": from_ts,
            "to_ts": to_ts,
            "widget_definition": {
                "type": "query_value",
                "precision": 2,
                "requests": [
                    {
                        "response_format": "scalar",
                        "queries": [
                            {
                                "name": "query1",
                                "data_source": "metrics",
                                "query": query1,
                                "aggregator": "sum",
                            },
                            {
                                "name": "query2",
                                "data_source": "metrics",
                                "query": query2,
                                "aggregator": "sum",
                            },
                        ],
                        "formulas": [{"formula": formula}],
                    }
                ],
            },
            "widget_response": {
                "type": "query_value_response",
                "data": [
                    {
                        "type": "query_value_data",
                        "attributes": {"unit": None, "value": value},
                    }
                ],
            },
        },
        "isError": False,
    }


def _make_structured_toplist_widget(
    query: str = "sum:kubernetes.memory.usage{*} by {kube_namespace}",
) -> dict:
    return {
        "structuredContent": {
            "from_ts": 1780904955,
            "to_ts": 1780908555,
            "widget_definition": {
                "type": "toplist",
                "requests": [
                    {
                        "response_format": "scalar",
                        "queries": [
                            {
                                "name": "query1",
                                "data_source": "metrics",
                                "query": query,
                                "aggregator": "avg",
                            }
                        ],
                        "formulas": [{"formula": "query1"}],
                    }
                ],
            },
            "widget_response": {
                "type": "toplist_response",
                "data": [
                    {
                        "type": "tree_data",
                        "attributes": {
                            "inputs": [
                                {
                                    "defaultLabel": "kube_namespace:ns-a",
                                    "metadata": {
                                        "groupTags": ["kube_namespace:ns-a"],
                                    },
                                    "value": 1234567.0,
                                },
                                {
                                    "defaultLabel": "kube_namespace:ns-b",
                                    "metadata": {
                                        "groupTags": ["kube_namespace:ns-b"],
                                    },
                                    "value": 987654.0,
                                },
                            ]
                        },
                    }
                ],
            },
        },
    }


def _make_structured_scalar_table_widget(
    query: str = (
        "avg:kubernetes.memory.usage{kube_namespace:app-*} by {kube_namespace}"
    ),
    *,
    from_ts: int = 1780905508,
    to_ts: int = 1780909108,
) -> dict:
    """A query_table widget returning the real MCP ``table_data_frame`` block.

    The Datadog widget-toolkit identifies columns by ``kind``
    (``string_list`` for the group, ``scalar`` for the value) and ``id`` —
    not by ``type``.  This mirrors the live ``get_widget`` response captured
    from ``mcp.datadoghq.com``.
    """
    return {
        "structuredContent": {
            "from_ts": from_ts,
            "to_ts": to_ts,
            "widget_definition": {
                "type": "query_table",
                "requests": [
                    {
                        "response_format": "scalar",
                        "queries": [
                            {
                                "name": "query1",
                                "data_source": "metrics",
                                "query": query,
                                "aggregator": "avg",
                            }
                        ],
                        "formulas": [{"formula": "query1"}],
                    }
                ],
            },
            "widget_response": {
                "type": "query_table_response",
                "data": [
                    {
                        "type": "table_data_frame",
                        "attributes": {
                            "columns": [
                                {
                                    "id": "kube_namespace",
                                    "kind": "string_list",
                                    "meta": {"header": "kube_namespace"},
                                    "values": [
                                        ["cluster-dddd-eeee-ffff-0002"],
                                        ["cluster-aaaa-bbbb-cccc-0001"],
                                        ["cluster-dddd-eeee"],
                                    ],
                                },
                                {
                                    "id": "query1",
                                    "kind": "scalar",
                                    "meta": {"header": query},
                                    "values": [
                                        3449570435.6652303,
                                        1302751716.5784345,
                                        1291163274.8088884,
                                    ],
                                },
                            ]
                        },
                    }
                ],
            },
        },
    }


def _make_request_results_envelope(
    query: str = (
        "avg:kubernetes.memory.usage{kube_namespace:app-*} by {kube_namespace}"
    ),
    *,
    from_ts: int = 1780905508,
    to_ts: int = 1780909108,
) -> dict:
    """A top-level ``request_results`` envelope (scripts/test_get_widget shape)."""
    return {
        "widget_title": "Top Memory by Namespace",
        "widget_type": "query_table",
        "from_ts": from_ts,
        "to_ts": to_ts,
        "widget_definition": {
            "type": "query_table",
            "requests": [
                {
                    "response_format": "scalar",
                    "queries": [
                        {
                            "name": "query1",
                            "data_source": "metrics",
                            "query": query,
                            "aggregator": "avg",
                        }
                    ],
                    "formulas": [{"formula": "query1"}],
                }
            ],
        },
        "request_results": [
            {
                "request_index": 0,
                "response_format": "scalar",
                "data": {
                    "data": {
                        "id": "0",
                        "type": "scalar_response",
                        "attributes": {
                            "columns": [
                                {
                                    "name": "kube_namespace",
                                    "type": "group",
                                    "values": [
                                        ["cluster-dddd-eeee-ffff-0002"],
                                        ["cluster-aaaa-bbbb-cccc-0001"],
                                    ],
                                },
                                {
                                    "name": "query1",
                                    "type": "number",
                                    "values": [
                                        3449570435.6652303,
                                        1302751716.5784345,
                                    ],
                                },
                            ]
                        },
                    }
                },
            }
        ],
    }


class TestCompactStructuredWidgetContent:
    def test_timeseries_preserves_widget_definition_query(self) -> None:
        expected = (
            "avg:kubernetes.memory.usage{kube_namespace:app-*} by {kube_namespace}"
        )
        result = compact_widget_response(_make_structured_timeseries_widget())
        assert result["queries"][0]["query"] == expected  # nosec
        assert result["queries"][0]["group_by"] == ["kube_namespace"]  # nosec

    def test_timeseries_compacts_v2_values_to_stats(self) -> None:
        result = compact_widget_response(_make_structured_timeseries_widget())
        series = result["queries"][0]["series"]
        assert len(series) == 3  # nosec
        assert series[0]["stats"] is not None  # nosec
        assert series[0]["label"] == "cluster-aaaa-bbbb-cccc-0001"  # nosec

    def test_toplist_preserves_query_and_labels(self) -> None:
        result = compact_widget_response(_make_structured_toplist_widget())
        assert result["queries"][0]["query"] == (
            "sum:kubernetes.memory.usage{*} by {kube_namespace}"
        )  # nosec
        labels = [s["label"] for s in result["queries"][0]["series"]]
        assert labels == ["ns-a", "ns-b"]  # nosec

    def test_query_value_formula_preserves_component_queries(self) -> None:
        result = compact_widget_response(_make_structured_query_value_widget())
        assert len(result["queries"]) == 1  # nosec
        query_entry = result["queries"][0]
        assert query_entry["formula"] == "cutoff_min(((query1) / query2) * 100, 0)"  # nosec
        assert len(query_entry["component_queries"]) == 2  # nosec
        assert "status:review" in query_entry["component_queries"][0]  # nosec

    def test_query_value_formula_compacts_computed_scalar(self) -> None:
        result = compact_widget_response(_make_structured_query_value_widget())
        series = result["queries"][0]["series"]
        assert len(series) == 1  # nosec
        assert series[0]["stats"]["avg"] == round(13.656891672186427, 4)  # nosec
        assert series[0]["data_points_sampled"] == 1  # nosec

    def test_query_value_null_value_yields_empty_series(self) -> None:
        result = compact_widget_response(
            _make_structured_query_value_widget(value=None)
        )
        assert result["queries"][0]["series"] == []  # nosec

    def test_legacy_query_key_uses_inner_query_field(self) -> None:
        inner_query = (
            "avg:kubernetes.memory.usage{kube_namespace:app-*} by {kube_namespace}"
        )
        raw = _make_widget_response(
            queries={"query1": _make_query_result(query=inner_query)},
        )
        result = compact_widget_response(raw)
        assert result["queries"][0]["query"] == inner_query  # nosec

    def test_scalar_table_preserves_query_and_group_by(self) -> None:
        expected = (
            "avg:kubernetes.memory.usage{kube_namespace:app-*} by {kube_namespace}"
        )
        result = compact_widget_response(_make_structured_scalar_table_widget())
        assert result["queries"][0]["query"] == expected  # nosec
        assert result["queries"][0]["group_by"] == ["kube_namespace"]  # nosec

    def test_scalar_table_compacts_columns_to_series(self) -> None:
        result = compact_widget_response(_make_structured_scalar_table_widget())
        series = result["queries"][0]["series"]
        assert len(series) == 3  # nosec
        labels = [s["label"] for s in series]
        assert labels == [
            "cluster-dddd-eeee-ffff-0002",
            "cluster-aaaa-bbbb-cccc-0001",
            "cluster-dddd-eeee",
        ]  # nosec
        assert series[0]["stats"]["max"] == round(3449570435.6652303, 4)  # nosec

    def test_scalar_table_skips_null_values(self) -> None:
        widget = _make_structured_scalar_table_widget()
        columns = widget["structuredContent"]["widget_response"]["data"][0][
            "attributes"
        ]["columns"]
        columns[1]["values"][1] = None
        result = compact_widget_response(widget)
        series = result["queries"][0]["series"]
        assert len(series) == 2  # nosec
        assert [s["label"] for s in series] == [
            "cluster-dddd-eeee-ffff-0002",
            "cluster-dddd-eeee",
        ]  # nosec

    def test_request_results_envelope_is_compacted(self) -> None:
        expected = (
            "avg:kubernetes.memory.usage{kube_namespace:app-*} by {kube_namespace}"
        )
        result = compact_widget_response(_make_request_results_envelope())
        assert result["queries"][0]["query"] == expected  # nosec
        assert result["queries"][0]["group_by"] == ["kube_namespace"]  # nosec
        series = result["queries"][0]["series"]
        assert len(series) == 2  # nosec
        assert series[0]["label"] == "cluster-dddd-eeee-ffff-0002"  # nosec
        assert series[0]["stats"]["max"] == round(3449570435.6652303, 4)  # nosec

    def test_request_results_envelope_json_string_round_trip(self) -> None:
        raw = json.dumps(_make_request_results_envelope())
        result = compact_widget_response(raw)
        assert isinstance(result, str)  # nosec
        parsed = json.loads(result)
        assert parsed["queries"][0]["series"][0]["label"] == (
            "cluster-dddd-eeee-ffff-0002"
        )  # nosec

    def test_scalar_table_applies_text_format_label_replacements(self) -> None:
        widget = _make_structured_scalar_table_widget()
        widget["structuredContent"]["widget_definition"]["requests"][0][
            "text_formats"
        ] = [
            [
                {
                    "match": {
                        "type": "is",
                        "value": "cluster-dddd-eeee-ffff-0002",
                    },
                    "replace": {"type": "all", "with": "Service A"},
                },
                {
                    "match": {
                        "type": "is",
                        "value": "cluster-aaaa-bbbb-cccc-0001",
                    },
                    "replace": {"type": "all", "with": "Service B"},
                },
                {
                    "match": {"type": "is", "value": "cluster-dddd-eeee"},
                    "replace": {"type": "all", "with": "Main Cluster"},
                },
            ]
        ]
        result = compact_widget_response(widget)
        labels = [s["label"] for s in result["queries"][0]["series"]]
        assert labels == ["Service A", "Service B", "Main Cluster"]  # nosec
        assert result["label_replacements"]["cluster-aaaa-bbbb-cccc-0001"] == (
            "Service B"
        )  # nosec

    def test_request_results_envelope_applies_text_format_replacements(self) -> None:
        widget = _make_request_results_envelope()
        widget["widget_definition"]["requests"][0]["text_formats"] = [
            [
                {
                    "match": {
                        "type": "is",
                        "value": "cluster-dddd-eeee-ffff-0002",
                    },
                    "replace": {"type": "all", "with": "Service A"},
                },
                {
                    "match": {
                        "type": "is",
                        "value": "cluster-aaaa-bbbb-cccc-0001",
                    },
                    "replace": {"type": "all", "with": "Service B"},
                },
            ]
        ]
        result = compact_widget_response(widget)
        labels = [s["label"] for s in result["queries"][0]["series"]]
        assert labels == ["Service A", "Service B"]  # nosec

    def test_dashboard_fixture_widget_applies_all_label_replacements(self) -> None:
        fixture = Path(__file__).resolve().parents[3] / "abc-123-xyz_widget.json"
        if not fixture.is_file():
            pytest.skip(f"fixture not present: {fixture}")
        raw = json.loads(fixture.read_text())
        result = compact_widget_response(raw)
        labels = {s["label"] for s in result["queries"][0]["series"]}
        assert "Service B" in labels  # nosec
        assert "Main Cluster" in labels  # nosec
        assert "cluster-aaaa-bbbb-cccc-0001" not in labels  # nosec
        assert len(result["label_replacements"]) >= 20  # nosec


# ---------------------------------------------------------------------------
# TestCompactWidgetResponse
# ---------------------------------------------------------------------------


class TestCompactWidgetResponse:
    """Tests for compact_widget_response (public entry point)."""

    def test_dict_input_returns_dict(self) -> None:
        raw = _make_widget_response()
        result = compact_widget_response(raw)
        assert isinstance(result, dict)  # nosec

    def test_json_string_input_returns_json_string(self) -> None:
        raw = json.dumps(_make_widget_response())
        result = compact_widget_response(raw)
        assert isinstance(result, str)  # nosec
        parsed = json.loads(result)
        assert parsed["widget_title"] == "CPU Utilization"  # nosec

    def test_time_from_to_converted_to_time_window(self) -> None:
        raw = _make_widget_response(time_from=1780886387, time_to=1780889987)
        result = compact_widget_response(raw)
        assert "time_window" in result  # nosec
        assert "from" in result["time_window"]  # nosec
        assert "to" in result["time_window"]  # nosec
        assert "time_from" not in result  # nosec
        assert "time_to" not in result  # nosec
        # Verify ISO format (rough check)
        assert "T" in result["time_window"]["from"]  # nosec
        assert "Z" in result["time_window"]["from"]  # nosec

    def test_queries_dict_becomes_list(self) -> None:
        raw = _make_widget_response()
        result = compact_widget_response(raw)
        assert isinstance(result["queries"], list)  # nosec
        assert len(result["queries"]) == 1  # nosec

    def test_multi_query_widget(self) -> None:
        q1 = "avg:metric.a{...} by {host}"
        q2 = "avg:metric.b{...} by {host}"
        queries = {
            q1: _make_query_result(query=q1, series=[_make_series(metric="metric.a")]),
            q2: _make_query_result(query=q2, series=[_make_series(metric="metric.b")]),
        }
        raw = _make_widget_response(queries=queries)
        result = compact_widget_response(raw)
        assert len(result["queries"]) == 2  # nosec
        query_strings = [q["query"] for q in result["queries"]]
        assert q1 in query_strings  # nosec
        assert q2 in query_strings  # nosec

    def test_widget_identity_fields_preserved(self) -> None:
        raw = _make_widget_response(
            dashboard_id="abc-123",
            widget_id=999,
            widget_title="My Widget",
            widget_type="query_value",
        )
        result = compact_widget_response(raw)
        assert result["dashboard_id"] == "abc-123"  # nosec
        assert result["widget_id"] == 999  # nosec
        assert result["widget_title"] == "My Widget"  # nosec
        assert result["widget_type"] == "query_value"  # nosec

    def test_mcp_envelope_content_text_structured_widget_is_unwrapped(self) -> None:
        structured = _make_structured_timeseries_widget()
        envelope = {
            "isError": False,
            "content": [
                {"type": "text", "text": json.dumps(structured["structuredContent"])}
            ],
        }
        result = compact_widget_response(envelope)
        assert result["queries"][0]["series"][0]["stats"] is not None  # nosec

    def test_widget_without_queries_key_passes_through(self) -> None:
        raw = {
            "dashboard_id": "abc-123-xyz",
            "widget_id": 123,
            "widget_title": "Static Text",
            "widget_type": "free_text",
            "note": "No metric queries found.",
        }
        result = compact_widget_response(raw)
        # No queries key → _compact_widget_response returns data unchanged
        assert result == raw  # nosec

    def test_series_stats_present_in_output(self) -> None:
        raw = _make_widget_response()
        result = compact_widget_response(raw)
        series = result["queries"][0]["series"]
        assert len(series) == 1  # nosec
        s = series[0]
        assert "stats" in s  # nosec
        assert s["stats"] is not None  # nosec
        for key in ("avg", "min", "max", "max_at", "p50", "p95", "p99", "trend"):
            assert key in s["stats"], f"missing stats key: {key}"  # nosec

    def test_raw_pointlist_dropped_by_default(self) -> None:
        raw = _make_widget_response()
        result = compact_widget_response(raw)
        for q in result["queries"]:
            for s in q["series"]:
                assert "pointlist" not in s  # nosec

    def test_max_points_propagates_to_series(self) -> None:
        points = [(1780886400000.0 + i * 60_000, float(i)) for i in range(20)]
        q = "avg:metric.x{...} by {host}"
        series = [_make_series(metric="metric.x", points=points)]
        queries = {q: _make_query_result(query=q, series=series)}
        raw = _make_widget_response(queries=queries)
        result = compact_widget_response(raw, max_points=3)
        sampled = result["queries"][0]["series"][0]
        assert "pointlist" in sampled  # nosec
        assert len(sampled["pointlist"]) <= 3  # nosec

    def test_invalid_json_string_passes_through(self) -> None:
        bad = "not valid json {"
        assert compact_widget_response(bad) == bad  # nosec

    def test_non_string_non_dict_passes_through(self) -> None:
        for bad in (None, 42, True, []):
            assert compact_widget_response(bad) is bad  # nosec

    def test_never_raises(self) -> None:
        for bad in (None, "", "invalid", 0, [], {}):
            try:
                compact_widget_response(bad)
            except Exception as exc:  # noqa: BLE001
                pytest.fail(f"compact_widget_response raised on {bad!r}: {exc}")
