---
name: daily-bughunt
description: Template runbook for a recurring (e.g. weekday) full bug hunt over your product's critical user journeys — a core "signup to first value" path, order siblings, and rotated product first-actions — on staging and/or production. Use when running a bughunt, walking a critical journey end to end, or writing the ranked C/H/M/L hunt close for your release-review channel. Customize the journeys, environments, channels, and accounts for your organization.
type: workflow
inputs: target environment (staging or production), locale/region under test, device/browser, fresh-or-prepared test account as specified
outputs: hunt close — ranked C/H/M/L, greens, blocked-or-not-run with why, can-release or HOLD recommendation (not a ship call)
best_for: proving a real user can sign up, reach the core value of the product, complete a first meaningful action, and undo/exit cleanly
source: Generic daily bughunt runbook template (customize per organization)
---

# Daily full bughunt user journeys (template)

This skill is a **template**. Replace the example journeys, environments, channels, and accounts
below with your organization's own. Keep the structure: core path first, siblings second, rotated
product paths third, close with a ranked report.

Audience: PMs, developers, and QA reading your release-review channel (e.g. `#release-review`).

If a path cannot be completed, that is the bug. If it completes but a real user would plausibly
fail it, abandon it, or feel it is broken, that is also the bug.

Cosmetic issues only count when a real user would see them.

## Purpose

Prove a real user can:

1. Reach the product, create an account, complete onboarding, and get to the core value (for
   example: set up a workspace, create the first project, or complete a first order).
2. From that state, complete the first meaningful action in each live product area.
3. Reverse or exit cleanly (cancel, undo, export, delete, downgrade — whatever applies).

Do this on the devices and browsers your users actually use.

## Run order

Do not start on secondary product areas if signup or the core path is on fire.

If a step is blocked, log the blocker as the result for that path and continue to the next
reachable path. Do not stall the whole hunt on one blocked step.

Suggested order every run:

1. **Core path (P1–Pn)** on a **real (non-demo) test account**.
2. **Siblings** of the core path (e.g. update, cancel, transfer, export).
3. **Product paths** (rotate; one or two per run, not all of them every time).
4. **Role-specific flows** (e.g. admin, partner, or reviewer accounts) if your product has them.
   Passwords never leave the secure QA environment.

## Core path — signup to first value (example)

This is the path that can break the product as a whole. Define your own steps; the example below
is a typical signup → onboarding → first order flow.

| # | Step | How | Pass |
|---|---|---|---|
| P1 | Land on the right site | `https://your-app.com` (plus any regional variants) | Correct locale shown |
| P2 | Create account | Display name and email | Form accepts; verification email/OTP sent |
| P3 | Verify email / OTP | Enter the code before expiry; resend if needed | Lands in the app, not a dead loop |
| P4 | Password + onboarding | Set password; skip marketing noise | Home/dashboard visible |
| P5 | Extra profile steps only if they gate the core path | Use the sample data the app provides | Core path still reachable, or the gate is documented as the path outcome |
| P6 | Open the core feature | e.g. Checkout / Create first project | Feature loads on a fresh session |
| P7 | Choose a valid option for the region | e.g. a plan available in that region | The choice is shown **before** the user commits |
| P8 | Complete first action | Smallest valid quantity / simplest input | Any third-party handoff is visible (not silent) |
| P9 | Confirm result | Wait for the app to reflect it | Result is visible and understandable; history is correct |

### Usability checkpoints on the core path

Walk these in the same pass. A path that completes but would make a typical first-time user
choose wrong, stall, or give up is still a bug.

- Is the region/plan choice obvious, or a self-classification puzzle?
- Does the OTP screen say where the code went, and what to do if it does not arrive?
- Is "Skip" findable without reading?
- Is the primary call to action the most prominent thing on the home screen?
- Are the outcome and the next step stated before the user commits?
- Is any third-party handoff announced (new window / redirect)? Does Back return cleanly?
- Does the UI update without a hard refresh? Does the user know where the result landed?

For a full usability write-up, use the `usability-review` skill. Do not mix taste into this hunt.

### Timing budgets (example — flag if worse)

- Signup complete: under **30 seconds** of wall time after the OTP is in hand.
- Core action to visible result: under **10 minutes** for instant flows.
- Pages that stay blank, or a tap that produces no visible response, **fail** even if the step
  eventually completes.

## Siblings of the core path (example)

Treat the reverse of the core action (cancel, undo, export) as a sibling of the core
action, not optional.

| Path | Steps | Pass |
|---|---|---|
| Update | Change the thing created in the core path | Change persists and is reflected everywhere |
| Reverse | Cancel / undo a small change | Completes within the promised time; status is clear |
| Move | Transfer between workspaces if supported | Both sides reflect the change; no surprise extra steps |

Usability: is the reverse action as findable as the forward one; are timing and limits
shown before confirm; does the confirmation say what happens next.

## Product paths (rotate)

A feature that is hidden for a region is a path outcome, not a skip — record it as a result.

Rotate across runs. For each product area record: whether it appeared for this region/plan,
first-action result, and whether the entry is labelled in words a new user would scan for.

| Product area | Path | Pass |
|---|---|---|
| Product area A | Entry point → first meaningful action → result | Action completes; state matches elsewhere in the app |
| Product area B | Entry point → configure → run → stop | Runs and stops as expected |
| Mobile app | Install/open → login → state in sync with web → first action | State matches web; SSO works |

## Environments and reporting

Configure these per organization:

- **Environments:** staging (e.g. daily at a fixed time) and production. Keep findings for each
  environment in its own channel (e.g. `#bughunt-staging-DDMM`, `#bughunt-prod-DDMM`).
- **Regions:** rotate the region across runs if your product behaves differently per region.
- **Test accounts:** use a dedicated test-inbox alias per run (e.g.
  `qa+<run>.<yyyymmdd>@example.com`) and a small set of standing prepared accounts. Store secrets
  only in your secret manager — never in chat, docs, hunt write-ups, or this skill.
- **Device/browser:** document the default (e.g. Chrome latest, desktop 1440×900) and any mobile
  device passes.
- **Evidence:** keep original PNG screenshots (no lossy compression).
- Also walk the day's tagged features / bug fixes from your release-review channel.
- Close with ranked **C / H / M / L**, greens, blocked-or-not-run with why, and a recommendation of
  **can-release** or **HOLD**. This is **not a ship call** — the release owner decides.

## Role-specific flows (optional)

If your product has privileged roles (admin, partner, reviewer, support agent), add a short flow
for each: log in as the role, perform the role's core action against a test user, then verify the
result from the test user's side. Use only dedicated test accounts configured in your credential
store; file exact UI copy on failure — do not invent data or balances.

## What is out

- **Demo/sandbox modes** as a substitute for real signup. Demo is extra, not the proof.
- **QA-only identities** — synthetic data a real user would never have. File only what a real
  user on their own device would hit.
- **Taste** — colours, fonts, menu style, "feels dated". Usability findings describe behaviour,
  never preference.
- **Trivial wrong turns** — a brief wrong turn you noticed instantly, recovered from unaided, and
  that would not bother a real user. Only escalate when the task failed, needed help, required a
  third attempt, or you were confidently wrong without realising.
