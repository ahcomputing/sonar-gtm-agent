"""Tests for agent/guardrails.py — cooldowns, caps, kill switch, allowlist."""

from datetime import datetime, timedelta, timezone

import pytest

from agent.activity import Activity
from agent.playbook import Playbook
from agent.guardrails import Guardrails
from agent.surfaces.base import Post

T0 = datetime(2026, 8, 15, 10, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _post(pid: str = "p1", author_id: str = "a1", mood: str = "asking") -> Post:
    return Post(
        id=pid,
        author="Test Author",
        author_id=author_id,
        headline="Headline",
        text="Body text",
        posted_at=T0,
        degree="2nd",
        seniority="ic",
        mood=mood,
        hashtags=(),
        reactions=5,
        comments=2,
    )


def _make_guardrails(tmp_path, *, paused: bool = False, cooldown: int = 72, max_drafts: int = 25):
    pb = Playbook.seed(T0)
    # Override guardrail settings.
    pb._data["guardrails"]["paused"] = paused
    pb._data["guardrails"]["author_cooldown_hours"] = cooldown
    pb._data["guardrails"]["max_drafts_per_session"] = max_drafts
    act = Activity(tmp_path / "activity.jsonl")
    return Guardrails(pb, act), act, pb


# ---------------------------------------------------------------------------
# 1. paused()
# ---------------------------------------------------------------------------

def test_paused_false_by_default(tmp_path):
    gr, _, _ = _make_guardrails(tmp_path)
    assert gr.paused() is False


def test_paused_true_when_set(tmp_path):
    gr, _, _ = _make_guardrails(tmp_path, paused=True)
    assert gr.paused() is True


# ---------------------------------------------------------------------------
# 2. Author cooldown drops same-author posts
# ---------------------------------------------------------------------------

def test_cooldown_drops_same_author(tmp_path):
    gr, act, _ = _make_guardrails(tmp_path, cooldown=72)

    # Record a sent activity for author "a1" 1 hour ago.
    now = T0
    act.log("sent", author_id="a1", sent_at=(now - timedelta(hours=1)).isoformat() + "Z")

    posts = [_post(pid="p1", author_id="a1"), _post(pid="p2", author_id="a2")]
    filtered = gr.filter(posts, now)
    assert len(filtered) == 1
    assert filtered[0].author_id == "a2"


def test_cooldown_allows_after_window(tmp_path):
    gr, act, _ = _make_guardrails(tmp_path, cooldown=72)

    now = T0
    # Sent 73 hours ago — outside the 72-hour window.
    act.log("sent", author_id="a1", sent_at=(now - timedelta(hours=73)).isoformat() + "Z")

    posts = [_post(pid="p1", author_id="a1")]
    filtered = gr.filter(posts, now)
    assert len(filtered) == 1


def test_cooldown_ignores_non_sent_activity(tmp_path):
    gr, act, _ = _make_guardrails(tmp_path, cooldown=72)

    now = T0
    act.log("proposed", author_id="a1")

    posts = [_post(pid="p1", author_id="a1")]
    filtered = gr.filter(posts, now)
    assert len(filtered) == 1  # "proposed" doesn't trigger cooldown.


# ---------------------------------------------------------------------------
# 3. Drafts cap
# ---------------------------------------------------------------------------

def test_drafts_cap_limits_posts(tmp_path):
    gr, _, _ = _make_guardrails(tmp_path, max_drafts=3)
    assert gr.drafts_remaining() == 3

    posts = [_post(pid=f"p{i}", author_id=f"a{i}") for i in range(10)]
    filtered = gr.filter(posts, T0)
    assert len(filtered) == 3


def test_drafts_remaining_decrements(tmp_path):
    gr, _, _ = _make_guardrails(tmp_path, max_drafts=5)
    assert gr.drafts_remaining() == 5
    gr.record_proposal()
    assert gr.drafts_remaining() == 4
    gr.record_proposal()
    gr.record_proposal()
    assert gr.drafts_remaining() == 2


def test_drafts_remaining_never_negative(tmp_path):
    gr, _, _ = _make_guardrails(tmp_path, max_drafts=2)
    gr.record_proposal()
    gr.record_proposal()
    gr.record_proposal()
    assert gr.drafts_remaining() == 0


# ---------------------------------------------------------------------------
# 4. check_outbound always False with empty allowlist
# ---------------------------------------------------------------------------

def test_check_outbound_false_by_default(tmp_path):
    gr, _, _ = _make_guardrails(tmp_path)
    assert gr.check_outbound("dm") is False
    assert gr.check_outbound("connect") is False
    assert gr.check_outbound("comment") is False


def test_check_outbound_true_when_in_allowlist(tmp_path):
    gr, _, pb = _make_guardrails(tmp_path)
    pb._data["guardrails"]["outbound_allowlist"] = ["comment"]
    # Need to re-read from playbook since we mutated directly.
    gr2 = Guardrails(pb, Activity(tmp_path / "activity.jsonl"))
    assert gr2.check_outbound("comment") is True
    assert gr2.check_outbound("dm") is False


# ---------------------------------------------------------------------------
# 5. require_human_send
# ---------------------------------------------------------------------------

def test_require_human_send_is_true(tmp_path):
    gr, _, _ = _make_guardrails(tmp_path)
    assert gr.require_human_send is True
