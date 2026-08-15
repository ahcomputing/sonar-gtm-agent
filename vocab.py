"""Closed vocabulary shared by the agent and the world.

PLAYBOOK.md §1: the vocabulary is fixed and closed; ``world/`` and ``agent/``
must agree exactly or the bench scorecard silently measures nothing. This
module is the single source of truth for the labels and the deterministic entry
id convention. It contains NO hidden truth — every value here is either exposed
on a Post or is the agent's own choice, so importing it does not leak the world's
answers.
"""

from __future__ import annotations

SENIORITY = ("cto", "vp", "head", "ic")
MOOD = ("venting", "asking", "announcement", "celebrating")
DEGREE = ("1st", "2nd", "3rd")
POST_AGE = ("lt_90m", "90m_to_6h", "gt_6h")
TACTIC = ("specific_question", "insight", "resource_offer", "pitch")
LENGTH = ("le_3_sent", "4_to_5_sent", "gt_5_sent")

# The axes a draft records in axes_used, and the playbook list each maps to.
# Keys are the axes_used keys; values are the playbook list name.
AXES = {
    "seniority": "segments",
    "mood": "segments",
    "degree": "segments",
    "segment": "segments",   # the mood x degree interaction
    "timing": "timing",
    "tactic": "tactics",
    "format": "formats",
}


def entry_id(axis: str, match: dict[str, str]) -> str:
    """Deterministic id for a playbook AxisEntry, derived from its match dict.

    Stable ordering means the same (axis, match) always yields the same id, so
    the scorecard, learning, and scoring can all address the same entry without
    a shared registry.
    """
    parts = [axis] + [f"{k}-{v}" for k, v in sorted(match.items())]
    return "-".join(parts)
