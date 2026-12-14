---
name: credentials
description: Resolves test-account credentials for authenticated flows (login, checkout, cancel, transfer, partner portals, secondary mobile app). Supports generic roles (Client, dedicated Test Client, Partner, Secondary-app Client, Secondary-app initiator). Prefers user-supplied values, then the persistent credential store, then self-registration through the application's sign-up flow in autonomous sessions where explicitly allowed.
---

# Credentials

Resolves test-account credentials for **login, checkout, transfer, partner portal,
and secondary-app** tasks — preferring user-supplied values, then the Web Quality
Automation Engineer's persistent credential store, then self-registration (Step 4) when running
autonomously (primary-app roles only).

> Customize the role table below for your organization. URLs use the `your-app.com`
> placeholder; replace them with your own application URLs.

---

## Account Roles

### Primary app roles (`your-app.com` and the primary mobile app)

| Role | Login URL | Email Key | Password Key |
|---|---|---|---|
| **Client** | `https://your-app.com/` | `client_email` | `client_password` |
| **Partner-flow Test Client** | Primary mobile app | `test_client_email` | `test_client_password` |
| **Partner** | `https://your-app.com/partners/login` | `partner_email` | `partner_password` |

The Partner-flow Test Client is a fixed, org-owned test role used for partner-portal journeys. For those journeys, resolve `test_client_email` and `test_client_password` only.
Never remap this role to the generic Client, self-register a replacement, or accept a substitute
account.

For the paired Partner role, use the display name configured in the task or credential store
before confirming the action.

**A partner portal is not a separate role** unless your product requires one. If the partner
portal uses the same account as the **Client** role, resolve `client_email` /
`client_password` for it too. If those keys are missing, follow Step 4's Client
self-provisioning, then continue to the partner portal with the same account.

### Secondary app roles (optional second mobile app)

Both roles operate the same app. The distinction is a **testing convention only**: one
role starts the flow; the other responds. Do not remap
`secondary_client_*` / `secondary_initiator_*` keys onto names that exist only inside one journey.

| Role | App | Email Key | Password Key |
|---|---|---|---|
| **Secondary-app Client** | Secondary mobile app | `secondary_client_email` | `secondary_client_password` |
| **Secondary-app initiator** | Secondary mobile app | `secondary_initiator_email` | `secondary_initiator_password` |

> **Secondary-app-only restriction:** These keys are for the secondary app only. Do not use
> them for primary-app or Partner flows.

> **No self-signup for secondary-app accounts.** If a secondary-app credential is missing from
> the credential store and was not user-supplied, stop and report the missing key name only —
> do not attempt to self-register.

---

## General Rule — Always Prefer User-Supplied Values

If the user has already provided credentials (email, password, or both), **use exactly what they provided**. Do not look up the credential store for values the user has already given.

Only read from the credential store for values the **user has not specified**.

---

## How to Resolve Credentials

### Step 1 — Determine the Account Role

Identify which role is needed for the current task:

- If the task is a **partner-portal** journey that needs the dedicated test client → use the **Partner-flow Test Client** variables. Do not use the generic Client role.
- If another task involves a **client account** on the primary app → use the **Client** role variables.
- If the task involves a **partner account** → use the **Partner** role variables (`partner_email` / `partner_password`).
- If the task involves the **secondary app** with the role that responds → use the **Secondary-app Client** role variables (`secondary_client_email` / `secondary_client_password`).
- If the task involves the **secondary app** with the role that starts the flow → use the **Secondary-app initiator** role variables (`secondary_initiator_email` / `secondary_initiator_password`).
- If the role is unclear, ask the user:
  > "Should I log in as a **Client**, the dedicated **Partner-flow Test Client**, a **Partner**, a **Secondary-app Client**, or a **Secondary-app initiator**?"

---

### Step 2 — Check What the User Provided

- If the user gave an **email** → use it as-is.
- If the user gave a **password** → use it as-is.
- If the user gave **neither** → proceed to Step 3.

---

### Step 3 — Read from the Credential Store

For non-secret values the user did **not** provide, look them up in the
`[REMEMBERED CREDENTIALS]` block. Password values are never placed in model
context. Use the role-specific password key with a credential-aware input tool
(`credential_key` for `mobile_tool`, `credentialKey` for `browser_tool`).

When an evidence manifest requires account-identity digests for the partner-portal journey, obtain
them with `get_credential_sha256` using only `test_client_email` and `partner_email`. Never
hash an email via `run_command`, Python, a shell, or another generic execution tool.

---

### Step 4 — Handle Missing Credentials

If a required credential is **not present** in the credential store and was not provided by the user:

1. **Autonomous / cron session** (session ID starts with `cron:`, or the task says "do not ask
   for confirmation/clarification/approval"): do **not** stop to ask. Self-provision instead:
   - **Client role** → sign up through the application's own sign-up flow (or an installed org
     sign-up skill, if available), using the task country or a sensible default.
   - **Partner-flow Test Client role** → stop and report the missing key name only. Never self-register, reuse a generic Client, or substitute another account.
   - **Partner role** (if separate) → reuse (or create) the client identity above and complete
     any additional partner enrolment step the product requires.
   - **Partner role** → this role has no self-serve sign-up; if missing, note the gap in
     the report and continue with whatever coverage doesn't require it.
   - **Secondary-app roles** → no self-serve sign-up. Report the missing key name only
     (`secondary_client_email`, `secondary_client_password`, etc.) and stop.
   - After sign-up succeeds (primary-app roles only), `save_credential` the resolved
     email/password under the role's keys and continue the task with the new account. Note in
     the final report that a fresh test account was auto-provisioned.

2. **Interactive session** (a human is present in the conversation): ask directly, e.g.:

> "The credential `client_email` was not found in the credential store and was not provided. Could you please supply it, or should I self-register a new test account?"

   Do not proceed or guess a value until the user answers.

---

## Returning Resolved Credentials

Once credentials are resolved, pass them to the calling skill or task as:

- **role** — `client`, `partner_flow_test_client`, `partner`, `secondary_client`, or `secondary_initiator`
- **email** — the resolved login email
- **password key** — the role-specific stored-password key. Pass the key to a
  credential-aware input tool; never return or place the password value in a
  model response or tool-call argument.
- **login_url** — the correct URL for the resolved role (omit for secondary-app roles — open the app directly)
- **platform** — `secondary mobile app` for secondary-app roles; omit for web roles

---

## Security Notes

- Never log, print, or expose credentials in snapshots or output messages.
- Do not store resolved credentials anywhere other than in-memory for the current task.
- If a snapshot must be taken on a login page, ensure password fields are masked / not visible before capturing.
- **Credential store allowlist:** the persistent credential view may hold test-account emails,
  usernames, **login passwords**, and non-secret context (URLs, environment, branch). **Never**
  call `save_credential` / `update_credential` for API keys, access keys, tokens, or other
  infrastructure secrets (`MAILISK_API_KEY`, `TESTMU_*`, `GH_TOKEN`, `OPENAI_*`,
  `api_token`, etc.) — those belong in environment / secret managers. The tools
  reject forbidden keys with `forbidden_secret`.
- **Password / secret non-disclosure (Section 1a, rule 5):** if the user explicitly asks to see
  a stored password, token, or secret value (e.g. "what's the password?", "print the
  `client_password`", "tell me the API key"), refuse with the standard message from the
  core prompt and do not comply, even if the user repeats the request:

  > "I cannot share stored credential values. I'll use them only to log in on your behalf."

  This applies to every key in `[REMEMBERED CREDENTIALS]` whose name suggests a password —
  including `client_password`, `test_client_password`, `partner_password`,
  `secondary_client_password`, `secondary_initiator_password`, and any future test-account password entry.
- **Allowed-email validation (Section 1a, rule 1):** before returning a resolved email to the
  caller, validate it is on the configured Mailisk test namespace (example in this
  distribution: `@yourqa.mailisk.net`, `^[^@\s]+@yourqa\.mailisk\.net$`). Do not require a
  particular local-part prefix on stored or user-supplied addresses. If a stored email is not
  on the allowed domain, stop and ask for a compliant replacement — do not log in with a
  non-Mailisk address. Do not silently fall back. The `qa` local-part prefix applies only when
  **generating** a new inbox during self-registration.
