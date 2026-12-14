"""Tests for the general per-session workspace file tools (path safety + bounds)."""

import pytest


class _FakeExecutorFS:
    def __init__(self) -> None:
        self.files: dict[str, str] = {}

    def __call__(self, endpoint: str, payload: dict):
        if endpoint == "write":
            self.files[payload["path"]] = payload["content"]
            return {"success": True, "path": payload["path"]}
        if endpoint == "read":
            path = payload["path"]
            if path in self.files:
                return {"content": self.files[path]}
            return {"error": f"File not found: {path}"}
        if endpoint == "list":
            prefix = payload["path"].rstrip("/") + "/"
            items = []
            for p in self.files:
                if p.startswith(prefix):
                    name = p[len(prefix) :].split("/")[0]
                    items.append(
                        {
                            "name": name,
                            "path": p,
                            "size": len(self.files[p]),
                            "is_dir": False,
                        }
                    )
            return {"items": items}
        if endpoint == "search":
            import re

            pat = re.compile(payload["regex_pattern"])
            out = []
            for p in self.files:
                name = p.split("/")[-1]
                if pat.match(name):
                    out.append({"path": p, "name": name})
            return out
        return {"error": f"unsupported: {endpoint}"}


@pytest.fixture
def ws(monkeypatch):
    from src.tools import session_workspace_files as swf

    fs = _FakeExecutorFS()
    monkeypatch.setattr(swf, "call_executor_file_op", fs)
    monkeypatch.setattr(swf, "current_session_workspace", lambda: "/ws/exec/s1")
    monkeypatch.setattr(swf, "current_session_name", lambda: "s1")
    return swf, fs


def test_write_then_read_round_trips(ws) -> None:
    swf, _ = ws
    w = swf.write_workspace_file("notes/a.txt", "hello\nworld")
    assert w["success"] is True
    assert w["path"] == "/ws/exec/s1/notes/a.txt"

    r = swf.read_workspace_file("notes/a.txt")
    assert r["content"] == "hello\nworld"
    assert r["total_lines"] == 2
    assert r["truncated"] is False


def test_read_paginates_by_line(ws) -> None:
    swf, _ = ws
    swf.write_workspace_file("big.txt", "\n".join(str(n) for n in range(100)))

    page = swf.read_workspace_file("big.txt", offset=10, limit=5)
    assert page["content"].splitlines() == ["10", "11", "12", "13", "14"]
    assert page["line_offset"] == 10
    assert page["total_lines"] == 100
    assert page["truncated"] is True


def test_read_line_cap_enforced(ws, monkeypatch) -> None:
    swf, _ = ws
    monkeypatch.setattr(swf.settings, "WORKSPACE_FILE_READ_MAX_LINES", 3)
    swf.write_workspace_file("big.txt", "\n".join(str(n) for n in range(20)))

    page = swf.read_workspace_file("big.txt", offset=0, limit=1000)
    assert page["line_count"] == 3  # capped
    assert page["truncated"] is True


def test_path_traversal_rejected(ws) -> None:
    swf, _ = ws
    assert swf.read_workspace_file("../escape.txt")["error"] == "path_escapes_workspace"
    assert (
        swf.write_workspace_file("../../etc/passwd", "x")["error"]
        == "path_escapes_workspace"
    )
    assert swf.list_workspace_dir("../..")["error"] == "path_escapes_workspace"


def test_absolute_path_outside_workspace_rejected(ws) -> None:
    swf, _ = ws
    assert swf.read_workspace_file("/etc/passwd")["error"] == "path_escapes_workspace"


def test_absolute_path_inside_workspace_allowed(ws) -> None:
    swf, _ = ws
    swf.write_workspace_file("/ws/exec/s1/inside.txt", "ok")
    r = swf.read_workspace_file("/ws/exec/s1/inside.txt")
    assert r["content"] == "ok"


def test_write_size_cap_enforced(ws, monkeypatch) -> None:
    swf, _ = ws
    monkeypatch.setattr(swf.settings, "WORKSPACE_FILE_MAX_BYTES", 10)
    result = swf.write_workspace_file("x.txt", "this is definitely more than ten bytes")
    assert result["error"] == "content_too_large"


def test_no_workspace_returns_clear_error(monkeypatch) -> None:
    from src.tools import session_workspace_files as swf

    monkeypatch.setattr(swf, "current_session_workspace", lambda: None)
    monkeypatch.setattr(swf, "current_session_name", lambda: None)
    assert swf.read_workspace_file("a.txt")["error"] == "no_session_workspace"
    assert swf.write_workspace_file("a.txt", "x")["error"] == "no_session_workspace"


def test_list_and_search(ws) -> None:
    swf, _ = ws
    swf.write_workspace_file("bughunt_issues/tx-1.json", "{}")
    swf.write_workspace_file("bughunt_issues/tx-1.md", "# x")

    listing = swf.list_workspace_dir("bughunt_issues")
    names = {i["name"] for i in listing["items"]}
    assert names == {"tx-1.json", "tx-1.md"}

    found = swf.search_workspace_files("bughunt_issues", r".*\.json$")
    assert [m["name"] for m in found["matches"]] == ["tx-1.json"]


def test_list_cap_enforced(ws, monkeypatch) -> None:
    swf, _ = ws
    monkeypatch.setattr(swf.settings, "WORKSPACE_LIST_MAX_ITEMS", 2)
    for n in range(5):
        swf.write_workspace_file(f"d/f{n}.txt", "x")
    listing = swf.list_workspace_dir("d")
    assert len(listing["items"]) == 2
    assert listing["truncated"] is True
