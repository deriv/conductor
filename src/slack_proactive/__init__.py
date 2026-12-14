"""Slack proactive channel relevance classification."""

from .classify import (
    ProactiveClassifyResult,
    ProactiveClassifySchema,
    classify_slack_message,
    proactive_classify_from_api_payload,
)

__all__ = [
    "ProactiveClassifyResult",
    "ProactiveClassifySchema",
    "classify_slack_message",
    "proactive_classify_from_api_payload",
]
