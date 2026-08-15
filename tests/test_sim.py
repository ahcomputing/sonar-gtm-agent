"""Tests for agent/surfaces/sim.py — the SimulatedSurface.

Spins up the real world server in a background thread (TestClient won't
work for a requests-based client).  Each test resets the world to a fresh
seed.
"""

from __future__ import annotations

import socket
import threading
import time
from datetime import datetime, timezone

import pytest
import requests
import uvicorn

from agent.surfaces.base import CommentRef, Draft, Observation, Post
from agent.surfaces.sim import SimulatedSurface, SurfaceError
from world.server import app as world_app


# ── fixtures ───────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def _server():
    """Start the world server on an ephemeral port, yield the URL."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    config = uvicorn.Config(
        world_app, host="127.0.0.1", port=port, log_level="warning"
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    url = f"http://127.0.0.1:{port}"
    # Wait until the server is responsive.
    for _ in range(100):
        try:
            resp = requests.get(f"{url}/world/feed", params={"limit": 1}, timeout=0.5)
            # 200 or 500 (not initialised) both mean the server is up.
            if resp.status_code in (200, 500):
                break
        except Exception:
            pass
        time.sleep(0.05)
    else:
        pytest.fail("World server did not start in time")

    yield url


@pytest.fixture()
def surface(_server):
    """Fresh SimulatedSurface with the world reset to seed 42."""
    s = SimulatedSurface(_server, timeout=2.0)
    s.reset(seed=42)
    return s


# ── 1. now() parses world time ─────────────────────────────────────────


def test_now_returns_aware_datetime(surface):
    t = surface.now()
    assert isinstance(t, datetime)
    assert t.tzinfo is not None


def test_now_is_consistent(surface):
    """Two calls to now() without advancing return the same time."""
    t1 = surface.now()
    t2 = surface.now()
    assert t1 == t2


def test_now_changes_after_advance(surface):
    t1 = surface.now()
    surface.advance(hours=6)
    t2 = surface.now()
    assert t2 > t1


# ── 2. list_opportunities ──────────────────────────────────────────────


def test_feed_empty_after_reset(surface):
    posts = surface.list_opportunities(limit=20)
    assert posts == []


def test_feed_returns_posts_after_advance(surface):
    surface.advance(hours=24)
    posts = surface.list_opportunities(limit=20)
    assert len(posts) > 0
    first = posts[0]
    assert isinstance(first, Post)
    assert first.id
    assert first.author
    assert isinstance(first.hashtags, tuple)
    assert isinstance(first.reactions, int)
    assert isinstance(first.comments, int)
    assert first.posted_at.tzinfo is not None


def test_feed_respects_limit(surface):
    surface.advance(hours=24)
    posts = surface.list_opportunities(limit=5)
    assert len(posts) <= 5


# ── 3. stage_comment stores pending, returns Draft ─────────────────────


def test_stage_returns_draft(surface):
    surface.advance(hours=6)
    posts = surface.list_opportunities(limit=1)
    assert posts
    draft = surface.stage_comment(posts[0].id, "Interesting point!")
    assert isinstance(draft, Draft)
    assert draft.post_id == posts[0].id
    assert draft.text == "Interesting point!"


# ── 4. confirm_sent returns CommentRef ─────────────────────────────────


def test_confirm_returns_comment_ref(surface):
    surface.advance(hours=6)
    posts = surface.list_opportunities(limit=1)
    assert posts
    draft = Draft(
        post_id=posts[0].id,
        text="What changed most for you?",
        tactic="specific_question",
        objective="Get a reply",
        rationale="Test",
        playbook_version=1,
        axes_used={},
    )
    surface.stage_comment(posts[0].id, draft.text)
    ref = surface.confirm_sent(draft, timeout_s=2.0)
    assert ref is not None
    assert isinstance(ref, CommentRef)
    assert ref.post_id == posts[0].id
    assert ref.final_text == draft.text  # sim sends as-drafted
    assert ref.sent_at.tzinfo is not None
    assert ref.id.startswith("ref-")


def test_confirm_returns_none_on_bad_post(surface):
    """Commenting on a non-existent post should still succeed (the world
    never rejects), but let's verify the happy path works for unknown
    posts too."""
    draft = Draft(
        post_id="nonexistent",
        text="Hello!",
        tactic="insight",
        objective="",
        rationale="",
        playbook_version=1,
        axes_used={},
    )
    surface.stage_comment("nonexistent", "Hello!")
    ref = surface.confirm_sent(draft, timeout_s=2.0)
    # The world never rejects a comment.
    assert ref is not None


# ── 5. observe: unresolved then resolved after advance ──────────────────


def test_observe_unresolved_then_resolved(surface):
    surface.advance(hours=6)
    posts = surface.list_opportunities(limit=1)
    assert posts
    draft = Draft(
        post_id=posts[0].id,
        text="Great post!",
        tactic="insight",
        objective="",
        rationale="",
        playbook_version=1,
        axes_used={},
    )
    surface.stage_comment(posts[0].id, draft.text)
    ref = surface.confirm_sent(draft, timeout_s=2.0)
    assert ref is not None

    # Immediately — should be unresolved.
    obs_list = surface.observe([ref])
    assert len(obs_list) == 1
    obs = obs_list[0]
    assert isinstance(obs, Observation)
    assert obs.ref_id == ref.id
    assert obs.resolved is False
    assert obs.replies == 0

    # Advance enough to resolve (max latency is 480 min = 8h).
    surface.advance(hours=12)
    obs_list = surface.observe([ref])
    assert len(obs_list) == 1
    obs = obs_list[0]
    assert obs.resolved is True
    assert obs.observed_at.tzinfo is not None


def test_observe_empty_returns_empty(surface):
    result = surface.observe([])
    assert result == []


# ── 6. reset / advance ─────────────────────────────────────────────────


def test_reset_deterministic(surface):
    """Same seed → same start time."""
    surface.reset(seed=42)
    t1 = surface.now()
    surface.reset(seed=42)
    t2 = surface.now()
    assert t1 == t2


def test_reset_different_seeds(surface):
    surface.reset(seed=42)
    t1 = surface.now()
    surface.reset(seed=99)
    t2 = surface.now()
    assert t1 != t2


def test_advance_returns_expected_shape(surface):
    result = surface.advance(hours=6)
    assert "t" in result
    assert "resolved" in result
    assert isinstance(result["resolved"], int)


def test_advance_generates_posts(surface):
    surface.advance(hours=24)
    posts = surface.list_opportunities(limit=500)
    # λ=6/h * 24h ≈ 144 posts
    assert len(posts) > 50


# ── 7. SurfaceError on unreachable server ──────────────────────────────


def test_now_raises_surface_error_on_bad_url():
    bad = SimulatedSurface("http://127.0.0.1:1", timeout=0.1)
    with pytest.raises(SurfaceError):
        bad.now()


def test_list_opportunities_returns_empty_on_bad_url():
    bad = SimulatedSurface("http://127.0.0.1:1", timeout=0.1)
    assert bad.list_opportunities(10) == []


def test_confirm_sent_returns_none_on_bad_url():
    bad = SimulatedSurface("http://127.0.0.1:1", timeout=0.1)
    draft = Draft(
        post_id="p1", text="hi", tactic="insight",
        objective="", rationale="", playbook_version=1, axes_used={},
    )
    assert bad.confirm_sent(draft, timeout_s=0.1) is None


def test_observe_returns_empty_on_bad_url():
    bad = SimulatedSurface("http://127.0.0.1:1", timeout=0.1)
    ref = CommentRef(
        id="r1", post_id="p1",
        sent_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        draft=Draft(
            post_id="p1", text="hi", tactic="insight",
            objective="", rationale="", playbook_version=1, axes_used={},
        ),
        final_text="hi",
    )
    assert bad.observe([ref]) == []


def test_reset_raises_on_bad_url():
    bad = SimulatedSurface("http://127.0.0.1:1", timeout=0.1)
    with pytest.raises(SurfaceError):
        bad.reset(42)


def test_advance_raises_on_bad_url():
    bad = SimulatedSurface("http://127.0.0.1:1", timeout=0.1)
    with pytest.raises(SurfaceError):
        bad.advance(6)
