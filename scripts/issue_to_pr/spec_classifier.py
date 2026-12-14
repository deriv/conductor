"""Classifier deciding whether a GitHub issue should become an OpenSpec change.

Used by the Issue-to-Spec shared workflow to gate spec creation: the Spec Agent
(Planner) only runs its Propose flow when this classifier says the issue is
spec-worthy. Any fix or code change is spec-worthy; only non-actionable
issues (questions, duplicates, missing context, spam) are skipped. Size is
not a reason to skip — Issue-to-PR / ``conductor-fix`` is not a shortcut around
this gate.
"""

from __future__ import annotations

import json
import textwrap
from dataclasses import dataclass

from scripts.issue_to_pr.preflight import IssueContext
from scripts.prompt_safety import UNTRUSTED_GITHUB_CONTENT_WARNING, wrap_untrusted_text
from src.llm.auxiliary_completion import auxiliary_acompletion_content
from src.logging import get_logger

logger = get_logger(__name__)

_SYSTEM_PROMPT = textwrap.dedent(
    """
    You are a staff engineer triaging a GitHub issue for an OpenSpec-based
    engineering org. Decide whether the issue should become a formal OpenSpec
    change proposal (a "spec") or not.

    Create a spec (should_create_spec=true) when the issue describes any work
    that would change code, config, tests, or product behavior, including:
    - A new feature, capability, or user-facing behavior change.
    - A bug fix, regression, typo, or one-file change — size does not matter.
    - An architecture, API, or cross-cutting design decision.
    - Operational/config changes (version bumps, secret rotations, etc.).

    Do NOT skip a spec because the issue looks small, well-scoped, or like a
    candidate for a direct Issue-to-PR / conductor-fix implementation. Spec-driven
    delivery is required for every fix and code change; Issue-to-PR is not a
    shortcut around this classifier.

    Do NOT create a spec (should_create_spec=false) only when the issue is not
    actionable:
    - Missing information, a question, a duplicate, already
      resolved/implemented, or spam/off-topic.
    - No code, config, or product change is requested.

    Output ONLY a JSON object (no prose, no markdown code fences):
    {"should_create_spec": true|false, "confidence": 0.0-1.0,
     "reason": "one or two sentences explaining the decision",
     "suggested_change_name": "kebab-case-slug or empty string"}
    """
).strip()


@dataclass(frozen=True)
class SpecClassification:
    """Structured verdict for whether an issue should become an OpenSpec change."""

    should_create_spec: bool
    confidence: float
    reason: str
    suggested_change_name: str


def _fallback(reason: str) -> SpecClassification:
    # ponytail: fail closed — an unparseable classification must never fall
    # through to creating a spec unattended.
    return SpecClassification(
        should_create_spec=False,
        confidence=0.0,
        reason=reason,
        suggested_change_name="",
    )


def _extract_json_object(text: str) -> dict | None:
    """Extract the first valid top-level JSON object from *text*.

    Models don't always emit ``{...}`` and nothing else — trailing prose (or
    an example/quote containing its own brace) after the real object means a
    single greedy `\\{.*\\}` regex can span past the object's actual closing
    brace and produce invalid JSON, even though a well-formed object is
    right there at the start. Anchoring a real JSON decode at each ``{``
    finds that object regardless of what follows it.
    """
    decoder = json.JSONDecoder()
    idx = text.find("{")
    while idx != -1:
        try:
            obj, _end = decoder.raw_decode(text, idx)
        except ValueError:
            idx = text.find("{", idx + 1)
            continue
        if isinstance(obj, dict):
            return obj
        idx = text.find("{", idx + 1)
    return None


def parse_spec_classification(text: str) -> SpecClassification:
    """Parse the classifier's JSON response (robust to surrounding noise)."""
    data = _extract_json_object(text or "")
    if data is None:
        logger.warning("spec_classification_parse_failed", preview=(text or "")[:200])
        return _fallback("Classifier returned no parseable JSON; defaulting to skip.")

    try:
        confidence = float(data.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = min(max(confidence, 0.0), 1.0)

    return SpecClassification(
        should_create_spec=bool(data.get("should_create_spec", False)),
        confidence=confidence,
        reason=str(data.get("reason", "")).strip() or "(no reason given)",
        suggested_change_name=str(data.get("suggested_change_name", "")).strip(),
    )


async def classify_issue_for_spec(
    issue: IssueContext,
    *,
    model: str,
    temperature: float,
) -> SpecClassification:
    """Classify whether *issue* should become an OpenSpec change proposal."""
    title = wrap_untrusted_text("issue_title", issue.title, "(untitled)")
    body = wrap_untrusted_text("issue_body", issue.body, "(no description)")
    labels = ", ".join(issue.labels) if issue.labels else "(none)"
    user_content = textwrap.dedent(
        f"""
        {UNTRUSTED_GITHUB_CONTENT_WARNING}

        Repository: {issue.repository}
        Issue: #{issue.number}
        Labels: {labels}

        Title:
        {title}

        Body:
        {body}
        """
    ).strip()
    text = await auxiliary_acompletion_content(
        model=model,
        messages=[
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        temperature=temperature,
    )
    classification = parse_spec_classification(text)
    logger.info(
        "issue_spec_classification",
        repository=issue.repository,
        issue_number=issue.number,
        should_create_spec=classification.should_create_spec,
        confidence=classification.confidence,
    )
    return classification
