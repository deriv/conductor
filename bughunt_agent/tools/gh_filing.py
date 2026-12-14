"""GitHub-first filing for extracted bughunt issues."""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from typing import Any

from discovery_agent.tools.github import (
    _list_issues_via_repo_list,
)
from discovery_agent.tools.github import (
    create_github_issue as _create_github_issue,
)
from src.logging import get_logger
from src.utils import github_app_auth

from ..schemas.issue import Issue

logger = get_logger(__name__)

_REPOSITORY_RE = re.compile(
    r"^(?P<owner>[A-Za-z0-9_.-]{1,100})/(?P<repo>[A-Za-z0-9_.-]{1,100})$"
)
_MESSAGE_TS_RE = re.compile(r"(?:Message TS:\*{0,2}\s*|at\s+)`(?P<ts>\d+\.\d+)`")
# Durable per-source label so exact dedup survives issue-body edits.
_SOURCE_TS_LABEL_PREFIX = "slack-ts:"
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_LABEL_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "at",
        "for",
        "from",
        "in",
        "is",
        "not",
        "of",
        "on",
        "the",
        "to",
        "with",
    }
)


@dataclass(frozen=True)
class TitleIndexEntry:
    """One open GitHub issue indexed for title similarity."""

    number: int
    title: str
    tokens: frozenset[str]


@dataclass
class ExistingIssueIndex:
    """Cached GitHub issue indexes for one extraction run."""

    message_ts_to_issue: dict[str, int] = field(default_factory=dict)
    open_titles: list[TitleIndexEntry] = field(default_factory=list)


@dataclass(frozen=True)
class DuplicateCheck:
    """Result of the deterministic-first two-pass duplicate check."""

    existing_issue_number: int | None = None
    title_duplicate: tuple[int, str] | None = None
    related_issue: tuple[int, str] | None = None

    @property
    def should_skip(self) -> bool:
        return (
            self.existing_issue_number is not None or self.title_duplicate is not None
        )


def _repository_parts(repository: str) -> tuple[str, str]:
    match = _REPOSITORY_RE.fullmatch((repository or "").strip())
    if match is None:
        raise ValueError("repository must use the 'owner/repo' format.")
    return match.group("owner"), match.group("repo")


def _redact_email(value: str | None) -> str:
    return _EMAIL_RE.sub("[redacted email]", value or "")


def _markdown_text(value: str | None) -> str:
    """Return redacted text safe to place in GitHub-flavoured Markdown."""
    return html.escape(_redact_email(value), quote=False)


def _sender_display_name(sender: str) -> str:
    display_name = sender.split("(", 1)[0].strip()
    return _markdown_text(display_name or "Unknown reporter")


def _label_value(value: str | None, *, fallback: str = "unknown") -> str:
    redacted = _redact_email(value).strip().lower()
    normalized = _LABEL_UNSAFE_RE.sub("-", redacted).strip("-._")
    return (normalized or fallback)[:50]


def labels_from_issue(issue: Issue, channel_name: str) -> list[str]:
    """Build standard labels exclusively from validated Issue fields."""
    channel_label = _label_value(channel_name or issue.labels, fallback="bughunt")
    labels = [
        "bug",
        channel_label,
        f"priority:{issue.priority}",
        f"domain:{_label_value(issue.bug_domain)}",
        f"product:{_label_value(issue.product)}",
        f"category:{_label_value(issue.category)}",
        f"status:{_label_value(issue.status)}",
    ]
    message_ts = _label_value(issue.source.message_ts, fallback="").strip()
    if message_ts:
        labels.append(f"{_SOURCE_TS_LABEL_PREFIX}{message_ts}")
    return labels


def build_issue_body(
    issue: Issue,
    channel_name: str,
    related_issue: tuple[int, str] | None = None,
) -> str:
    """Render the code-owned GitHub body with source evidence and metadata."""
    source = issue.source
    permalink = source.permalink.strip()
    source_link = (
        f"[{_markdown_text(source.timestamp)}]({permalink})"
        if permalink.startswith("https://")
        else _markdown_text(source.timestamp)
    )
    lines = [
        "## Description",
        _markdown_text(issue.description),
        "",
        "## Source",
        f"- **Reported by:** {_sender_display_name(source.sender)}",
        f"- **Slack thread:** {source_link}",
        f"- **Message TS:** `{source.message_ts}`",
        f"- **Channel:** #{_label_value(channel_name or issue.labels, fallback='bughunt')}",
        "",
        "## Details",
        f"- **Status:** {issue.status}",
        f"- **Priority:** {issue.priority}",
        f"- **Domain:** {issue.bug_domain}",
        f"- **Product:** {_markdown_text(issue.product)}",
        f"- **Category:** {_markdown_text(issue.category)}",
    ]
    if issue.suggested_assignee:
        lines.append(f"- **Assigned to:** {_markdown_text(issue.suggested_assignee)}")
    if related_issue is not None:
        number, title = related_issue
        lines.extend(
            [
                "",
                "## Related",
                f"⚠️ Possibly related to #{int(number)}: {_markdown_text(title)}",
            ]
        )
    return _redact_email("\n".join(lines)).strip()


def _stem(token: str) -> str:
    # ponytail: intentionally naive English stemming for advisory-only matching;
    # upgrade to a language-aware stemmer if false flags become operational noise.
    for suffix in ("ingly", "edly", "ing", "ed", "es", "s"):
        if len(token) - len(suffix) >= 3 and token.endswith(suffix):
            return token[: -len(suffix)]
    return token


def title_tokens(title: str) -> frozenset[str]:
    """Normalize a title into tokens for local overlap matching."""
    return frozenset(
        _stem(token)
        for token in _TOKEN_RE.findall((title or "").lower())
        if token not in _STOPWORDS
    )


def overlap_coefficient(left: frozenset[str], right: frozenset[str]) -> float:
    """Return |A∩B| / min(|A|, |B|), or zero for an empty title."""
    if not left or not right:
        return 0.0
    return len(left & right) / min(len(left), len(right))


def _load_issue_rows(
    owner: str, repo: str, *, state: str, limit: int
) -> list[dict[str, Any]]:
    token = github_app_auth.installation_token(owner)
    rows = _list_issues_via_repo_list(
        owner,
        repo,
        state=state,
        limit=limit,
        labels=None,
        search=None,
        token=token,
    )
    if isinstance(rows, str):
        raise RuntimeError(rows)
    return rows


def load_existing_issues(repository: str) -> ExistingIssueIndex:
    """Load all-state source ids and open-title candidates in two batch calls."""
    owner, repo = _repository_parts(repository)
    all_state_rows = _load_issue_rows(owner, repo, state="all", limit=1_000)
    open_rows = _load_issue_rows(owner, repo, state="open", limit=500)

    index = ExistingIssueIndex()
    for row in all_state_rows:
        number = row.get("number")
        if not isinstance(number, int):
            continue
        for match in _MESSAGE_TS_RE.finditer(row.get("body") or ""):
            index.message_ts_to_issue.setdefault(match.group("ts"), number)
        for match in _source_ts_labels(row):
            index.message_ts_to_issue.setdefault(match, number)

    for row in open_rows:
        number = row.get("number")
        title = row.get("title")
        if not isinstance(number, int) or not isinstance(title, str):
            continue
        index.open_titles.append(
            TitleIndexEntry(number=number, title=title, tokens=title_tokens(title))
        )
    return index


def _source_ts_labels(row: dict[str, Any]) -> list[str]:
    """Extract ``slack-ts:`` source timestamps from a GitHub issue row's labels."""
    timestamps: list[str] = []
    for label in row.get("labels") or []:
        name = label.get("name") if isinstance(label, dict) else label
        if isinstance(name, str) and name.startswith(_SOURCE_TS_LABEL_PREFIX):
            ts = name[len(_SOURCE_TS_LABEL_PREFIX) :].strip()
            if ts:
                timestamps.append(ts)
    return timestamps


def check_duplicate(
    issue: Issue,
    index: ExistingIssueIndex,
    *,
    related_threshold: float = 0.5,
    skip_threshold: float = 0.8,
) -> DuplicateCheck:
    """Skip exact/near-exact duplicates and flag the closest similar open title.

    Exact ``source.message_ts`` matches (body marker or ``slack-ts:`` label)
    and open titles at or above ``skip_threshold`` are skipped; open titles at
    or above ``related_threshold`` are filed with a "possibly related" note.
    """
    existing_number = index.message_ts_to_issue.get(issue.source.message_ts)
    if existing_number is not None:
        return DuplicateCheck(existing_issue_number=existing_number)

    tokens = title_tokens(issue.bug_name)
    best_entry: TitleIndexEntry | None = None
    best_score = 0.0
    for entry in index.open_titles:
        score = overlap_coefficient(tokens, entry.tokens)
        if score > best_score:
            best_entry = entry
            best_score = score
    if best_entry is None:
        return DuplicateCheck()
    if best_score >= skip_threshold:
        return DuplicateCheck(title_duplicate=(best_entry.number, best_entry.title))
    if best_score >= related_threshold:
        return DuplicateCheck(related_issue=(best_entry.number, best_entry.title))
    return DuplicateCheck()


def file_bug_to_github(
    issue: Issue,
    channel_name: str,
    repo: str,
    related_issue: tuple[int, str] | None = None,
) -> dict[str, Any]:
    """Create one GitHub issue and return its durable identity."""
    owner, repository = _repository_parts(repo)
    title = _redact_email(f"[{issue.priority}] {issue.bug_name}").strip()
    result = _create_github_issue(
        owner=owner,
        repo=repository,
        title=title,
        body=build_issue_body(issue, channel_name, related_issue),
        labels=labels_from_issue(issue, channel_name),
        assignees=None,
    )
    try:
        data = json.loads(result)
    except (json.JSONDecodeError, TypeError):
        logger.warning("bughunt_gh_filing_failed", title=title, error=str(result)[:300])
        return {"filed": False, "error": str(result)}
    if not isinstance(data, dict) or not data.get("html_url"):
        logger.warning("bughunt_gh_filing_failed", title=title, error=str(result)[:300])
        return {"filed": False, "error": str(result)}
    return {
        "filed": True,
        "issue_number": data.get("issue_number"),
        "html_url": data["html_url"],
        "repository": data.get("repository") or repo,
    }
