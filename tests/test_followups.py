"""Tests for agent/followups.py — due ordering, reschedule, close, round-trip."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from agent.followups import FOLLOWUP_BACKOFF, FollowUps
from agent.surfaces.base import CommentRef, Draft

T0 = datetime(2026, 8, 15, 10, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _draft(post_id: str = "p1", tactic: str = "insight") -> Draft:
    return Draft(
        post_id=post_id,
        text="Great post!",
        tactic=tactic,
        objective="Get a reply",
        rationale="Relevant topic",
        playbook_version=1,
        axes_used={"mood": "mood-mood-asking"},
    )


def _ref(ref_id: str = "c1", post_id: str = "p1", sent_at: datetime = T0) -> CommentRef:
    return CommentRef(
        id=ref_id,
        post_id=post_id,
        sent_at=sent_at,
        draft=_draft(post_id),
        final_text="Great post!",
    )


# ---------------------------------------------------------------------------
# 1. Schedule + due ordering
# ---------------------------------------------------------------------------

def test_due_returns_scheduled_refs(tmp_path):
    fu = FollowUps(tmp_path / "follow_ups.json")
    now = T0
    fu.schedule(_ref("c1"), due_at=now + timedelta(hours=1))
    fu.schedule(_ref("c2"), due_at=now + timedelta(hours=3))

    # Before any are due.
    assert fu.due(now) == []

    # After 1 hour — c1 is due.
    due = fu.due(now + timedelta(hours=1, minutes=1))
    assert len(due) == 1
    assert due[0].id == "c1"

    # After 3 hours — both are due, c1 first (sorted by due time).
    due = fu.due(now + timedelta(hours=4))
    assert len(due) == 2
    assert due[0].id == "c1"
    assert due[1].id == "c2"


def test_due_excludes_closed_refs(tmp_path):
    fu = FollowUps(tmp_path / "follow_ups.json")
    now = T0
    fu.schedule(_ref("c1"), due_at=now + timedelta(hours=1))
    fu.schedule(_ref("c2"), due_at=now + timedelta(hours=1))
    fu.close("c1")

    due = fu.due(now + timedelta(hours=2))
    assert len(due) == 1
    assert due[0].id == "c2"


# ---------------------------------------------------------------------------
# 2. Reschedule advances backoff
# ---------------------------------------------------------------------------

def test_reschedule_advances_backoff(tmp_path):
    fu = FollowUps(tmp_path / "follow_ups.json")
    now = T0
    fu.schedule(_ref("c1"), due_at=now + FOLLOWUP_BACKOFF[0])

    # First reschedule: advances to backoff_index=1, due += FOLLOWUP_BACKOFF[1]
    result = fu.reschedule("c1")
    assert result is True

    due = fu.due(now + timedelta(days=2))
    assert len(due) == 1
    assert due[0].id == "c1"


# ---------------------------------------------------------------------------
# 3. Third reschedule closes (returns False)
# ---------------------------------------------------------------------------

def test_third_reschedule_closes(tmp_path):
    fu = FollowUps(tmp_path / "follow_ups.json")
    now = T0
    fu.schedule(_ref("c1"), due_at=now + FOLLOWUP_BACKOFF[0])

    # First reschedule (index 0 → 1).
    assert fu.reschedule("c1") is True
    # Second reschedule (index 1 → 2).
    assert fu.reschedule("c1") is True
    # Third reschedule (index 2 → 3, past last step) → closes.
    assert fu.reschedule("c1") is False

    # Ref should be gone from the queue.
    due = fu.due(now + timedelta(days=10))
    assert len(due) == 0


def test_reschedule_missing_ref_returns_false(tmp_path):
    fu = FollowUps(tmp_path / "follow_ups.json")
    assert fu.reschedule("nonexistent") is False


# ---------------------------------------------------------------------------
# 4. Save/load round-trip
# ---------------------------------------------------------------------------

def test_save_load_round_trip(tmp_path):
    path = tmp_path / "follow_ups.json"
    fu = FollowUps(path)
    now = T0
    fu.schedule(_ref("c1"), due_at=now + timedelta(hours=2))
    fu.schedule(_ref("c2"), due_at=now + timedelta(hours=24))
    fu.reschedule("c1")  # advance c1's backoff

    # Load fresh from disk.
    fu2 = FollowUps(path)
    due = fu2.due(now + timedelta(days=2))
    assert len(due) == 2
    ids = [r.id for r in due]
    assert "c1" in ids
    assert "c2" in ids


def test_close_removes_entry(tmp_path):
    path = tmp_path / "follow_ups.json"
    fu = FollowUps(path)
    now = T0
    fu.schedule(_ref("c1"), due_at=now + timedelta(hours=2))
    fu.close("c1")

    fu2 = FollowUps(path)
    assert fu2.due(now + timedelta(days=1)) == []


# ---------------------------------------------------------------------------
# 5. CommentRef round-trip fidelity
# ---------------------------------------------------------------------------

def test_ref_round_trip_preserves_draft_fields(tmp_path):
    path = tmp_path / "follow_ups.json"
    fu = FollowUps(path)
    ref = _ref("c1")
    fu.schedule(ref, due_at=T0 + timedelta(hours=1))

    fu2 = FollowUps(path)
    due = fu2.due(T0 + timedelta(hours=2))
    assert len(due) == 1
    r = due[0]
    assert r.id == "c1"
    assert r.post_id == "p1"
    assert r.draft.tactic == "insight"
    assert r.draft.objective == "Get a reply"
    assert r.draft.axes_used == {"mood": "mood-mood-asking"}
    assert r.final_text == "Great post!"


# ---------------------------------------------------------------------------
# 6. FOLLOWUP_BACKOFF values
# ---------------------------------------------------------------------------

def test_backoff_schedule():
    assert FOLLOWUP_BACKOFF == [timedelta(hours=2), timedelta(hours=24), timedelta(hours=72)]
