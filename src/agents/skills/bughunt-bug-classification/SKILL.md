---
name: bughunt-bug-classification
description: >-
  Rubric for classifying and prioritizing bughunt bugs P0-P3 using the core-value
  critical-journey test (the main task, user acquisition, core value, regulatory, trust).
  Use when editing or reviewing the bughunt_agent's classification prompt, or when
  manually triaging the priority of a bug reported in a bughunt channel.
---

# Bughunt Bug Classification

Classify every bug reported in a bughunt channel as **P0, P1, P2, or P3**. Do it
in two steps: first gate on whether a critical journey is involved, then pick the
tier by severity, reach, and workaround.

## Step 1: Critical-journey gate (the core value)

Ask the 5-point test. If the answer to **any** of these is "yes", a critical
journey is involved:

- **Main task**: would failure here block the primary task?
- **User acquisition**: does this block new users from joining?
- **Core value**: is this central to why users come to this platform?
- **Regulatory**: could failure create compliance issues?
- **Trust**: would failure damage user trust (especially around an order or personal data)?

This 5-point test is the base. The P0-P3 tiers below may be refined later, but
they always build on this gate.

## Step 2: Assign the tier

- **P0 — Critical, drop everything.** A critical journey is fully broken for
  many/all users, with no workaround. E.g. users can't sign up, can't
  check out, an order looks wrong, data loss, or
  a security/compliance breach.
- **P1 — High, next in line.** A critical journey is seriously degraded but a
  workaround exists, OR it hits only a subset of users / is intermittent; or an
  important non-critical feature is completely broken.
- **P2 — Medium (default).** A non-critical journey is broken, or a critical
  journey has minor impact with an easy workaround; limited reach. Use this when
  the signals are unclear.
- **P3 — Low.** Cosmetic, copy, polish, or a rare edge case; no functional
  or trust impact.

Deciding factors, in order:

1. **Critical-journey gate** — did any of the 5 aspects come back "yes"?
2. **Severity** — fully blocked vs. degraded vs. cosmetic.
3. **Reach** — all/most users vs. a subset vs. rare.
4. **Workaround** — none vs. one exists.
