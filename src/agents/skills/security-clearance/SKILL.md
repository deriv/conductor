---
name: security-clearance
description: The automated API-surface security clearance that runs in CI on every change and blocks merge until cleared - the rubric the security-engineer agent applies. Uniform model, no risk tiers.
type: reference
best_for: clearing API-surface exposure (new/changed endpoint, auth scope, widened response, relaxed rate-limit/CORS) inside CI/CD
---

# Security clearance (automated CI gate)

The one automated security gate: it clears **API-surface exposure** and **blocks merge** until
cleared. Production deploy (gate 2) depends on it having passed. Uniform for every product — no
risk tiers.

## Verdict

**PASS** clears the merge; **FAIL** blocks it and reports the specific failing check(s). Any single
FAIL below blocks. When nothing on the API surface changed and all scans are clean, it is an
automatic PASS.

## FAIL conditions (block merge)

**API surface**
- A new or modified endpoint whose spec / `design.md` does **not** state its auth scope and exactly
  who may call it.
- Authorization inferred from caller-supplied context — it must be verified server-side, never
  trusted from the request.
- A widened response (new fields or records exposed), or a relaxed rate-limit / CORS, with no
  approved reason recorded in the change.
- An endpoint reachable without the auth its spec declares.

**Code & dependencies**
- Any committed secret — key, token, or connection string (secrets scan hit).
- Any OWASP-category finding the scan rates **high or critical** (injection, broken access control,
  SSRF, and the rest).
- `govulncheck` (Go) reports a **called** known-vulnerable code path.

## PASS requires

- Every API-surface change declares auth scope + caller, verified server-side.
- Secrets scan, OWASP checks, and `govulncheck` all clean — no high/critical, no called vuln.
- Any response-widening / rate-limit / CORS change is intentional and recorded in the change.

## Canonical source

The org engineering **constitution** (§ Security model) and the **golden-path stack** (§4–5),
both in `org-skills`. The agent persona is
`service-template/.buildwright/agents/security-engineer.md`. See also `critical-journeys`
(protected paths) and the two human gates in the constitution.
