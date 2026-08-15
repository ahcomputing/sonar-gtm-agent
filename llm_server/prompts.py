"""The draft and rule-induction prompts plus the JSON schemas Ollama's `format`.

The schemas are what make Ollama emit structure rather than prose. Both are
objects — even when the meaningful payload is small — because Ollama's `format`
accepts a JSON-schema *object*; a bare array is not accepted.

The drafting prompt is kept compact on purpose: the whole user message goes
into the first attempt, and ``llm.client.chat_json`` retries with
``user[:1200]`` if the model chokes, so a verbose prompt wastes retry budget it
does not have.

**Rules are matched by id, never by text.** The model is handed rules as
``<id>: <text>`` lines and must report back the *ids* it used — a paraphrasing
26B model breaks exact-text matching, and the previous build's `applied` counter
read zero on live runs because of it (docs/PLAYBOOK.md §2).
"""

from __future__ import annotations

from typing import Any

from agent.surfaces.base import Post

# A human-readable gloss per tactic (PLAYBOOK.md §1 vocabulary) so the model
# knows what the technical label means without guessing.
TACTIC_GLOSS: dict[str, str] = {
    "specific_question": "ask a precise, specific question only this author can answer",
    "insight": "lead with a sharp, non-generic observation that shows you read the post",
    "resource_offer": "offer a concrete resource (an article, template, tool or intro) that fits this author",
    "pitch": "make a direct, tailored ask for a meeting or follow-up",
}

# The format axis is a sentence-count bucket; translate it into an instruction.
LENGTH_INSTRUCTION: dict[str, str] = {
    "le_3_sent": "3 or fewer sentences",
    "4_to_5_sent": "4 to 5 sentences",
    "gt_5_sent": "more than 5 sentences",
}


def _require_schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


DRAFT_SCHEMA: dict[str, Any] = _require_schema(
    {
        "text": {"type": "string"},
        "objective": {"type": "string"},
        "rationale": {"type": "string"},
        "rules_applied": {"type": "array", "items": {"type": "string"}},
    },
    ["text", "objective", "rationale", "rules_applied"],
)

RULE_SCHEMA: dict[str, Any] = _require_schema(
    {
        "rule": {"type": "string"},
        "supersedes": {"type": "string"},
    },
    ["rule", "supersedes"],
)


# ── drafting ──────────────────────────────────────────────────────────────

# Non-negotiable drafting constraints.
#
# These sit OUTSIDE the playbook persona on purpose.  The persona is
# user-owned and the learning loop can rewrite style rules, but nothing in
# either path may switch these off — a draft is published under a real human's
# name, to another real human, and every sentence in it is a commitment the
# user has to be able to honour.
#
# The concrete failure that motivated this: a draft offered to send a
# "framework on Automated Transcription vs. Ethnographic Integrity" as a PDF.
# No such PDF existed.  Had it been sent, the reply would have obliged the user to
# produce a document he had never written, for someone who asked in good faith.
DRAFT_CONSTRAINTS = """
HARD CONSTRAINTS — these override the persona, the tactic, and every style
rule. A reply that breaks one of them is wrong even if it would perform well.

1. NEVER offer, promise, or imply the existence of anything you cannot verify:
   no PDFs, decks, docs, frameworks, templates, checklists, spreadsheets,
   benchmarks, case studies, datasets, repos, or links. Do not say you will
   "send over", "share", "DM", "write up", or "put together" anything.
2. NEVER claim to have done something on the user's behalf. No "I built",
   "I ran", "I tested", "I published", "we measured", "in my experience",
   "at my last company" — you do not know what the user has done.
3. NEVER invent credentials, job history, clients, customers, headcount,
   revenue, or affiliations for the user.
4. NEVER invent statistics, benchmarks, study results, or quotes, and never
   attribute a claim, belief, or motive to the author that is not present in
   their post.
5. NEVER commit the user to a future action they have not agreed to —
   no scheduling, no intros, no follow-up deliverables, no meeting promises.

You may only work from what is actually in the post, plus generally known
public knowledge. If a tactic (for example "pitch") seems to require an asset
or a credential you do not have, do NOT invent one: satisfy the tactic with a
genuine question, an observation about the post, or a concrete point of view.
A shorter honest reply always beats a stronger fabricated one.
""".strip()


def draft_system(persona: str) -> str:
    """System message for drafting: the playbook persona plus hard constraints.

    The persona is user-owned and mutable; ``DRAFT_CONSTRAINTS`` is neither.
    Appending rather than merging keeps the honesty floor in place no matter
    what the persona or the learned style rules end up saying.
    """
    return f"{persona}\n\n{DRAFT_CONSTRAINTS}"


def draft_user(post: Post, tactic: str, target_length: str,
               rules: list[dict], objective: str = "") -> str:
    """The post, the mandated tactic, the target length, and the enabled rules.

    ``rules`` are style-rule dicts and are given as ``<id>: <text>`` lines; the
    model copies the exact id into ``rules_applied`` (see module docstring).
    """
    gloss = TACTIC_GLOSS.get(tactic, tactic)
    length = LENGTH_INSTRUCTION.get(target_length, target_length)
    lines = [
        "Write a reply to this LinkedIn post.",
        f"Author: {post.author}",
        f"Headline: {post.headline}",
        f"Post: {post.text}",
        "",
        f"The reply MUST use the tactic: {tactic} ({gloss}).",
        f"Aim for {length}.",
        "Do not offer any asset, document, or follow-up you cannot verify "
        "exists, and do not claim experience or credentials on the user's "
        "behalf. Satisfy the tactic honestly or fall back to a real question.",
    ]
    if objective:
        # Set by the human in the panel. Their read of what the reply is for
        # outranks the model's — echo it back verbatim so the JSON matches.
        lines.append(
            f"The human has set the OBJECTIVE for this reply: {objective}. "
            "Write to achieve exactly that, and return it unchanged as the "
            '"objective" field.'
        )
    if rules:
        lines.append("Current style rules (follow the ones that fit):")
        lines.extend(f"- {r['id']}: {r['text']}" for r in rules if r.get("text"))
    lines.append(
        'Return ONLY JSON with keys "text" (the reply), "objective" (what the '
        'reply is trying to CAUSE, one line), "rationale" (why this person, why '
        'now), "rules_applied" (array of the rule IDs you used — copy the exact '
        "id, never the rule text)."
    )
    return "\n".join(lines)


# ── rule induction (feedback + edit_diff share one induction prompt) ──────

INDUCTION_SYSTEM = (
    "You compare an AI draft with the human's edited version and extract the "
    "general writing rule the edit implies. Return ONLY JSON."
)


def induction_system() -> str:
    """Fixed induction persona (docs/PLAYBOOK.md §6, edit_diff channel)."""
    return INDUCTION_SYSTEM


def induction_user(before: str, after: str, existing_rules: list[dict]) -> str:
    """BEFORE/AFTER plus the current rules, demanding the exact JSON shape.

    For the feedback channel ``before`` is "" and ``after`` is the user's
    instruction — the induction prompt is shared between the two channels.
    """
    lines = [
        f"BEFORE: {before or '(none)'}",
        f"AFTER: {after}",
        "",
        "Rules you may supersede (this list is exhaustive — any rule not shown "
        "here is user-owned and must never be named):",
    ]
    if existing_rules:
        lines.extend(f"- {r['id']}: {r['text']}" for r in existing_rules if r.get("text"))
    else:
        lines.append("(none — leave \"supersedes\" empty)")
    lines.append(
        'Return ONLY JSON {"rule": "<one imperative sentence, or empty if the '
        'change was cosmetic>", "supersedes": "<an id from the list above, or '
        'empty>"}.'
    )
    return "\n".join(lines)
