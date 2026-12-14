"""Tests for the local Figma REST-API tools (PAT auth, no OAuth)."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

from src.config.settings import settings
from src.tools import figma_tools as ft


@pytest.fixture(autouse=True)
def _figma_token(monkeypatch):
    monkeypatch.setattr(settings, "FIGMA_ACCESS_TOKEN", "figd_test_token")
    monkeypatch.setattr(settings, "FIGMA_TOOLS", "")


def _fake_response(payload: dict, status_code: int = 200) -> MagicMock:
    response = MagicMock()
    response.json.return_value = payload
    response.status_code = status_code
    if status_code >= 400:
        request = httpx.Request("GET", "https://api.figma.com/x")
        response.raise_for_status.side_effect = httpx.HTTPStatusError(
            f"{status_code} error",
            request=request,
            response=httpx.Response(status_code, request=request),
        )
    else:
        response.raise_for_status.return_value = None
    return response


# ---------------------------------------------------------------------------
# build_figma_tools
# ---------------------------------------------------------------------------


def test_build_figma_tools_returns_empty_without_token(monkeypatch) -> None:
    monkeypatch.setattr(settings, "FIGMA_ACCESS_TOKEN", "")
    assert ft.build_figma_tools() == []


def test_build_figma_tools_returns_all_by_default() -> None:
    tools = ft.build_figma_tools()
    assert {t.__name__ for t in tools} == {t.__name__ for t in ft._ALL_FIGMA_TOOLS}


def test_build_figma_tools_applies_filter() -> None:
    tools = ft.build_figma_tools(tool_filter=["figma_whoami", "figma_get_screenshot"])
    assert {t.__name__ for t in tools} == {"figma_whoami", "figma_get_screenshot"}


# ---------------------------------------------------------------------------
# parse_figma_reference
# ---------------------------------------------------------------------------


def test_parse_figma_reference_bare_key() -> None:
    assert ft.parse_figma_reference("abc123") == ("abc123", None)


def test_parse_figma_reference_url_with_dash_node_id() -> None:
    url = "https://www.figma.com/design/abc123/My-File?node-id=12-34"
    assert ft.parse_figma_reference(url) == ("abc123", "12:34")


def test_parse_figma_reference_url_with_colon_node_id() -> None:
    url = "https://www.figma.com/file/abc123/My-File?node-id=12%3A34"
    file_key, node_id = ft.parse_figma_reference(url)
    assert file_key == "abc123"
    assert node_id == "12:34"


def test_parse_figma_reference_url_without_node_id() -> None:
    url = "https://www.figma.com/file/abc123/My-File"
    assert ft.parse_figma_reference(url) == ("abc123", None)


# ---------------------------------------------------------------------------
# _normalize_node_id
# ---------------------------------------------------------------------------


def test_normalize_node_id_converts_dash_to_colon() -> None:
    assert ft._normalize_node_id("12-34") == "12:34"


def test_normalize_node_id_leaves_colon_form_untouched() -> None:
    assert ft._normalize_node_id("12:34") == "12:34"


def test_normalize_node_id_leaves_non_matching_strings_untouched() -> None:
    assert ft._normalize_node_id("My-Component-Name") == "My-Component-Name"


def test_normalize_node_id_passes_through_none() -> None:
    assert ft._normalize_node_id(None) is None


# ---------------------------------------------------------------------------
# figma_whoami
# ---------------------------------------------------------------------------


def test_figma_whoami_sends_pat_header(monkeypatch) -> None:
    fake_get = MagicMock(
        return_value=_fake_response(
            {
                "id": "1",
                "email": "dev@example.com",
                "handle": "dev",
                "img_url": "https://x",
            }
        )
    )
    monkeypatch.setattr(ft.httpx, "get", fake_get)

    result = ft.figma_whoami()

    assert result == {
        "id": "1",
        "email": "dev@example.com",
        "handle": "dev",
        "img_url": "https://x",
    }
    call_kwargs = fake_get.call_args.kwargs
    assert call_kwargs["headers"]["X-Figma-Token"] == "figd_test_token"
    assert fake_get.call_args.args[0] == "https://api.figma.com/v1/me"


def test_figma_whoami_requires_token(monkeypatch) -> None:
    monkeypatch.setattr(settings, "FIGMA_ACCESS_TOKEN", "")
    with pytest.raises(ValueError, match="FIGMA_ACCESS_TOKEN"):
        ft.figma_whoami()


# ---------------------------------------------------------------------------
# _get retry/backoff on 429 rate limiting
# ---------------------------------------------------------------------------


def _whoami_payload() -> dict:
    return {
        "id": "1",
        "email": "dev@example.com",
        "handle": "dev",
        "img_url": "https://x",
    }


def test_get_retries_on_429_then_succeeds(monkeypatch) -> None:
    monkeypatch.setattr(ft.time, "sleep", lambda _seconds: None)
    rate_limited = _fake_response({}, status_code=429)
    rate_limited.headers = {}
    ok = _fake_response(_whoami_payload())
    ok.headers = {}
    fake_get = MagicMock(side_effect=[rate_limited, ok])
    monkeypatch.setattr(ft.httpx, "get", fake_get)

    result = ft.figma_whoami()

    assert result["id"] == "1"
    assert fake_get.call_count == 2


def test_get_honors_retry_after_header(monkeypatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(ft.time, "sleep", sleeps.append)
    rate_limited = _fake_response({}, status_code=429)
    rate_limited.headers = {"Retry-After": "3"}
    ok = _fake_response(_whoami_payload())
    ok.headers = {}
    fake_get = MagicMock(side_effect=[rate_limited, ok])
    monkeypatch.setattr(ft.httpx, "get", fake_get)

    ft.figma_whoami()

    assert sleeps == [3.0]


def test_get_raises_after_exhausting_retries(monkeypatch) -> None:
    monkeypatch.setattr(ft.time, "sleep", lambda _seconds: None)
    rate_limited = _fake_response({}, status_code=429)
    rate_limited.headers = {}
    fake_get = MagicMock(return_value=rate_limited)
    monkeypatch.setattr(ft.httpx, "get", fake_get)

    with pytest.raises(httpx.HTTPStatusError):
        ft.figma_whoami()

    assert fake_get.call_count == ft._MAX_RETRIES + 1


# ---------------------------------------------------------------------------
# figma_get_metadata
# ---------------------------------------------------------------------------


def test_figma_get_metadata_lists_pages_without_node_id(monkeypatch) -> None:
    fake_get = MagicMock(
        return_value=_fake_response(
            {
                "name": "My File",
                "document": {
                    "children": [
                        {"id": "0:1", "name": "Page 1", "type": "CANVAS"},
                        {"id": "0:2", "name": "Page 2", "type": "CANVAS"},
                    ]
                },
            }
        )
    )
    monkeypatch.setattr(ft.httpx, "get", fake_get)

    result = ft.figma_get_metadata("abc123")

    assert result["file_key"] == "abc123"
    assert result["pages"] == [
        {"id": "0:1", "name": "Page 1", "type": "CANVAS"},
        {"id": "0:2", "name": "Page 2", "type": "CANVAS"},
    ]


def test_figma_get_metadata_builds_outline_for_node(monkeypatch) -> None:
    fake_get = MagicMock(
        return_value=_fake_response(
            {
                "nodes": {
                    "1:2": {
                        "document": {
                            "id": "1:2",
                            "name": "Frame",
                            "type": "FRAME",
                            "absoluteBoundingBox": {
                                "x": 0,
                                "y": 0,
                                "width": 100,
                                "height": 50,
                            },
                            "children": [
                                {"id": "1:3", "name": "Text", "type": "TEXT"},
                            ],
                        }
                    }
                }
            }
        )
    )
    monkeypatch.setattr(ft.httpx, "get", fake_get)

    result = ft.figma_get_metadata("abc123", node_id="1:2")

    assert result["outline"]["id"] == "1:2"
    assert result["outline"]["width"] == 100
    assert result["outline"]["children"][0]["id"] == "1:3"


def test_figma_get_metadata_raises_for_unknown_node(monkeypatch) -> None:
    monkeypatch.setattr(
        ft.httpx, "get", MagicMock(return_value=_fake_response({"nodes": {}}))
    )
    with pytest.raises(ValueError, match="not found"):
        ft.figma_get_metadata("abc123", node_id="9:9")


def test_figma_get_metadata_normalizes_dash_node_id_passed_directly(
    monkeypatch,
) -> None:
    captured = {}

    def fake_get(url, **kwargs):
        captured["params"] = kwargs["params"]
        return _fake_response(
            {"nodes": {"1:2": {"document": {"id": "1:2", "name": "Frame"}}}}
        )

    monkeypatch.setattr(ft.httpx, "get", fake_get)

    result = ft.figma_get_metadata("abc123", node_id="1-2")

    assert captured["params"]["ids"] == "1:2"
    assert result["node_id"] == "1:2"


# ---------------------------------------------------------------------------
# figma_get_design_context
# ---------------------------------------------------------------------------


def test_figma_get_design_context_simplifies_layout_fills_and_text(monkeypatch) -> None:
    fake_get = MagicMock(
        return_value=_fake_response(
            {
                "nodes": {
                    "1:2": {
                        "document": {
                            "id": "1:2",
                            "name": "Card",
                            "type": "FRAME",
                            "absoluteBoundingBox": {
                                "x": 0,
                                "y": 0,
                                "width": 200,
                                "height": 80,
                            },
                            "layoutMode": "VERTICAL",
                            "itemSpacing": 8,
                            "paddingTop": 16,
                            "paddingRight": 16,
                            "paddingBottom": 16,
                            "paddingLeft": 16,
                            "cornerRadius": 12,
                            "fills": [
                                {
                                    "type": "SOLID",
                                    "visible": True,
                                    "opacity": 1,
                                    "color": {"r": 1, "g": 1, "b": 1, "a": 1},
                                }
                            ],
                            "children": [
                                {
                                    "id": "1:3",
                                    "name": "Title",
                                    "type": "TEXT",
                                    "characters": "Hello",
                                    "style": {
                                        "fontFamily": "Inter",
                                        "fontWeight": 600,
                                        "fontSize": 16,
                                    },
                                }
                            ],
                        }
                    }
                }
            }
        )
    )
    monkeypatch.setattr(ft.httpx, "get", fake_get)

    result = ft.figma_get_design_context("abc123", node_id="1:2")

    node = result["node"]
    assert node["layout"]["mode"] == "VERTICAL"
    assert node["layout"]["itemSpacing"] == 8
    assert node["cornerRadius"] == 12
    assert node["fills"][0]["color"] == "#ffffff"
    text_child = node["children"][0]
    assert text_child["characters"] == "Hello"
    assert text_child["textStyle"]["fontFamily"] == "Inter"


def test_figma_get_design_context_requires_node_id() -> None:
    with pytest.raises(ValueError, match="node_id"):
        ft.figma_get_design_context("abc123")


# ---------------------------------------------------------------------------
# figma_get_variable_defs
# ---------------------------------------------------------------------------


def test_figma_get_variable_defs_returns_variables(monkeypatch) -> None:
    fake_get = MagicMock(
        return_value=_fake_response(
            {
                "meta": {
                    "variables": {
                        "VariableID:1:1": {
                            "name": "color/brand",
                            "resolvedType": "COLOR",
                            "variableCollectionId": "VariableCollectionId:1:1",
                            "valuesByMode": {"1:0": {"r": 1, "g": 0, "b": 0, "a": 1}},
                        }
                    },
                    "variableCollections": {
                        "VariableCollectionId:1:1": {"name": "Colors"},
                    },
                }
            }
        )
    )
    monkeypatch.setattr(ft.httpx, "get", fake_get)

    result = ft.figma_get_variable_defs("abc123")

    assert result["variables"][0]["name"] == "color/brand"
    assert result["variables"][0]["collection"] == "Colors"


def test_figma_get_variable_defs_falls_back_on_403(monkeypatch) -> None:
    request = httpx.Request(
        "GET", "https://api.figma.com/v1/files/abc123/variables/local"
    )
    forbidden_response = httpx.Response(403, request=request)

    def fake_get(url, **kwargs):
        if "variables/local" in url:
            resp = MagicMock()
            resp.raise_for_status.side_effect = httpx.HTTPStatusError(
                "403", request=request, response=forbidden_response
            )
            return resp
        return _fake_response(
            {
                "nodes": {
                    "1:2": {
                        "document": {
                            "id": "1:2",
                            "name": "Card",
                            "type": "FRAME",
                            "fills": [
                                {
                                    "type": "SOLID",
                                    "visible": True,
                                    "color": {"r": 0, "g": 0, "b": 0, "a": 1},
                                }
                            ],
                        }
                    }
                }
            }
        )

    monkeypatch.setattr(ft.httpx, "get", fake_get)

    result = ft.figma_get_variable_defs("abc123", node_id="1:2")

    assert result["variables"] == []
    assert "note" in result
    assert result["rawStyles"][0]["kind"] == "fill"


# ---------------------------------------------------------------------------
# figma_get_screenshot
# ---------------------------------------------------------------------------


def test_figma_get_screenshot_returns_base64(monkeypatch) -> None:
    def fake_get(url, **kwargs):
        if url.startswith("https://api.figma.com/v1/images/"):
            return _fake_response({"images": {"1:2": "https://render.example/img.png"}})
        return MagicMock(content=b"PNGDATA", raise_for_status=MagicMock())

    monkeypatch.setattr(ft.httpx, "get", fake_get)

    result = ft.figma_get_screenshot("abc123", node_id="1:2")

    assert result["url"] == "https://render.example/img.png"
    assert base64.b64decode(result["base64_png"]) == b"PNGDATA"


def test_figma_get_screenshot_without_inline_base64(monkeypatch) -> None:
    fake_get = MagicMock(
        return_value=_fake_response(
            {"images": {"1:2": "https://render.example/img.png"}}
        )
    )
    monkeypatch.setattr(ft.httpx, "get", fake_get)

    result = ft.figma_get_screenshot("abc123", node_id="1:2", inline_base64=False)

    assert "base64_png" not in result
    assert fake_get.call_count == 1


def test_figma_get_screenshot_requires_node_id() -> None:
    with pytest.raises(ValueError, match="node_id"):
        ft.figma_get_screenshot("abc123")


# ---------------------------------------------------------------------------
# figma_download_assets
# ---------------------------------------------------------------------------


def test_figma_download_assets_combines_exports_and_raw_images(monkeypatch) -> None:
    def fake_get(url, **kwargs):
        if "/v1/images/" in url:
            return _fake_response({"images": {"1:2": "https://render.example/1.svg"}})
        if "/v1/files/" in url and url.endswith("/images"):
            return _fake_response(
                {"meta": {"images": {"abcdef": "https://source.example/orig.png"}}}
            )
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr(ft.httpx, "get", fake_get)

    result = ft.figma_download_assets("abc123", ["1:2"], export_format="svg")

    assert result["exports"] == {"1:2": "https://render.example/1.svg"}
    assert result["raw_images"] == {"abcdef": "https://source.example/orig.png"}


def test_figma_download_assets_normalizes_dash_node_ids(monkeypatch) -> None:
    def fake_get(url, **kwargs):
        if "/v1/images/" in url:
            return _fake_response({"images": {"1:2": "https://render.example/1.svg"}})
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr(ft.httpx, "get", fake_get)

    result = ft.figma_download_assets(
        "abc123", ["1-2"], export_format="svg", include_raw_images=False
    )

    assert result["exports"] == {"1:2": "https://render.example/1.svg"}


def test_figma_download_assets_rejects_too_many_ids() -> None:
    with pytest.raises(ValueError, match="At most 20"):
        ft.figma_download_assets("abc123", [str(i) for i in range(21)])


def test_figma_download_assets_rejects_bad_format() -> None:
    with pytest.raises(ValueError, match="export_format"):
        ft.figma_download_assets("abc123", ["1:2"], export_format="bmp")


def test_figma_download_assets_accepts_comma_separated_string(monkeypatch) -> None:
    captured = {}

    def fake_get(url, **kwargs):
        if "/v1/images/" in url:
            captured["params"] = kwargs["params"]
            return _fake_response({"images": {}})
        return _fake_response({"meta": {"images": {}}})

    monkeypatch.setattr(ft.httpx, "get", fake_get)

    ft.figma_download_assets("abc123", "1:2, 1:3")

    assert captured["params"]["ids"] == "1:2,1:3"


# ---------------------------------------------------------------------------
# Local Code Connect mapping
# ---------------------------------------------------------------------------


def test_code_connect_map_round_trips(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "TEMP_PATH", str(tmp_path))

    added = ft.figma_add_code_connect_map(
        "abc123", "1:2", component_name="Button", source="src/ui/Button.tsx"
    )
    assert added["mapping"]["componentName"] == "Button"

    fetched = ft.figma_get_code_connect_map("abc123", node_id="1:2")
    assert fetched["mapping"]["source"] == "src/ui/Button.tsx"

    all_mappings = ft.figma_get_code_connect_map("abc123")
    assert "1:2" in all_mappings["mappings"]

    store_file = tmp_path / "figma_code_connect_map.json"
    assert store_file.exists()
    on_disk = json.loads(store_file.read_text())
    assert on_disk["abc123"]["1:2"]["componentName"] == "Button"


def test_code_connect_map_missing_node_returns_none(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "TEMP_PATH", str(tmp_path))

    result = ft.figma_get_code_connect_map("abc123", node_id="9:9")

    assert result["mapping"] is None


def test_code_connect_map_normalizes_dash_node_id_on_add(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "TEMP_PATH", str(tmp_path))

    added = ft.figma_add_code_connect_map(
        "abc123", "1-2", component_name="Button", source="src/ui/Button.tsx"
    )
    assert added["node_id"] == "1:2"

    fetched = ft.figma_get_code_connect_map("abc123", node_id="1-2")
    assert fetched["mapping"]["componentName"] == "Button"


# ---------------------------------------------------------------------------
# figma_get_design_context — sizing / constraints
# ---------------------------------------------------------------------------


def test_figma_get_design_context_includes_sizing_and_constraints(monkeypatch) -> None:
    fake_get = MagicMock(
        return_value=_fake_response(
            {
                "nodes": {
                    "1:2": {
                        "document": {
                            "id": "1:2",
                            "name": "Card",
                            "type": "FRAME",
                            "layoutMode": "VERTICAL",
                            "layoutSizingHorizontal": "FILL",
                            "layoutSizingVertical": "HUG",
                            "layoutGrow": 1,
                            "layoutAlign": "STRETCH",
                            "constraints": {
                                "horizontal": "LEFT_RIGHT",
                                "vertical": "TOP",
                            },
                            "children": [],
                        }
                    }
                }
            }
        )
    )
    monkeypatch.setattr(ft.httpx, "get", fake_get)

    node = ft.figma_get_design_context("abc123", node_id="1:2")["node"]
    assert node["layoutSizingHorizontal"] == "FILL"
    assert node["layoutSizingVertical"] == "HUG"
    assert node["layoutGrow"] == 1
    assert node["layoutAlign"] == "STRETCH"
    assert node["constraints"] == {"horizontal": "LEFT_RIGHT", "vertical": "TOP"}


# ---------------------------------------------------------------------------
# figma_get_components
# ---------------------------------------------------------------------------


def test_figma_get_components_simplifies_properties_and_resolves_names(
    monkeypatch,
) -> None:
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs.get("params")))
        if "/nodes" in url and kwargs.get("params", {}).get("ids") == "1:2":
            return _fake_response(
                {
                    "nodes": {
                        "1:2": {
                            "document": {
                                "id": "1:2",
                                "name": "Screen",
                                "type": "FRAME",
                                "children": [
                                    {
                                        "id": "1:3",
                                        "name": "ui",
                                        "type": "INSTANCE",
                                        "componentId": "330:1384",
                                        "absoluteBoundingBox": {
                                            "x": 0,
                                            "y": 0,
                                            "width": 390,
                                            "height": 844,
                                        },
                                        "componentProperties": {
                                            "showHeader#1:0": {
                                                "type": "BOOLEAN",
                                                "value": True,
                                            },
                                            "slot#2:0": {
                                                "type": "SLOT",
                                                "value": "guid-xyz",
                                            },
                                            "label#3:0": {
                                                "type": "TEXT",
                                                "value": "Hello",
                                            },
                                        },
                                    },
                                    {
                                        "id": "1:4",
                                        "name": "MyButton",
                                        "type": "COMPONENT",
                                        "absoluteBoundingBox": {
                                            "x": 10,
                                            "y": 10,
                                            "width": 40,
                                            "height": 20,
                                        },
                                    },
                                ],
                            }
                        }
                    }
                }
            )
        # batch resolve of componentId
        return _fake_response(
            {
                "nodes": {
                    "330:1384": {
                        "document": {
                            "id": "330:1384",
                            "name": "[mobile] title",
                            "type": "COMPONENT",
                        }
                    }
                }
            }
        )

    monkeypatch.setattr(ft.httpx, "get", fake_get)

    result = ft.figma_get_components("abc123", node_id="1:2")
    components = {c["id"]: c for c in result["components"]}
    assert components["1:3"]["type"] == "INSTANCE"
    assert components["1:3"]["componentName"] == "[mobile] title"
    assert components["1:3"]["properties"] == {
        "showHeader": True,
        "slot": {"type": "SLOT"},
        "label": "Hello",
    }
    assert components["1:4"]["type"] == "COMPONENT"


# ---------------------------------------------------------------------------
# figma_get_dom_tree
# ---------------------------------------------------------------------------


def test_figma_get_dom_tree_infers_roles(monkeypatch) -> None:
    def fake_get(url, **kwargs):
        ids = (kwargs.get("params") or {}).get("ids", "")
        if ids == "1:2":
            return _fake_response(
                {
                    "nodes": {
                        "1:2": {
                            "document": {
                                "id": "1:2",
                                "name": "Page",
                                "type": "FRAME",
                                "layoutMode": "VERTICAL",
                                "children": [
                                    {
                                        "id": "1:3",
                                        "name": "Title",
                                        "type": "TEXT",
                                        "characters": "Hello",
                                        "style": {"fontSize": 24},
                                    },
                                    {
                                        "id": "1:4",
                                        "name": "Body",
                                        "type": "TEXT",
                                        "characters": "World",
                                        "style": {"fontSize": 14},
                                    },
                                    {
                                        "id": "1:5",
                                        "name": "Primary Button",
                                        "type": "INSTANCE",
                                        "componentId": "9:9",
                                        "children": [],
                                    },
                                    {
                                        "id": "1:6",
                                        "name": "Photo",
                                        "type": "RECTANGLE",
                                        "fills": [
                                            {
                                                "type": "IMAGE",
                                                "visible": True,
                                                "imageRef": "abc",
                                            }
                                        ],
                                    },
                                ],
                            }
                        }
                    }
                }
            )
        return _fake_response(
            {
                "nodes": {
                    "9:9": {
                        "document": {
                            "id": "9:9",
                            "name": "Button/Primary",
                            "type": "COMPONENT",
                        }
                    }
                }
            }
        )

    monkeypatch.setattr(ft.httpx, "get", fake_get)

    tree = ft.figma_get_dom_tree("abc123", node_id="1:2")["tree"]
    assert tree["role"] == "column"
    roles = {c["id"]: c["role"] for c in tree["children"]}
    assert roles["1:3"] == "heading"
    assert roles["1:4"] == "text"
    assert roles["1:5"] == "button"
    assert roles["1:6"] == "image"


# ---------------------------------------------------------------------------
# figma_get_flow
# ---------------------------------------------------------------------------


def test_figma_get_flow_returns_explicit_graph(monkeypatch) -> None:
    monkeypatch.setattr(
        ft.httpx,
        "get",
        MagicMock(
            return_value=_fake_response(
                {
                    "nodes": {
                        "1:2": {
                            "document": {
                                "id": "1:2",
                                "name": "Flow",
                                "type": "FRAME",
                                "prototypeStartNodeID": "1:3",
                                "children": [
                                    {
                                        "id": "1:3",
                                        "name": "Step A",
                                        "type": "FRAME",
                                        "interactions": [
                                            {
                                                "trigger": {"type": "ON_CLICK"},
                                                "actions": [
                                                    {
                                                        "type": "NODE",
                                                        "destinationId": "1:4",
                                                        "navigation": "NAVIGATE",
                                                    }
                                                ],
                                            }
                                        ],
                                    },
                                    {"id": "1:4", "name": "Step B", "type": "FRAME"},
                                ],
                            }
                        }
                    }
                }
            )
        ),
    )

    result = ft.figma_get_flow("abc123", node_id="1:2")
    assert result["inferred"] is False
    assert result["startingPoints"][0]["nodeId"] == "1:3"
    assert result["edges"][0]["to"] == "1:4"
    assert result["edges"][0]["toName"] == "Step B"


def test_figma_get_flow_infers_from_position(monkeypatch) -> None:
    monkeypatch.setattr(
        ft.httpx,
        "get",
        MagicMock(
            return_value=_fake_response(
                {
                    "nodes": {
                        "1:2": {
                            "document": {
                                "id": "1:2",
                                "name": "Sign up",
                                "type": "SECTION",
                                "children": [
                                    {
                                        "id": "1:4",
                                        "name": "verify email",
                                        "type": "FRAME",
                                        "absoluteBoundingBox": {
                                            "x": 500,
                                            "y": 0,
                                            "width": 100,
                                            "height": 100,
                                        },
                                    },
                                    {
                                        "id": "1:3",
                                        "name": "choose country",
                                        "type": "FRAME",
                                        "absoluteBoundingBox": {
                                            "x": 0,
                                            "y": 0,
                                            "width": 100,
                                            "height": 100,
                                        },
                                    },
                                ],
                            }
                        }
                    }
                }
            )
        ),
    )

    result = ft.figma_get_flow("abc123", node_id="1:2")
    assert result["inferred"] is True
    assert [s["name"] for s in result["steps"]] == ["choose country", "verify email"]


# ---------------------------------------------------------------------------
# figma_diff_dom
# ---------------------------------------------------------------------------


def test_figma_diff_dom_reports_missing_and_extra(monkeypatch) -> None:
    monkeypatch.setattr(
        ft,
        "figma_get_dom_tree",
        MagicMock(
            return_value={
                "tree": {
                    "role": "column",
                    "children": [
                        {"role": "heading", "characters": "Sign up"},
                        {"role": "text", "characters": "Choose country"},
                        {"role": "text", "characters": "Continue"},
                    ],
                }
            }
        ),
    )

    live = 'heading "Sign up" [ref=e1]\ntext "Choose country" [ref=e2]\ntext "Extra junk" [ref=e3]'
    result = ft.figma_diff_dom("abc123", "1:2", live)
    assert result["score"] < 1.0
    assert "Continue" in result["missing_in_live"]
    assert "Extra junk" in result["extra_in_live"]
    assert result["figma_text_count"] == 3
    assert result["live_text_count"] == 3


def test_figma_get_dom_tree_ignores_invisible_subtrees(monkeypatch) -> None:
    monkeypatch.setattr(
        ft,
        "_fetch_node_document",
        MagicMock(
            return_value={
                "id": "1:2",
                "type": "FRAME",
                "children": [
                    {"id": "1:3", "type": "TEXT", "characters": "Visible"},
                    {
                        "id": "1:4",
                        "type": "FRAME",
                        "visible": False,
                        "children": [
                            {"id": "1:5", "type": "TEXT", "characters": "Hidden"}
                        ],
                    },
                ],
            }
        ),
    )
    monkeypatch.setattr(ft, "_batch_resolve_node_names", MagicMock(return_value={}))

    tree = ft.figma_get_dom_tree("abc123", "1:2")["tree"]

    assert [child["characters"] for child in tree["children"]] == ["Visible"]


# ---------------------------------------------------------------------------
# figma_diff_screenshot
# ---------------------------------------------------------------------------


def test_figma_diff_screenshot_match_score_and_attribution(
    tmp_path, monkeypatch
) -> None:
    from PIL import Image as PILImage

    live_path = tmp_path / "live.png"
    # Create under /tmp via symlink-friendly path: write to real /tmp
    import tempfile

    with tempfile.NamedTemporaryFile(suffix=".png", dir="/tmp", delete=False) as f:
        live_path = Path(f.name)

    figma_img = PILImage.new("RGB", (40, 40), (255, 0, 0))
    live_img = PILImage.new("RGB", (40, 40), (255, 0, 0))
    # paint a different square in live so there is a localized mismatch
    for x in range(5, 15):
        for y in range(5, 15):
            live_img.putpixel((x, y), (0, 255, 0))
    live_img.save(live_path)

    import io as _io

    buf = _io.BytesIO()
    figma_img.save(buf, format="PNG")
    figma_b64 = base64.b64encode(buf.getvalue()).decode()

    monkeypatch.setattr(
        ft,
        "figma_get_screenshot",
        MagicMock(
            return_value={
                "base64_png": figma_b64,
                "file_key": "abc123",
                "node_id": "1:2",
            }
        ),
    )
    monkeypatch.setattr(
        ft,
        "figma_get_design_context",
        MagicMock(
            return_value={
                "node": {
                    "id": "1:2",
                    "name": "Root",
                    "type": "FRAME",
                    "box": {"x": 0, "y": 0, "width": 40, "height": 40},
                    "fills": [{"type": "SOLID", "color": "#ff0000"}],
                    "children": [
                        {
                            "id": "1:3",
                            "name": "Badge",
                            "type": "RECTANGLE",
                            "box": {"x": 5, "y": 5, "width": 10, "height": 10},
                            "fills": [{"type": "SOLID", "color": "#ff0000"}],
                        }
                    ],
                }
            }
        ),
    )

    result = ft.figma_diff_screenshot("abc123", "1:2", str(live_path))
    assert 0.0 < result["match_score"] < 1.0
    assert result["diff_bbox"] is not None
    assert any(e["id"] == "1:3" for e in result["element_mismatches"])
    live_path.unlink(missing_ok=True)


def test_figma_diff_screenshot_rejects_non_tmp_path() -> None:
    with pytest.raises(ValueError, match="/tmp/"):
        ft.figma_diff_screenshot("abc123", "1:2", "/var/live.png")


# ---------------------------------------------------------------------------
# figma_diff_styles
# ---------------------------------------------------------------------------


def _styles_design_context(node: dict) -> dict:
    return {"node": node}


def test_figma_diff_styles_exact_text_match_line_height(monkeypatch) -> None:
    monkeypatch.setattr(
        ft,
        "figma_get_design_context",
        MagicMock(
            return_value=_styles_design_context(
                {
                    "id": "1:2",
                    "name": "Root",
                    "type": "FRAME",
                    "box": {"x": 0, "y": 0, "width": 100, "height": 100},
                    "children": [
                        {
                            "id": "1:3",
                            "name": "Title",
                            "type": "TEXT",
                            "characters": "Hello",
                            "box": {"x": 10, "y": 10, "width": 80, "height": 24},
                            "textStyle": {
                                "fontFamily": "Inter",
                                "fontWeight": 600,
                                "fontSize": 16,
                                "lineHeightPx": 24,
                            },
                            "fills": [{"type": "SOLID", "color": "#000000"}],
                        }
                    ],
                }
            )
        ),
    )
    live = [
        {
            "text": "Hello",
            "nodeId": None,
            "box": {"x": 0.1, "y": 0.1, "width": 0.8, "height": 0.24},
            "styles": {
                "fontFamily": "Inter",
                "fontSize": "16px",
                "fontWeight": "600",
                "lineHeight": "22.4px",
                "letterSpacing": "0px",
                "color": "rgb(0, 0, 0)",
                "backgroundColor": "rgba(0, 0, 0, 0)",
                "backgroundImage": "none",
                "borderRadius": "0px",
                "borderWidth": "0px",
                "borderColor": "rgb(0, 0, 0)",
                "boxShadow": "none",
            },
        }
    ]
    result = ft.figma_diff_styles("abc123", "1:2", live)
    assert result["matched_count"] == 1
    assert result["match_score"] == 0.0
    props = {m["property"] for m in result["mismatches"]}
    assert "line-height" in props
    lh = next(m for m in result["mismatches"] if m["property"] == "line-height")
    assert "1.50" in lh["expected"] or "24px" in lh["expected"]
    assert lh["match_type"] == "exact"


def test_figma_diff_styles_fuzzy_text_match(monkeypatch) -> None:
    monkeypatch.setattr(
        ft,
        "figma_get_design_context",
        MagicMock(
            return_value=_styles_design_context(
                {
                    "id": "1:2",
                    "name": "Root",
                    "type": "FRAME",
                    "box": {"x": 0, "y": 0, "width": 100, "height": 100},
                    "children": [
                        {
                            "id": "1:3",
                            "name": "Title",
                            "type": "TEXT",
                            "characters": "Sign up for a demat account",
                            "box": {"x": 10, "y": 10, "width": 80, "height": 20},
                            "textStyle": {
                                "fontSize": 16,
                                "fontWeight": 400,
                                "lineHeightPx": 20,
                            },
                            "fills": [{"type": "SOLID", "color": "#111111"}],
                        }
                    ],
                }
            )
        ),
    )
    live = [
        {
            "text": "Sign up for a demat acco...",
            "nodeId": None,
            "box": {"x": 0.1, "y": 0.1, "width": 0.8, "height": 0.2},
            "styles": {
                "fontSize": "16px",
                "fontWeight": "400",
                "lineHeight": "20px",
                "letterSpacing": "normal",
                "color": "rgb(17, 17, 17)",
                "backgroundColor": "rgba(0, 0, 0, 0)",
                "backgroundImage": "none",
                "borderRadius": "0px",
                "borderWidth": "0px",
                "borderColor": "rgb(0, 0, 0)",
                "boxShadow": "none",
            },
        }
    ]
    result = ft.figma_diff_styles("abc123", "1:2", live)
    assert result["matched_count"] == 1
    assert result["match_score"] == 0.5
    assert result["figma_coverage"] == 0.5
    # fuzzy match succeeded — no unmatched figma text
    assert not any(u.get("id") == "1:3" for u in result["unmatched_figma_elements"])


def test_figma_diff_styles_geometry_match_border_radius(monkeypatch) -> None:
    monkeypatch.setattr(
        ft,
        "figma_get_design_context",
        MagicMock(
            return_value=_styles_design_context(
                {
                    "id": "1:2",
                    "name": "Root",
                    "type": "FRAME",
                    "box": {"x": 0, "y": 0, "width": 100, "height": 100},
                    "children": [
                        {
                            "id": "1:3",
                            "name": "Card",
                            "type": "RECTANGLE",
                            "box": {"x": 10, "y": 10, "width": 80, "height": 80},
                            "cornerRadius": 8,
                            "fills": [{"type": "SOLID", "color": "#ffffff"}],
                        }
                    ],
                }
            )
        ),
    )
    live = [
        {
            "text": None,
            "nodeId": None,
            "box": {"x": 0.1, "y": 0.1, "width": 0.8, "height": 0.8},
            "styles": {
                "fontSize": "16px",
                "fontWeight": "400",
                "lineHeight": "16px",
                "letterSpacing": "normal",
                "color": "rgb(0, 0, 0)",
                "backgroundColor": "rgb(255, 255, 255)",
                "backgroundImage": "none",
                "borderRadius": "4px",
                "borderWidth": "0px",
                "borderColor": "rgb(0, 0, 0)",
                "boxShadow": "none",
            },
        }
    ]
    result = ft.figma_diff_styles("abc123", "1:2", live)
    assert result["matched_count"] >= 1
    br = [m for m in result["mismatches"] if m["property"] == "border-radius"]
    assert br
    assert br[0]["match_type"] == "geometry"


def test_figma_diff_styles_id_match_bypasses_language(monkeypatch) -> None:
    monkeypatch.setattr(
        ft,
        "figma_get_design_context",
        MagicMock(
            return_value=_styles_design_context(
                {
                    "id": "1:2",
                    "name": "Root",
                    "type": "FRAME",
                    "box": {"x": 0, "y": 0, "width": 100, "height": 100},
                    "children": [
                        {
                            "id": "42:1",
                            "name": "CTA",
                            "type": "TEXT",
                            "characters": "Sign up",
                            "box": {"x": 10, "y": 10, "width": 40, "height": 20},
                            "textStyle": {
                                "fontSize": 16,
                                "fontWeight": 600,
                                "lineHeightPx": 24,
                            },
                            "fills": [{"type": "SOLID", "color": "#cc3d45"}],
                        },
                        {
                            "id": "42:2",
                            "name": "CTA twin",
                            "type": "TEXT",
                            "characters": "Sign up",
                            "box": {"x": 60, "y": 10, "width": 40, "height": 20},
                            "textStyle": {
                                "fontSize": 16,
                                "fontWeight": 600,
                                "lineHeightPx": 24,
                            },
                            "fills": [{"type": "SOLID", "color": "#cc3d45"}],
                        },
                    ],
                }
            )
        ),
    )
    live = [
        {
            "text": "登録",
            "nodeId": "42:1",
            "box": {"x": 0.6, "y": 0.1, "width": 0.4, "height": 0.2},
            "styles": {
                "fontSize": "14px",
                "fontWeight": "600",
                "lineHeight": "20px",
                "letterSpacing": "normal",
                "color": "rgb(204, 61, 69)",
                "backgroundColor": "rgba(0, 0, 0, 0)",
                "backgroundImage": "none",
                "borderRadius": "0px",
                "borderWidth": "0px",
                "borderColor": "rgb(0, 0, 0)",
                "boxShadow": "none",
            },
        }
    ]
    result = ft.figma_diff_styles("abc123", "1:2", live)
    assert (
        any(m.get("match_type") == "id" for m in result["mismatches"])
        or result["matched_count"] >= 1
    )
    # The ID-matched element should surface font-size mismatch with match_type id
    id_mismatches = [m for m in result["mismatches"] if m.get("match_type") == "id"]
    assert id_mismatches
    assert any(m["property"] == "font-size" for m in id_mismatches)


def test_figma_diff_styles_multi_layer_shadow_and_gradient(monkeypatch) -> None:
    monkeypatch.setattr(
        ft,
        "figma_get_design_context",
        MagicMock(
            return_value=_styles_design_context(
                {
                    "id": "1:2",
                    "name": "Root",
                    "type": "FRAME",
                    "box": {"x": 0, "y": 0, "width": 100, "height": 100},
                    "children": [
                        {
                            "id": "1:3",
                            "name": "Card",
                            "type": "RECTANGLE",
                            "box": {"x": 0, "y": 0, "width": 100, "height": 100},
                            "fills": [
                                {
                                    "type": "GRADIENT_LINEAR",
                                    "stops": [
                                        {"position": 0, "color": "#ff0000"},
                                        {"position": 1, "color": "#0000ff"},
                                    ],
                                }
                            ],
                            "effects": [
                                {
                                    "type": "DROP_SHADOW",
                                    "radius": 2,
                                    "offset": {"x": 0, "y": 1},
                                    "color": "#0000000f",
                                },
                                {
                                    "type": "DROP_SHADOW",
                                    "radius": 8,
                                    "offset": {"x": 0, "y": 4},
                                    "color": "#0000001a",
                                },
                            ],
                        }
                    ],
                }
            )
        ),
    )
    live = [
        {
            "text": None,
            "nodeId": "1:3",
            "box": {"x": 0, "y": 0, "width": 1, "height": 1},
            "styles": {
                "fontSize": "16px",
                "fontWeight": "400",
                "lineHeight": "16px",
                "letterSpacing": "normal",
                "color": "rgb(0, 0, 0)",
                "backgroundColor": "rgba(0, 0, 0, 0)",
                "backgroundImage": "linear-gradient(rgb(255, 0, 0) 0%, rgb(0, 0, 255) 100%)",
                "borderRadius": "0px",
                "borderWidth": "0px",
                "borderColor": "rgb(0, 0, 0)",
                "boxShadow": "rgba(0, 0, 0, 0.06) 0px 1px 2px 0px",
            },
        }
    ]
    result = ft.figma_diff_styles("abc123", "1:2", live)
    shadow_mismatches = [
        m for m in result["mismatches"] if "box-shadow" in m["property"]
    ]
    assert shadow_mismatches
    assert any("2 shadow layers" in (m["expected"] or "") for m in shadow_mismatches)


def test_figma_diff_styles_reading_order_tie_break(monkeypatch) -> None:
    monkeypatch.setattr(
        ft,
        "figma_get_design_context",
        MagicMock(
            return_value=_styles_design_context(
                {
                    "id": "1:2",
                    "name": "Root",
                    "type": "FRAME",
                    "box": {"x": 0, "y": 0, "width": 100, "height": 20},
                    "children": [
                        {
                            "id": "1:3",
                            "name": "IconA",
                            "type": "RECTANGLE",
                            "box": {"x": 0, "y": 0, "width": 20, "height": 20},
                            "cornerRadius": 4,
                            "fills": [{"type": "SOLID", "color": "#111111"}],
                        },
                        {
                            "id": "1:4",
                            "name": "IconB",
                            "type": "RECTANGLE",
                            "box": {"x": 30, "y": 0, "width": 20, "height": 20},
                            "cornerRadius": 8,
                            "fills": [{"type": "SOLID", "color": "#111111"}],
                        },
                    ],
                }
            )
        ),
    )
    live = [
        {
            "text": None,
            "nodeId": None,
            "box": {"x": 0.0, "y": 0.0, "width": 0.2, "height": 1.0},
            "styles": {
                "fontSize": "16px",
                "fontWeight": "400",
                "lineHeight": "16px",
                "letterSpacing": "normal",
                "color": "rgb(0, 0, 0)",
                "backgroundColor": "rgb(17, 17, 17)",
                "backgroundImage": "none",
                "borderRadius": "4px",
                "borderWidth": "0px",
                "borderColor": "rgb(0, 0, 0)",
                "boxShadow": "none",
            },
        },
        {
            "text": None,
            "nodeId": None,
            "box": {"x": 0.3, "y": 0.0, "width": 0.2, "height": 1.0},
            "styles": {
                "fontSize": "16px",
                "fontWeight": "400",
                "lineHeight": "16px",
                "letterSpacing": "normal",
                "color": "rgb(0, 0, 0)",
                "backgroundColor": "rgb(17, 17, 17)",
                "backgroundImage": "none",
                "borderRadius": "2px",
                "borderWidth": "0px",
                "borderColor": "rgb(0, 0, 0)",
                "boxShadow": "none",
            },
        },
    ]
    result = ft.figma_diff_styles("abc123", "1:2", live)
    assert result["matched_count"] >= 2
    # IconB expected 8px vs live 2px
    br = [m for m in result["mismatches"] if m["property"] == "border-radius"]
    assert br


def test_correlate_geometry_mutual_nn_prefers_true_best() -> None:
    figma_items = [
        {
            "id": "a",
            "box": {"x": 0.0, "y": 0.0, "width": 0.4, "height": 0.4},
            "_is_text": False,
            "type": "RECTANGLE",
        },
        {
            "id": "b",
            "box": {"x": 0.5, "y": 0.0, "width": 0.4, "height": 0.4},
            "_is_text": False,
            "type": "RECTANGLE",
        },
    ]
    live_items = [
        {
            "_idx": 0,
            "text": None,
            "box": {"x": 0.05, "y": 0.0, "width": 0.4, "height": 0.4},
        },
        {
            "_idx": 1,
            "text": None,
            "box": {"x": 0.5, "y": 0.0, "width": 0.4, "height": 0.4},
        },
    ]
    pairs = ft._correlate_geometry(figma_items, live_items)
    by_id = {f["id"]: live["_idx"] for f, live, _, _ in pairs}
    assert by_id["a"] == 0
    assert by_id["b"] == 1
    assert all(conf == "high" for _, _, conf, _ in pairs)


def test_figma_diff_styles_local_renormalization(monkeypatch) -> None:
    """Nested child pairs against sibling inside matched parent, not page look-alike."""
    monkeypatch.setattr(
        ft,
        "figma_get_design_context",
        MagicMock(
            return_value=_styles_design_context(
                {
                    "id": "1:2",
                    "name": "Root",
                    "type": "FRAME",
                    "box": {"x": 0, "y": 0, "width": 200, "height": 100},
                    "children": [
                        {
                            "id": "1:10",
                            "name": "Card",
                            "type": "FRAME",
                            "box": {"x": 100, "y": 0, "width": 100, "height": 100},
                            "fills": [{"type": "SOLID", "color": "#eeeeee"}],
                            "children": [
                                {
                                    "id": "1:11",
                                    "name": "Inner",
                                    "type": "RECTANGLE",
                                    "box": {
                                        "x": 110,
                                        "y": 10,
                                        "width": 40,
                                        "height": 40,
                                    },
                                    "cornerRadius": 12,
                                    "fills": [{"type": "SOLID", "color": "#ff0000"}],
                                }
                            ],
                        },
                        {
                            "id": "1:20",
                            "name": "LookAlike",
                            "type": "RECTANGLE",
                            "box": {"x": 10, "y": 10, "width": 40, "height": 40},
                            "cornerRadius": 2,
                            "fills": [{"type": "SOLID", "color": "#00ff00"}],
                        },
                    ],
                }
            )
        ),
    )
    live = [
        {
            "text": None,
            "nodeId": "1:10",
            "box": {"x": 0.5, "y": 0.0, "width": 0.5, "height": 1.0},
            "styles": {
                "fontSize": "16px",
                "fontWeight": "400",
                "lineHeight": "16px",
                "letterSpacing": "normal",
                "color": "rgb(0, 0, 0)",
                "backgroundColor": "rgb(238, 238, 238)",
                "backgroundImage": "none",
                "borderRadius": "0px",
                "borderWidth": "0px",
                "borderColor": "rgb(0, 0, 0)",
                "boxShadow": "none",
            },
        },
        {
            "text": None,
            "nodeId": None,
            "box": {"x": 0.55, "y": 0.1, "width": 0.2, "height": 0.4},
            "styles": {
                "fontSize": "16px",
                "fontWeight": "400",
                "lineHeight": "16px",
                "letterSpacing": "normal",
                "color": "rgb(0, 0, 0)",
                "backgroundColor": "rgb(255, 0, 0)",
                "backgroundImage": "none",
                "borderRadius": "4px",
                "borderWidth": "0px",
                "borderColor": "rgb(0, 0, 0)",
                "boxShadow": "none",
            },
        },
    ]
    result = ft.figma_diff_styles("abc123", "1:2", live)
    br = [
        m
        for m in result["mismatches"]
        if m["property"] == "border-radius" and "12" in str(m["expected"])
    ]
    assert br
