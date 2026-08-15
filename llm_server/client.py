"""Ollama client — the single place the call discipline lives.

Harvested nearly verbatim from the previous build's ``server/llm.py``; the call
discipline (spec.md §3) is enforced here and nowhere else, so there is exactly
one place to audit it:

  * native ``/api/chat`` — never the OpenAI-compatible surface
  * ``"think": false``, ``"stream": false``, ``"format": <schema>`` on every call
  * ``"options": {"temperature": 0.2, "num_ctx": 8192}`` — the default; callers
    may override ``temperature`` per call (the reply draft runs hotter so two
    runs differ, the rule induction stays cold so its JSON stays reliable)
  * every call wrapped in a timeout
  * on timeout or malformed JSON: retry **once** with a shortened prompt, then
    return a deterministic fallback

The retry budget is a constant, not a loop variable, because a retry loop
against a 26B model on a shared GPU is a documented production failure on this
fleet. ``MAX_ATTEMPTS = 2`` and the only way to change it is to edit this line.

Models verified present on the model host via ``GET /api/tags`` — see ``verify_models()``:

  * ``gemma4:26b`` (CHAT_MODEL) — the agent's drafts and rule induction
  * ``gemma4:12b`` (VOLUME_MODEL) — the world's synthetic reply text, volume only

Both endpoint and models are env-overridable (``OLLAMA_BASE_URL``,
``OLLAMA_CHAT_MODEL``, ``OLLAMA_VOLUME_MODEL``) so tests and the bench can point
anywhere without editing code.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any

import httpx

log = logging.getLogger("sonar.llm")

# ── endpoints and models ──────────────────────────────────────────────────

OLLAMA_BASE = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
CHAT_URL = f"{OLLAMA_BASE}/api/chat"
TAGS_URL = f"{OLLAMA_BASE}/api/tags"

# gemma4:26b confirmed loaded on the model host 2026-08-14 (GET /api/tags).
CHAT_MODEL = os.environ.get("OLLAMA_CHAT_MODEL", "gemma4:26b")
# gemma4:12b confirmed loaded on the model host — volume work only, never drafting.
VOLUME_MODEL = os.environ.get("OLLAMA_VOLUME_MODEL", "gemma4:12b")

# ── call discipline constants ─────────────────────────────────────────────

MAX_ATTEMPTS = 2          # first try + exactly one shortened retry. Never a loop.
CHAT_TIMEOUT_S = float(os.environ.get("LLM_TIMEOUT_S", "60"))
RETRY_TIMEOUT_S = float(os.environ.get("LLM_RETRY_TIMEOUT_S", "40"))

OPTIONS: dict[str, Any] = {"temperature": 0.2, "num_ctx": 8192}


class LLMResult:
    """What a structured call produced, and how it got there.

    `mode` is surfaced so callers can tell the difference between a real answer
    and a deterministic fallback without inspecting the payload.
    """

    __slots__ = ("data", "mode", "elapsed_ms", "detail")

    def __init__(self, data: Any, mode: str, elapsed_ms: int, detail: str = "") -> None:
        self.data = data
        self.mode = mode          # "ok" | "retry_ok" | "fallback"
        self.elapsed_ms = elapsed_ms
        self.detail = detail

    @property
    def ok(self) -> bool:
        return self.mode != "fallback"

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<LLMResult {self.mode} {self.elapsed_ms}ms {self.detail}>"


def _payload(
    system: str,
    user: str,
    schema: dict[str, Any],
    temperature: float | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    options = dict(OPTIONS)
    if temperature is not None:
        options["temperature"] = temperature
    return {
        "model": model or CHAT_MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "think": False,
        "stream": False,
        "format": schema,
        "options": options,
    }


def _parse(content: str) -> Any:
    """Ollama with `format: <schema>` returns a JSON document in `message.content`.

    It is normally clean, but a model that runs out of `num_predict` produces a
    truncated document, so parse failures are expected and handled — they are
    what triggers the single retry.
    """
    text = (content or "").strip()
    if not text:
        raise ValueError("empty content")
    return json.loads(text)


async def chat_json(
    system: str,
    user: str,
    schema: dict[str, Any],
    fallback: Any = None,
    *,
    short_user: str | None = None,
    timeout: float | None = None,
    retry_timeout: float | None = None,
    temperature: float | None = None,
    client: httpx.AsyncClient | None = None,
    model: str | None = None,
) -> LLMResult:
    """One structured call, one retry, then a deterministic fallback.

    Attempt 1 uses the full prompt. Attempt 2 uses a truncated `user` (~1200
    chars — the shortened-prompt half of the discipline) and a tighter timeout.
    There is no attempt 3 — `MAX_ATTEMPTS` is 2 and the loop below cannot run
    longer than that.
    """
    started = time.monotonic()
    own_client = client is None
    client = client or httpx.AsyncClient()

    attempts = [
        (system, user, timeout or CHAT_TIMEOUT_S),
        (system, short_user or user[:1200], retry_timeout or RETRY_TIMEOUT_S),
    ]
    assert len(attempts) == MAX_ATTEMPTS

    last_detail = ""
    try:
        for index, (sys_msg, usr_msg, tmo) in enumerate(attempts):
            try:
                response = await client.post(
                    CHAT_URL, json=_payload(sys_msg, usr_msg, schema, temperature, model),
                    timeout=tmo,
                )
                response.raise_for_status()
                body = response.json()
                data = _parse(body.get("message", {}).get("content", ""))
            except (httpx.TimeoutException, asyncio.TimeoutError) as exc:
                last_detail = f"timeout after {tmo}s ({type(exc).__name__})"
            except (httpx.HTTPError, json.JSONDecodeError, ValueError, KeyError) as exc:
                last_detail = f"{type(exc).__name__}: {exc}"
            else:
                elapsed = int((time.monotonic() - started) * 1000)
                return LLMResult(data, "ok" if index == 0 else "retry_ok", elapsed)
            log.warning("chat attempt %d/%d failed: %s", index + 1, MAX_ATTEMPTS, last_detail)
    finally:
        if own_client:
            await client.aclose()

    elapsed = int((time.monotonic() - started) * 1000)
    log.error("chat fell back to deterministic default after %d attempts: %s",
              MAX_ATTEMPTS, last_detail)
    return LLMResult(fallback, "fallback", elapsed, last_detail)


async def verify_models(client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    """Reachability of the model host plus confirmation the configured models exist.

    Used by health endpoints. Never raises — health checks that throw are worse
    than useless.
    """
    own_client = client is None
    client = client or httpx.AsyncClient()
    started = time.monotonic()
    try:
        response = await client.get(TAGS_URL, timeout=5.0)
        response.raise_for_status()
        names = [m.get("name", "") for m in response.json().get("models", [])]
        return {
            "reachable": True,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "chat_model": CHAT_MODEL,
            "chat_model_present": CHAT_MODEL in names,
            "volume_model": VOLUME_MODEL,
            "volume_model_present": VOLUME_MODEL in names,
            "models": names,
        }
    except Exception as exc:  # noqa: BLE001 — health must never raise
        return {
            "reachable": False,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "chat_model": CHAT_MODEL,
            "chat_model_present": False,
            "volume_model": VOLUME_MODEL,
            "volume_model_present": False,
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        if own_client:
            await client.aclose()
