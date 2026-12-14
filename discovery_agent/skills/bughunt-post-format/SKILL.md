---
name: bughunt-post-format
description: >-
  Deterministic two-part Slack post format for a filed bug in a bughunt
  channel: screenshot + one-line summary at the channel root, full bug
  record threaded as the reply. Load whenever posting a bug to a
  `#bughunt_*` channel via `slack_send_message`. Not for the kickoff
  message or the end-of-run pickup list — those are single root posts,
  not this two-part format.
---

# Bughunt Slack Post Format

Every filed bug gets exactly **one root post + one thread reply** — never
more, never less. This is the standard; do not improvise a different shape.

| Post | Where | Content |
|------|-------|---------|
| Summary | channel root (visible without opening the thread) | Screenshot + priority + one-line description |
| Detail | thread reply | Full bug record: URL, repro steps, expected/actual, GitHub issue link |

## 1. Root post — screenshot + summary

```
slack_send_message(
    channel_id=<bughunt channel id>,
    text=<summary — template below>,
    file_paths=[<lead screenshot path>, ...],
    files_at_root=True,
)
```

`files_at_root=True` attaches the **first** screenshot directly to this
message as one combined image+caption post, so it's visible in the channel
without anyone opening the thread — do not omit this flag for bug posts, or
the screenshot silently falls back to a threaded reply instead. Any *extra*
screenshots beyond the first upload threaded under this same message
automatically. Capture the returned `ts` — it's the thread root for step 2 —
and the returned `permalink`: the end-of-run pick-up list links back to this
root post from its Slack thread column.

**Summary template** (root text / image caption), 2 lines max:

```
<priority emoji> <Priority> — <short bug title>
<one-line, plain-English description of what's broken>
```

Priority emoji: 🔴 P1-Urgent, 🟠 P2-High, 🟡 P3-Normal, ⚪ P4-Low (standardized
Bug Priority scale — core prompt Section 5).

Example:

```
🔴 P1-Urgent — Checkout button unresponsive on Chrome/Android
Tapping "Checkout" on the order does nothing; no navigation, no error toast.
```

No repro steps, environment, or links here — that belongs in the thread.

## 2. Thread reply — the bug record

Immediately after the root post, reply in its thread with the full record:

```
slack_send_message(
    channel_id=<same channel id>,
    text=<detail — template below>,
    thread_ts=<ts returned from step 1>,
)
```

**Detail template** (thread text) — required fields from the standard bug
record:

```
URL: <page/deep-link>
Device/browser: <device, OS, browser>
Language: <locale>
Auth state: <account type, if authenticated>
Repro steps:
1. ...
2. ...
Expected: <expected behaviour>
Actual: <actual behaviour>
Reproducibility: always | intermittent
GitHub issue: <url>
```

Omit a field entirely when it doesn't apply (e.g. "Language" for a
locale-agnostic bug) rather than filling it with an empty placeholder. Add a
`Console/network:` line only when there's a relevant excerpt.

## Sequence per bug

1. File the GitHub issue first (core prompt Section 5 gate) — the thread
   reply needs the issue URL.
2. Root post: step 1 above (`files_at_root=True`).
3. Thread reply: step 2 above (`thread_ts=<root ts>`).

## No screenshot available

If a bug genuinely has no screenshot (e.g. a semantic-only `dump_ui`
finding), post the root summary as plain text —
`slack_send_message(channel_id, summary_text)`, omitting `file_paths` /
`files_at_root` — and note `no screenshot` in the thread detail. Still
capture the returned `ts` / `permalink` for the pick-up list.

## Does not apply to

- **Kickoff message** (Website / Testing type / Scope) — plain root post,
  no thread.
- **End-of-run pickup list** — a single table posted as the final root
  message, one row per bug (Priority / Task / GitHub / Slack thread). See
  `bughunt-pickup-list` skill (read-side, different channel-digest shape).
