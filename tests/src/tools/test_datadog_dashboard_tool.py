"""Tests for datadog_dashboard_tool helpers and composite widget retrieval."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.tools.datadog_dashboard_tool import (
    _coerce_widget_id,
    _find_widget,
    _resolve_template_vars,
    _strip_requests,
    _widget_definition_from_dashboard,
    make_get_dashboard_widget,
    resolve_widget_definition,
)


def _now_epoch() -> int:
    """Return the current UTC Unix epoch in seconds."""
    return int(time.time())


def _epoch_1h_ago() -> int:
    """Return the UTC Unix epoch 1 hour ago."""
    return _now_epoch() - 3600


# ---------------------------------------------------------------------------
# _resolve_template_vars
# ---------------------------------------------------------------------------


class TestResolveTemplateVars:
    def test_substitutes_non_wildcard(self) -> None:
        query = "count:m{status:open,$env}.as_count()"
        result = _resolve_template_vars(query, {"env": "env:production"})
        assert result == "count:m{status:open,env:production}.as_count()"  # nosec

    def test_drops_wildcard_token_with_leading_comma(self) -> None:
        query = "count:m{status:open,$service}.as_count()"
        result = _resolve_template_vars(query, {"service": "*"})
        assert result == "count:m{status:open}.as_count()"  # nosec

    def test_drops_wildcard_token_when_first_cleans_leading_comma(self) -> None:
        query = "count:m{$service,status:open}.as_count()"
        result = _resolve_template_vars(query, {"service": "*"})
        assert result == "count:m{status:open}.as_count()"  # nosec

    def test_drops_all_wildcard_tokens_normalises_to_match_all(self) -> None:
        # An empty scope ({}) is rejected by Datadog; when every token is a
        # dropped wildcard the scope must collapse to the match-all wildcard.
        query = "count:m{$service}.as_count()"
        result = _resolve_template_vars(query, {"service": "*"})
        assert result == "count:m{*}.as_count()"  # nosec

    def test_v2_metric_all_wildcard_template_vars_normalises_to_match_all(
        self,
    ) -> None:
        query = "count:example.metric.orders{$service,$host,$team,$region}.as_count()"
        result = _resolve_template_vars(
            query,
            {
                "service": "*",
                "host": "*",
                "team": "*",
                "region": "*",
            },
        )
        assert result == "count:example.metric.orders{*}.as_count()"  # nosec

    def test_mixed_static_and_wildcard_tags_not_over_normalized(self) -> None:
        query = "count:m{status:open,$service}.as_count()"
        result = _resolve_template_vars(query, {"service": "*"})
        assert result == "count:m{status:open}.as_count()"  # nosec

    def test_drops_wildcard_tokens_in_boolean_and_syntax(self) -> None:
        query = (
            "avg:example.request.latency"
            "{$service AND $host AND $team AND $region "
            "AND (target:ready OR target:failed) "
            "AND $service}.as_count()"
        )
        result = _resolve_template_vars(
            query,
            {
                "service": "*",
                "host": "*",
                "team": "*",
                "region": "*",
            },
        )
        assert result == (
            "avg:example.request.latency{(target:ready OR target:failed)}.as_count()"
        )  # nosec

    def test_substitutes_multiple_vars(self) -> None:
        query = "count:m{$env,$service,status:open}.as_count()"
        result = _resolve_template_vars(
            query, {"env": "env:production", "service": "*"}
        )
        assert result == "count:m{env:production,status:open}.as_count()"  # nosec

    def test_empty_template_vars_leaves_query_unchanged(self) -> None:
        query = "count:m{$env}.as_count()"
        assert _resolve_template_vars(query, {}) == query  # nosec

    def test_does_not_replace_partial_name(self) -> None:
        # $env should not match $environment
        query = "count:m{$environment,$env}.as_count()"
        result = _resolve_template_vars(query, {"env": "env:production"})
        # Only $env is replaced; $environment is left as-is
        assert "$environment" in result  # nosec
        assert "env:production" in result  # nosec

    def test_drops_wildcard_tokens_joined_by_and_after_group(self) -> None:
        # Regression: AND-joined wildcard tokens must not leave dangling
        # "AND AND AND" operators that break the Datadog query.
        query = (
            "count:example.metric.orders{(status:ready "
            "OR status:failed) AND $service AND $host "
            "AND $team AND $region}.as_count()"
        )
        result = _resolve_template_vars(
            query,
            {
                "service": "*",
                "host": "*",
                "team": "*",
                "region": "*",
            },
        )
        assert "AND AND" not in result  # nosec
        assert result == (  # nosec
            "count:example.metric.orders{(status:ready OR status:failed)}.as_count()"
        )

    def test_drops_wildcard_tokens_around_group_keeps_env(self) -> None:
        # Leading wildcard tokens dropped; the legit OR group and the
        # non-wildcard $env survive.
        query = (
            "avg:example.request.latency{$service AND $host AND $team "
            "AND $region AND (target:ready "
            "OR target:failed) AND $env}.as_count()"
        )
        result = _resolve_template_vars(
            query,
            {
                "service": "*",
                "host": "*",
                "team": "*",
                "region": "*",
                "env": "env:production",
            },
        )
        assert "AND AND" not in result  # nosec
        assert not result.split("{", 1)[1].startswith("AND")  # nosec
        assert result == (  # nosec
            "avg:example.request.latency{(target:ready "
            "OR target:failed) AND env:production}.as_count()"
        )

    def test_drops_all_and_joined_wildcards_leaving_single_term(self) -> None:
        query = "count:m{$service AND $host AND $team AND $region AND $env}.as_count()"
        result = _resolve_template_vars(
            query,
            {
                "service": "*",
                "host": "*",
                "team": "*",
                "region": "*",
                "env": "env:production",
            },
        )
        assert result == "count:m{env:production}.as_count()"  # nosec

    def test_preserves_legit_and_between_non_wildcard_terms(self) -> None:
        # A genuine AND between two non-wildcard filters must be left intact.
        query = "count:m{status:open AND $env}.as_count()"
        result = _resolve_template_vars(query, {"env": "env:production"})
        assert result == "count:m{status:open AND env:production}.as_count()"  # nosec


# ---------------------------------------------------------------------------
# _strip_requests
# ---------------------------------------------------------------------------


class TestStripRequests:
    def test_keeps_required_fields(self) -> None:
        raw = [
            {
                "response_format": "timeseries",
                "queries": [
                    {
                        "name": "query1",
                        "data_source": "metrics",
                        "query": "avg:cpu{*}",
                        "aggregator": "avg",
                        "style": {"palette": "dog_classic"},
                    }
                ],
                "formulas": [{"formula": "query1", "limit": {"count": 10}}],
            }
        ]
        result = _strip_requests(raw)
        assert len(result) == 1  # nosec
        assert result[0]["response_format"] == "timeseries"  # nosec
        assert result[0]["queries"][0] == {
            "name": "query1",
            "data_source": "metrics",
            "query": "avg:cpu{*}",
            "aggregator": "avg",
        }  # nosec
        assert result[0]["formulas"] == [{"formula": "query1", "limit": {"count": 10}}]  # nosec

    def test_keeps_legacy_q_string(self) -> None:
        result = _strip_requests(
            [{"q": "avg:system.cpu.user{*}", "display_type": "line"}]
        )
        assert result == [{"q": "avg:system.cpu.user{*}"}]  # nosec

    def test_resolves_template_vars_in_query_strings(self) -> None:
        raw = [
            {
                "response_format": "timeseries",
                "queries": [
                    {
                        "name": "q1",
                        "data_source": "metrics",
                        "query": "count:example.metric.orders{status:open,$env,$service}.as_count()",
                        "aggregator": "sum",
                    }
                ],
            }
        ]
        result = _strip_requests(raw, {"env": "env:production", "service": "*"})
        assert (
            result[0]["queries"][0]["query"]
            == "count:example.metric.orders{status:open,env:production}.as_count()"
        )  # nosec

    def test_resolves_template_vars_in_legacy_q(self) -> None:
        result = _strip_requests(
            [{"q": "avg:cpu{$env}", "display_type": "line"}],
            {"env": "env:production"},
        )
        assert result == [{"q": "avg:cpu{env:production}"}]  # nosec

    def test_keeps_text_formats_for_label_replacement(self) -> None:
        text_formats = [
            [
                {
                    "match": {
                        "type": "is",
                        "value": "cluster-aaaa-bbbb-cccc-0001",
                    },
                    "replace": {"type": "all", "with": "Service B"},
                }
            ]
        ]
        raw = [
            {
                "response_format": "scalar",
                "queries": [
                    {
                        "name": "query1",
                        "data_source": "metrics",
                        "query": "avg:mem{*} by {kube_namespace}",
                        "aggregator": "avg",
                    }
                ],
                "formulas": [{"formula": "query1"}],
                "text_formats": text_formats,
                "style": {"palette": "dog_classic"},
            }
        ]
        result = _strip_requests(raw)
        assert result[0]["text_formats"] == text_formats  # nosec
        assert "style" not in result[0]  # nosec


# ---------------------------------------------------------------------------
# _find_widget
# ---------------------------------------------------------------------------


class TestCoerceWidgetId:
    def test_accepts_string_digits(self) -> None:
        assert _coerce_widget_id("8342230099809847") == 8342230099809847  # nosec

    def test_rejects_non_numeric_string(self) -> None:
        assert _coerce_widget_id("abc") is None  # nosec


class TestFindWidget:
    def test_finds_nested_widget(self) -> None:
        widgets = [
            {
                "id": 1,
                "definition": {
                    "type": "group",
                    "widgets": [{"id": 42, "definition": {"type": "timeseries"}}],
                },
            }
        ]
        found = _find_widget(widgets, 42)
        assert found is not None  # nosec
        assert found["id"] == 42  # nosec

    def test_finds_widget_when_id_is_string(self) -> None:
        widgets = [{"id": "42", "definition": {"type": "timeseries"}}]
        found = _find_widget(widgets, 42)
        assert found is not None  # nosec

    def test_returns_none_when_missing(self) -> None:
        assert (
            _find_widget([{"id": 1, "definition": {"type": "timeseries"}}], 99) is None
        )  # nosec


# ---------------------------------------------------------------------------
# _widget_definition_from_dashboard
# ---------------------------------------------------------------------------


class TestWidgetDefinitionFromDashboard:
    def test_extracts_type_and_requests(self) -> None:
        data = {
            "widgets": [
                {
                    "id": 10,
                    "definition": {
                        "type": "timeseries",
                        "requests": [
                            {
                                "response_format": "timeseries",
                                "queries": [
                                    {
                                        "name": "q1",
                                        "data_source": "metrics",
                                        "query": "avg:cpu{*}",
                                        "aggregator": "avg",
                                    }
                                ],
                            }
                        ],
                    },
                }
            ]
        }
        result = _widget_definition_from_dashboard(data, "dash-1", 10)
        assert result["type"] == "timeseries"  # nosec
        assert "requests" in result  # nosec

    def test_widget_not_found_returns_error(self) -> None:
        result = _widget_definition_from_dashboard({"widgets": []}, "dash-1", 10)
        assert "error" in result  # nosec

    def test_resolves_template_vars_when_provided(self) -> None:
        data = {
            "widgets": [
                {
                    "id": 10,
                    "definition": {
                        "type": "timeseries",
                        "requests": [
                            {
                                "response_format": "timeseries",
                                "queries": [
                                    {
                                        "name": "q1",
                                        "data_source": "metrics",
                                        "query": "count:m{$env,$service}.as_count()",
                                        "aggregator": "sum",
                                    }
                                ],
                            }
                        ],
                    },
                }
            ]
        }
        result = _widget_definition_from_dashboard(
            data, "dash-1", 10, {"env": "env:production", "service": "*"}
        )
        assert (
            result["requests"][0]["queries"][0]["query"]
            == "count:m{env:production}.as_count()"
        )  # nosec


# ---------------------------------------------------------------------------
# resolve_widget_definition
# ---------------------------------------------------------------------------


class TestResolveWidgetDefinition:
    def test_missing_credentials(self) -> None:
        result = resolve_widget_definition("dash", 1, api_key="", app_key="")
        assert "error" in result  # nosec

    def test_success(self) -> None:
        dashboard_body = {
            "widgets": [
                {
                    "id": 5,
                    "definition": {
                        "type": "query_value",
                        "requests": [
                            {
                                "response_format": "scalar",
                                "queries": [
                                    {
                                        "name": "q1",
                                        "data_source": "metrics",
                                        "query": "sum:oom{*}",
                                        "aggregator": "sum",
                                    }
                                ],
                            }
                        ],
                    },
                }
            ]
        }

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = dashboard_body

        mock_client = MagicMock()
        mock_client.get.return_value = mock_response
        mock_client.__enter__.return_value = mock_client
        mock_client.__exit__.return_value = None

        with patch(
            "src.tools.datadog_dashboard_tool.httpx.Client",
            return_value=mock_client,
        ):
            result = resolve_widget_definition(
                "abc-123-xyz", 5, api_key="key", app_key="app"
            )

        assert result["type"] == "query_value"  # nosec
        assert result["requests"][0]["response_format"] == "scalar"  # nosec

    def test_resolves_template_vars_from_dashboard_definition(self) -> None:
        dashboard_body = {
            "template_variables": [
                {"name": "env", "prefix": "env", "default": "production"},
                {"name": "service", "prefix": "service", "default": "*"},
            ],
            "widgets": [
                {
                    "id": 5,
                    "definition": {
                        "type": "timeseries",
                        "requests": [
                            {
                                "response_format": "timeseries",
                                "queries": [
                                    {
                                        "name": "q1",
                                        "data_source": "metrics",
                                        "query": "count:example.metric.orders{status:open,$env,$service}.as_count()",
                                        "aggregator": "sum",
                                    }
                                ],
                            }
                        ],
                    },
                }
            ],
        }

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = dashboard_body

        mock_client = MagicMock()
        mock_client.get.return_value = mock_response
        mock_client.__enter__.return_value = mock_client
        mock_client.__exit__.return_value = None

        with patch(
            "src.tools.datadog_dashboard_tool.httpx.Client",
            return_value=mock_client,
        ):
            result = resolve_widget_definition(
                "def-456-uvw", 5, api_key="key", app_key="app"
            )

        resolved_query = result["requests"][0]["queries"][0]["query"]
        assert resolved_query == (
            "count:example.metric.orders{status:open,env:production}.as_count()"
        )  # nosec

    def test_all_wildcard_template_vars_normalise_empty_filter_to_match_all(
        self,
    ) -> None:
        # Mirrors a multi-query widget whose template vars all default to wildcards.
        dashboard_body = {
            "template_variables": [
                {"name": "service", "prefix": "service", "default": "*"},
                {"name": "host", "prefix": "host", "default": "*"},
                {"name": "team", "prefix": "team", "default": "*"},
                {"name": "region", "prefix": "region", "default": "*"},
            ],
            "widgets": [
                {
                    "id": 1234567890123456,
                    "definition": {
                        "type": "query_value",
                        "requests": [
                            {
                                "response_format": "scalar",
                                "queries": [
                                    {
                                        "name": "query2",
                                        "data_source": "metrics",
                                        "query": (
                                            "count:example.metric.orders"
                                            "{$service,$host,$team,$region}"
                                            ".as_count()"
                                        ),
                                        "aggregator": "sum",
                                    },
                                    {
                                        "name": "query4",
                                        "data_source": "metrics",
                                        "query": (
                                            "avg:example.request.latency"
                                            "{$service AND $host AND $team AND "
                                            "$region AND "
                                            "(target:ready OR "
                                            "target:failed) AND "
                                            "$service}.as_count()"
                                        ),
                                        "aggregator": "sum",
                                    },
                                ],
                            }
                        ],
                    },
                }
            ],
        }

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = dashboard_body

        mock_client = MagicMock()
        mock_client.get.return_value = mock_response
        mock_client.__enter__.return_value = mock_client
        mock_client.__exit__.return_value = None

        with patch(
            "src.tools.datadog_dashboard_tool.httpx.Client",
            return_value=mock_client,
        ):
            result = resolve_widget_definition(
                "def-456-uvw",
                1234567890123456,
                api_key="key",
                app_key="app",
            )

        queries = {q["name"]: q["query"] for q in result["requests"][0]["queries"]}
        assert queries["query2"] == "count:example.metric.orders{*}.as_count()"  # nosec
        assert queries["query4"] == (
            "avg:example.request.latency{(target:ready OR target:failed)}.as_count()"
        )  # nosec

    def test_404(self) -> None:
        mock_response = MagicMock()
        mock_response.status_code = 404

        mock_client = MagicMock()
        mock_client.get.return_value = mock_response
        mock_client.__enter__.return_value = mock_client
        mock_client.__exit__.return_value = None

        with patch(
            "src.tools.datadog_dashboard_tool.httpx.Client",
            return_value=mock_client,
        ):
            result = resolve_widget_definition(
                "missing", 1, api_key="key", app_key="app"
            )

        assert "not found" in result["error"]  # nosec


# ---------------------------------------------------------------------------
# make_get_dashboard_widget
# ---------------------------------------------------------------------------


class TestMakeGetDashboardWidget:
    @pytest.mark.asyncio
    async def test_delegates_to_get_widget_on_success(self) -> None:
        get_widget_run = AsyncMock(return_value='{"queries": []}')

        dashboard_body = {
            "widgets": [
                {
                    "id": 7,
                    "definition": {
                        "type": "timeseries",
                        "requests": [
                            {
                                "response_format": "timeseries",
                                "q": "avg:cpu{*}",
                            }
                        ],
                    },
                }
            ]
        }

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = dashboard_body

        mock_client = MagicMock()
        mock_client.get.return_value = mock_response
        mock_client.__enter__.return_value = mock_client
        mock_client.__exit__.return_value = None

        tool = make_get_dashboard_widget(
            get_widget_run_async=get_widget_run,
            api_key="key",
            app_key="app",
        )

        from_epoch = _epoch_1h_ago()
        to_epoch = _now_epoch()

        with patch(
            "src.tools.datadog_dashboard_tool.httpx.Client",
            return_value=mock_client,
        ):
            result = await tool(
                dashboard_id="abc-123-xyz",
                widget_id=7,
                from_ts=str(from_epoch),
                to_ts=str(to_epoch),
            )

        assert result == '{"queries": []}'  # nosec
        get_widget_run.assert_awaited_once()
        call_args = get_widget_run.await_args.kwargs["args"]
        assert call_args["from_ts"] == str(from_epoch)  # nosec
        assert call_args["to_ts"] == str(to_epoch)  # nosec
        assert call_args["widget_definition"]["type"] == "timeseries"  # nosec

    @pytest.mark.asyncio
    async def test_forwards_tool_context_to_get_widget(self) -> None:
        # Regression: the composite must forward the real ToolContext so the
        # internal MCP get_widget can call tool_context.render_ui_widget(...)
        # for MCP App UI tools.  Passing None raised AttributeError and made
        # the agent fall back to a fabricated metric query.
        get_widget_run = AsyncMock(return_value='{"queries": []}')

        dashboard_body = {
            "widgets": [
                {
                    "id": 7,
                    "definition": {
                        "type": "query_table",
                        "requests": [{"response_format": "scalar", "q": "avg:mem{*}"}],
                    },
                }
            ]
        }
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = dashboard_body

        mock_client = MagicMock()
        mock_client.get.return_value = mock_response
        mock_client.__enter__.return_value = mock_client
        mock_client.__exit__.return_value = None

        tool = make_get_dashboard_widget(
            get_widget_run_async=get_widget_run,
            api_key="key",
            app_key="app",
        )

        sentinel_context = object()
        with patch(
            "src.tools.datadog_dashboard_tool.httpx.Client",
            return_value=mock_client,
        ):
            await tool(
                dashboard_id="abc-123-xyz",
                widget_id=7,
                from_ts=str(_epoch_1h_ago()),
                to_ts=str(_now_epoch()),
                tool_context=sentinel_context,
            )

        get_widget_run.assert_awaited_once()
        assert get_widget_run.await_args.kwargs["tool_context"] is sentinel_context  # nosec

    @pytest.mark.asyncio
    async def test_returns_error_without_calling_get_widget(self) -> None:
        get_widget_run = AsyncMock()

        mock_response = MagicMock()
        mock_response.status_code = 404

        mock_client = MagicMock()
        mock_client.get.return_value = mock_response
        mock_client.__enter__.return_value = mock_client
        mock_client.__exit__.return_value = None

        tool = make_get_dashboard_widget(
            get_widget_run_async=get_widget_run,
            api_key="key",
            app_key="app",
        )

        with patch(
            "src.tools.datadog_dashboard_tool.httpx.Client",
            return_value=mock_client,
        ):
            result = await tool(
                dashboard_id="missing",
                widget_id=1,
                from_ts=str(_epoch_1h_ago()),
                to_ts=str(_now_epoch()),
            )

        parsed = json.loads(result)
        assert "error" in parsed  # nosec
        get_widget_run.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_defaults_timestamps_when_omitted(self) -> None:
        """Omitting from_ts and to_ts should not raise — defaults to last 1 hour."""
        get_widget_run = AsyncMock(return_value='{"queries": []}')

        dashboard_body = {
            "widgets": [
                {
                    "id": 5,
                    "definition": {
                        "type": "timeseries",
                        "requests": [
                            {"response_format": "timeseries", "q": "avg:cpu{*}"}
                        ],
                    },
                }
            ]
        }
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = dashboard_body

        mock_client = MagicMock()
        mock_client.get.return_value = mock_response
        mock_client.__enter__.return_value = mock_client
        mock_client.__exit__.return_value = None

        tool = make_get_dashboard_widget(
            get_widget_run_async=get_widget_run,
            api_key="key",
            app_key="app",
        )

        with patch(
            "src.tools.datadog_dashboard_tool.httpx.Client",
            return_value=mock_client,
        ):
            result = await tool(dashboard_id="abc-123-xyz", widget_id=5)

        assert result == '{"queries": []}'  # nosec
        get_widget_run.assert_awaited_once()
        call_args = get_widget_run.await_args.kwargs["args"]
        # Both timestamps should be numeric strings in the current year
        from_epoch = int(call_args["from_ts"])
        to_epoch = int(call_args["to_ts"])
        current_year = datetime.now(tz=UTC).year
        assert datetime.fromtimestamp(to_epoch, tz=UTC).year == current_year  # nosec
        assert datetime.fromtimestamp(from_epoch, tz=UTC).year == current_year  # nosec
        assert to_epoch - from_epoch == 3600  # nosec

    @pytest.mark.asyncio
    async def test_rejects_inverted_time_window(self) -> None:
        """from_ts >= to_ts must return an error without calling get_widget."""
        get_widget_run = AsyncMock()
        dashboard_body = {
            "widgets": [
                {
                    "id": 5,
                    "definition": {
                        "type": "timeseries",
                        "requests": [
                            {"response_format": "timeseries", "q": "avg:cpu{*}"}
                        ],
                    },
                }
            ]
        }
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = dashboard_body

        mock_client = MagicMock()
        mock_client.get.return_value = mock_response
        mock_client.__enter__.return_value = mock_client
        mock_client.__exit__.return_value = None

        tool = make_get_dashboard_widget(
            get_widget_run_async=get_widget_run,
            api_key="key",
            app_key="app",
        )

        now = _now_epoch()
        with patch(
            "src.tools.datadog_dashboard_tool.httpx.Client",
            return_value=mock_client,
        ):
            result = await tool(
                dashboard_id="abc-123-xyz",
                widget_id=5,
                from_ts=str(now),
                to_ts=str(now - 3600),
            )

        parsed = json.loads(result)
        assert "error" in parsed  # nosec
        assert "inverted" in parsed["error"].lower()  # nosec
        get_widget_run.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_rejects_stale_year_timestamps(self) -> None:
        """to_ts ending in a prior year must return a corrective error."""
        get_widget_run = AsyncMock()
        dashboard_body = {
            "widgets": [
                {
                    "id": 5,
                    "definition": {
                        "type": "timeseries",
                        "requests": [
                            {"response_format": "timeseries", "q": "avg:cpu{*}"}
                        ],
                    },
                }
            ]
        }
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = dashboard_body

        mock_client = MagicMock()
        mock_client.get.return_value = mock_client
        mock_client.get.return_value = mock_response
        mock_client.__enter__.return_value = mock_client
        mock_client.__exit__.return_value = None

        tool = make_get_dashboard_widget(
            get_widget_run_async=get_widget_run,
            api_key="key",
            app_key="app",
        )

        # Epoch for 2024-06-01 00:00:00 UTC — always a prior year from 2026+
        stale_to = 1717200000
        stale_from = stale_to - 3600

        with patch(
            "src.tools.datadog_dashboard_tool.httpx.Client",
            return_value=mock_client,
        ):
            result = await tool(
                dashboard_id="abc-123-xyz",
                widget_id=5,
                from_ts=str(stale_from),
                to_ts=str(stale_to),
            )

        parsed = json.loads(result)
        assert "error" in parsed  # nosec
        assert "2024" in parsed["error"]  # nosec
        assert "allow_historical" in parsed.get("hint", "")  # nosec
        get_widget_run.assert_not_awaited()
