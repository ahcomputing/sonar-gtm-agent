"""Tests for agent/live.py — the CLI's own logic, no browser and no LLM.

Covers the button-driven paths (draft_for_post, learn_and_redraft) that the
live loop exposes to the overlay.
"""

from __future__ import annotations

import random
from datetime import datetime, timezone
from pathlib import Path

import pytest

import llm_server.client as client
from agent.activity import Activity
from agent.live import _handle_event, draft_for_post, learn_and_redraft
from agent.playbook import Playbook
from agent.surfaces.base import Post
from llm_server.client import LLMResult

T0 = datetime(2026, 8, 15, 10, 0, 0, tzinfo=timezone.utc)


def _result(data: dict) -> LLMResult:
    return LLMResult(data=data, mode="ok", elapsed_ms=1)


class FakeSurface:
    """Just enough Surface for the button paths."""

    def __init__(self, post: Post | None = None):
        self.staged: list[tuple[str, str]] = []
        self._post = post

    def now(self):
        return datetime.now(timezone.utc)

    def read_post(self, post_id):
        if self._post is not None:
            return self._post
        return Post(
            id=post_id, author="Scott Peterman", author_id="speterman",
            headline="Principal Network Engineer", text="I spent the day doing QA.",
            posted_at=datetime.now(timezone.utc), degree="3rd", seniority="ic",
            mood="asking", hashtags=(), reactions=9, comments=1,
        )

    def stage_comment(self, post_id, text):
        self.staged.append((post_id, text))


@pytest.fixture
def env(tmp_path, monkeypatch):
    async def fake(system, user, schema, fallback=None, **kw):
        if "BEFORE" in user:                       # induction
            return _result({"rule": "Never offer to hop on a call", "supersedes": ""})
        return _result({                            # drafting
            "text": "Curious what pushed you to start now?",
            "objective": "learn context", "rationale": "asked",
            "rules_applied": [],
        })
    monkeypatch.setattr(client, "chat_json", fake)
    return (
        FakeSurface(),
        Playbook.seed(T0),
        Activity(tmp_path / "activity.jsonl"),
        random.Random(0),
    )


class TestLearnAndRedraft:
    """'Learn & redraft' induced a rule and then did nothing to the draft."""

    def test_induces_a_rule(self, env):
        surface, pb, act, rng = env
        before = len(pb.entries("style_rules"))
        _, _, note = learn_and_redraft("no calls", "urn:li:activity:1",
                                       surface, pb, act, rng, fast=False)
        assert len(pb.entries("style_rules")) == before + 1
        assert "Never offer to hop on a call" in note

    def test_actually_redrafts(self, env):
        surface, pb, act, rng = env
        draft, post, note = learn_and_redraft("no calls", "urn:li:activity:1",
                                              surface, pb, act, rng, fast=False)
        assert draft is not None
        assert draft.text == "Curious what pushed you to start now?"
        assert post is not None and post.author == "Scott Peterman"
        assert "redrafted" in note

    def test_new_draft_is_typed_into_the_box(self, env):
        surface, pb, act, rng = env
        learn_and_redraft("no calls", "urn:li:activity:1",
                          surface, pb, act, rng, fast=False)
        assert len(surface.staged) == 1
        assert surface.staged[0][1] == "Curious what pushed you to start now?"

    def test_fast_mode_says_so_instead_of_silently_doing_nothing(self, env):
        surface, pb, act, rng = env
        draft, _, note = learn_and_redraft("no calls", "urn:li:activity:1",
                                           surface, pb, act, rng, fast=True)
        assert draft is None
        assert "--fast" in note
        assert len(pb.entries("style_rules")) == 2      # nothing written

    def test_no_rule_induced_is_reported(self, env, monkeypatch):
        surface, pb, act, rng = env

        async def empty(system, user, schema, fallback=None, **kw):
            return _result({"rule": "", "supersedes": ""})
        monkeypatch.setattr(client, "chat_json", empty)
        draft, _, note = learn_and_redraft("mumble", "urn:li:activity:1",
                                           surface, pb, act, rng, fast=False)
        assert draft is None and "No rule induced" in note


class TestToggleRuleHandler:
    """The overlay emitted toggle_rule; nothing on the host handled it, so the
    switch flipped and sprang back on the next state push."""

    def test_disabling_a_rule_sticks(self, tmp_path):
        pb = Playbook.seed(T0)
        act = Activity(tmp_path / "a.jsonl")
        rid = pb.entries("style_rules")[0]["id"]
        _handle_event({"type": "toggle_rule", "rule_id": rid, "enabled": False},
                      None, pb, act, None)
        assert pb._find_style_rule(rid)["enabled"] is False

    def test_re_enabling_works_too(self, tmp_path):
        pb = Playbook.seed(T0)
        act = Activity(tmp_path / "a.jsonl")
        rid = pb.entries("style_rules")[0]["id"]
        pb._find_style_rule(rid)["enabled"] = False
        _handle_event({"type": "toggle_rule", "rule_id": rid, "enabled": True},
                      None, pb, act, None)
        assert pb._find_style_rule(rid)["enabled"] is True

    def test_unknown_rule_id_is_ignored(self, tmp_path):
        pb = Playbook.seed(T0)
        act = Activity(tmp_path / "a.jsonl")
        _handle_event({"type": "toggle_rule", "rule_id": "sty-999", "enabled": False},
                      None, pb, act, None)      # must not raise


class TestDraftForPost:

    def test_button_path_produces_and_stages_a_draft(self, env):
        surface, pb, act, rng = env
        draft, post = draft_for_post("urn:li:activity:1", surface, pb, act,
                                     rng, fast=False)
        assert draft is not None and post is not None
        assert surface.staged == [("urn:li:activity:1", draft.text)]
        assert [r["kind"] for r in act.items()] == ["proposed"]

    def test_unreadable_post_is_logged_not_crashed(self, env):
        surface, pb, act, rng = env
        surface.read_post = lambda pid: None
        draft, post = draft_for_post("urn:li:activity:9", surface, pb, act,
                                     rng, fast=False)
        assert draft is None and post is None
        assert "couldn't read post" in act.items()[0]["text"]


class TestDraftClearing:
    """Discard left the card on screen and blocked every later draft.

    Two causes: build_overlay_state omitted the `draft` key when it was None
    (the overlay reads `undefined` as "unchanged"), and _pump handed
    loop-owned events to _handle_event, which has no branch for them — so a
    click on another post while a draft was staged was silently dropped.
    """

    def test_none_draft_is_an_instruction_not_an_omission(self):
        from agent.surfaces.live import build_overlay_state
        state = build_overlay_state({}, [], None)
        assert state["draft"] is None

    def test_loop_owned_events_are_not_handled_by_handle_event(self, tmp_path):
        from agent.live import LOOP_OWNED_EVENTS
        assert {"draft_for_post", "instruct", "discard"} <= LOOP_OWNED_EVENTS

    def test_cancel_wait_aborts_confirm_sent(self, tmp_path):
        """A Discard must not wait out the full --timeout."""
        import threading
        import time as _t
        from agent.surfaces.base import Draft as D
        from agent.surfaces.live import LiveLinkedInSurface

        class Drv:
            requests: list = []
            response_interceptor = None
            def execute_script(self, *a, **k): return None
            def find_elements(self, *a, **k): return []

        surface = LiveLinkedInSurface(Drv(), user_data_dir=tmp_path / "c")
        draft = D(post_id="p", text="t", tactic="", objective="",
                  rationale="", playbook_version=1, axes_used={})
        threading.Timer(0.3, surface.cancel_wait).start()
        started = _t.monotonic()
        assert surface.confirm_sent(draft, timeout_s=30.0) is None
        assert _t.monotonic() - started < 5.0, "cancel_wait did not abort the wait"
