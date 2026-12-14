---
name: github
description: GitHub clone, branch, push, and pull request workflow. Use when the task involves cloning, branching, pushing, or creating PRs — trigger keywords include "clone", "branch", "push", "repository", "clone_repository", "create_pull_request".
---

## Playwright / TestMu setup — pick the right repo

Clone the repo that matches the product surface (same table as core instruction Section 8):

| Product surface | Repository |
|-----------------|------------|
| **your-app.com web** (public pages and the signed-in app) | `{QUALITY_AUTOMATION_REPO}` |
| **Your Org native mobile app** | `{MOBILE_APP_REPO}` |

For your-app.com work, also load `quality-automation-knowledge`, call
`list_quality_automation_skills` (then `load_quality_automation_skill` for any remaining
mirror pack under `skills/`), and read `knowledge/` from the clone. UI/UX packs
(`ui-standards-audit`, `ui-*`) are already on this agent's SkillToolset.

Call **`clone_repository("https://github.com/<selected-owner/repo>.git")`** first. Do not scaffold
under `/tmp/testmu-*`. Pin `@playwright/test` to exact `1.61.0` in the clone
(`npm install --save-exact @playwright/test@1.61.0`) — no version ranges.

## Finalization — Pushing Changes and Creating Pull Requests

This section applies after all phases are complete (tests pass, Phase 3 healer has confirmed zero failures).
Do NOT re-clone the repository — use the existing clone from Phase 0.

- **Before pushing or creating the PR:**
  - **Local Playwright work:** Run `run_playwright_script` on **every** new/changed spec under
    `playwright/tests/` and require all pass. Do **not** push if any run still has errors, failures, or skipped steps — fix first.
  - **TestMu work** (cloud MCP from the selected clone):
    do **not** invent a local green run as the cloud verdict. Only push/PR after the user answers
    **yes** to the post-run PR ask (`testmu-testing` §6 Playwright PR gate) and cloud
    `testmu_*` runs already passed (or the user explicitly wants a WIP PR). Specs must live
    under `playwright/tests/` in the selected clone before push — never only under `/tmp`.
    Before `push_files`, if `lambdatest.yml` (or `hyperexecute.yaml`) is committed: set `platforms` to **every** device
    the user asked to test (full matrix). Per-device yml is fine while running Automate; do not
    leave a single-device leftover from the last test run in the pushed file.
  - Then remove the following from the repository (using the available file or command tools). Do not commit or include any of them in the PR — they are agent workspace and debugging artifacts only:
    - **specs/** — entire folder (plan, generated.txt, and any other plan/manifest files).
    - **lambdatest.yml** / **hyperexecute.yaml** if it contains credentials (never commit secrets).
    - **TestMu SDK logs:** never push `log/` (default) or any custom `logDir` from
      `lambdatest.yml`. When the repo runs Playwright on TestMu, always add `log/` to
      `.gitignore` (and the custom `logDir` if set) if missing, then delete any existing log
      folder before push.
    - **All debugging and test-output files:** e.g. `test-results/`, `playwright-report/`, `blob-report/`, `playwright/test-results/`, `playwright/playwright-report/`, and any trace or screenshot artifacts produced by Playwright runs. Delete these directories/files if they exist so the PR does not contain test results, reports, or traces.
  - **Safe cleanup:** delete each directory with `rm -r <full-path>` (no `-f`,
    no `--recursive` / `--force` / `-rf` / `-fr` — those flags are blocked by
    command security). Never wildcards. One absolute path per call.
- Call `push_files` with the existing `repo_path` from Phase 0, `branch`, and a descriptive commit message to stage, commit, and push all changes to the feature branch on origin (the upstream repository)
- Call `create_branch(repo_path, "feat/…")` **without** hardcoding `from_branch="master"` —
  omit `from_branch` so the tool auto-detects the remote default (`main` / `master` / other).
- Call `create_pull_request` with `repository` set to the **same selected** `owner/repo` you cloned,
  `base` set to that same detected default branch (usually `main` — **not** a blind `master`),
  `head="branch-name"`, and a meaningful title and body
- Always report the resulting PR URL to the user — the task is not complete until the PR is created
