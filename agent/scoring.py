"""Opportunity scoring — Thompson sampling over the playbook.

Implements PLAYBOOK.md §4 + spec.md §4: for each candidate post, gather
applicable axis entries, draw a Thompson sample per entry, combine as a
product, and return the argmax post.

Fully deterministic given the caller's rng; no module-level random state.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any

import vocab
from agent.playbook import Playbook

__all__ = ["pick", "explain", "post_age_bucket"]

# ---------------------------------------------------------------------------
# post_age_bucket — classify age into the three timing buckets
# ---------------------------------------------------------------------------

def post_age_bucket(age: timedelta) -> str:
    """Classify a post age into the timing vocabulary bucket.

    PLAYBOOK.md §1: lt_90m · 90m_to_6h · gt_6h.
    """
    total_seconds = age.total_seconds()
    if total_seconds < 90 * 60:  # < 90 minutes
        return "lt_90m"
    elif total_seconds < 6 * 3600:  # < 6 hours
        return "90m_to_6h"
    else:
        return "gt_6h"


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _sorted_dict_items(d: dict) -> list:
    """Sorted items for deterministic iteration."""
    return sorted(d.items())


def _thompson_sample_entry(entry: dict, rng: random.Random) -> float:
    """Thompson draw for one AxisEntry, with avoided + discard penalties.

    From PLAYBOOK.md §4 + §6:
    - Base sample via Beta(1+successes, 1+failures) using the caller's rng
      (NOT the global random — determinism requires the caller to control the seed)
    - avoided entries: multiply by 0.15
    - discard penalty: multiply by min(0.9 ** discards, 0.5)
    """
    ev = entry["evidence"]
    a = 1 + ev["successes"]
    b = 1 + ev["trials"] - ev["successes"]
    s = rng.betavariate(a, b)
    # avoided downweight
    if entry["state"] == "avoided":
        s *= 0.15
    # discard penalty: multiply by 0.9**discards, floored at 0.5
    discards = ev.get("discards", 0)
    mult = max(0.9 ** discards, 0.5)
    s *= mult
    return s


def _tactic_entry_for_post(
    playbook: Playbook, rng: random.Random
) -> tuple[str, dict, float]:
    """Thompson-sample over all tactic entries; return (tactic_value, entry, sample)."""
    best_tactic = None
    best_entry = None
    best_sample = -1.0
    for tactic in vocab.TACTIC:
        entry = playbook.entry("tactics", {"tactic": tactic})
        s = _thompson_sample_entry(entry, rng)
        if s > best_sample:
            best_sample = s
            best_tactic = tactic
            best_entry = entry
    return best_tactic, best_entry, best_sample


def _format_entry_for_post(
    playbook: Playbook, rng: random.Random
) -> tuple[str, dict, float]:
    """Thompson-sample over all length entries; return (length_value, entry, sample)."""
    best_length = None
    best_entry = None
    best_sample = -1.0
    for length in vocab.LENGTH:
        entry = playbook.entry("formats", {"length": length})
        s = _thompson_sample_entry(entry, rng)
        if s > best_sample:
            best_sample = s
            best_length = length
            best_entry = entry
    return best_length, best_entry, best_sample


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def pick(
    posts: list, playbook: Playbook, rng: random.Random, now: datetime
) -> tuple[Any, dict]:
    """Thompson sampling over the playbook.

    Returns (best_post, axes_used) or (None, {}) when no post has a
    positive score. ``axes_used`` maps axis key → entry id.
    """
    if not posts:
        return None, {}

    best_post = None
    best_score = -1.0
    best_axes: dict[str, str] = {}

    for post in posts:
        # Gather per-axis entries and their Thompson samples.
        seniority_entry = playbook.entry("segments", {"seniority": post.seniority})
        mood_entry = playbook.entry("segments", {"mood": post.mood})
        degree_entry = playbook.entry("segments", {"degree": post.degree})
        segment_entry = playbook.entry("segments", {"mood": post.mood, "degree": post.degree})

        age = now - post.posted_at
        bucket = post_age_bucket(age)
        timing_entry = playbook.entry("timing", {"post_age": bucket})

        # Tactic & format: Thompson-sample across all values, pick the max.
        tactic_val, tactic_entry, _ = _tactic_entry_for_post(playbook, rng)
        format_val, format_entry, _ = _format_entry_for_post(playbook, rng)

        # Per-entry samples with penalties.
        entries_and_keys: list[tuple[str, str, dict]] = [
            ("seniority", vocab.entry_id("seniority", {"seniority": post.seniority}), seniority_entry),
            ("mood", vocab.entry_id("mood", {"mood": post.mood}), mood_entry),
            ("degree", vocab.entry_id("degree", {"degree": post.degree}), degree_entry),
            ("segment", vocab.entry_id("segment", {"mood": post.mood, "degree": post.degree}), segment_entry),
            ("timing", vocab.entry_id("timing", {"post_age": bucket}), timing_entry),
            ("tactic", vocab.entry_id("tactic", {"tactic": tactic_val}), tactic_entry),
            ("format", vocab.entry_id("format", {"length": format_val}), format_entry),
        ]

        score = 1.0
        axes_used: dict[str, str] = {}
        for axis_key, eid, entry in entries_and_keys:
            s = _thompson_sample_entry(entry, rng)
            score *= s
            axes_used[axis_key] = eid

        if score > best_score:
            best_score = score
            best_post = post
            best_axes = axes_used

    if best_score <= 0.0:
        return None, {}

    return best_post, best_axes


def explain(
    post: Any, axes_used: dict, playbook: Playbook
) -> list[str]:
    """Per-axis human-readable explanation for the "Why I chose this" card.

    Returns lines like ``"mood=venting: 11/32 — 34% (≥21% at 90%)"``.
    """
    lines: list[str] = []
    for axis_key, eid in _sorted_dict_items(axes_used):
        entry = playbook.find_entry(eid)
        if entry is None:
            lines.append(f"{axis_key}={eid}: (no data)")
            continue
        ev = entry["evidence"]
        match_str = ", ".join(f"{k}={v}" for k, v in _sorted_dict_items(entry["match"]))
        trials = ev["trials"]
        successes = ev["successes"]
        if trials == 0:
            lines.append(f"{axis_key}={match_str}: 0/0 — no trials yet")
        else:
            pct = round(100 * successes / trials)
            wilson_low = round(100 * ev["wilson_low"])
            lines.append(
                f"{axis_key}={match_str}: {successes}/{trials} — {pct}% "
                f"(≥{wilson_low}% at 90%)"
            )
    return lines
