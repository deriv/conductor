#!/usr/bin/env python3
"""Generate the seed CSV for the ``service_repo_registry`` table.

Fetches every active (non-archived, non-fork) repository across the GitHub
orgs you configure and predicts a ``service_name`` for each from its
repository name. Known ground-truth mappings (``CONFIRMED_MAPPINGS`` below —
edit them to match your own services, e.g. the repos your KB-sync Edge
Functions read from) always win and are marked ``confidence=confirmed``;
everything else fetched from GitHub is a heuristic guess marked
``confidence=suggested``.

Usage:
    python scripts/supabase/generate_service_repo_registry_seed.py --org your-org
    SERVICE_REPO_REGISTRY_ORGS=your-org,your-other-org python scripts/supabase/generate_service_repo_registry_seed.py

Requires the ``gh`` CLI to be authenticated (``gh auth status``) with at
least ``read:org`` access to the configured orgs. Writes
``supabase/seed/service_repo_registry.csv``.

Note: the authenticated ``gh`` user may not see every repository a
production service-account token can see. The ``CONFIRMED_MAPPINGS`` below
are kept regardless of what the live fetch returns, so known services are
never lost due to visibility gaps.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess  # nosec B404 - fixed argv list, no shell, no user input
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_CSV = REPO_ROOT / "supabase" / "seed" / "service_repo_registry.csv"

# GitHub orgs to scan. Configure via ``--org`` (repeatable) or the
# comma-separated ``SERVICE_REPO_REGISTRY_ORGS`` environment variable.
ORGS_ENV_VAR = "SERVICE_REPO_REGISTRY_ORGS"

# Repos that are never a Delivery Flow target: org meta/config repos (dotfile
# names like ".github-private") and this agent's own source repository.
# Extend via the comma-separated ``SERVICE_REPO_REGISTRY_EXCLUDE`` env var.
EXCLUDE_ENV_VAR = "SERVICE_REPO_REGISTRY_EXCLUDE"
_EXCLUDED_REPOS = {"your-org/conductor"}


def configured_orgs(cli_orgs: list[str] | None = None) -> list[str]:
    """Return the orgs to scan: CLI ``--org`` values, else the env var."""
    if cli_orgs:
        return [org.strip() for org in cli_orgs if org.strip()]
    raw = os.environ.get(ORGS_ENV_VAR, "")
    return [org.strip() for org in raw.split(",") if org.strip()]


def _excluded_repos() -> set[str]:
    extra = os.environ.get(EXCLUDE_ENV_VAR, "")
    return _EXCLUDED_REPOS | {
        repo.strip().lower() for repo in extra.split(",") if repo.strip()
    }


def _is_excluded(repo_name: str, full_name: str) -> bool:
    return repo_name.startswith(".") or full_name.lower() in _excluded_repos()


# Ground truth: service_name -> (repository, notes). Always confirmed, always
# kept even if the fetching token can't see the repo. These are generic
# examples — replace them with your own service-to-repository mappings.
CONFIRMED_MAPPINGS: dict[str, tuple[str, str]] = {
    "example-service": (
        "your-org/example-service",
        "Example backend service (replace with your own mapping)",
    ),
    "example-business-rules": (
        "your-org/example-business-rules",
        "Example business rules source (sync-business-rules)",
    ),
    "database-example": (
        "your-org/database-example",
        "Example database schema source",
    ),
    "go-service-template": (
        "your-org/service-template",
        "Scaffold template for new microservices — not a live service; used only when recommending a brand-new repository",
    ),
}
CONFIRMED_REPOS = {repo.lower() for repo, _ in CONFIRMED_MAPPINGS.values()}

_VERSION_SUFFIX_RE = re.compile(r"-v\d+$")
_STRIP_PREFIXES = ("xano-", "service-", "database-")
_STRIP_SUFFIXES = ("-business-rules",)
_MIN_STRIPPED_LENGTH = 3


def predict_service_name(repo_name: str) -> str:
    """Predict a human-friendly service name from a repository name.

    Strips a trailing version suffix (``-v2``, ``-v3``, ...), then at most
    one known noise suffix and one known noise prefix — but only when doing
    so leaves a name of at least ``_MIN_STRIPPED_LENGTH`` characters, to
    avoid collapsing distinct repos (``database-common``,
    ``database-core``, ...) into overly generic, colliding names.
    """
    name = _VERSION_SUFFIX_RE.sub("", repo_name.lower())

    for suffix in _STRIP_SUFFIXES:
        if name.endswith(suffix) and len(name) - len(suffix) >= _MIN_STRIPPED_LENGTH:
            name = name[: -len(suffix)]
            break

    for prefix in _STRIP_PREFIXES:
        if name.startswith(prefix) and len(name) - len(prefix) >= _MIN_STRIPPED_LENGTH:
            name = name[len(prefix) :]
            break

    return name


def fetch_org_repos(org: str) -> list[dict]:
    """List active (non-archived, non-fork) repos for an org via the gh CLI."""
    result = subprocess.run(  # noqa: S603  # nosec B603 B607 — fixed argv, no shell
        [
            "gh",
            "repo",
            "list",
            org,
            "--no-archived",
            "--source",
            "--limit",
            "1000",
            "--json",
            "name,owner",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def _dedupe_service_name(candidate: str, org: str, taken: set[str]) -> str:
    """Return a service_name not already in ``taken``, namespacing by org on collision."""
    if candidate not in taken:
        return candidate
    namespaced = f"{candidate}-{org}"
    if namespaced not in taken:
        return namespaced
    suffix = 2
    while f"{namespaced}-{suffix}" in taken:
        suffix += 1
    return f"{namespaced}-{suffix}"


def build_rows(orgs: list[str] | None = None) -> list[dict[str, str]]:
    """Merge known ground truth with predictions from a live GitHub fetch."""
    rows: dict[str, dict[str, str]] = {
        service_name: {
            "service_name": service_name,
            "repository": repository,
            "confidence": "confirmed",
            "notes": notes,
        }
        for service_name, (repository, notes) in CONFIRMED_MAPPINGS.items()
    }
    taken_service_names = set(rows.keys())

    for org in configured_orgs() if orgs is None else orgs:
        try:
            repos = fetch_org_repos(org)
        except subprocess.CalledProcessError as exc:
            print(f"warning: could not list repos for {org}: {exc.stderr.strip()}")
            continue

        for repo in repos:
            full_name = f"{org}/{repo['name']}"
            if full_name.lower() in CONFIRMED_REPOS:
                continue  # already covered by ground truth, don't duplicate
            if _is_excluded(repo["name"], full_name):
                continue

            predicted = predict_service_name(repo["name"])
            service_name = _dedupe_service_name(predicted, org, taken_service_names)
            taken_service_names.add(service_name)
            rows[service_name] = {
                "service_name": service_name,
                "repository": full_name,
                "confidence": "suggested",
                "notes": f"Predicted from repository name (gh repo list {org})",
            }

    return sorted(rows.values(), key=lambda r: r["service_name"])


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--org",
        action="append",
        dest="orgs",
        help=f"GitHub org to scan (repeatable). Defaults to ${ORGS_ENV_VAR}.",
    )
    args = parser.parse_args(argv)
    orgs = configured_orgs(args.orgs)
    if not orgs:
        print(
            f"warning: no orgs configured (use --org or ${ORGS_ENV_VAR}); "
            "writing CONFIRMED_MAPPINGS only"
        )
    rows = build_rows(orgs)
    OUTPUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT_CSV.open("w", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=["service_name", "repository", "confidence", "notes"]
        )
        writer.writeheader()
        writer.writerows(rows)

    confirmed_count = sum(1 for row in rows if row["confidence"] == "confirmed")
    print(
        f"Wrote {len(rows)} rows to {OUTPUT_CSV} "
        f"({confirmed_count} confirmed, {len(rows) - confirmed_count} suggested)"
    )


if __name__ == "__main__":
    main()
