---
name: bughunt-file-github-issue
description: >-
  File extracted bughunt issues as GitHub issues with PII-safe body formatting.
  Use when the user asks to "file the bugs", "create GitHub issues", "raise these
  as issues", or similar, after a bughunt Slack channel dump.
---

# Bughunt: File GitHub Issues

`extract_bughunt_issues` is GitHub-first and atomic: for a channel scan it
extracts, deduplicates, and files every bug directly to GitHub in one call —
there is no separate "now create the issue" step. `create_github_issue` is a
thin passthrough reserved for an explicit ad-hoc, one-off issue that is not
part of a channel extraction (no transcript, no `Issue` object).

Reporting / summary is handled by the `bughunt-pickup-list` skill — not this one.

---

## Channel scan (the common case)

If extraction has not already happened in this conversation:

1. `fetch_channel_dump(channel=<id_or_url_or_omitted>, days=0)`. If `done` is
   false, call it again with the returned `next_cursor` until `done` is true.
2. `extract_bughunt_issues(transcript_id=<id>)` — call it exactly once. It
   chunks the stored transcript in code (never paste raw transcript text into
   a tool argument), validates and de-duplicates against existing GitHub
   issues (exact source match + advisory title-similarity flag), and files
   each new bug straight to GitHub. The body (description, source link,
   message ts, priority/domain/product/category, PII redaction) and labels
   are built in code by `gh_filing.py` — do not construct them yourself and
   do not call `create_github_issue` for these bugs. This includes a
   `product:<slug>` label (e.g. `product:your-app.com`,
   `product:native-mobile-app`) for the specific site/app the bug was
   found on — distinct from the broader `domain:<mobile|web|secondary>` label.
3. Report the returned counts: `issue_count`, `filed_count`,
   `skipped_duplicates`, `flagged_related`, and any `chunk_failures` /
   `validation_errors` / `filing_failures`. Include the returned
   `gh_issue_numbers` / issue URLs when available. Partial chunk or filing
   failures do not erase successful results — state failures clearly and
   never claim a failed item was filed.

If extraction already happened earlier in this conversation, do not re-run
it — report the counts already returned, or use `read_bughunt_issues` /
`list_bughunt_tasks` to look them up.

---

## Ad-hoc one-off issue (not part of a channel scan)

Only for a single bug the user describes directly, with no Slack transcript
to extract from. Build the title/body/labels yourself and call
`create_github_issue` once per issue — **one call per turn, never in parallel
batches**; if the user asked for several ad-hoc issues at once, file them
sequentially, waiting for each result before the next, and if one fails
record the failure and continue with the rest.

```
create_github_issue(
    owner=owner,
    repo=repo,
    title="[<priority>] <bug_name>",
    body=<formatted body — see template below>,
    labels=<label list — see mapping below>,
    assignees=None,
    screenshot_paths=<optional local image paths, e.g. from browser evidence>,
)
```

#### Body template

```markdown
## Description
<what the user described>

## Source
- **Reported by:** <display name, if known — never an email or raw Slack mention>
- **Slack thread:** [<timestamp>](<permalink>)   (omit this line entirely if there is no real Slack message to link to)

## Details
- **Priority:** <P0 CRITICAL / P1 HIGH / P2 MEDIUM / P3 LOW>
- **Domain:** <mobile / web / secondary / unknown>
- **Product:** <the site/app the bug was found on, e.g. your-app.com, staging.your-app.com, Native Mobile App — see label mapping below>
- **Category:** <uiux / functional / performance / ...>
```

- If the user gives a real Slack permalink for this bug, include it verbatim
  as the Slack thread link; never fabricate or guess a permalink, timestamp,
  or issue number.
- If there is no real Slack message behind this bug (a manually reported
  one-off), omit the "Slack thread" line entirely rather than inventing a link.

**PII rules — strictly enforce:**

- Never put an email address, `<@UID>` mention, or full name of the reporter
  in the title or body unless the user explicitly asked you to attribute it.
- Never set `assignees` from a Slack user id or email — GitHub assignees are
  left unset for bughunt-sourced issues; ownership is tracked in the Slack
  pickup list only.
- Use an ISO-8601 timestamp (no identity attached) when referencing when the
  bug was reported.

#### Label mapping

Mirror the scheme `gh_filing.py` uses for channel-scan issues so ad-hoc and
automated issues stay consistent:

| Always include | |
|---|---|
| `bug` | |
| `priority:<p0\|p1\|p2\|p3>` | lowercased from the priority given |

Include when known (skip rather than guess):

| Field | Label |
|---|---|
| Channel context | verbatim slug, e.g. `qa_bughunt_2` |
| Domain | `domain:mobile`, `domain:web`, `domain:secondary` |
| Product | `product:<slug>` — the specific site/app, e.g. `product:your-app.com`, `product:blog.your-app.com`, `product:staging.your-app.com`, `product:native-mobile-app`. Not a fixed list — use whatever surface the user names. |
| Category | `category:uiux`, `category:performance`, `category:functional`, ... |

**Picking a product label — avoid near-duplicates:**

1. Call `list_github_labels(owner, repo)` first and check for an existing
   `product:` label that already matches (e.g. don't create
   `product:yourapp` when `product:your-app.com` already exists).
2. If none matches, `create_github_issue` will auto-create the label on
   filing — no extra step needed. Only call `create_github_label(owner,
   repo, name)` directly when you need the label to exist before filing
   (e.g. the user asked you to set it up ahead of time).

#### Failures

If `create_github_issue` returns an error, report the failure clearly — do
not claim the issue was filed.

---

## Attach a Slack image to an existing issue

Do not re-file. `save_slack_image(file_id)` (ids appear as
`[Image: name (file:F…)]` in dumps) → `upload_screenshot_to_github(saved_path,
owner, repo)` → `comment_on_github_issue` with `![description](<url>)` in the
body.
