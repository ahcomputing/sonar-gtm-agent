"""Sonar's LLM layer — Ollama proxy to the model host.

Re-exports the harvested client (call discipline unchanged from the previous
build) and the prompt/schema builders. The agent imports these through this
package, and tests monkeypatch ``llm_server.client.chat_json`` here.
"""

from llm_server.client import (
    CHAT_MODEL,
    MAX_ATTEMPTS,
    OLLAMA_BASE,
    VOLUME_MODEL,
    LLMResult,
    chat_json,
    verify_models,
)
from llm_server.prompts import (
    DRAFT_SCHEMA,
    RULE_SCHEMA,
    draft_system,
    draft_user,
    induction_system,
    induction_user,
)

__all__ = [
    "CHAT_MODEL",
    "VOLUME_MODEL",
    "OLLAMA_BASE",
    "MAX_ATTEMPTS",
    "LLMResult",
    "chat_json",
    "verify_models",
    "DRAFT_SCHEMA",
    "RULE_SCHEMA",
    "draft_system",
    "draft_user",
    "induction_system",
    "induction_user",
]
