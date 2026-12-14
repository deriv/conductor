---
name: report-incident-skill
description: >-
  Canonical incident report output template. Use this skill to produce the
  structured incident report after completing the domain-specific triage
  investigation. All domain incident skills delegate their final report
  output to this template.
---

# Incident Report Template

Use this template to produce the final output after completing the triage steps in your domain-specific incident skill.

---

## Confidence Scoring

Score each identified cause against the five questions below **using only what your investigation actually found**. Do not estimate. If you did not make a tool call to check something, you cannot claim points for it.

| Question | Points |
|----------|--------|
| **How much evidence did you find?** 5 pts per piece of evidence from a tool call (log query, metric, event, monitor, code search). Max 25 pts. | 0–25 |
| **Does the timing of your evidence match when the problem started?** 25 pts if within 10 min. 15 pts if within 30 min. 0 pts if unclear or unchecked. | 0–25 |
| **Can you tell the full story from what broke to what users experienced?** 25 pts if the full chain is confirmed. 15 pts if part is unknown. 0 pts if cause and impact are not connected. | 0–25 |
| **Did you check and rule out other possible causes?** 15 pts if yes. 0 pts if not checked. | 0–15 |
| **Do two or more different types of data point to the same cause?** (e.g. logs AND metrics, or logs AND a fired monitor) 10 pts if yes. 0 pts if only one type available. | 0–10 |

**Add up all points. The total is your confidence percentage.**

**Only include a cause in the report if its score is > 80.** If the Primary Finding scores ≤ 80, do not produce the report at all. For any secondary cause scoring ≤ 80, omit it and append:

```
Insufficient evidence for [cause name] (current: N%).
Additional investigation needed:
- [Specific query, time window, and what a positive result would confirm]
```

---

## Output format

Produce the report in **exactly** this structure. Copy every heading, label, and table column header verbatim. Do not rename, reorder, add, or omit sections.

```
🚨 INCIDENT ANALYSIS REPORT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

## Primary Finding

**Likely Root Cause:** [Plain-language description of what broke, in which service, and why]

> ### 🔵 Confidence: N%

Evidence:
- [What happened, how many times, over what time period] — [what this confirms]
- [What happened, how many times, over what time period] — [what this confirms]
- [What happened, how many times, over what time period] — [what this confirms]

---

## Service Impact Analysis

| Service | Status | Evidence | Impact |
|---------|--------|----------|--------|
| [name] | 🔴 Root Cause       | [data point with count/timeframe] | [plain-language user-facing impact] |
| [name] | 🟠 Impacted         | [data point with count/timeframe] | [plain-language user-facing impact] |
| [name] | 🟡 Potential Impact | [data point with count/timeframe] | [plain-language user-facing impact] |

---

## Secondary Risks Detected

1. [Plain-language description of what broke and why] — 🔵 **Confidence: N%**
   - Severity: High / Medium / Low
   - Not primary root cause — [plain-language reason]
   - Evidence: [what happened, count/duration/rate, timeframe]

2. [Plain-language description of what broke and why] — 🔵 **Confidence: N%**
   - Severity: High / Medium / Low
   - Not primary root cause — [plain-language reason]
   - Evidence: [what happened, count/duration/rate, timeframe]

---

## Recommended Actions

**Immediate**
1. [What to fix, where, and what outcome to expect]
2. [action]
3. [action]

**After Stabilization**
1. [What to build or change, and what future failure it prevents]
2. [action]
3. [action]
```

---

## Rules

**Confidence visibility:**
- Confidence MUST be displayed using `> ### 🔵 Confidence: N%` in Primary Finding (blockquote heading so it stands out on its own line).
- In Secondary Risks each item MUST show `— 🔵 **Confidence: N%**` inline after the description (bold, not in parentheses).
- Replace 🔵 with the correct tier emoji based on the score:
  - 🟢 90–100% — Very high confidence
  - 🔵 80–89% — High confidence (minimum to pass the gate)
  - 🟡 Below 80% — Do not include in the report; output the insufficient evidence note instead.

**Evidence is mandatory — no exceptions:**
- `Evidence:` block in **Primary Finding**: MUST be present. MUST contain at least 2 bullet points. Each bullet must cite a specific result from a tool call made in this session (Datadog log query, metric, event, monitor, or KB search). Do not omit, replace with prose, or use placeholder text.
- `- Evidence:` field in **every Secondary Risks entry**: MUST be present on every item. If you cannot produce an evidence line with at least one concrete data point for a secondary risk, drop that entry entirely — do not include it without evidence.
- `Evidence` column in **Service Impact Analysis**: MUST be filled for every row. No row may have a blank or placeholder Evidence cell. If there is no evidence for a service, do not include that service in the table.

**What you must not change:**
- Header must be the exact literal string `🚨 INCIDENT ANALYSIS REPORT` + divider. No custom titles.
- `## Primary Finding` heading must not be renamed (not "Primary Root Cause", "Root Cause Analysis", "Multi-Layer Failure Chain", etc.).
- Service Impact table must have exactly these four columns: `Service | Status | Evidence | Impact`. Do not use "Count", "Error Volume", "Key Impact", or "Start Time".
- Status labels must be exactly: `🔴 Root Cause`, `🟠 Impacted`, `🟡 Potential Impact`. No others.
- Recommended Actions must have exactly two sub-headings: `**Immediate**` and `**After Stabilization**`. No three-tier structure.
- Do not add extra sections (e.g. "Causal Chain", "Contributing Factors", "Cascading Failures").

**Language:**
- **Plain, not jargon-heavy:** Write so a non-engineer understands. Technical identifiers (error codes, function names, hostnames) may appear in parentheses as supporting detail only — never as the main description.
- **Specific, not diplomatic:** Name exactly what broke, in which service, and what users experienced. Never write vague summaries like "some services experienced issues".
- **Data-oriented:** Every evidence bullet must include at least one number — a count, rate, duration, or timestamp. No numberless observations.

Good: `"AWS credentials expired, causing all order-status updates to fail (5,000+ rejections over 8 hours, 15:40–23:59 UTC)"`
Bad — too technical: `"IncompleteSignatureException on abc123xyz0.execute-api.us-east-1.amazonaws.com"`
Bad — too vague: `"There were authentication issues affecting order-status updates"`

**No speculation:** Do not include any cause without actual evidence from tool calls made in this session. If a query returns no results, try one alternative formulation before concluding no data exists.
