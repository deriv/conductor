# Cost optimization: evidence preservation and validation

The goal is lower cost and latency per **successfully completed** task, with the
same model, reasoning configuration, and acceptance criteria. A smaller prompt
or fewer calls alone does not establish that result.

## Implementation

- Planner deduplication retains every unique file result. It replaces only an
  earlier identical large response when a full copy exists later in the current
  request. The fingerprint includes response metadata, paths and ranges.
- CI file caches continue storing results and serving cache hits. Cached file
  bodies are not additionally injected into every prompt. Skill bodies/resources
  still use the existing caching and context recovery mechanisms.
- Large Discovery outputs are persisted in the same session workspace before
  replacing inline output with a preview, path, size and SHA-256. Errors and
  warnings are prioritized in previews. Every original field and failure remains
  retrievable. If persistence fails, the original result is returned unchanged.
- CI Discovery retains normal web QA, performance, credentials, repository tools,
  the full skill catalog and the analyst sub-agent. Uncommon tools are deferred;
  `enable_discovery_capabilities` makes them available on the next model call.
  Each profile owns its own analyst instance.
- Completed CI analytics returns to Discovery in the same invocation. The worker
  drains all events so cleanup runs, and assembles every visible final text part
  without returning reasoning text. Interactive analytics keeps its usual behavior.
- OpenSpec artifact writing and validation can be grouped into one tool call.
  Draft contents still come from the Planner. Partial writes and failed validation
  are explicit; successful tool execution is required before claiming completion.
- OpenSpec API contents accept GitHub's wrapped Base64. A passing deterministic
  precheck is reusable only for its recorded PR head. Unavailable checks or a
  changed revision require full verification. Historical quality metrics are
  baselines; a different build, route, device, auth state or configuration needs
  a new measurement.
- Removal/rename deltas fall back to full OpenSpec validation; the fast precheck
  does not apply added-requirement scenario rules to them. Ledger-like text in
  source evidence is preserved during summarization. Deduplication pointers are
  applied only after summary persistence, so they cannot outlive their full copy.
- Verifier facts enter session state through a versioned runner envelope. Issue
  text cannot create trusted metadata by copying ledger markers. `N/A` is treated
  as uncertain UI coverage, so repair jobs retain the full Spec Coder.

There are no new model downgrades, reasoning reductions or Planner turn caps.
Existing overflow summarization still applies; these changes do not make LLM
summarization lossless. File artifacts last for the session workspace lifetime.
They are not a substitute for durable PR/spec artifacts.

## Spec-to-PR optimizations

CI Coder profiles now also deduplicate exact file-read responses and disable
redundant file-cache reinjection. Cached reads, unique file contents, credentials,
model settings and output limits retain their existing behavior. This also applies
to review-fix jobs routed through the same CI Coder profile.

The runner fetches capability `spec.md` bodies at the pinned source PR SHA before
dispatch. This includes requirements that were absent from a truncated PR patch
or unchanged in the latest diff. Each already-loaded primary artifact is reused
instead of requested again. The prompt permits reuse only after checking the
checkout revision, and still requires reconciling changed or missing evidence.
Prefetching adds API work but should reduce model-driven discovery round trips;
measure total cost/latency to confirm the tradeoff for real repositories.

Code and security reviews are both dispatched before run-correlation polling.
Pending runs are polled together, so a slow-to-appear code-review run no longer
delays starting security review. Both reviews must still complete successfully,
with matching correlation, cycle and PR head; fixes still trigger fresh reviews.
No review, test, visual-acceptance, sync or archive gate is removed.

Focused regression command:

```bash
python -m pytest tests/spec_coder_agent tests/scripts/spec_to_pr \
  tests/scripts/issue_to_pr/test_spec_context.py tests/src/ci_browser_jobs -q
```

## Deterministic checks

Run the focused tests with the project environment:

```bash
python -m pytest tests/spec_agent tests/discovery_agent/callbacks \
  tests/discovery_agent/test_ci_profiles.py \
  tests/discovery_agent/test_ci_analyst_handoff.py \
  tests/discovery_agent/tools/test_tool_manager.py \
  tests/discovery_agent/tools/test_capabilities.py \
  tests/scripts/discovery tests/scripts/spec_to_pr/test_run_verifier_fix_agent.py \
  tests/scripts/issue_to_pr/test_issue_to_spec_propose_prompt.py \
  tests/src/utils/test_spec_ci_unattended.py tests/src/ci_browser_jobs \
  tests/src/callbacks tests/src/plugins/test_context_summarization.py \
  tests/src/tools/test_result_artifacts.py -q
```

These cover payload preservation, duplicate versus changed reads, cache behavior,
all diagnostic failures beyond the former cutoff, persistence failure, tool
activation, actual profile construction, precheck fallback, metadata injection,
UI repair routing, and grouped artifact failure behavior. They do not measure
whether a model will retrieve the right evidence or finish with equal quality.

## Model behavior probes

No model-behavior eval dataset or eval harness ships with this repository.
The pytest suite covers the deterministic cases. Model calls in production are
live and billed. Persistence is tested deterministically.

## Production comparison

1. Pin the `master` and candidate commit IDs, dependency versions, provider/model
   revisions, reasoning/output limits and source repository SHAs. Record the
   full runtime profile selected by the poller. Hold these constant across arms.
2. Replay representative tasks through each actual CI profile in an isolated
   test repository: a small bug, a broad change, business-context unavailability,
   long requirements with a decisive middle constraint, protected previews,
   changed performance baselines and skipped UI verification. Use the same
   evidence snapshots and authorization in both arms.
3. Alternate arms across repeated runs. Separate cold-cache from warm-cache
   measurements. Include failed runs, retries, repair cycles and any manual
   intervention in the cost per successful task.
4. Require equivalent requirement/scenario coverage, correct final verdicts,
   passing OpenSpec validation, current performance evidence and successful UI
   repair. Have reviewers assess outputs without knowing the branch. A missing
   tool, missing requirement or unsupported COMPLETE verdict is a quality failure.
5. Compare success rate, cost per success, total input/output/reasoning tokens,
   provider-reported cached tokens, sequential call count, and p50/p95 wall time.
   Split provider latency from callbacks, summarization, tools and queue delay.
   ADK `call_llm` spans can include callback work; do not equate them with pure
   provider inference. Preserve per-run reports and task revisions.

Set rollout thresholds from baseline variance and review requirements before
enabling a gate. Provider-side savings and unchanged task quality have not yet
been established by these deterministic tests or by validating the YAML schema.

Existing Anthropic prompt caching is already configured in `model_factory.py`.
Measure its actual hit rate where supported. Do not send Anthropic-specific cache
options to Grok without verified provider support. Artifact persistence and
specialist activation also have overhead; retain them only where end-to-end
measurements justify the tradeoff.

## Deployment compatibility

Deploy the worker with `decode_verification_prompt` before deploying the runner
that sends envelopes. The new worker accepts legacy plain prompts; legacy
marker text is not promoted to trusted state. An old worker cannot decode the
new envelope. Update runner and worker together or roll back the runner first.
