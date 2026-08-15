"""Tests for agent/learning.py — the four channels, all against a real Playbook.

Never touches the model host: ``llm_server.client.chat_json`` is monkeypatched on every
LLM path. The async channels are driven with ``asyncio.run`` (no pytest-asyncio
dependency in the venv).
"""

import asyncio

import pytest
from datetime import datetime, timezone

from agent.drafting import stub_draft
from agent.learning import ingest_discard, ingest_edit, ingest_feedback, ingest_outcome
from agent.playbook import Playbook
from agent.surfaces.base import Observation, Post
from llm_server.client import LLMResult

T0 = datetime(2026, 8, 15, 10, 0, 0, tzinfo=timezone.utc)


def make_post(**overrides) -> Post:
    base = dict(
        id="urn:li:post:7",
        author="Sam Rivera",
        author_id="author-7",
        headline="VP Sales",
        text="Drowning in CRM data. What actually moves the number?",
        posted_at=T0,
        degree="1st",
        seniority="vp",
        mood="venting",
        hashtags=("revenue",),
        reactions=8,
        comments=2,
    )
    base.update(overrides)
    return Post(**base)


def make_axes(pb: Playbook) -> dict:
    return {
        "mood": pb.entry("segments", {"mood": "venting"})["id"],
        "tactic": pb.entry("tactics", {"tactic": "specific_question"})["id"],
        "format": pb.entry("formats", {"length": "le_3_sent"})["id"],
    }


def make_draft(pb: Playbook):
    return stub_draft(make_post(), pb, make_axes(pb))


def _result(data: dict) -> LLMResult:
    return LLMResult(data, "ok", 12)


# --------------------------------------------------------------------------
# outcome — statistical, no LLM
# --------------------------------------------------------------------------

def test_ingest_outcome_success():
    pb = Playbook.seed(T0)
    draft = make_draft(pb)
    obs = Observation(ref_id="r1", observed_at=T0, replies=2, poster_replied=True,
                      reactions=1, resolved=True)
    transitions = ingest_outcome(pb, obs, draft)
    assert isinstance(transitions, list)
    for eid in draft.axes_used.values():
        e = pb.find_entry(eid)
        assert e["evidence"]["trials"] == 1
        assert e["evidence"]["successes"] == 1
        assert e["evidence"]["engagement_sum"] == 4.0   # 2 replies + 2 for poster
    assert pb.to_dict()["baseline_trials"] == 1
    assert pb.to_dict()["baseline_successes"] == 1
    assert transitions == []                            # trials < 8, nothing promotes


def test_ingest_outcome_failure():
    pb = Playbook.seed(T0)
    draft = make_draft(pb)
    obs = Observation(ref_id="r2", observed_at=T0, replies=0, poster_replied=False,
                      reactions=0, resolved=True)
    ingest_outcome(pb, obs, draft)
    e = pb.find_entry(draft.axes_used["tactic"])
    assert e["evidence"]["trials"] == 1
    assert e["evidence"]["successes"] == 0
    assert e["evidence"]["engagement_sum"] == 0.0
    assert pb.to_dict()["baseline_successes"] == 0


def test_ingest_outcome_returns_transition_lines():
    """Once an entry passes 8 trials + beats baseline, transitions come back."""
    pb = Playbook.seed(T0)
    draft = make_draft(pb)
    tactic_id = draft.axes_used["tactic"]
    # baseline: 8 failures on another tactic, then 8 wins on this one
    other = pb.entry("tactics", {"tactic": "pitch"})["id"]
    for i in range(8):
        pb.record_outcome({"tactic": other}, False, 0.0, T0)  # baseline 0/8
    lines = []
    for i in range(8):
        obs = Observation(ref_id=f"r{i}", observed_at=T0, replies=1,
                          poster_replied=False, reactions=0, resolved=True)
        lines.extend(ingest_outcome(pb, obs, draft))
    assert any("PROMOTED" in l for l in lines)
    assert pb.find_entry(tactic_id)["state"] == "preferred"


# --------------------------------------------------------------------------
# discard — counted, never a trial
# --------------------------------------------------------------------------

def test_ingest_discard():
    pb = Playbook.seed(T0)
    draft = make_draft(pb)
    ingest_discard(pb, draft)
    ingest_discard(pb, draft)
    e = pb.find_entry(draft.axes_used["tactic"])
    assert e["evidence"]["discards"] == 2
    assert e["evidence"]["trials"] == 0
    assert e["evidence"]["successes"] == 0
    assert pb.to_dict()["baseline_trials"] == 0
    assert pb.to_dict()["change"]["kind"] == "discard"


# --------------------------------------------------------------------------
# edit_diff — LLM induction, origin edit_diff
# --------------------------------------------------------------------------

def test_ingest_edit_adds_rule(monkeypatch):
    pb = Playbook.seed(T0)
    draft = make_draft(pb)

    async def fake(system, user, schema, fallback=None, **kw):
        return _result({"rule": "Never pitch to VPs", "supersedes": ""})

    monkeypatch.setattr("llm_server.client.chat_json", fake)
    rule = asyncio.run(ingest_edit(pb, draft, "Edited final text."))
    assert rule is not None
    assert rule["origin"] == "edit_diff"
    assert rule["text"] == "Never pitch to VPs"
    rules = pb.entries("style_rules")
    assert any(r["text"] == "Never pitch to VPs" and r["origin"] == "edit_diff" for r in rules)


def test_ingest_edit_cosmetic_no_rule(monkeypatch):
    pb = Playbook.seed(T0)
    draft = make_draft(pb)

    async def fake(system, user, schema, fallback=None, **kw):
        return _result({"rule": "", "supersedes": ""})

    monkeypatch.setattr("llm_server.client.chat_json", fake)
    rule = asyncio.run(ingest_edit(pb, draft, "typo fix"))
    assert rule is None
    assert len(pb.entries("style_rules")) == 2   # seed rules only
    assert pb.version == 1                        # no mutation at all


def test_ingest_edit_supersedes_by_id(monkeypatch):
    pb = Playbook.seed(T0)
    old = pb.add_style_rule("Keep it brief", "feedback", "user")
    draft = make_draft(pb)

    async def fake(system, user, schema, fallback=None, **kw):
        return _result({"rule": "Keep replies under two sentences", "supersedes": old["id"]})

    monkeypatch.setattr("llm_server.client.chat_json", fake)
    rule = asyncio.run(ingest_edit(pb, draft, "shortened the reply"))
    rules = pb.entries("style_rules")
    ids = [r["id"] for r in rules]
    assert old["id"] not in ids                    # old id gone
    assert rule["id"] in ids
    assert [r["text"] for r in rules].count("Keep replies under two sentences") == 1
    assert rule["origin"] == "edit_diff"


def test_ingest_edit_unknown_supersedes_no_mutation(monkeypatch):
    pb = Playbook.seed(T0)
    draft = make_draft(pb)

    async def fake(system, user, schema, fallback=None, **kw):
        return _result({"rule": "Some rule", "supersedes": "sty-999"})

    monkeypatch.setattr("llm_server.client.chat_json", fake)
    rule = asyncio.run(ingest_edit(pb, draft, "x"))
    assert rule is None
    assert len(pb.entries("style_rules")) == 2
    assert pb.version == 1


def test_ingest_edit_llm_failure_returns_none(monkeypatch):
    pb = Playbook.seed(T0)
    draft = make_draft(pb)

    async def fake(system, user, schema, fallback=None, **kw):
        raise RuntimeError("model host down")

    monkeypatch.setattr("llm_server.client.chat_json", fake)
    rule = asyncio.run(ingest_edit(pb, draft, "x"))
    assert rule is None
    assert len(pb.entries("style_rules")) == 2


# --------------------------------------------------------------------------
# feedback — same induction, origin feedback
# --------------------------------------------------------------------------

def test_ingest_feedback_adds_rule(monkeypatch):
    pb = Playbook.seed(T0)

    async def fake(system, user, schema, fallback=None, **kw):
        return _result({"rule": "Always lead with data", "supersedes": ""})

    monkeypatch.setattr("llm_server.client.chat_json", fake)
    rule = asyncio.run(ingest_feedback(pb, "always lead with data"))
    assert rule is not None
    assert rule["origin"] == "feedback"
    assert any(r["text"] == "Always lead with data" and r["origin"] == "feedback"
               for r in pb.entries("style_rules"))


def test_ingest_feedback_cosmetic_no_rule(monkeypatch):
    pb = Playbook.seed(T0)

    async def fake(system, user, schema, fallback=None, **kw):
        return _result({"rule": "", "supersedes": ""})

    monkeypatch.setattr("llm_server.client.chat_json", fake)
    assert asyncio.run(ingest_feedback(pb, "looks good to me")) is None
    assert len(pb.entries("style_rules")) == 2


def test_ingest_feedback_supersedes_by_id(monkeypatch):
    pb = Playbook.seed(T0)
    old = pb.add_style_rule("Keep replies under 3 sentences", "seed", None)

    async def fake(system, user, schema, fallback=None, **kw):
        return _result({"rule": "Keep replies under 2 sentences", "supersedes": old["id"]})

    monkeypatch.setattr("llm_server.client.chat_json", fake)
    rule = asyncio.run(ingest_feedback(pb, "too long"))
    ids = [r["id"] for r in pb.entries("style_rules")]
    assert old["id"] not in ids
    assert rule["id"] in ids
    assert rule["origin"] == "feedback"


# ═══════════════════════════════════════════════════════════════════════
# Regression: the phantom-rule incident (live, 2026-08-15)
#
# LinkedIn's SDUI layer POSTs to *fetch* comments. That POST was matched as a
# send; its body could not be parsed, so extract_request_text returned the raw
# JSON; that became final_text; final_text != draft.text fired ingest_edit; and
# the induction model concluded the user wanted replies written as raw JSON.
# The resulting rule was then disabled by the user and immediately resurrected
# by the next induction, which superseded the disabled rule with a copy.
# ═══════════════════════════════════════════════════════════════════════

from agent.learning import is_prose
from agent.surfaces.live import (
    extract_request_text,
    is_comment_creation_request,
)

SDUI_FETCH_BODY = (
    '{"requestId":"com.linkedin.sdui.feed.update.comments.fetchComment",'
    '"serverRequest":{"requestedArguments":{"$type":"proto.sdui.actions.requests'
    '.RequestedArguments"},"payload":{"threadUrn":{"activityId":"749207992855"}}}}'
).encode()


class _Req:
    def __init__(self, url, body=b"", resp_body=b"", method="POST"):
        self.url, self.body, self.method = url, body, method
        self.response = type("R", (), {"body": resp_body, "headers": {}})()


class TestPhantomRuleRegression:

    def test_fetch_post_is_not_a_send(self):
        req = _Req(
            "https://www.linkedin.com/sdui/feed/comments/fetchComment",
            body=SDUI_FETCH_BODY, resp_body=b'{"id":"urn:li:comment:(x,1)"}',
        )
        assert not is_comment_creation_request(req)

    def test_unparseable_body_yields_empty_not_raw_json(self):
        assert extract_request_text(_Req("x", body=SDUI_FETCH_BODY)) == ""

    def test_real_comment_text_still_extracted(self):
        import json as _json
        body = _json.dumps({"commentary": {"text": "Great post!"}}).encode()
        assert extract_request_text(_Req("x", body=body)) == "Great post!"

    @pytest.mark.parametrize("blob", [
        SDUI_FETCH_BODY.decode(),
        '{"a":1}',
        '[{"b":2}]',
        '"$type":"proto.sdui.State"',
        "urn:li:activity:7492079928553938944",
        "",
        "   ",
    ])
    def test_is_prose_rejects_machine_text(self, blob):
        assert not is_prose(blob)

    @pytest.mark.parametrize("text", [
        "Great post — what made you commit to now?",
        "This is exactly why ground truth in LLM evaluations is so hard.",
        "Nice work! How did you handle the migration?",
    ])
    def test_is_prose_accepts_real_replies(self, text):
        assert is_prose(text)


class TestDisabledRuleIsUserOwned:

    def _pb(self):
        pb = Playbook.seed(T0)
        pb.supersede_style_rule("Some induced rule", "edit_diff", "src", None)
        return pb

    def test_disabled_rule_cannot_be_superseded(self):
        pb = self._pb()
        rid = pb.entries("style_rules")[-1]["id"]
        pb._find_style_rule(rid)["enabled"] = False
        with pytest.raises(ValueError, match="disabled"):
            pb.supersede_style_rule("Replacement", "edit_diff", "src", rid)

    def test_disabled_rule_survives_the_attempt(self):
        pb = self._pb()
        rid = pb.entries("style_rules")[-1]["id"]
        pb._find_style_rule(rid)["enabled"] = False
        try:
            pb.supersede_style_rule("Replacement", "edit_diff", "src", rid)
        except ValueError:
            pass
        rule = pb._find_style_rule(rid)
        assert rule is not None and rule["enabled"] is False

    def test_pinned_rule_still_protected(self):
        pb = self._pb()
        rid = pb.entries("style_rules")[-1]["id"]
        pb._find_style_rule(rid)["pinned"] = True
        with pytest.raises(ValueError, match="pinned"):
            pb.supersede_style_rule("Replacement", "edit_diff", "src", rid)

    def test_protected_target_keeps_the_lesson(self, monkeypatch):
        """Pinned/disabled target: drop the removal, keep the new rule."""
        pb = Playbook.seed(T0)
        rid = pb.entries("style_rules")[0]["id"]
        pb._find_style_rule(rid)["enabled"] = False
        draft = make_draft(pb)

        async def fake(system, user, schema, fallback=None, **kw):
            return _result({"rule": "Open with a question", "supersedes": rid})

        monkeypatch.setattr("llm_server.client.chat_json", fake)
        rule = asyncio.run(ingest_edit(pb, draft, "a genuinely edited reply"))
        assert rule is not None and rule["text"] == "Open with a question"
        old = pb._find_style_rule(rid)
        assert old is not None and old["enabled"] is False   # untouched

    def test_induction_never_offers_protected_rules(self, monkeypatch):
        pb = Playbook.seed(T0)
        ids = [r["id"] for r in pb.entries("style_rules")]
        pb._find_style_rule(ids[0])["enabled"] = False
        pb._find_style_rule(ids[1])["pinned"] = True
        seen = {}

        async def fake(system, user, schema, fallback=None, **kw):
            seen["user"] = user
            return _result({"rule": "", "supersedes": ""})

        monkeypatch.setattr("llm_server.client.chat_json", fake)
        asyncio.run(ingest_edit(pb, make_draft(pb), "an edited reply here"))
        assert ids[0] not in seen["user"]
        assert ids[1] not in seen["user"]

    def test_machine_text_never_reaches_the_model(self, monkeypatch):
        called = {"n": 0}

        async def fake(system, user, schema, fallback=None, **kw):
            called["n"] += 1
            return _result({"rule": "bad", "supersedes": ""})

        monkeypatch.setattr("llm_server.client.chat_json", fake)
        pb = Playbook.seed(T0)
        rule = asyncio.run(ingest_edit(pb, make_draft(pb), SDUI_FETCH_BODY.decode()))
        assert rule is None and called["n"] == 0
