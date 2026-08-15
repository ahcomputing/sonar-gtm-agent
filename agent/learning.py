"""The four learning channels → one playbook (spec.md §5, docs/PLAYBOOK.md §6).

    outcome    statistical, no LLM — a resolved follow-up updates every axis
               entry the draft used and runs promotion.
    discard    counted, no LLM — a dismissed proposal bumps `discards` only.
    edit_diff  LLM — user edited the draft; induce a general rule (26B).
    feedback   LLM — the "Instruct AI…" box; same induction, same supersedes.

Only ``outcome`` is statistical; the other two are rule induction. All four
write through ``playbook`` so the evidence stays the single source of truth.

No LLM path may raise: ``ingest_edit`` / ``ingest_feedback`` catch everything
and return None on failure, so the tick loop never dies on a model hiccup.
"""

from __future__ import annotations

from agent import playbook as _pb
from agent.surfaces.base import Draft, Observation
from llm_server import client
from llm_server.prompts import RULE_SCHEMA, induction_system, induction_user

__all__ = [
    "ingest_outcome",
    "ingest_discard",
    "ingest_edit",
    "ingest_feedback",
]

_EMPTY_RULE = {"rule": "", "supersedes": ""}


def ingest_outcome(playbook, observation: Observation, draft: Draft) -> list[str]:
    """Fold one resolved follow-up into the playbook; return transition lines."""
    success = _pb.success_of(observation.replies)
    engagement = _pb.engagement_of(observation.replies, observation.poster_replied)
    return playbook.record_outcome(
        draft.axes_used, success, engagement, observation.observed_at
    )


def ingest_discard(playbook, draft: Draft) -> None:
    """Count a dismissed proposal — negative evidence, never a trial."""
    playbook.record_discard(draft.axes_used)


def is_prose(text: str) -> bool:
    """Whether *text* plausibly is something a human wrote in a comment box.

    The edit channel is the highest-signal input to the playbook, so it must
    never be fed machine output.  When the Voyager POST body could not be
    parsed, ``final_text`` used to arrive here as a raw JSON payload and the
    induction model learned "write replies as raw technical data" — a rule that
    then shaped every subsequent draft.  Upstream is fixed; this is the guard
    that keeps any future upstream slip from reaching the playbook.
    """
    t = (text or "").strip()
    if not t:
        return False
    if t[0] in "{[":
        return False
    for marker in ('":', '":{', "urn:li:", "\\u", "}}", '"$type"'):
        if marker in t:
            return False
    # Serialised payloads are punctuation-dense; prose is not.
    punct = sum(1 for c in t if c in '{}[]":\\')
    return punct / len(t) < 0.08


async def ingest_edit(playbook, draft: Draft, final_text: str) -> dict | None:
    """Induce a style rule from the human's edit of the draft (highest signal).

    Returns the created/replaced rule dict, or None when the model says the edit
    was cosmetic, the text does not look like something a human typed, or the
    LLM path failed.
    """
    if not is_prose(final_text) or final_text.strip() == (draft.text or "").strip():
        return None
    return await _induce(
        playbook,
        before=draft.text,
        after=final_text,
        origin="edit_diff",
        source=f"user edited draft from {draft.text!r} to {final_text!r}",
    )


async def ingest_feedback(playbook, feedback: str) -> dict | None:
    """Induce a style rule from the "Instruct AI…" box."""
    return await _induce(
        playbook,
        before="",
        after=feedback,
        origin="feedback",
        source=f"user feedback: {feedback}",
    )


async def _induce(
    playbook,
    *,
    before: str,
    after: str,
    origin: str,
    source: str,
) -> dict | None:
    """Shared induction: LLM → {rule, supersedes} → playbook.supersede_style_rule.

    ``supersedes`` is applied BY ID and a removed rule is never re-appended
    (the old build's bug — docs/PLAYBOOK.md §6 ⚠️). An empty rule means the
    change was cosmetic and nothing is written.
    """
    # Only offer rules the model is actually allowed to supersede.  Handing it
    # the full list invites it to name a pinned or switched-off rule, and a
    # user's "off" is an instruction, not a starting position.
    existing = [
        r for r in playbook.entries("style_rules")
        if r.get("enabled") and not r.get("pinned")
    ]
    try:
        result = await client.chat_json(
            induction_system(),
            induction_user(before, after, existing),
            RULE_SCHEMA,
            fallback=dict(_EMPTY_RULE),
        )
    except Exception:
        return None
    data = result.data if result is not None else None
    if not isinstance(data, dict):
        return None

    rule_text = (data.get("rule") or "").strip()
    if not rule_text:
        return None
    supersedes_id = (data.get("supersedes") or "").strip() or None

    try:
        return playbook.supersede_style_rule(rule_text, origin, source, supersedes_id)
    except ValueError:
        # Two different failures land here and they deserve different answers.
        #
        # Target exists but is user-owned (pinned or disabled): the model had a
        # real lesson and picked a target it wasn't allowed to touch.  Keep the
        # lesson, drop the removal.
        #
        # Target doesn't exist at all: the model invented an id, so its whole
        # answer is suspect.  Write nothing.
        if supersedes_id and playbook._find_style_rule(supersedes_id) is not None:
            try:
                return playbook.supersede_style_rule(rule_text, origin, source, None)
            except Exception:
                return None
        return None
    except Exception:
        return None
