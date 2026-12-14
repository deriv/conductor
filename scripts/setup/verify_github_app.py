#!/usr/bin/env python3
"""Smoke-test GitHub App credentials: JWT, installation lookup, token mint."""

from __future__ import annotations

import argparse
import sys

from src.github_app import GitHubAppConfigError, github_app


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify GitHub App setup.")
    parser.add_argument(
        "--repo",
        default="your-org/conductor",
        help="owner/repo to mint an installation token for",
    )
    args = parser.parse_args()

    try:
        jwt = github_app.mint_app_jwt()
        print(f"JWT minted ({len(jwt)} chars)")
        token = github_app.get_token_for_repo(args.repo)
        print(f"Installation token minted for {args.repo} ({len(token)} chars)")
    except GitHubAppConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"Verification failed: {exc}", file=sys.stderr)
        return 1

    print("GitHub App verification succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
