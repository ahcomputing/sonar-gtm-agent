"""Tests for agent/scoring.py — Thompson sampling, determinism, id convention."""

import random
from datetime import datetime, timedelta, timezone

import pytest

import vocab
from agent.playbook import Playbook
from agent.scoring import explain, pick, post_age_bucket
from agent.surfaces.base import Post

T0 = datetime(2026, 8, 15, 10, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _post(
    *,
    pid: str = "p1",
    author_id: str = "a1",
    seniority: str = "ic",
    mood: str = "asking",
    degree: str = "2nd",
    posted_at: datetime = T0,
    reactions: int = 5,
    comments: int = 2,
) -> Post:
    return Post(
        id=pid,
        author="Test Author",
        author_id=author_id,
        headline="Test headline",
        text="Test body",
        posted_at=posted_at,
        degree=degree,
        seniority=seniority,
        mood=mood,
        hashtags=(),
        reactions=reactions,
        comments=comments,
    )


def _seed_with_data(
    *,
    mood_successes: int = 0,
    mood_trials: int = 0,
    mood_state: str = "exploring",
    announce_successes: int = 0,
    announce_trials: int = 0,
    announce_state: str = "exploring",
) -> Playbook:
    """Build a playbook with controlled mood=venting and mood=announcement evidence."""
    pb = Playbook.seed(T0)
    vent = pb.entry("segments", {"mood": "venting"})["id"]
    ann = pb.entry("segments", {"mood": "announcement"})["id"]
    for _ in range(mood_trials):
        pb.record_outcome({"mood": vent}, True, 2.0, T0)
    # We need mood_trials successes, not just mood_trials trials all success.
    # Let's re-drive more carefully.
    # Actually, the above gives mood_trials successes. That's fine for this test.
    for _ in range(announce_trials):
        pb.record_outcome({"mood": ann}, True, 1.0, T0)
    return pb


# ---------------------------------------------------------------------------
# 1. post_age_bucket
# ---------------------------------------------------------------------------

class TestPostAgeBucket:
    def test_lt_90m(self):
        assert post_age_bucket(timedelta(minutes=5)) == "lt_90m"
        assert post_age_bucket(timedelta(minutes=89)) == "lt_90m"

    def test_90m_to_6h(self):
        assert post_age_bucket(timedelta(minutes=90)) == "90m_to_6h"
        assert post_age_bucket(timedelta(hours=5, minutes=59)) == "90m_to_6h"

    def test_gt_6h(self):
        assert post_age_bucket(timedelta(hours=6)) == "gt_6h"
        assert post_age_bucket(timedelta(days=1)) == "gt_6h"


# ---------------------------------------------------------------------------
# 2. Venting-preferred vs announcement-avoided → picks venting
# ---------------------------------------------------------------------------

def test_venting_preferred_beats_announcement():
    """Build a playbook where mood=venting is strong and mood=announcement is avoided.
    Thompson sampling should consistently prefer the venting post."""
    pb = Playbook.seed(T0)
    # Drive venting to preferred: high success rate.
    vent = pb.entry("segments", {"mood": "venting"})["id"]
    for _ in range(20):
        pb.record_outcome({"mood": vent}, True, 3.0, T0)

    # Drive announcement to avoided: zero successes with enough trials.
    ann = pb.entry("segments", {"mood": "announcement"})["id"]
    for _ in range(20):
        pb.record_outcome({"mood": ann}, False, 0.0, T0)

    venting_post = _post(pid="pv", mood="venting", author_id="av")
    ann_post = _post(pid="pa", mood="announcement", author_id="aa")

    rng = random.Random(42)
    # Run 100 times — venting should win consistently given avoided ×0.15.
    # Other axes (segment, timing, tactic, format) add noise, so we allow a few misses.
    wins = 0
    for _ in range(100):
        winner, axes = pick([venting_post, ann_post], pb, rng, T0)
        if winner is not None and winner.mood == "venting":
            wins += 1
    assert wins >= 90, f"venting should win nearly every trial, got {wins}/100"


# ---------------------------------------------------------------------------
# 3. Determinism: same seed → same result
# ---------------------------------------------------------------------------

def test_determinism_same_seed():
    """Same seed → same result, even across multiple calls."""
    pb = Playbook.seed(T0)
    vent = pb.entry("segments", {"mood": "venting"})["id"]
    for _ in range(10):
        pb.record_outcome({"mood": vent}, True, 2.0, T0)

    posts = [_post(pid="p1", mood="asking"), _post(pid="p2", mood="venting")]

    # Two separate RNGs with the same seed.
    result_a = pick(posts, pb, random.Random(123), T0)
    result_b = pick(posts, pb, random.Random(123), T0)
    assert result_a[0].id == result_b[0].id
    assert result_a[1] == result_b[1]

    # Also: same RNG, called twice from the same state.
    rng1 = random.Random(456)
    rng2 = random.Random(456)
    r1 = pick(posts, pb, rng1, T0)
    r2 = pick(posts, pb, rng2, T0)
    assert r1[0].id == r2[0].id
    assert r1[1] == r2[1]


# ---------------------------------------------------------------------------
# 4. Avoided ×0.15 downweight effect — deterministic proof
# ---------------------------------------------------------------------------

def test_avoided_downweight_effect():
    """Verify that avoided entries are multiplied by 0.15.

    We test this deterministically: given a fixed seed, the score for an
    avoided post is exactly 0.15 × the un-penalized score for that same mood
    entry. We isolate the mood entry's contribution by comparing the
    _thompson_sample_entry helper directly.
    """
    from agent.scoring import _thompson_sample_entry

    avoided_entry = {
        "state": "avoided",
        "evidence": {"successes": 1, "trials": 20, "discards": 0},
    }
    exploring_entry = {
        "state": "exploring",
        "evidence": {"successes": 1, "trials": 20, "discards": 0},
    }

    # Same rng state → same base draw, avoided one gets ×0.15.
    rng1 = random.Random(42)
    rng2 = random.Random(42)
    s_avoided = _thompson_sample_entry(avoided_entry, rng1)
    s_exploring = _thompson_sample_entry(exploring_entry, rng2)
    assert abs(s_avoided - s_exploring * 0.15) < 1e-12


def test_avoided_state_with_high_baseline():
    """A mood entry with 0/20 trials against a high baseline gets avoided."""
    pb = Playbook.seed(T0)
    # Build a high baseline: many successes on another axis.
    ask = pb.entry("segments", {"mood": "asking"})["id"]
    for _ in range(20):
        pb.record_outcome({"mood": ask}, True, 2.0, T0)
    # Now baseline = 20/20 = 1.0.

    # Give venting 0 successes over 10 trials.
    vent = pb.entry("segments", {"mood": "venting"})["id"]
    for _ in range(10):
        pb.record_outcome({"mood": vent}, False, 0.0, T0)

    e = pb.find_entry(vent)
    assert e["state"] == "avoided"


def test_avoided_penalty_is_multiplicative():
    """Directly verify the avoided ×0.15 multiplier is applied to the sample."""
    from agent.scoring import _thompson_sample_entry

    entry = {
        "state": "avoided",
        "evidence": {"successes": 5, "trials": 10, "discards": 0},
    }
    entry_exploring = {
        "state": "exploring",
        "evidence": {"successes": 5, "trials": 10, "discards": 0},
    }

    # With same rng state, the avoided sample should be 0.15× the base.
    rng1 = random.Random(42)
    rng2 = random.Random(42)
    s_avoided = _thompson_sample_entry(entry, rng1)
    s_exploring = _thompson_sample_entry(entry_exploring, rng2)
    assert abs(s_avoided - s_exploring * 0.15) < 1e-12


# ---------------------------------------------------------------------------
# 5. Discard penalty lowers score — deterministic proof
# ---------------------------------------------------------------------------

def test_discard_penalty_lowers_score():
    """Verify that discards reduce the Thompson sample via max(0.9^n, 0.5)."""
    from agent.scoring import _thompson_sample_entry

    base_entry = {
        "state": "exploring",
        "evidence": {"successes": 5, "trials": 10, "discards": 0},
    }
    discarded_entry = {
        "state": "exploring",
        "evidence": {"successes": 5, "trials": 10, "discards": 10},
    }

    # Same rng state → same base sample, but the discarded one gets a penalty.
    rng1 = random.Random(42)
    rng2 = random.Random(42)
    s_base = _thompson_sample_entry(base_entry, rng1)
    s_discarded = _thompson_sample_entry(discarded_entry, rng2)
    # discards=10 → max(0.9^10, 0.5) = max(0.349, 0.5) = 0.5
    assert s_discarded < s_base
    expected_mult = max(0.9 ** 10, 0.5)  # = 0.5
    assert abs(s_discarded - s_base * expected_mult) < 1e-12


def test_discard_penalty_few_discards():
    """With few discards, the penalty is 0.9^n (not yet at the floor)."""
    from agent.scoring import _thompson_sample_entry

    base_entry = {
        "state": "exploring",
        "evidence": {"successes": 5, "trials": 10, "discards": 0},
    }
    few_discards = {
        "state": "exploring",
        "evidence": {"successes": 5, "trials": 10, "discards": 3},
    }

    rng1 = random.Random(42)
    rng2 = random.Random(42)
    s_base = _thompson_sample_entry(base_entry, rng1)
    s_few = _thompson_sample_entry(few_discards, rng2)
    # 0.9^3 = 0.729 > 0.5, so the multiplier is 0.729
    expected_mult = max(0.9 ** 3, 0.5)  # = 0.729
    assert abs(s_few - s_base * expected_mult) < 1e-12


def test_discard_penalty_capped_at_half():
    """The discard multiplier is floored at 0.5 (never goes below)."""
    from agent.scoring import _thompson_sample_entry

    entry_many = {
        "state": "exploring",
        "evidence": {"successes": 5, "trials": 10, "discards": 100},
    }
    rng = random.Random(42)
    s = _thompson_sample_entry(entry_many, rng)
    rng2 = random.Random(42)
    base_entry = {
        "state": "exploring",
        "evidence": {"successes": 5, "trials": 10, "discards": 0},
    }
    s_base = _thompson_sample_entry(base_entry, rng2)
    # 0.9^100 ≈ 0.0000265, but floored at 0.5
    assert abs(s - s_base * 0.5) < 1e-12


# ---------------------------------------------------------------------------
# 6. axes_used ids round-trip through record_outcome
# ---------------------------------------------------------------------------

def test_axes_used_ids_round_trip_through_record_outcome():
    """The entry ids returned by pick() must be accepted by playbook.record_outcome()
    without error — this proves the id convention is compatible."""
    pb = Playbook.seed(T0)
    posts = [
        _post(pid="p1", mood="venting", seniority="cto", degree="2nd", author_id="a1"),
    ]
    rng = random.Random(42)
    post, axes = pick(posts, pb, rng, T0)
    assert post is not None
    assert len(axes) == 7  # seniority, mood, degree, segment, timing, tactic, format

    # Verify all keys are present.
    for key in ("seniority", "mood", "degree", "segment", "timing", "tactic", "format"):
        assert key in axes, f"missing axis key {key!r}"

    # Verify ids are valid: record_outcome should not raise.
    pb.record_outcome(axes, True, 2.0, T0)

    # Verify the entries actually exist in the playbook after record_outcome.
    for key, eid in axes.items():
        entry = pb.find_entry(eid)
        assert entry is not None, f"entry {eid!r} for axis {key!r} not found"
        assert entry["evidence"]["trials"] >= 1


# ---------------------------------------------------------------------------
# 7. axes_used id convention — specific id formats
# ---------------------------------------------------------------------------

def test_axes_used_id_convention():
    """Verify the exact id format matches vocab.entry_id conventions."""
    pb = Playbook.seed(T0)
    posts = [
        _post(pid="p1", mood="venting", seniority="cto", degree="2nd", author_id="a1"),
    ]
    rng = random.Random(42)
    post, axes = pick(posts, pb, rng, T0)
    assert post is not None

    # Check specific id formats.
    assert axes["seniority"] == vocab.entry_id("seniority", {"seniority": "cto"})
    assert axes["seniority"] == "seniority-seniority-cto"
    assert axes["mood"] == vocab.entry_id("mood", {"mood": "venting"})
    assert axes["mood"] == "mood-mood-venting"
    assert axes["degree"] == vocab.entry_id("degree", {"degree": "2nd"})
    assert axes["degree"] == "degree-degree-2nd"
    assert axes["segment"] == vocab.entry_id("segment", {"mood": "venting", "degree": "2nd"})
    assert axes["segment"] == "segment-degree-2nd-mood-venting"

    # timing id depends on post age.
    assert axes["timing"].startswith("timing-post_age-")

    # tactic and format are single-key entries.
    assert axes["tactic"].startswith("tactic-tactic-")
    assert axes["format"].startswith("format-length-")


# ---------------------------------------------------------------------------
# 8. Empty posts → (None, {})
# ---------------------------------------------------------------------------

def test_empty_posts_returns_none():
    pb = Playbook.seed(T0)
    rng = random.Random(42)
    post, axes = pick([], pb, rng, T0)
    assert post is None
    assert axes == {}


# ---------------------------------------------------------------------------
# 9. explain() output
# ---------------------------------------------------------------------------

def test_explain_basic():
    pb = Playbook.seed(T0)
    vent = pb.entry("segments", {"mood": "venting"})["id"]
    for _ in range(10):
        pb.record_outcome({"mood": vent}, True, 2.0, T0)
    axes = {
        "mood": vent,
        "seniority": "seniority-seniority-cto",
    }
    post = _post(mood="venting", seniority="cto")
    lines = explain(post, axes, pb)
    assert len(lines) == 2
    assert any("mood" in l for l in lines)
    assert any("seniority" in l for l in lines)


def test_explain_no_trials():
    pb = Playbook.seed(T0)
    axes = {"mood": "mood-mood-venting"}
    lines = explain(_post(), axes, pb)
    assert any("no trials" in l for l in lines)


# ---------------------------------------------------------------------------
# 10. Tactic and format selection is per-post
# ---------------------------------------------------------------------------

def test_tactic_and_format_selected():
    """pick() should select exactly one tactic and one format per post."""
    pb = Playbook.seed(T0)
    posts = [_post(pid="p1", mood="asking")]
    rng = random.Random(42)
    post, axes = pick(posts, pb, rng, T0)
    assert post is not None
    tactic_id = axes["tactic"]
    format_id = axes["format"]
    # Should be a valid tactic id.
    assert tactic_id.startswith("tactic-tactic-")
    assert any(tactic_id == vocab.entry_id("tactic", {"tactic": t}) for t in vocab.TACTIC)
    # Should be a valid format id.
    assert format_id.startswith("format-length-")
    assert any(format_id == vocab.entry_id("format", {"length": l}) for l in vocab.LENGTH)
