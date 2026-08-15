"""Tests for agent/core.py — the tick loop.

Uses a scripted in-memory FakeSurface (deterministic, no HTTP) and a
seeded RNG to verify every path through the tick.
"""

from __future__ import annotations

import asyncio
import random
from datetime import datetime, timedelta, timezone

import pytest

from agent import learning
from agent.activity import Activity
from agent.core import SonarAgent
from agent.followups import FOLLOWUP_BACKOFF, FollowUps
from agent.guardrails import Guardrails
from agent.playbook import Playbook
from agent.surfaces.base import CommentRef, Draft, Observation, Post

T0 = datetime(2026, 8, 15, 10, 0, 0, tzinfo=timezone.utc)


# ═══════════════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════════════


def _post(
    pid: str = "post-0001",
    author_id: str = "author-0001",
    mood: str = "venting",
    seniority: str = "cto",
    degree: str = "1st",
    posted_at: datetime = T0,
) -> Post:
    return Post(
        id=pid,
        author="Test Author",
        author_id=author_id,
        headline="Headline",
        text="Body text",
        posted_at=posted_at,
        degree=degree,
        seniority=seniority,
        mood=mood,
        hashtags=(),
        reactions=5,
        comments=2,
    )


def _make_ref(
    ref_id: str,
    draft: Draft,
    *,
    sent_at: datetime = T0,
    final_text: str | None = None,
) -> CommentRef:
    return CommentRef(
        id=ref_id,
        post_id=draft.post_id,
        sent_at=sent_at,
        draft=draft,
        final_text=final_text if final_text is not None else draft.text,
    )


def _resolved_obs(
    ref_id: str,
    replies: int = 1,
    *,
    poster_replied: bool = False,
    reactions: int = 0,
    observed_at: datetime = T0,
) -> Observation:
    return Observation(
        ref_id=ref_id,
        observed_at=observed_at,
        replies=replies,
        poster_replied=poster_replied,
        reactions=reactions,
        resolved=True,
    )


def _unresolved_obs(ref_id: str, observed_at: datetime = T0) -> Observation:
    return Observation(
        ref_id=ref_id,
        observed_at=observed_at,
        replies=0,
        poster_replied=False,
        reactions=0,
        resolved=False,
    )


# ═══════════════════════════════════════════════════════════════════════
# FakeSurface — in-memory, deterministic
# ═══════════════════════════════════════════════════════════════════════

@pytest.fixture(autouse=True)
def _hermetic_learning(monkeypatch):
    """Unit tests must never reach the model host.

    The edit channel fires whenever a scripted ref's final_text differs from
    the composed draft; without this patch those tests call the real LLM and
    flake whenever the model host is reachable.
    """

    async def _noop_edit(playbook, draft, final_text):
        return None

    async def _noop_feedback(playbook, feedback):
        return None

    monkeypatch.setattr(learning, "ingest_edit", _noop_edit)
    monkeypatch.setattr(learning, "ingest_feedback", _noop_feedback)


class FakeSurface:
    """A scripted surface for unit-testing the tick loop.

    Attributes can be mutated between ticks to control what the surface
    returns.  Every method is safe — it never raises.
    """

    def __init__(self) -> None:
        self._now: datetime = T0
        self._posts: list[Post] = []
        self._confirm: CommentRef | None = None
        self._obs: dict[str, Observation] = {}
        self._staged: list[tuple[str, str]] = []

    # -- Surface ABC -----------------------------------------------------

    def now(self) -> datetime:
        return self._now

    def list_opportunities(self, limit: int) -> list[Post]:
        return list(self._posts[:limit])

    def stage_comment(self, post_id: str, text: str) -> Draft:
        self._staged.append((post_id, text))
        return Draft(
            post_id=post_id,
            text=text,
            tactic="insight",
            objective="",
            rationale="",
            playbook_version=0,
            axes_used={},
        )

    def confirm_sent(self, draft: Draft, timeout_s: float) -> CommentRef | None:
        return self._confirm

    def observe(self, refs: list[CommentRef]) -> list[Observation]:
        out: list[Observation] = []
        for ref in refs:
            if ref.id in self._obs:
                out.append(self._obs[ref.id])
            else:
                out.append(
                    Observation(
                        ref_id=ref.id,
                        observed_at=self._now,
                        replies=0,
                        poster_replied=False,
                        reactions=0,
                        resolved=False,
                    )
                )
        return out

    # -- control helpers --------------------------------------------------

    def set_now(self, t: datetime) -> None:
        self._now = t

    def set_posts(self, posts: list[Post]) -> None:
        self._posts = list(posts)

    def set_confirm(self, ref: CommentRef | None) -> None:
        self._confirm = ref

    def set_observation(self, ref_id: str, obs: Observation) -> None:
        self._obs[ref_id] = obs

    def clear_observations(self) -> None:
        self._obs.clear()


# ═══════════════════════════════════════════════════════════════════════
# Agent factory
# ═══════════════════════════════════════════════════════════════════════


def _make_agent(
    tmp_path,
    surface: FakeSurface,
    *,
    rng_seed: int = 42,
    fast: bool = True,
    max_drafts: int = 25,
    paused: bool = False,
    cooldown: int = 72,
) -> tuple[SonarAgent, Playbook, Activity, FollowUps]:
    """Build a SonarAgent wired to a FakeSurface + temp-file state."""
    playbook = Playbook.seed(T0)
    playbook._data["guardrails"]["max_drafts_per_session"] = max_drafts
    playbook._data["guardrails"]["author_cooldown_hours"] = cooldown
    playbook._data["guardrails"]["paused"] = paused

    activity = Activity(tmp_path / "activity.jsonl")
    followups = FollowUps(tmp_path / "follow_ups.json")
    guardrails = Guardrails(playbook, activity)

    agent = SonarAgent(
        surface,
        playbook,
        activity,
        followups,
        guardrails,
        rng=random.Random(rng_seed),
        fast=fast,
        confirm_timeout_s=0.0,  # no sleeping in tests
        playbook_path=tmp_path / "playbook.json",
    )
    return agent, playbook, activity, followups


# ═══════════════════════════════════════════════════════════════════════
# (a) Full cycle: propose → sent → scheduled → observe resolved success
# ═══════════════════════════════════════════════════════════════════════


def test_full_cycle(tmp_path):
    surface = FakeSurface()
    surface.set_now(T0)
    surface.set_posts([_post("p1", mood="venting", degree="1st")])

    agent, playbook, activity, followups = _make_agent(tmp_path, surface)

    # --- Tick 1: propose and send ---
    draft = Draft(
        post_id="p1",
        text="What worked?",
        tactic="specific_question",
        objective="Get a reply",
        rationale="Test",
        playbook_version=playbook.version,
        axes_used={
            "mood": playbook.entry("segments", {"mood": "venting"})["id"],
            "tactic": playbook.entry("tactics", {"tactic": "specific_question"})["id"],
        },
    )
    ref = _make_ref("ref-001", draft, sent_at=T0)
    surface.set_confirm(ref)

    status = agent.tick()
    assert status is not None
    assert "proposed p1" in status

    # A followup should have been scheduled.
    assert len(followups.due(T0 + timedelta(hours=10))) == 1

    # Activity should have "proposed" and "sent".
    kinds = [r["kind"] for r in activity.items()]
    assert "proposed" in kinds
    assert "sent" in kinds

    # --- Tick 2: observe resolved success ---
    surface.set_now(T0 + timedelta(hours=3))
    surface.set_observation(
        "ref-001",
        _resolved_obs("ref-001", replies=2, poster_replied=True, observed_at=T0 + timedelta(hours=3)),
    )
    surface.set_posts([])  # No new opportunities.

    status2 = agent.tick()
    # Should have observed the followup.
    assert status2 is not None
    assert "observed 1" in status2

    # Playbook evidence should be updated.
    tactic_entry = playbook.find_entry(draft.axes_used["tactic"])
    assert tactic_entry is not None
    assert tactic_entry["evidence"]["trials"] == 1
    assert tactic_entry["evidence"]["successes"] == 1
    # engagement = 2 replies + 2 (poster_replied) = 4
    assert tactic_entry["evidence"]["engagement_sum"] == 4.0

    # Baseline should be updated.
    d = playbook.to_dict()
    assert d["baseline_trials"] == 1
    assert d["baseline_successes"] == 1

    # Activity should have "observed".
    kinds2 = [r["kind"] for r in activity.items()]
    assert "observed" in kinds2


# ═══════════════════════════════════════════════════════════════════════
# (b) Discard path: confirm returns None → discards recorded
# ═══════════════════════════════════════════════════════════════════════


def test_discard_path(tmp_path):
    surface = FakeSurface()
    surface.set_now(T0)
    surface.set_posts([_post("p1", mood="asking")])
    surface.set_confirm(None)  # User dismisses.

    agent, playbook, activity, followups = _make_agent(tmp_path, surface)

    status = agent.tick()
    assert status is not None
    assert "proposed p1" in status

    # Activity should have "discarded".
    kinds = [r["kind"] for r in activity.items()]
    assert "discarded" in kinds
    assert "proposed" in kinds

    # No followup should be scheduled.
    assert followups.due(T0 + timedelta(days=10)) == []


# ═══════════════════════════════════════════════════════════════════════
# (c) Edit path: final_text differs → edit channel invoked
# ═══════════════════════════════════════════════════════════════════════


def test_edit_path(monkeypatch, tmp_path):
    surface = FakeSurface()
    surface.set_now(T0)
    surface.set_posts([_post("p1", mood="venting")])

    edited_drafts: list[tuple[str, str]] = []

    async def _spy_ingest_edit(playbook, draft, final_text):
        edited_drafts.append((draft.text, final_text))
        return None  # Simulate LLM returning no rule.

    monkeypatch.setattr(learning, "ingest_edit", _spy_ingest_edit)

    # Monkeypatch compose to return a predictable draft.
    from agent import drafting as drafting_mod
    fixed_draft = Draft(
        post_id="p1",
        text="Original draft text.",
        tactic="insight",
        objective="Get a reply",
        rationale="Test",
        playbook_version=1,
        axes_used={"tactic": "tactic-insight"},
    )

    def _fake_compose(post, playbook, axes, *, fast=False, temperature=0.8):
        return fixed_draft

    monkeypatch.setattr(drafting_mod, "compose", _fake_compose)

    agent, playbook, activity, followups = _make_agent(tmp_path, surface)

    # Confirm with edited text (differs from the fixed draft).
    ref = _make_ref("ref-001", fixed_draft, final_text="Edited by human.")
    surface.set_confirm(ref)

    status = agent.tick()
    assert status is not None

    # The edit spy should have been called with the fixed draft vs human edit.
    assert len(edited_drafts) == 1
    assert edited_drafts[0] == ("Original draft text.", "Edited by human.")

    # Activity should have "edited".
    kinds = [r["kind"] for r in activity.items()]
    assert "edited" in kinds


# ═══════════════════════════════════════════════════════════════════════
# (d) Zero-reply final-close records a resolved failure
# ═══════════════════════════════════════════════════════════════════════


def test_zero_reply_final_close(tmp_path):
    surface = FakeSurface()
    surface.set_now(T0)
    surface.set_posts([_post("p1", mood="asking")])

    agent, playbook, activity, followups = _make_agent(tmp_path, surface)

    # --- Tick 1: propose + send ---
    draft = Draft(
        post_id="p1",
        text="Good question!",
        tactic="insight",
        objective="",
        rationale="",
        playbook_version=playbook.version,
        axes_used={
            "tactic": playbook.entry("tactics", {"tactic": "insight"})["id"],
        },
    )
    ref = _make_ref("ref-001", draft, sent_at=T0)
    surface.set_confirm(ref)

    agent.tick()

    # --- Tick 2: backoff step 0 → observe unresolved → reschedule (step 0→1) ---
    surface.set_now(T0 + timedelta(hours=3))
    surface.set_posts([])
    surface.set_observation("ref-001", _unresolved_obs("ref-001", T0 + timedelta(hours=3)))
    agent.tick()

    # --- Tick 3: backoff step 1 → observe unresolved → reschedule (step 1→2) ---
    surface.set_now(T0 + timedelta(hours=27))
    surface.set_observation("ref-001", _unresolved_obs("ref-001", T0 + timedelta(hours=27)))
    agent.tick()

    # --- Tick 4: backoff step 2 → observe unresolved → reschedule returns False → failure ---
    surface.set_now(T0 + timedelta(hours=100))
    surface.set_observation("ref-001", _unresolved_obs("ref-001", T0 + timedelta(hours=100)))
    agent.tick()

    # The followup should be gone (closed by reschedule returning False).
    assert followups.due(T0 + timedelta(days=100)) == []

    # The tactic entry should have 1 trial, 0 successes (zero-reply failure).
    tactic_entry = playbook.find_entry(draft.axes_used["tactic"])
    assert tactic_entry is not None
    assert tactic_entry["evidence"]["trials"] == 1
    assert tactic_entry["evidence"]["successes"] == 0

    # Baseline: 1 trial, 0 successes.
    d = playbook.to_dict()
    assert d["baseline_trials"] == 1
    assert d["baseline_successes"] == 0

    # Activity should have an "observed" with replies=0.
    observed_records = [r for r in activity.items() if r["kind"] == "observed"]
    assert len(observed_records) >= 1
    assert observed_records[0]["replies"] == 0


# ═══════════════════════════════════════════════════════════════════════
# (e) Paused returns immediately
# ═══════════════════════════════════════════════════════════════════════


def test_paused_returns_none(tmp_path):
    surface = FakeSurface()
    surface.set_now(T0)
    surface.set_posts([_post("p1")])
    surface.set_confirm(
        _make_ref(
            "ref-001",
            Draft(
                post_id="p1", text="x", tactic="insight",
                objective="", rationale="", playbook_version=1, axes_used={},
            ),
        )
    )

    agent, playbook, activity, followups = _make_agent(
        tmp_path, surface, paused=True
    )

    result = agent.tick()
    assert result is None

    # Nothing should have been logged or staged.
    assert activity.items() == []
    assert surface._staged == []


# ═══════════════════════════════════════════════════════════════════════
# (f) Determinism — same seed + same surface → identical playbook dicts
# ═══════════════════════════════════════════════════════════════════════


def test_determinism(tmp_path):
    """Run two identical agents on the same scripted surface and verify
    the final playbook dicts are byte-identical."""

    def _run(run_id: int) -> dict:
        surface = FakeSurface()
        surface.set_now(T0)
        surface.set_posts([
            _post("p1", mood="venting", degree="1st"),
            _post("p2", mood="asking", degree="2nd"),
        ])

        # Draft + ref for the first tick.
        pb = Playbook.seed(T0)
        axes = {
            "mood": pb.entry("segments", {"mood": "venting"})["id"],
            "tactic": pb.entry("tactics", {"tactic": "specific_question"})["id"],
        }
        draft = Draft(
            post_id="p1", text="What worked?", tactic="specific_question",
            objective="", rationale="", playbook_version=pb.version, axes_used=axes,
        )
        ref = _make_ref("ref-001", draft, sent_at=T0)
        surface.set_confirm(ref)

        state_dir = tmp_path / f"run-{run_id}"
        state_dir.mkdir()

        activity = Activity(state_dir / "activity.jsonl")
        followups = FollowUps(state_dir / "follow_ups.json")
        guardrails = Guardrails(pb, activity)

        agent = SonarAgent(
            surface, pb, activity, followups, guardrails,
            rng=random.Random(0),
            fast=True,
            confirm_timeout_s=0.0,
            playbook_path=state_dir / "playbook.json",
        )

        # Tick 1: propose + send.
        agent.tick()

        # Tick 2: observe resolved.
        surface.set_now(T0 + timedelta(hours=3))
        surface.set_posts([])
        surface.set_observation(
            "ref-001",
            _resolved_obs("ref-001", replies=1, observed_at=T0 + timedelta(hours=3)),
        )
        agent.tick()

        return pb.to_dict()

    dict_a = _run(0)
    dict_b = _run(1)
    assert dict_a == dict_b, "Playbook dicts diverge with same seed and surface"


# ═══════════════════════════════════════════════════════════════════════
# (g) No-op when no posts and no followups
# ═══════════════════════════════════════════════════════════════════════


def test_noop_when_no_posts(tmp_path):
    surface = FakeSurface()
    surface.set_now(T0)
    surface.set_posts([])

    agent, _, activity, _ = _make_agent(tmp_path, surface)
    result = agent.tick()
    assert result is None
    # Activity should be empty (no actions taken).
    assert activity.items() == []


# ═══════════════════════════════════════════════════════════════════════
# (h) Failure in surface calls degrades gracefully
# ═══════════════════════════════════════════════════════════════════════


class BrokenSurface(FakeSurface):
    """A surface that raises on every method."""

    def now(self):
        raise RuntimeError("broken")

    def list_opportunities(self, limit):
        raise RuntimeError("broken")

    def stage_comment(self, post_id, text):
        raise RuntimeError("broken")

    def confirm_sent(self, draft, timeout_s):
        raise RuntimeError("broken")

    def observe(self, refs):
        raise RuntimeError("broken")


def test_broken_surface_returns_none(tmp_path):
    surface = BrokenSurface()
    agent, _, _, _ = _make_agent(tmp_path, surface)
    # Should not crash — returns None (couldn't get now()).
    assert agent.tick() is None


# ═══════════════════════════════════════════════════════════════════════
# (i) set_playbook_path
# ═══════════════════════════════════════════════════════════════════════


def test_set_playbook_path(tmp_path):
    surface = FakeSurface()
    surface.set_now(T0)
    surface.set_posts([_post("p1", mood="venting")])

    # Create agent WITHOUT a playbook path.
    agent, playbook, activity, followups = _make_agent(
        tmp_path, surface
    )
    # Override: clear the path that _make_agent set.
    agent._playbook_path = None

    # Set path later.
    new_path = tmp_path / "new_playbook.json"
    agent.set_playbook_path(new_path)
    assert agent._playbook_path == new_path


# ═══════════════════════════════════════════════════════════════════════
# (j) Multiple observations in one drain pass
# ═══════════════════════════════════════════════════════════════════════


def test_multiple_followups_resolved(tmp_path):
    surface = FakeSurface()
    surface.set_now(T0)
    surface.set_posts([
        _post("p1", mood="venting", degree="1st"),
    ])

    agent, playbook, activity, followups = _make_agent(tmp_path, surface)

    # Tick 1: propose + send.
    draft = Draft(
        post_id="p1",
        text="Great post!",
        tactic="insight",
        objective="",
        rationale="",
        playbook_version=playbook.version,
        axes_used={
            "tactic": playbook.entry("tactics", {"tactic": "insight"})["id"],
        },
    )
    ref1 = _make_ref("ref-001", draft, sent_at=T0)
    surface.set_confirm(ref1)
    agent.tick()

    # Now set up a second post for the next tick.
    surface.set_posts([_post("p2", author_id="author-0002", mood="asking", degree="2nd")])
    draft2 = Draft(
        post_id="p2",
        text="Interesting!",
        tactic="insight",
        objective="",
        rationale="",
        playbook_version=playbook.version,
        axes_used={
            "tactic": playbook.entry("tactics", {"tactic": "insight"})["id"],
        },
    )
    ref2 = _make_ref("ref-002", draft2, sent_at=T0)
    surface.set_confirm(ref2)

    surface.set_now(T0 + timedelta(hours=1))
    agent.tick()

    # Both followups should be due now.
    surface.set_now(T0 + timedelta(hours=3))
    surface.set_posts([])
    surface.set_observation("ref-001", _resolved_obs("ref-001", replies=1, observed_at=T0 + timedelta(hours=3)))
    surface.set_observation("ref-002", _resolved_obs("ref-002", replies=0, observed_at=T0 + timedelta(hours=3)))

    status = agent.tick()
    assert status is not None
    assert "observed 2" in status

    # The tactic entry should have 2 trials (1 success, 1 failure).
    tactic_entry = playbook.find_entry(draft.axes_used["tactic"])
    assert tactic_entry["evidence"]["trials"] == 2
    assert tactic_entry["evidence"]["successes"] == 1


def test_sent_lines_carry_author_id_for_cooldown(tmp_path):
    surface = FakeSurface()
    surface.set_now(T0)
    surface.set_posts([_post("p1", author_id="author-0001")])

    agent, _playbook, activity, _followups = _make_agent(tmp_path, surface)

    draft = Draft(
        post_id="p1",
        text="Great post!",
        tactic="insight",
        objective="",
        rationale="",
        playbook_version=_playbook.version,
        axes_used={"tactic": _playbook.entry("tactics", {"tactic": "insight"})["id"]},
    )
    surface.set_confirm(_make_ref("ref-001", draft, sent_at=T0))

    agent.tick()

    sent_lines = [r for r in activity.items() if r.get("kind") == "sent"]
    assert sent_lines, "expected a sent line"
    assert sent_lines[0].get("author_id") == "author-0001"
    assert sent_lines[0].get("ref_id") == "ref-001"
