#!/usr/bin/env python3
"""Smoke-test PostHog personal API key from env (POSTHOG_API_KEY)."""

from __future__ import annotations

import argparse
import sys

import httpx

from src.config.settings import settings

_HOST_BY_REGION = {
    "us": "https://us.posthog.com",
    "eu": "https://eu.posthog.com",
}


def _mask_key(key: str) -> str:
    if len(key) <= 8:
        return "***"
    return f"{key[:4]}…{key[-4:]}"


def _regions_to_try(preferred: str) -> list[str]:
    preferred = (preferred or "us").strip().lower()
    other = "eu" if preferred == "us" else "us"
    return [preferred, other]


def _get(client: httpx.Client, host: str, path: str, api_key: str) -> httpx.Response:
    return client.get(
        f"{host}{path}",
        headers={"Authorization": f"Bearer {api_key}"},
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Verify POSTHOG_API_KEY via PostHog /api/personal_api_keys/@current/."
        )
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="HTTP timeout in seconds (default: 15)",
    )
    args = parser.parse_args()

    api_key = settings.POSTHOG_API_KEY.strip()
    if not api_key:
        print("POSTHOG_API_KEY is empty or unset.", file=sys.stderr)
        return 1

    preferred = settings.POSTHOG_MCP_REGION
    print(f"Checking key {_mask_key(api_key)} (POSTHOG_MCP_REGION={preferred})")

    key_info: dict | None = None
    used_region: str | None = None
    last_error = "no response"

    with httpx.Client(timeout=args.timeout) as client:
        for region in _regions_to_try(preferred):
            host = _HOST_BY_REGION[region]
            try:
                response = _get(
                    client, host, "/api/personal_api_keys/@current/", api_key
                )
            except httpx.HTTPError as exc:
                last_error = str(exc)
                continue

            if response.status_code == 401:
                last_error = f"{host}: 401 unauthorized"
                continue
            if response.status_code != 200:
                last_error = f"{host}: {response.status_code} {response.text[:160]}"
                continue

            try:
                key_info = response.json()
            except ValueError:
                last_error = f"{host}: non-JSON response"
                continue

            used_region = region
            break

        if key_info is None or used_region is None:
            print(f"Verification failed: {last_error}", file=sys.stderr)
            return 1

        host = _HOST_BY_REGION[used_region]
        label = key_info.get("label") or "(no label)"
        mask = key_info.get("mask_value") or _mask_key(api_key)
        scopes = key_info.get("scopes") or key_info.get("scope") or "?"
        print(f"Key accepted on {host} (region={used_region})")
        print(f"Label: {label}  mask: {mask}")
        print(f"Scopes: {scopes}")

        if used_region != preferred:
            print(
                f"Warning: key lives in '{used_region}' but "
                f"POSTHOG_MCP_REGION='{preferred}'. "
                "Update POSTHOG_MCP_REGION to match.",
                file=sys.stderr,
            )

        project_resp = _get(client, host, "/api/projects/@current/", api_key)
        if project_resp.status_code == 200:
            project = project_resp.json()
            project_id = project.get("id")
            org_id = project.get("organization")
            name = project.get("name") or "?"
            print(f"Current project: {name} (id={project_id}, org={org_id})")

            pinned_org = settings.POSTHOG_MCP_ORGANIZATION_ID.strip()
            pinned_project = settings.POSTHOG_MCP_PROJECT_ID.strip()
            if pinned_org and org_id and pinned_org != str(org_id):
                print(
                    f"Warning: POSTHOG_MCP_ORGANIZATION_ID={pinned_org} "
                    f"!= current org {org_id}",
                    file=sys.stderr,
                )
            if pinned_project and project_id is not None:
                if pinned_project != str(project_id):
                    print(
                        f"Warning: POSTHOG_MCP_PROJECT_ID={pinned_project} "
                        f"!= current project {project_id}",
                        file=sys.stderr,
                    )
        elif project_resp.status_code not in {401, 403}:
            print(
                f"Note: /api/projects/@current/ -> {project_resp.status_code}",
                file=sys.stderr,
            )

    print("PostHog API key verification succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
