---
name: issue-to-spec-dispatch
description: Dispatch the hub issue-to-spec workflow after filing an app fix issue. Use when auto-fix is enabled and a confirmed bug has an app fix issue in the target application repo — trigger keywords include "auto-fix", "issue-to-spec", "dispatch fix", "trigger_github_workflow", "ai-issue-to-spec-dispatch".
---

## Issue-to-Spec Hub Dispatch

After a confirmed bug has an **app fix issue** filed (see Section 8 / 8a in the core prompt), dispatch the central issue-to-spec workflow so the spec agent can propose an OpenSpec change and, once implemented, open an application fix PR.

### Prerequisites

- App fix issue exists with URL, numbered repro steps, expected/actual behaviour, and environment.
- Tracking issue created in `DISCOVERY_BUG_REPORT_REPO` when it differs from the fix repo (or one issue when repos are the same).
- `DISCOVERY_AUTO_FIX_ENABLED` is `true`. If `false`, do not dispatch — issue filing alone is sufficient.

### App-repo allowlist

- If `DISCOVERY_AUTO_FIX_ALLOWED_REPOS` is **empty** or `(any repo)`: any fix repo is allowed.
- If **non-empty**: the app fix `repository` input must appear in that comma-separated list (case-insensitive). Stop and report to the user if not allowed.

### Workflow to trigger

| Field | Value |
|-------|-------|
| Hub repo | `{DISCOVERY_AUTO_FIX_HUB_REPO}` |
| Workflow file | `ai-issue-to-spec-dispatch.yml` |
| Ref | `qa` |
| Tool | `trigger_github_workflow` |

### Call `trigger_github_workflow`

Use the **app fix issue** only (not the tracking issue):

```
repo = "{DISCOVERY_AUTO_FIX_HUB_REPO}"
workflow_id = "ai-issue-to-spec-dispatch.yml"
ref = "master"
inputs = {
  "repository": "<owner/repo where app fix issue was filed>",
  "issue_number": "<app fix issue number>",
  "github_actor": "{GITHUB_USERNAME}",
  "skip_if_pr_exists": "true"
}
```

Parse `issue_number` from `create_github_issue` JSON output (`issue_number` field) or from the issue URL (`.../issues/<N>`).

### Fire-and-forget

- Do **not** call `wait_for_workflow_completion`. The workflow may run up to 360 minutes.
- Continue exploration, test planning, or Phase 2+ immediately after a successful dispatch.
- Report the dispatch run URL and app fix issue URL to the user.
- Note that the spec agent classifies the issue first — it may propose an OpenSpec change (which spec-to-pr later turns into a PR) or skip it if the issue doesn't qualify. Either way, the eventual PR will appear as a comment on the **app fix issue** when the workflow completes.

### Safety — skip dispatch when

- Bug was not reproduced in the browser with numbered steps.
- Issue is a duplicate of an open issue (use existing issue URL instead).
- Failure is flaky-only or the issue body lacks URL + repro steps.
- App fix issue creation failed.
