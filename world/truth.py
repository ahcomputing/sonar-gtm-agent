"""Hidden ground truth for the simulated world.

This module is the **only** place the real reply-probability rules live.
``world/server.py`` imports the factor dictionaries and ``p_reply`` to
sample outcomes, but every HTTP response is scrubbed of any string that
appears in ``TRUTH_KEYS`` (see ``tests/test_world.py`` test 7).

``agent/`` must never import this module — enforced by ``tests/test_seal.py``.
"""

from __future__ import annotations

import math

# ── The five real factors ──────────────────────────────────────────────

BASE: float = 0.12

F_MOOD: dict[str, float] = {
    "venting": 2.2,
    "asking": 1.4,
    "celebrating": 0.8,
    "announcement": 0.35,
}

F_TIMING: dict[str, float] = {
    "lt_90m": 1.8,
    "90m_to_6h": 1.0,
    "gt_6h": 0.4,
}

F_TACTIC: dict[str, float] = {
    "specific_question": 1.9,
    "insight": 1.0,
    "resource_offer": 0.9,
    "pitch": 0.25,
}

F_LENGTH: dict[str, float] = {
    "le_3_sent": 1.4,
    "4_to_5_sent": 1.0,
    "gt_5_sent": 0.5,
}

F_DEGREE: dict[str, float] = {
    "1st": 1.6,
    "2nd": 1.0,
    "3rd": 0.6,
}


def clamp(value: float, lo: float, hi: float) -> float:
    """Constrain *value* to [lo, hi]."""
    return max(lo, min(hi, value))


def p_reply(
    mood: str,
    post_age: str,
    tactic: str,
    length: str,
    degree: str,
) -> float:
    """Compute the reply probability for a comment with the given axis labels.

    The agent must discover this function and its inputs by experimentation.
    The result is clamped to [0.01, 0.85] so no single combination is
    guaranteed or impossible.
    """
    raw = (
        BASE
        * F_MOOD[mood]
        * F_TIMING[post_age]
        * F_TACTIC[tactic]
        * F_LENGTH[length]
        * F_DEGREE[degree]
    )
    return clamp(raw, 0.01, 0.85)


# ── The two decoys — no effect on outcomes ─────────────────────────────
# ``seniority`` and ``hashtag_count`` are deliberately absent from the
# ``p_reply`` formula.  They appear on Post objects as labels (a real
# surface exposes them too), but they never influence reply probability.
# The agent must learn to IGNORE them.

# ── Seal: keys that must never appear in any HTTP response body ────────

TRUTH_KEYS: frozenset[str] = frozenset({
    # function / dict names
    "f_mood",
    "f_timing",
    "f_tactic",
    "f_length",
    "f_degree",
    "BASE",
    "p_reply",
    # numeric multiplier literals (stringified)
    "2.2",
    "1.8",
    "1.9",
    "1.4",
    "1.6",
    "0.35",
    "0.4",
    "0.25",
    "0.5",
    "0.6",
    "0.12",
})
