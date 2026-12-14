"""The issue<->PR link contract that makes a GitHub issue a complete verifier input.

The spec-driven loop spans three artifacts — the source issue, the spec-delta PR
(Issue-to-Spec), and the implementation PR (Spec-to-PR) — but each stage only knew
about its own. This module records all three on the *source issue* in a
machine-readable marker block, so a downstream consumer (the `verifier` workflow in
`your-org/quality-automation`) can start from an issue number alone:

    <!-- conductor-verifier-links v1
    spec_pr: https://github.com/owner/repo/pull/12
    implementation_pr: https://github.com/owner/repo/pull/34
    openspec_change: openspec/changes/my-change
    -->

Each stage appends its own block; `parse_links_blocks` merges them in comment order
so a later block wins per field. The block is an HTML comment, so it stays invisible
in the rendered issue while remaining exactly parseable — no LLM output is trusted
to carry these links.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

from scripts.issue_to_pr.changed_spec_paths import (
    OPENSPEC_CAPABILITY_PATTERN,
    OPENSPEC_CHANGE_ARTIFACT_AT_CHANGE_ROOT,
    OPENSPEC_CHANGE_ARTIFACT_AT_SPECS_ROOT,
    SPEC_FOLDER_FILE_STATUSES,
)
from src.github_app.auth import GITHUB_API_VERSION
from src.logging import get_logger

logger = get_logger(__name__)

API_BASE = "https://api.github.com"

BLOCK_MARKER = "conductor-verifier-links"
BLOCK_VERSION = "v1"

# Fields carried in the block. Order is the rendering order; unknown keys are ignored
# on parse so a newer producer can add fields without breaking an older consumer.
#
# `source_issue` only appears in a *PR* body block (the way home from a PR to its
# issue); the other three only appear in an *issue* comment block. One parser handles
# both so there is a single grammar to reason about.
# `pipeline_run_id` is optional for dashboard correlation. Older producers omit it;
# older consumers ignore unknown keys, so adding it here stays backward compatible.
LINK_FIELDS = (
    "spec_pr",
    "implementation_pr",
    "openspec_change",
    "source_issue",
    "pipeline_run_id",
)

_BLOCK_RE = re.compile(
    rf"<!--\s*{re.escape(BLOCK_MARKER)}\s+v\d+\s*\n(?P<body>.*?)-->",
    re.DOTALL,
)
_FIELD_RE = re.compile(r"^\s*(?P<key>[a-z_]+)\s*:\s*(?P<value>\S.*?)\s*$")

# `Relates to #12` / `Closes #12` / `Fixes #12` — the human-readable backlink, used as
# a fallback when a PR predates the marker block.
_ISSUE_REF_RE = re.compile(
    r"\b(?:relates\s+to|references|refs?|fixes|closes|resolves|fix|close|resolve)\s+#(\d+)",
    re.IGNORECASE,
)

# GitHub auto-closes the issue when a PR targeting the default branch is merged
# with one of these keywords in the body. Spec PRs must not use them.
_CLOSING_KEYWORD = r"(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)"
_CLOSING_ISSUE_REF_RE = re.compile(
    rf"\b{_CLOSING_KEYWORD}\s*:?\s*"
    rf"(?:[\w.-]+/[\w.-]+#(\d+)"
    rf"|https?://github\.com/[\w.-]+/[\w.-]+/issues/(\d+)"
    rf"|#(\d+))\b",
    re.IGNORECASE,
)

RELATES_TO_TEMPLATE = "Relates to #{issue_number}"
CLOSES_TEMPLATE = "Closes #{issue_number}"

# Prose backlink only — used to upgrade `Relates to #N` → `Closes #N` once the
# same PR becomes the implementation.
_RELATES_ISSUE_REF_RE = re.compile(
    r"\brelates\s+to\s+#(\d+)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class VerifierLinks:
    """Resolved links for one source issue. Empty strings mean "not recorded yet"."""

    spec_pr: str = ""
    implementation_pr: str = ""
    openspec_change: str = ""
    source_issue: str = ""
    pipeline_run_id: str = ""

    def merged_with(self, other: VerifierLinks) -> VerifierLinks:
        """Return self overlaid by every non-empty field of *other* (other wins)."""
        return VerifierLinks(
            **{
                field: getattr(other, field) or getattr(self, field)
                for field in LINK_FIELDS
            }
        )

    def as_dict(self) -> dict[str, str]:
        return {field: getattr(self, field) for field in LINK_FIELDS}


def _github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
    }


def build_links_block(**fields: str | None) -> str:
    """Render the marker block for the given fields, skipping empty ones.

    Returns an empty string when nothing is worth recording, so callers can
    unconditionally append the result to a comment body.
    """
    unknown = sorted(set(fields) - set(LINK_FIELDS))
    if unknown:
        # A typo'd kwarg would otherwise vanish silently and break the consumer.
        raise ValueError(f"Unknown verifier-link field(s): {', '.join(unknown)}")
    lines = [
        f"{field}: {str(fields[field]).strip()}"
        for field in LINK_FIELDS
        if fields.get(field) and str(fields[field]).strip()
    ]
    if not lines:
        return ""
    body = "\n".join(lines)
    return f"<!-- {BLOCK_MARKER} {BLOCK_VERSION}\n{body}\n-->"


def parse_links_block(text: str | None) -> VerifierLinks:
    """Parse every marker block in *text*, later blocks winning per field."""
    links = VerifierLinks()
    if not text:
        return links
    for match in _BLOCK_RE.finditer(text):
        found: dict[str, str] = {}
        for line in match.group("body").splitlines():
            field = _FIELD_RE.match(line)
            if field and field.group("key") in LINK_FIELDS:
                found[field.group("key")] = field.group("value")
        if found:
            links = links.merged_with(VerifierLinks(**found))
    return links


def parse_links_blocks(texts: list[str | None]) -> VerifierLinks:
    """Merge the marker blocks across an ordered list of texts (issue body, comments).

    Order matters: pass oldest first, so the newest recorded value for each field wins.
    """
    links = VerifierLinks()
    for text in texts:
        links = links.merged_with(parse_links_block(text))
    return links


def resolve_linked_issue(
    token: str,
    repository: str,
    pr_number: int,
    *,
    client: httpx.Client | None = None,
) -> int | None:
    """Return the source issue number a pull request belongs to, or None.

    Marker block in the PR body first (deterministic, written by this module), then
    the `Relates to #N` / `Closes #N` prose backlink as a fallback for PRs opened
    before the block existed.
    """

    def _resolve(http_client: httpx.Client) -> int | None:
        resp = http_client.get(
            f"{API_BASE}/repos/{repository}/pulls/{pr_number}",
            headers=_github_headers(token),
        )
        resp.raise_for_status()
        return linked_issue_from_body(resp.json().get("body") or "")

    if client is not None:
        return _resolve(client)
    with httpx.Client(timeout=30.0) as http_client:
        return _resolve(http_client)


def linked_issue_from_body(body: str) -> int | None:
    """Extract a source issue number from a PR body (marker block, then prose ref)."""
    recorded = parse_links_block(body).source_issue
    if recorded:
        try:
            return int(recorded.lstrip("#"))
        except ValueError:
            pass
    ref = _ISSUE_REF_RE.search(body)
    return int(ref.group(1)) if ref else None


def openspec_change_from_pr(
    token: str,
    repository: str,
    pr_number: int,
    *,
    client: httpx.Client | None = None,
) -> str | None:
    """Return the `openspec/changes/<change>` root a pull request touches, or None.

    Reuses the Spec-to-PR path rules (`changed_spec_paths`) so the change root this
    records is exactly the one Spec-to-PR would dispatch on.
    """

    def _fetch_files(http_client: httpx.Client) -> list[dict]:
        files: list[dict] = []
        page = 1
        while page <= 10:  # 1000 files is far beyond any spec-delta PR
            resp = http_client.get(
                f"{API_BASE}/repos/{repository}/pulls/{pr_number}/files",
                headers=_github_headers(token),
                params={"per_page": 100, "page": page},
            )
            resp.raise_for_status()
            batch = resp.json()
            if not batch:
                break
            files.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        return files

    if client is not None:
        files = _fetch_files(client)
    else:
        with httpx.Client(timeout=30.0) as http_client:
            files = _fetch_files(http_client)

    return change_root_from_file_list(
        [
            file.get("filename", "")
            for file in files
            if file.get("status") in SPEC_FOLDER_FILE_STATUSES
        ]
    )


def change_root_from_file_list(filenames: list[str]) -> str | None:
    """Return the single `openspec/changes/<change>` root covered by *filenames*.

    None when the list touches no OpenSpec change, or more than one — an ambiguous
    multi-change PR is not something the verifier can be pointed at, and guessing
    would silently verify the wrong change.
    """
    roots: set[str] = set()
    for filename in filenames:
        for pattern in (
            OPENSPEC_CHANGE_ARTIFACT_AT_CHANGE_ROOT,
            OPENSPEC_CHANGE_ARTIFACT_AT_SPECS_ROOT,
        ):
            match = pattern.match(filename)
            if match:
                archive, change = match.group(1), match.group(2)
                roots.add(_change_root(archive, change))
                break
        else:
            capability = OPENSPEC_CAPABILITY_PATTERN.match(filename)
            if capability:
                archive, change = capability.group(1), capability.group(2)
                roots.add(_change_root(archive, change))

    if len(roots) == 1:
        return roots.pop()
    if len(roots) > 1:
        logger.warning("verifier_links_ambiguous_change", roots=sorted(roots))
    return None


def _change_root(archive: str | None, change: str) -> str:
    prefix = "openspec/changes/"
    if archive:
        prefix += "archive/"
    return f"{prefix}{change}"


def ensure_relates_to_trailer(
    token: str,
    repository: str,
    pr_number: int,
    issue_number: int,
    *,
    links: VerifierLinks | None = None,
    client: httpx.Client | None = None,
) -> bool:
    """Patch a PR body so it carries a `Relates to #N` trailer and a marker block.

    The spec agent is *asked* to include the backlink but nothing enforces it, so
    Spec-to-PR later has no reliable way home to the issue. Writing it here makes the
    backlink independent of model behaviour. Also rewrites GitHub closing keywords
    (`Closes`/`Fixes`/`Resolves`) for that issue so merging the spec PR cannot
    auto-close it — unless *links* records this same PR as the implementation PR,
    in which case merging it is exactly what should close the issue.
    Returns True when the body was updated or the issue was closed.
    Never raises — a failed patch degrades the link chain, it should not fail the run.
    """

    def _patch(http_client: httpx.Client) -> bool:
        resp = http_client.get(
            f"{API_BASE}/repos/{repository}/pulls/{pr_number}",
            headers=_github_headers(token),
        )
        resp.raise_for_status()
        pull_request = resp.json()
        original = pull_request.get("body") or ""
        merged = bool(pull_request.get("merged"))
        implemented = links is not None and _is_pull_request_url(
            links.implementation_pr, repository, pr_number
        )
        body = (
            original
            if implemented
            else _without_closing_keywords(original, issue_number)
        )

        additions: list[str] = []
        if implemented:
            # Spec-to-PR upgrades the existing backlink in place so the body does
            # not keep a stale `Relates to #N` next to a newly appended `Closes #N`.
            body, upgraded = _upgrade_relates_to_closes(body, issue_number)
            if not upgraded and not _closes_issue(body, issue_number):
                additions.append(CLOSES_TEMPLATE.format(issue_number=issue_number))
        elif not _references_issue(body, issue_number):
            additions.append(RELATES_TO_TEMPLATE.format(issue_number=issue_number))

        if BLOCK_MARKER not in body:
            additions.append(
                build_links_block(
                    source_issue=str(issue_number),
                    openspec_change=links.openspec_change if links else "",
                )
            )

        updated = bool(additions) or body != original
        if updated:
            new_body = (
                "\n\n".join([body.rstrip(), *additions]).lstrip() if additions else body
            )
            patch_resp = http_client.patch(
                f"{API_BASE}/repos/{repository}/pulls/{pr_number}",
                headers=_github_headers(token),
                json={"body": new_body},
            )
            patch_resp.raise_for_status()

        # GitHub resolves closing keywords only while the PR is open, so `Closes #N`
        # written at or after the merge auto-closes nothing. Spec-to-PR records the
        # implementation after its agent turn, which can land after a fast merge —
        # close the issue directly rather than leave it open forever.
        if implemented and merged:
            return _close_issue(http_client, token, repository, issue_number) or updated
        return updated

    try:
        if client is not None:
            return _patch(client)
        with httpx.Client(timeout=30.0) as http_client:
            return _patch(http_client)
    except Exception as exc:  # noqa: BLE001 — advisory backlink, never fail the run
        logger.warning(
            "verifier_links_pr_body_patch_failed",
            repository=repository,
            pr=pr_number,
            error=str(exc)[:200],
        )
        return False


def _close_issue(
    http_client: httpx.Client, token: str, repository: str, issue_number: int
) -> bool:
    """Close *issue_number* as completed. Returns True when this call closed it."""
    resp = http_client.get(
        f"{API_BASE}/repos/{repository}/issues/{issue_number}",
        headers=_github_headers(token),
    )
    resp.raise_for_status()
    if resp.json().get("state") == "closed":
        return False
    patch_resp = http_client.patch(
        f"{API_BASE}/repos/{repository}/issues/{issue_number}",
        headers=_github_headers(token),
        json={"state": "closed", "state_reason": "completed"},
    )
    patch_resp.raise_for_status()
    logger.info(
        "verifier_links_closed_issue_after_merge",
        repository=repository,
        issue=issue_number,
    )
    return True


def _is_pull_request_url(url: str, repository: str, pr_number: int) -> bool:
    """True when *url* points at pull request *pr_number* of *repository*."""
    suffix = f"/{repository.strip('/').lower()}/pull/{pr_number}"
    return url.strip().rstrip("/").lower().endswith(suffix)


def _closes_issue(body: str, issue_number: int) -> bool:
    """True when *body* already carries a closing keyword for *issue_number*."""
    return any(
        int(next(group for group in match.groups() if group is not None))
        == issue_number
        for match in _CLOSING_ISSUE_REF_RE.finditer(body)
    )


def _upgrade_relates_to_closes(body: str, issue_number: int) -> tuple[str, bool]:
    """Rewrite `Relates to #N` → `Closes #N`. Returns (body, whether rewritten)."""
    upgraded = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal upgraded
        if int(match.group(1)) != issue_number:
            return match.group(0)
        upgraded = True
        return CLOSES_TEMPLATE.format(issue_number=issue_number)

    return _RELATES_ISSUE_REF_RE.sub(_replace, body), upgraded


def _references_issue(body: str, issue_number: int) -> bool:
    for match in _ISSUE_REF_RE.finditer(body):
        if int(match.group(1)) == issue_number:
            return True
    return False


def _without_closing_keywords(body: str, issue_number: int) -> str:
    """Drop GitHub closing keywords for *issue_number* so a spec-PR merge cannot close it."""
    removed = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal removed
        captured = next(group for group in match.groups() if group is not None)
        if int(captured) != issue_number:
            return match.group(0)
        removed = True
        return ""

    rewritten = _CLOSING_ISSUE_REF_RE.sub(_replace, body)
    if not removed:
        return body
    rewritten = re.sub(r"[ \t]+\n", "\n", rewritten)
    rewritten = re.sub(r"\n{3,}", "\n\n", rewritten)
    return rewritten.strip()
