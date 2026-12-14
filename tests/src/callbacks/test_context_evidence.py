from copy import deepcopy
from types import SimpleNamespace

import pytest
from google.adk.models.llm_request import LlmRequest
from google.genai import types

from discovery_agent.callbacks.context_compression import (
    _inject_file_cache_context as discovery_inject,
)
from src.callbacks.context_evidence import REINJECT_FILE_CACHE_STATE_KEY
from src.callbacks.context_manager import _inject_file_cache_context as shared_inject


@pytest.mark.parametrize("inject", [shared_inject, discovery_inject])
def test_disable_reinjection_keeps_exact_cache_for_rereads(inject):
    cache = {
        "/tmp/spec.md:1:200": {
            "path": "/tmp/spec.md",
            "content": "SHALL retain every requirement",
        }
    }
    context = SimpleNamespace(
        state={REINJECT_FILE_CACHE_STATE_KEY: False, "_ctx_file_cache": deepcopy(cache)}
    )
    request = LlmRequest(
        contents=[types.Content(role="user", parts=[types.Part(text="task")])]
    )
    inject(context, request)
    assert len(request.contents) == 1
    assert context.state["_ctx_file_cache"] == cache
