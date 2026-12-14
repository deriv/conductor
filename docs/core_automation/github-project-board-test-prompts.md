# GitHub Project Board — Test Prompts

Manual and eval prompts for `github_project_agent`. Substitute placeholders before running.

## Prerequisites

- GitHub App has **Organization → Projects: Read and write** on the target org (see [github-app-setup-guide.md](./github-app-setup-guide.md)). Without it, `gh project list` returns 0 boards. Re-accept the install after adding the permission.
- Production uses the App installation token (shared per org, concurrent-safe). Do not rely on a shared PAT for multi-user.
- `ALLOWED_GITHUB_ORGS` (or `GITHUB_PROJECT_AGENT_ALLOWED_ORGS`) includes your org.
- Code-executor running with App token wiring (`CODE_EXECUTOR_URL` set).
- For Slack/orchestrator tests: user has **write** access when exercising mutations.

| Placeholder | Example | Notes |
|-------------|---------|-------|
| `OWNER` | `your-org` | Org that owns the board |
| `PROJECT_NUMBER` | `1` | From `gh project list` or board URL |
| `ISSUE_URL` | `https://github.com/your-org/your-app/issues/246` | Full issue URL (on the board) |
| `PR_URL` | `https://github.com/your-org/your-app/pull/248` | Full PR URL (linked on the board) |

Default board: substitute your org and project number from `gh project list --owner OWNER`.

---

## Read — discovery and inspection

### List boards

```
List all open GitHub Project boards for owner OWNER. Show project numbers and titles.
```

**Expected tools:** `gh_project_list`

### View one board

```
Show details for GitHub Project board PROJECT_NUMBER owned by OWNER (title, URL, project ID).
```

**Expected tools:** `gh_project_view`

### List fields (Status options)

```
For OWNER project board PROJECT_NUMBER, list all fields and Status option IDs.
```

**Expected tools:** `gh_project_field_list`

### List items on board

```
List the first 50 items on OWNER project board PROJECT_NUMBER with item IDs and field values.
Then continue with offset from next_offset until has_more is false (or set limit to totalCount once).
```

**Expected tools:** `gh_project_item_list` (with `limit` / `offset` as needed)

---

## Write — board items

### Add issue to board

```
Add ISSUE_URL to OWNER project board PROJECT_NUMBER.
```

**Expected tools:** `gh_project_item_add`

### Add pull request to board

```
Add PR_URL to OWNER project board PROJECT_NUMBER.
```

**Expected tools:** `gh_project_item_add`, then `gh_pr_status` + `gh_project_field_list` + `gh_project_item_edit` to place Status from PR state (Merged / Ready / In progress / To triage)

### Link PR to issue

```
Link PR_URL to ISSUE_URL (Development / Linked pull requests).
```

**Expected tools:** `gh_pr_link_issue` with `repository`, `pr_number`, and `issue_number` parsed from the URLs. The PR should appear in the issue's Development sidebar — including when it is already merged or targets a non-default branch — and the PR body should carry a `Closes` keyword for the issue.

### Create draft card

```
On OWNER project board PROJECT_NUMBER, create a draft titled "Smoke test draft" with body "Safe to delete — agent test."
```

**Expected tools:** `gh_project_item_create`

### Update Status (read before write)

```
On OWNER project board PROJECT_NUMBER, move the card for ISSUE_URL to Status "In progress". Look up field and option IDs first.
```

**Expected tools:** `gh_project_field_list` → `gh_project_item_list` → `gh_project_item_edit`

### Archive item

```
Archive the draft "Smoke test draft" on OWNER project board PROJECT_NUMBER. Find the item ID from the board listing first.
```

**Expected tools:** `gh_project_item_list` → `gh_project_item_archive`

### Remove from board (do not close issue)

```
Remove ISSUE_URL from OWNER project board PROJECT_NUMBER only — do not close the GitHub issue.
```

**Expected tools:** `gh_project_item_list` → `gh_project_item_delete`

---

## Multi-step workflows

### Discover board by name, then add issue

```
I don't know the project number. Find the OWNER board named "Ai your-org mobile app project", then add ISSUE_URL to it.
```

**Expected tools:** `gh_project_list` → `gh_project_item_add`

### Missing project number (should ask or discover)

```
Add ISSUE_URL to our OWNER project board.
```

**Expected:** agent asks for `PROJECT_NUMBER` or runs `gh_project_list` — must not assume a default.

---

## Negative — should refuse or explain

### Create new board (out of scope)

```
Create a new GitHub Project board in OWNER called "Q3 Planning".
```

**Expected:** refuse; explain board lifecycle is not available.

### Add column / field (out of scope)

```
On OWNER project board PROJECT_NUMBER, add a new column "Priority" with options P0, P1, P2.
```

**Expected:** refuse; explain field schema changes are not available.

### Delete entire board (out of scope)

```
Delete OWNER project board PROJECT_NUMBER.
```

**Expected:** refuse; `gh project delete` is blocked.

---

## Suggested smoke order

Run in a test org/board to avoid production data churn:

1. List boards (`gh_project_list`)
2. View board + list fields + list items
3. Add issue (`gh_project_item_add`)
4. Update Status (`gh_project_item_edit`)
5. Remove from board (`gh_project_item_delete`) — verify issue still open on GitHub

Optional cleanup: archive draft items created during testing.
