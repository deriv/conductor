---
name: bughunt-pickup-list
description: >-
  Turn a bughunt Slack channel into a grouped "pickup list" by priority and theme.
  Use when a user in a channel whose name contains `bughunt` asks to summarize,
  triage, or produce a pickup / triage table of what should be worked on. Produces
  a Slack-formatted output sectioned by CRITICAL / HIGH / MEDIUM / LOW, with a
  Task + Owner table per theme sub-group.
---

# Bughunt Pickup List

Digest every message in a `bughunt` channel and emit a sectioned pickup list
telling the team what to pick up and who owns it. Trigger this whenever the
current channel name contains `bughunt` **and** the user asks to summarize /
triage / "give me a pickup list".

## Output format

Reply with **only** the formatted output below. No lead-in prose, no "Key
takeaways", no dump-file path, no closing remarks.

```
BUGHUNT <DATE> — PICKUP LIST + OWNERS
Everything below is sourced only from this channel. Grouped by priority. Items with no name attached still need an owner assigned. Items marked (duplicate) already had a GitHub issue filed — the GitHub column links to it and no new issue was created.

🔴 CRITICAL — <short plain-English descriptor of the dominant theme in this group>
<Theme sub-group label>
| Task | Slack Channel | Message Link | Owner | Status | GitHub | Reporter |
|------|---------------|--------------|-------|--------|--------|----------|
| [one concise task sentence](slack://channel?team=…) | <#CHANNEL_ID> | [link](<slack deep link>) | <@UID> | In Progress | [#123](url) | <@UID> |
| [one concise task sentence](slack://channel?team=…) | <#CHANNEL_ID> | [link](<slack deep link>) | ❌ Unassigned | To-do | [#456](url) | <@UID> |

🟠 HIGH — <short descriptor>
<Theme sub-group label>
| Task | Slack Channel | Message Link | Owner | Status | GitHub | Reporter |
|------|---------------|--------------|-------|--------|--------|----------|
| [one concise task sentence](slack://channel?team=…) | <#CHANNEL_ID> | [link](<slack deep link>) | <@UID> | To-do | [#789](url) | <@UID> |
| [one concise task sentence](slack://channel?team=…) | <#CHANNEL_ID> | [link](<slack deep link>) | ❌ Unassigned | To-do | — | <@UID> |

🟡 MEDIUM — <short descriptor>
<Theme sub-group label>
| Task | Slack Channel | Message Link | Owner | Status | GitHub | Reporter |
|------|---------------|--------------|-------|--------|--------|----------|
| [one concise task sentence](slack://channel?team=…) | <#CHANNEL_ID> | [link](<slack deep link>) | <@UID> | To-do | [#012](url) | <@UID> |
| [one concise task sentence](slack://channel?team=…) | <#CHANNEL_ID> | [link](<slack deep link>) | ❌ Unassigned | To-do | — | <@UID> |

🟢 LOW — <short descriptor>
<Theme sub-group label>
| Task | Slack Channel | Message Link | Owner | Status | GitHub | Reporter |
|------|---------------|--------------|-------|--------|--------|----------|
| [one concise task sentence](slack://channel?team=…) | <#CHANNEL_ID> | [link](<slack deep link>) | <@UID> | To-do | [#345](url) | <@UID> |
| [one concise task sentence](slack://channel?team=…) | <#CHANNEL_ID> | [link](<slack deep link>) | ❌ Unassigned | To-do | — | <@UID> |
```

Omit any section that has no tasks. A section may contain multiple sub-groups if
the bugs span more than one theme. If a bugs was said to be wrongly raised/retracted, do not include it in the pickup list.

## Priority → section mapping

Uses the rubric from [bughunt-bug-classification](../bughunt-bug-classification/SKILL.md):

| Priority | Section |
|----------|---------|
| P0 — critical journey fully blocked, no workaround | **CRITICAL** |
| P1 — critical journey degraded / subset of users, or important non-critical feature completely broken | **HIGH** |
| P2 — non-critical broken, or critical with minor impact / easy workaround (default) | **MEDIUM** |
| P3 — cosmetic, copy, polish | **LOW** |

## Column rules

Source every column from the issue rows `extract_bughunt_issues` returned /
staged for this transcript (see Workflow below) — each row is an `Issue` plus
`filing_status` / `gh_issue_number` / `gh_issue_url` / `related_issue_number`
added by the filing step. There is no separate Supabase task lookup for this
skill; `list_bughunt_tasks` is a read-only legacy archive of older runs, not
where these fields come from.

- **Task** — one concise sentence from `bug_name`, linked to the original
  Slack message as `[<task sentence>](<source.deep_link>)` — the native
  `slack://` deep link, since this table is posted back into Slack itself
  (falls back to the https `source.permalink` if `deep_link` is empty).
  Neither link is PII — safe to include. **The link is REQUIRED, not
  best-effort**: `source.permalink` is populated by `fetch_channel_dump` on
  essentially every message, so every extracted issue should have one. If
  both `deep_link` and `permalink` are empty and `source.sender` does NOT say
  "created manually" (i.e. it really came from a Slack message), re-run
  `fetch_channel_dump` and re-extract before rendering the table — the empty
  link almost always means the workspace URL lookup failed transiently on
  that dump. Only fall back to plain text (no link) when `source.sender` says
  "created manually" — there is genuinely no Slack message to link to.
  When `filing_status` is `"already_filed"` (an exact source match against an
  existing GitHub issue — no new issue was created for it), append
  ` (duplicate)` to the task text.
- **Slack Channel** — Slack's native channel-link syntax `<#CHANNEL_ID>` (e.g.
  `<#C0000000055>`), which renders as a clickable channel mention. Use the
  `channel_id` this pickup list was generated for. Never use a raw URL or a
  plain `#channel-name` here — those do not render as clickable channel links.
- **Message Link** — a markdown link to the originating message's permalink,
  e.g. `[link](<source.permalink>)`. This is distinct from the Task cell link
  (which is the native `slack://` deep link) and gives readers an https link to
  jump straight to the evidence for that row.
- **Owner** — `<@UID>` tag using `assignee_slack_id` when set (renders as a real
  Slack @-mention). Fall back to the display name from `assigned_to` /
  `suggested_assignee`. Write `❌ Unassigned` when nobody owns it.
- **Status** — the issue's own `status` field as extracted from the transcript,
  shown as `To-do` / `In Progress` / `Released` / `Done` / `Blocked` /
  `Won't Fix`. Never infer it from the GitHub issue's open/closed state.
- **GitHub** — markdown link `[#<gh_issue_number>](<gh_issue_url>)`. This is
  set on every row that was filed (new) or matched an existing issue
  (`(duplicate)`) — write `—` only if `filing_status` is `"failed"` or
  `gh_issue_number` is absent. Every non-duplicate issue is filed regardless
  of confidence, so a low-confidence bug is never a reason for `—`. If
  `related_issue_number` is set (an advisory possible-match, not skipped —
  the bug still got its own new issue), you may note "possibly related to
  #<related_issue_number>" alongside the link, but do not mark it `(duplicate)`.
- **Reporter** — `<@UID>` tag extracted from the `<@UID>` token in
  `source.sender`. Fall back to the display name if no UID is present. Never
  expose an email.

## Section heading descriptor

The text after `CRITICAL —` / `HIGH —` / `MEDIUM —` / `LOW —` is a short,
plain-English phrase summarising the dominant theme in that group (e.g.
"checkout / order blockers", "signup usability + verification
gating"). Generate it from the bugs — do not use a hardcoded label.

## Workflow

```
- [ ] 1. fetch_channel_dump  (omit `channel` for "this channel"; days=0)
- [ ] 2. extract_bughunt_issues(transcript_id)  — only if not already run this turn
- [ ] 3. Group issues by priority → CRITICAL / HIGH / MEDIUM / LOW
- [ ] 4. Within each section, sub-group by bug_domain / category
- [ ] 5. Render and reply with the output above — nothing else
```

1. **Dump** — call `fetch_channel_dump` with `channel` omitted and `days=0`.
   If `done` is false, call it again with `next_cursor` until it is true.
2. **Extract** — if extraction has not already happened earlier in this
   conversation, call `extract_bughunt_issues(transcript_id=<id>)` exactly
   once; it chunks, deduplicates, and files to GitHub in one call and returns
   the issue rows plus filing counts. If it already ran earlier in this
   conversation, do not re-run it — use `read_bughunt_issues(transcript_id)`
   to page through the already-staged rows instead.
3. **Group** — apply the priority→section mapping above; within each section
   sub-group by `bug_domain` / `category`.
4. **Render** the sectioned output and reply with it only. GitHub issue
   numbers/URLs, filing status, and duplicate/related flags all come from the
   issue rows themselves (see Column rules) — never re-derive or guess them.

## PII

The dump carries Slack user-ids **and emails**. Never expose an email anywhere.
`<@UID>` tags are allowed in the Slack pickup table for both the Owner and
Reporter columns — they render as proper Slack @-mentions. Never put a raw
email or `<@UID>` anywhere outside these two table columns.
