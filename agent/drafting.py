"""Draft composition — the LLM call plus the deterministic stub.

``compose`` is the sync entry point the core calls (spec.md §4, tick step 3).
It resolves the scoring choices in ``axes`` to real values (tactic, target
length), prompts the 26B model via ``llm_server``, and measures the ACTUAL
length of whatever text came back — re-pointing the ``format`` axis at the
measured bucket. Learning records what was actually written, not what was asked
for.

When the LLM is unavailable (``fast=True``, a failure, or empty output) we fall
back to ``stub_draft``, a deterministic canned reply — neither the bench nor any
headless run may ever depend on the model host being up.
"""

from __future__ import annotations

import asyncio
import re
from hashlib import sha256

from agent.surfaces.base import Draft, Post
from llm_server import client
from llm_server.prompts import DRAFT_SCHEMA, draft_system, draft_user
from vocab import LENGTH, TACTIC, entry_id

__all__ = ["compose", "stub_draft", "length_bucket"]

DEFAULT_TACTIC = "specific_question"
DEFAULT_LENGTH = "le_3_sent"

# A sentence ends at . ! ? followed by whitespace or end-of-string. Abbreviations
# ("e.g.", "U.S.") over-count slightly; that is a deliberate, deterministic trade
# for a measurement that must never depend on the model.
_SENTENCE_END = re.compile(r"[.!?](?:\s|$)")

# Deterministic stub replies — variants per tactic, chosen by post-id hash.
_STUB_TEXT_VARIANTS: dict[str, tuple[str, ...]] = {
    "specific_question": (
        "Interesting take — what's changed most for you since the start?",
        "Curious how you'd approach this now, given how fast the landscape is moving.",
        "What's the one constraint that still holds you back?",
    ),
    "insight": (
        "This is the part most people miss — the real friction is usually earlier in the funnel.",
        "The pattern I keep seeing: the constraint isn't the tech, it's the handoff.",
        "Most teams get this backwards — the bottleneck is usually the data, not the play.",
    ),
    "resource_offer": (
        "We've been building exactly this — happy to share what worked and what didn't.",
        "There's a template for this that we open-sourced. Worth a look?",
        "I wrote up something similar last quarter — happy to send it over.",
    ),
    "pitch": (
        "Love this. Worth 20 minutes to compare notes on how you're approaching it?",
        "This is close to our roadmap — would you be up for a quick call?",
        "Strong take. Could trade notes on how we're solving the same problem.",
    ),
}

_STUB_OBJECTIVES: dict[str, str] = {
    "specific_question": "Get the author to reply with a specific answer",
    "insight": "Establish credibility with a non-generic observation",
    "resource_offer": "Position a concrete resource as useful without pitching hard",
    "pitch": "Convert engagement into a scheduled follow-up",
}

# Filler sentences that pad a stub out to 4 or 6 sentences — the length axis
# must be learnable, so the bench's drafts vary in measured length.
_STUB_FILLERS: dict[str, tuple[str, ...]] = {
    "specific_question": (
        "I ask because the answer usually changes how you frame the fix.",
        "Most teams find the root cause sits a layer below where the pain shows.",
        "It would be interesting to hear what you tried before it broke.",
        "The people who solved this tend to start with a one-line audit.",
        "Either way it is worth naming the constraint out loud first.",
    ),
    "insight": (
        "The mistake is treating the symptom as the whole problem.",
        "When you look at the funnel, the leak is rarely where it feels like.",
        "Teams that fix this do it at the handoff, not at the tool.",
        "The pattern holds across companies I have worked with.",
        "It changes what a good first step looks like.",
    ),
    "resource_offer": (
        "It started as an internal doc and grew into something teams reuse.",
        "The checklist covers the parts nobody remembers on day one.",
        "Happy to send the version we use for new accounts.",
        "It works best paired with a ten-minute walkthrough.",
        "No pitch attached, just saves you the dead ends.",
    ),
    "pitch": (
        "The overlap with what we build is genuinely close.",
        "Twenty minutes and I can show the parts that map to your stack.",
        "We have run this play with three teams in the same spot.",
        "It is a two-way conversation, not a demo treadmill.",
        "Worst case you leave with a shorter list of options.",
    ),
}


def length_bucket(text: str) -> str:
    """Sentence-count bucket for the format axis (PLAYBOOK.md §1 vocabulary)."""
    text = (text or "").strip()
    if not text:
        return DEFAULT_LENGTH
    sentences = len(_SENTENCE_END.findall(text))
    if sentences <= 3:
        return "le_3_sent"
    if sentences <= 5:
        return "4_to_5_sent"
    return "gt_5_sent"


def _decode_entry_value(eid: str, values: tuple[str, ...]) -> str | None:
    """Read the match value out of an entry id directly.

    Entry ids are ``<axis>-<key>-<value>`` with no hyphens inside values, so
    the trailing segment is the value. Reading the id (instead of looking the
    entry up) keeps the control arm working — its playbook never materializes
    axis entries, so ``find_entry`` returns None.
    """
    if not eid or "-" not in eid:
        return None
    value = eid.rsplit("-", 1)[1]
    return value if value in values else None


def _format_entry_id(text: str) -> str:
    """The formats-list entry id for the ACTUAL length of ``text``.

    Axis is "format" (not "formats") — that is what ``vocab.entry_id`` needs to
    produce an id ``agent/playbook.py`` can resolve (its ids begin ``format-``).
    """
    return entry_id("format", {"length": length_bucket(text)})


def _resolve_tactic(playbook, axes: dict) -> str:
    eid = axes.get("tactic")
    value = _decode_entry_value(eid or "", TACTIC)
    if value is not None:
        return value
    e = playbook.find_entry(eid) if eid else None
    if e is not None:
        return (e.get("match") or {}).get("tactic") or DEFAULT_TACTIC
    return DEFAULT_TACTIC


def _resolve_target(playbook, axes: dict) -> str:
    eid = axes.get("format")
    value = _decode_entry_value(eid or "", LENGTH)
    if value is not None:
        return value
    e = playbook.find_entry(eid) if eid else None
    if e is not None:
        return (e.get("match") or {}).get("length") or DEFAULT_LENGTH
    return DEFAULT_LENGTH


def _enabled_rules(playbook) -> list[dict]:
    return [r for r in playbook.entries("style_rules") if r.get("enabled")]


def _stub_text(post: Post, tactic: str, target: str) -> str:
    """Deterministic stub text honouring the target length bucket.

    The world derives ``length`` from the text we send, so a stub that is
    always one sentence would make the format axis unlearnable — the bench
    needs variable-length drafts. The opening line is the tactic variant; the
    fillers pad it out to the target sentence count.
    """
    variants = _STUB_TEXT_VARIANTS.get(tactic) or _STUB_TEXT_VARIANTS[DEFAULT_TACTIC]
    fillers = _STUB_FILLERS.get(tactic) or _STUB_FILLERS[DEFAULT_TACTIC]
    target_count = {"le_3_sent": 1, "4_to_5_sent": 4, "gt_5_sent": 6}.get(
        target, 1)
    digest = sha256(f"{post.id}|{tactic}|{target}".encode("utf-8")).hexdigest()
    seed = int(digest[:8], 16)
    parts = [variants[seed % len(variants)]]
    for i in range(1, target_count):
        parts.append(fillers[(seed >> (3 * i)) % len(fillers)])
    return " ".join(parts)


def stub_draft(post: Post, playbook, axes: dict) -> Draft:
    """Deterministic, LLM-free draft — importable by the bench.

    Text is a canned reply keyed on ``post.id + tactic + target length``
    (stable across runs and across the sim/control arm). Still returns a fully
    valid Draft: the tactic is resolved, the ``format`` axis points at the
    measured bucket, and the text is always non-empty.
    """
    tactic = _resolve_tactic(playbook, axes)
    target = _resolve_target(playbook, axes)
    text = _stub_text(post, tactic, target)
    axes_used = dict(axes)
    axes_used["format"] = _format_entry_id(text)
    return Draft(
        post_id=post.id,
        text=text,
        tactic=tactic,
        objective=_STUB_OBJECTIVES.get(tactic, _STUB_OBJECTIVES[DEFAULT_TACTIC]),
        rationale=(
            f"Deterministic stub (no LLM): {post.author}, {post.seniority}/{post.mood}, "
            f"tactic {tactic}."
        ),
        playbook_version=playbook.version,
        axes_used=axes_used,
    )


def _record_applied(playbook, rule_ids: list[str]) -> None:
    """Increment ``applied`` on the rules the model reported in ``rules_applied``.

    Matches by rule id — never by text (docs/PLAYBOOK.md §2). agent/playbook.py
    has no public method for this yet; when a small ``record_style_applied(ids)``
    lands there, this will call it. Until then it is a deliberate no-op and is
    reported in the llm-layer build report rather than hacking playbook.py.
    """
    ids = [i for i in (rule_ids or []) if i]
    if not ids:
        return
    method = getattr(playbook, "record_style_applied", None)
    if callable(method):
        method(ids)


def compose(post: Post, playbook, axes: dict, *, fast: bool = False,
            temperature: float = 0.8, objective: str = "") -> Draft:
    """Sync wrapper: resolve axes, call the LLM, fall back to the stub.

    ``axes`` maps axis keys to playbook entry ids (chosen by scoring); ``tactic``
    and ``format`` are resolved to values, the enabled style rules go in as
    ``id: text`` lines, and the returned Draft records the ACTUAL length bucket.
    """
    if fast:
        return stub_draft(post, playbook, axes)

    tactic = _resolve_tactic(playbook, axes)
    target = _resolve_target(playbook, axes)
    rules = _enabled_rules(playbook)

    data = None
    try:
        result = asyncio.run(
            client.chat_json(
                draft_system(playbook.persona),
                draft_user(post, tactic, target, rules, objective=objective),
                DRAFT_SCHEMA,
                fallback=None,
                temperature=temperature,
            )
        )
        if result is not None:
            data = result.data
    except Exception:
        data = None

    text = ((data or {}).get("text") or "").strip()
    if not text:
        return stub_draft(post, playbook, axes)

    axes_used = dict(axes)
    axes_used["format"] = _format_entry_id(text)
    _record_applied(playbook, (data or {}).get("rules_applied"))

    return Draft(
        post_id=post.id,
        text=text,
        tactic=tactic,
        objective=((data or {}).get("objective") or "").strip() or _STUB_OBJECTIVES[DEFAULT_TACTIC],
        rationale=((data or {}).get("rationale") or "").strip(),
        playbook_version=playbook.version,
        axes_used=axes_used,
    )
