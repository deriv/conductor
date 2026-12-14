---
name: report-health-skill
description: >-
  Canonical health report output template for proactive 3-day service health
  analysis. Use this skill to produce the structured health report after
  completing the domain-specific health analysis steps. Defines the exact
  format, key metrics table, per-failure-point evidence blocks, capacity
  assessment, and monitor watch list. All domain health skills delegate their
  final report output to this template.
---

# Health Report Template

Use this template to produce the final output after completing the health analysis steps in your domain-specific health skill.

---

## Output format

Produce the report in exactly this structure. Do not add extra sections or omit sections.

```
🏥 HEALTH REPORT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Service: [service name]
Analysis Period: Past 3 days
Report Date: [ISO-8601 UTC timestamp]
Risk Score: N/10    |    Trend: Improving / Stable / Degrading    |    Confidence: High / Medium / Low

📊 KEY METRICS (3-day window)
| Metric           | 3-day Avg | Peak  | Trend |
|------------------|-----------|-------|-------|
| P95 Latency      | ...       | ...   | ↑/↓/→ |
| Error Rate       | ...       | ...   | ↑/↓/→ |
| Throughput (RPS) | ...       | ...   | ↑/↓/→ |

---

⚠️ TOP FAILURE POINTS

🥇 Failure Point 1 — [Descriptive title of the risk] *(High Risk)*

Evidence:
- [metric name / code limit with value from actual tool call] — [what this means for reliability under load]
- [metric trend or KB finding] — [interpretation]

> **Recommended action:** [Specific, actionable improvement — name the config key, code path, or infrastructure change required]

---

🥈 Failure Point 2 — [Descriptive title] *(Medium Risk)*

Evidence:
- [metric / KB finding] — [interpretation]
- [metric / KB finding] — [interpretation]

> **Recommended action:** [Specific improvement]

---

🥉 Failure Point 3 — [Descriptive title] *(Low Risk)*

Evidence:
- [metric / KB finding] — [interpretation]

> **Recommended action:** [Specific improvement]

---

📈 CAPACITY ASSESSMENT
| Traffic Level | P95 Latency | Error Rate | Bottleneck          |
|---------------|-------------|------------|---------------------|
| 1x (current)  | ...         | ...        | —                   |
| 2x            | ...         | ...        | [limit or "none"]   |
| 5x            | ...         | ...        | [first limit hit]   |
| 10x           | ...         | ...        | [primary failure]   |

Estimated safe ceiling: ~Nx current peak before degradation begins.
First failure point: [constraint name] at ~Nx load — [failure mode description].

🚨 MONITORS TO WATCH
| Monitor        | Current Value | Alert Threshold | Headroom |
|----------------|---------------|-----------------|----------|
| [monitor name] | ...           | ...             | ...%     |
```

---

## Rules

- **Maximum 3 failure points.** Include only as many as the evidence actually supports. Do not fabricate a third failure point to fill the template. Rank by risk level: highest risk first.
- **Medal emoji ranking is mandatory.** Use 🥇 for the highest-risk failure point, 🥈 for the second, 🥉 for the third. This provides instant visual priority for remediation.
- **Descriptive titles.** Each failure point title must describe the specific risk in plain language (e.g., "Connection Pool Exhaustion Under 3x Load"), not a generic label like "Failure Point 2".
- **Evidence is per-failure-point, not pooled.** Each failure point section contains its own evidence bullets. Do not aggregate all evidence into a single block.
- **Evidence must cite actual tool calls.** Every bullet must reference a specific Datadog metric, log query, KB search, or monitor retrieved in this analysis session. Do not paraphrase training knowledge as evidence.
- **Recommended action is mandatory for each failure point.** It must be specific: name the config key, code file, or infrastructure resource to change. Vague actions like "improve performance" are not acceptable.
- **Risk Score (N/10):** 1–3 = low risk, 4–6 = moderate, 7–9 = high, 10 = critical. Anchor the score to the highest-risk failure point found.
- **Trend:** Improving = metrics are getting better week-over-week. Stable = within normal variance. Degrading = metrics are worsening week-over-week.
- **Confidence:** High = all 4 baseline metrics retrieved + KB lookup completed. Medium = partial data (some metrics missing or KB unavailable). Low = Datadog unavailable or fewer than 3 days of data.
- **Capacity Assessment** rows must be grounded in actual peak RPS from the 3-day window. Do not project beyond what the data supports; use "insufficient data" if the baseline is unavailable.
- **Monitors to Watch:** include every monitor found within 50% of its alert threshold — these are at risk of firing under moderate load increase.

---

## Guardrails

- This skill governs output format only. The analysis procedure (baseline metrics, error pattern analysis, code-to-metric correlation, capacity extrapolation) is defined in your domain-specific health skill.
- Do not produce this report until the health analysis steps are complete and tool calls have been made.
- If Datadog or KB data is unavailable, reduce the number of failure points to what the available evidence supports, explicitly lower Confidence to Low or Medium, and note the gap in the report.
- This skill is forward-looking. Do not investigate or describe past incidents here — use the domain incident skill for that.
