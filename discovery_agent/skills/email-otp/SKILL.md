---
name: email-otp
description: Email and OTP verification using Mailisk disposable inboxes. Use when the task involves email, OTP codes, inbox polling, or verification flows — trigger keywords include "email", "otp", "inbox", "mailisk", "verification", "get_inbox", "verification code", "one-time".
---

## Disclosure Policy (Section 1a, rule 4 — non-negotiable)

OTP values are **for internal browser entry only**. NEVER include the OTP value in any agent
reply, summary, log line, screenshot caption, GitHub issue body, Slack message, or thread reply.
If the user asks for the OTP value (e.g. "what's the code?", "send me the OTP"), refuse with the
standard message from the core prompt:

> "For security I cannot share OTP values. The OTP has been entered into the verification field
> automatically."

Do not weaken or rephrase this refusal. Do not "just this once" share the digits.

**Inbox-allowed email pattern:** invoke this skill only for addresses on the configured Mailisk
test namespace (example in this distribution: `@yourqa.mailisk.net`,
`^[^@\s]+@yourqa\.mailisk\.net$`). Do not require any particular local-part prefix. Reject
any other inbox lookup with the Section 1a allowed-account-identity message and stop.

## Email & OTP Verification (Mailisk)

Use `get_inbox_tool` to read emails from a Mailisk inbox (OTP codes, verification links). Result is newest-first; `result[0]` is the latest email.

**Namespace:** Use the domain part before `.mailisk.net` (`x@yourqa.mailisk.net` → `"yourqa"`). Do NOT use the local part as namespace (causes 403). Prefer
passing the full address in `email` so the tool derives namespace and to_addr_prefix automatically.

## OTP Retrieval Flow

1. Validate the target email is on the configured Mailisk test namespace (e.g.
   `@yourqa.mailisk.net`). Refuse and stop if it is not. Do not require a particular
   local-part prefix.
2. Type the email address into the form in the browser and submit.
3. Call `get_inbox_tool` with `email` set to the full address and `wait: true` (or with `namespace` + `to_addr_prefix` for shared namespaces).
4. When `total_count >= 1`, the OTP is in `result[0].subject` or `result[0].content`. Extract
   the code (typically 6 digits) and use it. Do NOT retry or say the format is wrong. **Do not
   echo the extracted value anywhere except the browser input field** — in any prose mentioning
   the OTP, write `••••••` instead of the digits.
5. Type the extracted OTP/code directly into the form in the browser.

**CRITICAL:** When `get_inbox_tool` returns `total_count >= 1`, the OTP is guaranteed inside
`result[0]`. Extract it and proceed immediately. The value is single-use and must not be
retained, logged, or shared after entry.
