#!/usr/bin/env python3
r"""Smoke test: hit the Figma REST API with the configured PAT and list a file.

Exercises :mod:`src.tools.figma_tools` — the local Figma tools wired into the
Planner/Spec-Coder agents — so this script validates the full production path
(settings, ``X-Figma-Token`` auth, REST call) without needing Figma's remote
MCP server (which now requires OAuth rather than a bare PAT).

Usage::

    # whoami only (confirms the token is valid)
    uv run python scripts/test_figma_tools_connection.py

    # also fetch a file's top-level pages / a node's metadata
    uv run python scripts/test_figma_tools_connection.py --file-key <figma_file_key>
    uv run python scripts/test_figma_tools_connection.py --file-key <key> --node-id <node_id>

    # CI-friendly (suppress detail lines)
    uv run python scripts/test_figma_tools_connection.py --quiet

Required environment (declared in ``src/config/settings.py`` and ``.env``)::

    FIGMA_ACCESS_TOKEN  # required — Figma personal access token
    FIGMA_TOOLS  # optional comma-separated tool allowlist

Security:
  * ``FIGMA_ACCESS_TOKEN`` is never printed; only its presence and length are
    reported.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None  # type: ignore[assignment]

if load_dotenv is not None:
    load_dotenv()

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from src.config.settings import settings  # noqa: E402
from src.tools.figma_tools import (  # noqa: E402
    build_figma_tools,
    figma_get_metadata,
    figma_whoami,
)


def _ts() -> str:
    return time.strftime("%H:%M:%S", time.localtime())


def _log(msg: str, *, quiet: bool = False) -> None:
    if not quiet:
        print(msg, file=sys.stderr, flush=True)  # nosec


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="test_figma_tools_connection",
        description="Smoke test the Figma REST API connection (whoami, optionally a file/node).",
    )
    parser.add_argument(
        "--file-key",
        default=None,
        help="Figma file key (or full Figma URL) to fetch metadata for.",
    )
    parser.add_argument(
        "--node-id",
        default=None,
        help="Optional node id within --file-key to fetch outline for.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress detail stderr lines (final summary still printed).",
    )
    return parser.parse_args()


def _run(args: argparse.Namespace) -> int:
    quiet = args.quiet
    token = (settings.FIGMA_ACCESS_TOKEN or "").strip()

    if not token:
        print(  # nosec
            "ERROR: Figma tools are not configured.\n"
            "  Set FIGMA_ACCESS_TOKEN in your .env.",
            file=sys.stderr,
        )
        return 1

    tools = build_figma_tools()
    tool_names = [t.__name__ for t in tools]
    _log(
        f"[{_ts()}] token=<{len(token)} chars>, tools available: {', '.join(tool_names)}",
        quiet=quiet,
    )

    start = time.monotonic()
    try:
        who = figma_whoami()
    except Exception as exc:  # noqa: BLE001 — top-level smoke-test guard
        print(
            f"[{_ts()}] FAIL: whoami raised {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )  # nosec
        return 1
    elapsed = time.monotonic() - start

    print(f"  whoami: {who}")  # nosec
    print(f"\n[{_ts()}] --- summary ---\n  elapsed: {elapsed:.2f}s", file=sys.stderr)  # nosec

    if args.file_key:
        _log(
            f"[{_ts()}] Fetching metadata for file_key={args.file_key!r} node_id={args.node_id!r}",
            quiet=quiet,
        )
        try:
            metadata = figma_get_metadata(args.file_key, node_id=args.node_id)
        except Exception as exc:  # noqa: BLE001
            print(  # nosec
                f"[{_ts()}] FAIL: figma_get_metadata raised {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            return 1
        print(f"\n[{_ts()}] metadata:\n{metadata}")  # nosec

    print(
        f"[{_ts()}] OK — Figma REST API responded for account {who.get('email')!r}",
        file=sys.stderr,
    )  # nosec
    return 0


def main() -> int:
    args = _parse_args()
    return _run(args)


if __name__ == "__main__":
    sys.exit(main())
