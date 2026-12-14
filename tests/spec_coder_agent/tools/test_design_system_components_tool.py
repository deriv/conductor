"""Tests for list_design_system_components discovery."""

import io
import json
import tarfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from spec_coder_agent.tools import design_system_components_tool as qct


def test_parse_exports_from_dts() -> None:
    text = """
    export declare const Button: any;
    export type IconProps = {};
    export { Logo, Badge as UiBadge } from './x';
    """
    names = qct._parse_exports_from_dts(text)
    assert "Button" in names
    assert "IconProps" in names
    assert "Logo" in names
    assert "UiBadge" in names


def test_list_design_system_components_rejects_unknown_package() -> None:
    raw = qct.list_design_system_components(package="@not/a-design-pkg")
    data = json.loads(raw)
    assert data["ok"] is False
    assert "allowed" in data


def test_list_design_system_components_reads_node_modules(tmp_path: Path) -> None:
    pkg = "@your-org/ui-tokens"
    pkg_dir = tmp_path / "node_modules" / Path(*pkg.split("/"))
    (pkg_dir / "dist").mkdir(parents=True)
    (pkg_dir / "package.json").write_text(
        json.dumps({"version": "1.2.3"}), encoding="utf-8"
    )
    (pkg_dir / "dist" / "index.d.ts").write_text(
        "export declare const TokenButton: any;\n", encoding="utf-8"
    )

    with patch.object(qct, "_packages", return_value=[pkg]):
        raw = qct.list_design_system_components(repo_path=str(tmp_path))
    data = json.loads(raw)
    assert data["ok"] is True
    entry = data["packages"][0]
    assert entry["source"] == "node_modules"
    assert entry["version"] == "1.2.3"
    assert any(c["name"] == "TokenButton" for c in entry["components"])


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://registry.npmjs.org/pkg/-/pkg-1.0.0.tgz", True),
        ("https://registry.npmjs.com/@scope/pkg/-/pkg-1.0.0.tgz", True),
        ("http://registry.npmjs.org/pkg/-/pkg-1.0.0.tgz", False),
        ("https://evil.com/pkg.tgz", False),
        ("https://registry.npmjs.org.evil.com/pkg.tgz", False),
        ("https://evil-registry.npmjs.org.attacker/pkg.tgz", False),
    ],
)
def test_is_allowed_npm_tarball_url(url: str, allowed: bool) -> None:
    assert qct._is_allowed_npm_tarball_url(url) is allowed


def test_fetch_npm_latest_rejects_non_allowlisted_tarball_url() -> None:
    meta = {
        "version": "1.0.0",
        "dist": {"tarball": "https://evil.com/pkg-1.0.0.tgz"},
    }
    meta_resp = MagicMock()
    meta_resp.read.return_value = json.dumps(meta).encode("utf-8")
    meta_resp.__enter__ = MagicMock(return_value=meta_resp)
    meta_resp.__exit__ = MagicMock(return_value=False)

    with (
        patch.object(qct, "urlopen", return_value=meta_resp) as urlopen_mock,
        pytest.raises(ValueError, match="non-allowlisted URL"),
    ):
        qct._fetch_npm_latest("@your-org/ui")

    # Metadata fetch only — never open the evil tarball URL.
    assert urlopen_mock.call_count == 1


def test_assert_tar_within_size_limit_rejects_oversized() -> None:
    buf = io.BytesIO()
    payload = b"x" * 200
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo(name="package/big.bin")
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    buf.seek(0)

    with (
        tarfile.open(fileobj=buf, mode="r:gz") as tar,
        pytest.raises(ValueError, match="extraction size limit"),
    ):
        qct._assert_tar_within_size_limit(tar, max_bytes=100)
