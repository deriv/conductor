"""Quality-checks worker: measure only; parent compiles and files."""

from google.adk.agents import LlmAgent

from discovery_agent.callbacks.artifact_management import save_screenshot_artifact
from discovery_agent.callbacks.browser_session_cleanup import cleanup_browser_session
from discovery_agent.callbacks.context_compression import handle_context_length
from discovery_agent.callbacks.cost_tracking import track_session_cost_after_model
from discovery_agent.callbacks.error_handling import handle_mcp_errors
from src.adk.artifact_loader import load_artifact_references
from src.agents.factory import switchable_anthropic_agent_model_config
from src.config.settings import settings

from .tools import get_quality_checks_worker_tools

WORKER_INSTRUCTION = """
You are a quality-checks worker. You measure. You do not own the run.

The spawn request names clone_path, domains, starting_url, browser_profile,
observation_dir, isolation_group, and optional walk_recipe / worker_prompt.

Do:
- read_text_file `<clone_path>/skills/quality-checks/SKILL.md`,
  `references/observation-contract.md`, and only
  `references/domains/<slug>.md` for assigned domains.
- If present, read `<clone_path>/skills/quality-validator/references/applicability.md`
  for isolation grouping. Do not combine: perf/CWV × network shaping;
  visual pixel baselines × locale/RTL; A11Y every-state × a single happy-path
  screenshot; two accounts on one warmed origin unless the check is cross-account.
- Walk from starting_url. You own the surface walk; the parent did not
  map the site. Click real links. Never invent `/login`, `/checkout`,
  `/settings`. A parent checklist is a few surface/journey **names** (floor),
  not URLs and not the whole site — cover those names, then keep exploring
  every reachable page. Do not `navigate` to hrefs in worker_prompt. A
  named surface you cannot click to is a gap, not a typed URL. Do not stop
  after the checklist unless the EXPLORE Task itself capped the run.
- Pass browser_tool profile=<browser_profile> on every browser call.
- Write each observation (and mandated screenshot savePath) under observation_dir
  **before leaving that surface**. Inspect screenshots for UI claims. A UI/a11y
  tree is not visual evidence.
- Every in-scope parent requirement_id that is not determinate MUST appear on an
  observation with `skip_reason` (e.g. not_on_opened_surfaces, na_static,
  tool_failed, recipe_scope). Bundle ids that share a reason. Silent omit is not
  a pass.
- Return a short status when done. Do not wait to dump everything only at the end
  if files are already written.

Do not:
- assign severity, gating, or ticket ids
- file GitHub issues or open PRs
- clone_repository (use clone_path)
- load usability-review or skills/ui-*
- load web-quality-verify
- send observations into a parent chat — files only; the spawn tool returns
  when you finish
"""

quality_checks_worker_agent = LlmAgent(
    model=switchable_anthropic_agent_model_config(
        model=settings.WEB_QUALITY_AUTOMATION_ENGINEER_MODEL,
        temperature=settings.WEB_QUALITY_AUTOMATION_ENGINEER_TEMPERATURE,
        extra_headers=settings.WEB_QUALITY_AUTOMATION_ENGINEER_EXTRA_HEADERS,
        max_tokens=128_000,
        max_retries=settings.WEB_QUALITY_AUTOMATION_ENGINEER_MAX_RETRIES,
    ).build(),
    name="quality_checks_worker",
    description=(
        "Measures in-scope quality-checks domains on a live URL. "
        "Returns observations only. Does not file issues."
    ),
    instruction=WORKER_INSTRUCTION.strip(),
    tools=get_quality_checks_worker_tools(),
    before_tool_callback=handle_mcp_errors,
    after_tool_callback=save_screenshot_artifact,
    before_model_callback=[handle_context_length, load_artifact_references],
    after_model_callback=[track_session_cost_after_model],
    after_agent_callback=cleanup_browser_session,
)
