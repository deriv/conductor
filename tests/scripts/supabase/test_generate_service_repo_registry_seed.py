"""Tests for the service_repo_registry seed generator's prediction heuristic."""

import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from scripts.supabase.generate_service_repo_registry_seed import (
    _dedupe_service_name,
    _is_excluded,
    build_rows,
    configured_orgs,
    predict_service_name,
)


def test_predict_service_name_strips_version_suffix() -> None:
    assert predict_service_name("xano-catalog-v2") == "catalog"


def test_predict_service_name_strips_known_prefix() -> None:
    assert predict_service_name("xano-orders") == "orders"


def test_predict_service_name_strips_known_suffix() -> None:
    assert predict_service_name("plan-business-rules") == "plan"


def test_predict_service_name_keeps_short_remainder_unstripped() -> None:
    # Stripping "database-" from "database-abc" would leave "abc" (3 chars),
    # which meets the minimum — but "database-ai" would leave "ai" (2 chars,
    # below the minimum), so the prefix must stay.
    assert predict_service_name("database-ai") == "database-ai"


def test_predict_service_name_no_match_returns_lowercased_name() -> None:
    assert predict_service_name("Some-Repo") == "some-repo"


def test_is_excluded_dotfile_repo() -> None:
    assert _is_excluded(".github-private", "your-org/.github-private") is True


def test_is_excluded_own_repo() -> None:
    assert _is_excluded("conductor", "your-org/conductor") is True


def test_is_excluded_normal_repo_is_false() -> None:
    assert _is_excluded("example-service", "your-org/example-service") is False


def test_dedupe_service_name_no_collision_returns_candidate() -> None:
    assert _dedupe_service_name("orders", "your-org", set()) == "orders"


def test_dedupe_service_name_collision_namespaces_by_org() -> None:
    taken = {"orders"}
    assert _dedupe_service_name("orders", "other-org", taken) == "orders-other-org"


def test_dedupe_service_name_double_collision_appends_counter() -> None:
    taken = {"orders", "orders-other-org"}
    result = _dedupe_service_name("orders", "other-org", taken)
    assert result == "orders-other-org-2"


def test_configured_orgs_prefers_cli_then_env(monkeypatch) -> None:
    monkeypatch.setenv("SERVICE_REPO_REGISTRY_ORGS", "env-org, other-org ,")
    assert configured_orgs() == ["env-org", "other-org"]
    assert configured_orgs(["cli-org"]) == ["cli-org"]
    monkeypatch.delenv("SERVICE_REPO_REGISTRY_ORGS")
    assert configured_orgs() == []


def test_build_rows_merges_confirmed_and_predicted_without_duplicates() -> None:
    fake_repos = {
        "your-org": [
            {"name": "example-service", "owner": {"login": "your-org"}},
            {"name": "xano-orders-v2", "owner": {"login": "your-org"}},
        ],
        "other-org": [],
    }
    with patch(
        "scripts.supabase.generate_service_repo_registry_seed.fetch_org_repos",
        side_effect=lambda org: fake_repos[org],
    ):
        rows = build_rows(["your-org", "other-org"])

    by_service_name = {row["service_name"]: row for row in rows}
    # example-service is a known confirmed mapping — the live fetch must not
    # add a second row for the same repository.
    assert by_service_name["example-service"]["confidence"] == "confirmed"
    assert (
        sum(1 for row in rows if row["repository"] == "your-org/example-service") == 1
    )
    assert by_service_name["orders"]["confidence"] == "suggested"
    assert by_service_name["orders"]["repository"] == "your-org/xano-orders-v2"
