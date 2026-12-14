# Evals

These are two small, reproducible checks that measure whether Conductor's agents
do their jobs. They call the real agent prompts and the real model through your
LiteLLM proxy. They never post to Slack or GitHub, clone a repository or run a
specialist.

| Eval | Question | Dataset |
| --- | --- | --- |
| `routing` | Does the Engineer Manager (`slack_orchestrator`) send each request to the right specialist? | `routing/cases.jsonl`: 107 labelled Slack-style requests covering all 16 specialists, plus 5 the manager should handle itself |
| `review` | Do the Code Reviewer and Security Reviewer find planted bugs, and how much noise do they add? | `review/cases/`: 6 synthetic PR diffs with 15 planted bugs and 2 optional ones, including one clean control diff |

No results are checked in. Numbers depend on the model behind your proxy, so
record them together with the model name and git SHA, which the runners write
into the results file.

## Running

You need `OPENAI_BASE_URL` and `OPENAI_API_KEY` (or `LITELLM_BASE_URL` /
`LITELLM_API_KEY`) in `.env` or in the environment. Only these model variables
are read from `.env`. Slack, GitHub and Supabase tokens are left out on purpose.

```bash
make eval                      # validate datasets, then run both evals
make eval-routing EVAL_ARGS="--limit 10 --concurrency 2"
make eval-review EVAL_ARGS="--reviewer security_reviewer --repeat 3"
make eval-validate             # dataset checks only, no model needed
```

When no endpoint is configured, each runner prints a `SKIP` line and exits 0,
so `make eval` is safe in CI. Pass `--require-endpoint` to make a missing
endpoint fail with exit code 2.

Useful flags:

- Routing: `--id CASE` (repeatable), `--limit N`, `--concurrency N`,
  `--no-confirm`, `--rates FILE`, `--out PATH`.
- Review: `--reviewer code_reviewer|security_reviewer`, `--case CASE`,
  `--repeat N`, `--concurrency N`, `--rates FILE`, `--out PATH`.

Results go to `evals/results/<eval>-<UTC timestamp>.json`, which is gitignored.
The file includes every model response.

A full routing run is about 107 to 214 orchestrator calls, because most cases
need a confirmation turn. A full review run is 12 reviewer runs.

## Latency, tokens and cost

Both runners also record, for each case:

- `seconds`: wall-clock time from sending the request to the final reply.
  For routing this includes the confirmation turn when one was needed (see
  `turn`).
- `usage`: every model call's tokens (`input_tokens`, `cached_input_tokens`,
  `cache_write_tokens`, `output_tokens`), the model names, and `cost_usd`.

The report ends with median and p90 latency, tokens per case, and median,
mean and total cost (per reviewer for the review eval). The same numbers are
in the results JSON under `latency_cost`.

Cost comes from, in order:

1. `--rates FILE`, a JSON object of USD per million tokens by model name, in
   the same shape as the `llm_model_rates` table:

   ```json
   {"code-junkie": {"input": 3.0, "cached_input": 0.3, "cache_write": 3.75, "output": 15.0}}
   ```

2. LiteLLM's bundled price map, when it knows the model name.

Proxy aliases such as `code-junkie` are usually unknown to LiteLLM, so pass
`--rates` with your own rates. If any call in a case uses a model neither
source can price, that case's `cost_usd` is `null` and `cost_source` is
`unavailable`. The runner never guesses a price.

Latency here is measured against your proxy from wherever you run the eval,
with the orchestrator's other tools stubbed. Treat it as a baseline, not as
production response time in Slack.

## How the routing eval works

1. Each case is framed the way the Slack app tags messages
   (`[Slack message from … in #channel (…)]`) and sent to a fresh copy of the
   orchestrator. The user has full write access, so no specialist is filtered out.
2. An ADK plugin watches every model response. When the model calls
   `transfer_to_agent`, the plugin records the target and replaces the response
   with plain text. The handoff never happens and the specialist is never
   imported. Every other tool call gets a stub error.
3. Most specialists require a plan and a "Yes / Confirm" before a transfer. If
   turn 1 ends without a transfer, the runner replies `Yes, confirm.` once and
   records what happens next.

### Reading the routing report

```
strict  : N/107 (x%)     routed agent == expected_agent
lenient : N/107 (x%)     also counts cases' also_acceptable alternatives
auth    : N/107 (x%)     compares auth_name (spec_coder and modify_pr share one)
transfer on turn: {'1': a, '2': b, 'none': c}
```

- **Strict** is the headline number. **Lenient** shows how many misses fall on
  genuinely ambiguous cases. Each ambiguous case lists the defensible
  alternative in `also_acceptable` and explains it in `note`.
- **Per-agent recall** is the share of an agent's cases that reached it.
  **Precision** is the share of transfers to an agent that were correct.
  Low precision means the agent is a "sink" that takes other agents' work.
- **By tag** breaks out `read_vs_write` (pairs such as "explain the late-fee
  rule" and "change the late-fee rule", linked by `pair`), `ambiguous`,
  `channel_context` (only the channel name says it's a bughunt request) and
  `no_transfer` (greetings, meta questions, cron listing and access requests,
  which the manager handles itself).
- **Transfer on turn** shows whether the manager followed its own rules: immediate
  routes (incidents, API reference, bughunt dumps, named agents) should happen
  on turn 1, everything else after confirmation.
- **Confusions** lists each miss with the reply excerpt in the JSON, so you can
  tell whether a miss was a wrong agent or a clarifying question.

## How the review eval works

1. Each case has a `diff.patch` and a `key.json`. A key lists each planted bug's
   file, an `anchor` (text on the buggy added line), an optional `span` of
   lines around it, keywords, and which reviewers are expected to catch it.
   Line numbers are computed from the diff, so editing a diff doesn't break
   the key.
2. The diff is sent in the same PR-shaped, untrusted-content-wrapped format the
   CI review scripts use, plus an instruction to end the review with a JSON
   list of findings. Every tool call gets a stub error.
3. A finding catches a bug when it names the same file and either lands within
   the bug's lines (±3) or uses one of the bug's keywords. A second finding on
   a bug that was already caught counts as a duplicate, not as noise.

The secret in `02-billing-secret-leak` is stored as `{{PLANTED_SECRET}}` and
replaced with a fresh random fake key on every run, so the repo's own secret
scanning stays clean.

| Case | Planted bugs |
| --- | --- |
| `01-pagination-logic` | inverted `has_next`, `max` used as a cap, off-by-one offset (logic) |
| `02-billing-secret-leak` | hard-coded API key, bearer token logged, TLS verification off |
| `03-search-injection` | SQL injection, shell command injection (unbounded `limit` is optional) |
| `04-overbroad-permissions` | `s3:*` on `*`, `iam:PassRole` on `*`, public-read bucket, wildcard ClusterRole |
| `05-invoice-auth` | `jwt.decode` without verification, IDOR, inverted discount math (unvalidated percent is optional) |
| `06-clean-retry-helper` | none (control) |

Logic bugs are expected only from the Code Reviewer. Security bugs are expected
from both reviewers.

### Reading the review report

- **Recall (expected bugs)** is the headline number for each reviewer.
  **Recall (all bugs)** also counts bugs outside the reviewer's remit, such as
  logic bugs the Security Reviewer happened to catch.
- **False positives** are findings that match no planted or optional bug.
  Many of them will be legitimate nitpicks, so also read the **high/critical**
  count: a high-severity finding on correct code is real noise.
- **Clean-control findings** are everything reported on the bug-free diff.
- **JSON parsed** should be all runs. When a reviewer emits no parseable JSON,
  recall falls back to a loose keyword match on the review text and false
  positives aren't scored for that run.
- Use `--repeat 3` or more before quoting numbers. LLM reviews vary from run
  to run.

## Limitations

- **Small sample.** 107 routing cases and 15 bugs are enough to catch
  regressions and compare models. They are not enough for precise
  percentages, so quote counts alongside rates.
- **Synthetic data.** The cases are written by hand and anonymised. Real Slack
  traffic is messier, with long threads, pasted logs and mixed requests.
- **No repository context for reviewers.** The review eval checks the
  LLM's reading of the diff only. In CI, the Security Reviewer also runs
  static scanners (semgrep, gitleaks, …) on a real clone, and both reviewers can
  read the full files. Those layers are not measured here.
- **The manager's other tools are stubbed.** If the orchestrator would normally
  call `fetch_slack_thread` or `search_agent_capabilities` before routing, it
  gets an error here instead. The `tools_called` field records each attempt.
- **Single turn of confirmation.** If the manager asks a clarifying question,
  the runner still answers "Yes, confirm.", so the case usually scores as
  `none`.

## Adding cases

- Routing: add a line to `routing/cases.jsonl` with `id`, `text`,
  `expected_agent` (registry `agent_id` or `none`) and `expected_auth_name`.
  Add `tags`, `also_acceptable`, `pair`, `channel` or `note` where they help.
  Don't copy the few-shot examples from `orchestrator_prompt.yaml`.
- Review: add `cases/NN-name/diff.patch` and `key.json`. Use an anchor that
  matches exactly one added line, and never commit a real-looking secret.
  Use the placeholder instead.
- Run `make eval-validate` and `uv run pytest tests/evals`.
