"""Tests for agent/playbook.py — schema, maths, promotion, versioning, rollback."""

import random
from datetime import datetime, timedelta, timezone

import pytest

from agent.playbook import (
    GUARDRAILS_DEFAULTS,
    PERSONA,
    Playbook,
    engagement_of,
    sample,
    success_of,
    wilson,
)

T0 = datetime(2026, 8, 15, 10, 4, 11, tzinfo=timezone.utc)


def _step(i: int) -> datetime:
    return datetime(2026, 8, 15, 10, 0, 0, tzinfo=timezone.utc) + timedelta(minutes=i)


def _driver(pb: Playbook, trials: int, successes: int, start: int = 0) -> int:
    """Record `trials` outcomes on tactic=specific_question; returns next step idx."""
    did = pb.entry("tactics", {"tactic": "specific_question"})["id"]
    for i in range(trials):
        pb.record_outcome({"tactic": did}, i < successes, 1.0, _step(start + i))
    return start + trials


# --------------------------------------------------------------------------
# 1. seed shape + monotonic versioning
# --------------------------------------------------------------------------

def test_seed_v1_shape():
    pb = Playbook.seed(T0)
    d = pb.to_dict()
    assert d["version"] == 1
    assert d["parent_version"] is None
    assert d["schema"] == 1
    assert d["created_at"] == "2026-08-15T10:04:11Z"
    assert d["change"]["kind"] == "seed"
    assert d["persona"] == PERSONA
    assert d["baseline_rate"] == 0.0
    assert d["baseline_trials"] == 0
    assert d["baseline_successes"] == 0
    assert d["guardrails"] == GUARDRAILS_DEFAULTS
    assert len(d["segments"]) == 23   # 11 marginals + 12 mood x degree
    assert len(d["timing"]) == 3 and len(d["tactics"]) == 4
    assert len(d["formats"]) == 3 and d["next_actions"] == []
    assert all(e["state"] == "exploring" and e["evidence"]["trials"] == 0
               for e in d["segments"] + d["timing"] + d["tactics"] + d["formats"])

    rules = d["style_rules"]
    assert [r["text"] for r in rules] == ["Always ask a question", "Keep replies under 3 sentences"]
    assert all(r["enabled"] is True and r["pinned"] is False and r["applied"] == 0
               and r["created_version"] == 1 and r["origin"] == "seed" for r in rules)

    segs = d["segments"]
    assert len(segs) == 23  # 11 marginals + 12 mood x degree interactions
    keys = {e["id"] for e in segs}
    assert "seniority-seniority-cto" in keys
    assert "seniority-seniority-ic" in keys
    assert "mood-mood-venting" in keys
    assert "mood-mood-celebrating" in keys
    assert "degree-degree-1st" in keys
    assert "degree-degree-3rd" in keys
    assert all(e["state"] == "exploring" for e in segs)
    assert all(e["evidence"]["trials"] == 0 for e in segs)


def test_versioning_monotonic():
    pb = Playbook.seed(T0)
    vent = pb.entry("segments", {"mood": "venting"})["id"]
    pb.record_outcome({"mood": vent}, True, 2.0, T0)
    assert pb.version == 2
    assert pb.to_dict()["parent_version"] == 1
    pb.record_outcome({"mood": vent}, False, 1.0, T0)
    assert pb.version == 3
    pb.add_style_rule("Be brief", "feedback", "user")
    assert pb.version == 4
    assert pb.to_dict()["change"]["kind"] == "feedback"


# --------------------------------------------------------------------------
# 2. wilson known values
# --------------------------------------------------------------------------

def test_wilson_known_values():
    assert wilson(0, 0) == (0.0, 1.0)
    lo, hi = wilson(11, 32)
    assert abs(lo - 0.222751) < 0.002
    assert abs(hi - 0.489114) < 0.002
    # cross-check against PLAYBOOK.md §5 worked example: 5/8 -> wilson_low ~ 0.35
    assert abs(wilson(5, 8)[0] - 0.35) < 0.005


# --------------------------------------------------------------------------
# 3. record_outcome increments
# --------------------------------------------------------------------------

def test_record_outcome_increments():
    pb = Playbook.seed(T0)
    vent = pb.entry("segments", {"mood": "venting"})
    pb.record_outcome({"mood": vent["id"]}, True, 4.0, T0)
    e = pb.find_entry(vent["id"])
    assert e["evidence"]["trials"] == 1
    assert e["evidence"]["successes"] == 1
    assert e["evidence"]["engagement_sum"] == 4.0
    assert e["evidence"]["discards"] == 0
    assert e["evidence"]["rate"] == 1.0
    assert pb.baseline_rate == 1.0
    assert pb.to_dict()["baseline_trials"] == 1
    assert pb.to_dict()["baseline_successes"] == 1

    pb.record_outcome({"mood": vent["id"]}, False, 1.0, T0)
    e = pb.find_entry(vent["id"])
    assert e["evidence"]["trials"] == 2
    assert e["evidence"]["successes"] == 1
    assert e["evidence"]["engagement_sum"] == 5.0
    assert abs(pb.baseline_rate - 0.5) < 1e-12
    assert pb.to_dict()["baseline_trials"] == 2


def test_outcome_touches_multiple_axes():
    pb = Playbook.seed(T0)
    vent = pb.entry("segments", {"mood": "venting"})["id"]
    pitch = pb.entry("tactics", {"tactic": "pitch"})["id"]
    pb.record_outcome({"mood": vent, "tactic": pitch}, True, 3.0, T0)
    assert pb.find_entry(vent)["evidence"]["trials"] == 1
    assert pb.find_entry(pitch)["evidence"]["trials"] == 1
    assert pb.to_dict()["baseline_trials"] == 1  # one trial, not two


# --------------------------------------------------------------------------
# 4. promotion
# --------------------------------------------------------------------------

def test_promote_to_preferred_after_8_trials():
    pb = Playbook.seed(T0)
    idx = _driver(pb, trials=15, successes=3, start=0)  # baseline 3/15 = 0.2
    vent = pb.entry("segments", {"mood": "venting"})["id"]
    pattern = [True, True, True, True, False, True, True, True]  # 7/8
    transitions = []
    for i, s in enumerate(pattern):
        lines = pb.record_outcome({"mood": vent}, s, 2.0, _step(idx + i))
        if i < 7:
            assert all("PROMOTED" not in l for l in lines)
        transitions.extend(lines)
    assert pb.find_entry(vent)["state"] == "preferred"
    assert any("PROMOTED" in l for l in transitions)
    assert any("mood=venting" in l for l in transitions)
    assert pb.find_entry(vent)["evidence"]["trials"] == 8


def test_avoid_after_twelve_failures():
    pb = Playbook.seed(T0)
    idx = _driver(pb, trials=15, successes=12, start=0)  # baseline 12/15 = 0.8
    pitch = pb.entry("tactics", {"tactic": "pitch"})["id"]
    transitions = []
    for i in range(12):
        transitions.extend(pb.record_outcome({"tactic": pitch}, False, 0.0, _step(idx + i)))
    e = pb.find_entry(pitch)
    assert e["state"] == "avoided"
    assert e["evidence"]["trials"] == 12
    assert any("AVOIDED" in l for l in transitions)


def test_demote_preferred_when_baseline_overtakes():
    pb = Playbook.seed(T0)
    idx = _driver(pb, trials=15, successes=3, start=0)  # baseline 3/15 = 0.2
    vent = pb.entry("segments", {"mood": "venting"})["id"]
    pattern = [True, True, True, True, False, True, True, True]  # 7/8 -> preferred
    for i, s in enumerate(pattern):
        pb.record_outcome({"mood": vent}, s, 2.0, _step(idx + i))
    assert pb.find_entry(vent)["state"] == "preferred"

    # flood the baseline with successes so it climbs above vent's wilson_low
    idx = _driver(pb, trials=10, successes=10, start=idx + 8)
    lines = pb.record_outcome({"mood": vent}, False, 0.0, _step(idx))  # failure drags low down
    assert any("DEMOTED" in l for l in lines)
    assert pb.find_entry(vent)["state"] == "exploring"


def test_recover_avoided_when_baseline_collapses():
    pb = Playbook.seed(T0)
    idx = _driver(pb, trials=15, successes=12, start=0)  # baseline 12/15 = 0.8
    pitch = pb.entry("tactics", {"tactic": "pitch"})["id"]
    for i in range(12):
        pb.record_outcome({"tactic": pitch}, False, 0.0, _step(idx + i))
    assert pb.find_entry(pitch)["state"] == "avoided"

    # sink the baseline below pitch's wilson_high, then give pitch a success
    idx2 = _driver(pb, trials=40, successes=0, start=idx + 12)  # baseline 12/67 ~ 0.179
    lines = pb.record_outcome({"tactic": pitch}, True, 1.0, _step(idx2))
    assert any("RECOVERED" in l for l in lines)
    assert pb.find_entry(pitch)["state"] == "exploring"


# --------------------------------------------------------------------------
# 5. trials < 8 never promotes (the 1/1 = 100% guard)
# --------------------------------------------------------------------------

def test_no_premature_promotion():
    pb = Playbook.seed(T0)
    idx = _driver(pb, trials=15, successes=1, start=0)  # baseline 1/15 ~ 0.067
    vent = pb.entry("segments", {"mood": "venting"})["id"]
    lines = []
    for i in range(4):  # 4/4 = 100% but trials < 8
        lines.extend(pb.record_outcome({"mood": vent}, True, 3.0, _step(idx + i)))
    assert lines == []
    e = pb.find_entry(vent)
    assert e["state"] == "exploring"
    assert e["evidence"]["trials"] == 4
    assert e["evidence"]["successes"] == 4


# --------------------------------------------------------------------------
# 6. discard counts discards, not trials
# --------------------------------------------------------------------------

def test_record_discard_never_counts_trials():
    pb = Playbook.seed(T0)
    vent = pb.entry("segments", {"mood": "venting"})["id"]
    pb.record_discard({"mood": vent}, T0)
    pb.record_discard({"mood": vent}, T0)
    e = pb.find_entry(vent)
    assert e["evidence"]["discards"] == 2
    assert e["evidence"]["trials"] == 0
    assert e["evidence"]["successes"] == 0
    assert pb.to_dict()["baseline_trials"] == 0
    assert pb.to_dict()["change"]["kind"] == "discard"


# --------------------------------------------------------------------------
# 7. supersede replaces by id, never leaves both
# --------------------------------------------------------------------------

def test_supersede_style_rule():
    pb = Playbook.seed(T0)
    r1 = pb.add_style_rule("No sarcasm", "feedback", "user said")
    r2 = pb.supersede_style_rule("Never use sarcasm with C-level", "feedback",
                                 "user corrected", supersedes_id=r1["id"])
    ids = [r["id"] for r in pb.entries("style_rules")]
    assert r1["id"] not in ids
    assert r2["id"] in ids
    assert len(ids) == 3  # 2 seed + 1
    assert len(set(ids)) == len(ids)

    r3 = pb.supersede_style_rule("Keep it brief", "edit_diff", "user trimmed", None)
    assert r3["origin"] == "edit_diff"
    assert len(pb.entries("style_rules")) == 4


def test_supersede_unknown_id_raises():
    pb = Playbook.seed(T0)
    with pytest.raises(ValueError):
        pb.supersede_style_rule("x", "feedback", "y", supersedes_id="sty-999")


# --------------------------------------------------------------------------
# 8. user-owned protections
# --------------------------------------------------------------------------

def test_user_owned_protections():
    pb = Playbook.seed(T0)
    pinned = pb.add_style_rule("Never pitch to VPs", "feedback", "user")
    pb.pin_style_rule(pinned["id"])
    disabled = pb.add_style_rule("Always use emojis", "feedback", "user")
    pb.set_style_rule_enabled(disabled["id"], False)

    vent = pb.entry("segments", {"mood": "venting"})["id"]
    pb.record_outcome({"mood": vent}, True, 2.0, T0)
    pb.record_discard({"mood": vent}, T0)
    pb.add_style_rule("Be concise", "feedback", "user")

    rules = pb.entries("style_rules")
    assert any(r["id"] == pinned["id"] and r["pinned"] for r in rules)
    assert any(r["id"] == disabled["id"] and r["enabled"] is False for r in rules)
    assert pb.persona == PERSONA
    assert pb.guardrails == GUARDRAILS_DEFAULTS

    with pytest.raises(ValueError):
        pb.supersede_style_rule("replace it", "feedback", "user", supersedes_id=pinned["id"])
    assert any(r["id"] == pinned["id"] for r in pb.entries("style_rules"))


# --------------------------------------------------------------------------
# 9. rollback + diff
# --------------------------------------------------------------------------

def test_rollback_and_diff(tmp_path):
    p = tmp_path / "state" / "playbook.json"
    pb = Playbook.seed(T0)
    pb.save(p)  # persist v1 so rollback(1) has a history file
    pb.add_style_rule("Never pitch", "feedback", "user")
    pb.save(p)
    idx = _driver(pb, trials=15, successes=3, start=0)
    pb.save(p)
    vent = pb.entry("segments", {"mood": "venting"})["id"]
    pattern = [True, True, True, True, False, True, True, True]
    for i, s in enumerate(pattern):
        pb.record_outcome({"mood": vent}, s, 2.0, _step(idx + i))
        pb.save(p)
    assert pb.find_entry(vent)["state"] == "preferred"
    v_before = pb.version

    rb = pb.rollback(1)
    assert rb.version == v_before + 1
    assert rb.to_dict()["parent_version"] == v_before
    assert rb.to_dict()["change"]["kind"] == "rollback"
    assert rb.to_dict()["change"]["summary"] == "rolled back to version 1"
    assert all(e["state"] == "exploring" for e in rb.entries("segments"))

    d = Playbook.diff(pb, rb)
    sc = {e["id"] for e in d["segments"]["state_changed"]}
    assert vent in sc
    em = {e["id"] for e in d["segments"]["evidence_moved"]}
    assert vent in em
    added = {r["text"] for r in d["style_rules"]["added"]}
    removed = {r["text"] for r in d["style_rules"]["removed"]}
    assert "Never pitch" in removed  # in pb, gone from the rolled-back doc
    assert d["meta"]["from_version"] == v_before
    assert d["meta"]["to_version"] == rb.version

    # diff accepts a dict too
    d2 = Playbook.diff(pb.to_dict(), rb.to_dict())
    assert d2["meta"]["from_version"] == v_before


def test_rollback_to_missing_version_raises(tmp_path):
    p = tmp_path / "state" / "playbook.json"
    pb = Playbook.seed(T0)
    pb.save(p)
    with pytest.raises(ValueError):
        pb.rollback(99)


# --------------------------------------------------------------------------
# 10. atomic save + history
# --------------------------------------------------------------------------

def test_save_atomic_and_history_pruned(tmp_path):
    p = tmp_path / "state" / "playbook.json"
    pb = Playbook.seed(T0)
    vent = pb.entry("segments", {"mood": "venting"})["id"]
    pitch = pb.entry("tactics", {"tactic": "pitch"})["id"]
    for i in range(60):
        pb.record_outcome({"mood": vent, "tactic": pitch}, i % 2 == 0, 1.0, _step(i))
        pb.save(p)
    assert p.exists()
    assert not list(tmp_path.glob("*.tmp"))
    hist_dir = tmp_path / "state" / "playbook_history"
    files = sorted(hist_dir.glob("v*.json"))
    assert 1 <= len(files) <= 50
    newest = max(int(f.name[1:-5]) for f in files)
    assert newest == pb.version
    assert pb.history()[-1] == pb.version
    # round-trip through load
    reloaded = Playbook.load(p)
    assert reloaded.to_dict() == pb.to_dict()


def test_history_empty_without_path():
    pb = Playbook.seed(T0)
    assert pb.history() == []


# --------------------------------------------------------------------------
# 11. determinism
# --------------------------------------------------------------------------

def test_seed_deterministic():
    a = Playbook.seed(T0).to_dict()
    b = Playbook.seed(T0).to_dict()
    assert a == b


# --------------------------------------------------------------------------
# helpers + sample
# --------------------------------------------------------------------------

def test_signal_helpers():
    assert success_of(0) is False
    assert success_of(1) is True
    assert success_of(3) is True
    assert engagement_of(2, True) == 4.0
    assert engagement_of(2, False) == 2.0
    assert engagement_of(0, True) == 2.0
    assert engagement_of(0, False) == 0.0


def test_thompson_sample():
    random.seed(42)
    high = [sample({"evidence": {"successes": 9, "trials": 10}}) for _ in range(200)]
    low = [sample({"evidence": {"successes": 0, "trials": 10}}) for _ in range(200)]
    assert all(0.0 <= v <= 1.0 for v in high + low)
    assert sum(high) / len(high) > sum(low) / len(low)


def test_entry_id_convention():
    pb = Playbook.seed(T0)
    e = pb.entry("segments", {"mood": "venting", "degree": "2nd"})
    assert e["id"] == "segment-degree-2nd-mood-venting"
    assert e["match"] == {"mood": "venting", "degree": "2nd"}
    assert e["state"] == "exploring"
    # lazy create is idempotent
    assert pb.entry("segments", {"mood": "venting", "degree": "2nd"})["id"] == e["id"]
    assert len(pb.entries("segments")) == 23  # 11 marginals + 12 interactions


def test_outcome_updates_interaction_entry():
    pb = Playbook.seed(T0)
    seg = "segment-degree-2nd-mood-venting"  # pre-materialized at v1
    assert pb.find_entry(seg) is not None
    pb.record_outcome({"segment": seg}, True, 2.0, T0)
    e = pb.find_entry(seg)
    assert e is not None
    assert e["match"] == {"degree": "2nd", "mood": "venting"}
    assert e["evidence"]["trials"] == 1
    assert e["state_since_version"] == 1  # born at v1 (seed materialization)
    assert e["evidence"]["last_updated_v"] == 2
