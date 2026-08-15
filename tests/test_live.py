"""Tests for agent/surfaces/live.py — no real browser needed.

Every test uses synthetic Voyager JSON fixtures and stub driver objects.
All helper functions are tested in isolation:
  - Voyager feed parsing → Post
  - Comment-request matching (positive + negative)
  - Observation builder from thread fixture
  - Mood classifier prompt assembly + cache logic
  - Overlay state assembly
  - Degradation: stub driver whose methods raise → neutral values
  - Module import (CLI arg parsing only)
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent.surfaces.base import CommentRef, Draft, Observation, Post
from agent.surfaces.live import (
    LiveLinkedInSurface,
    _is_voyager_feed_url,
    build_overlay_state,
    classify_mood_seniority,
    extract_comment_urn,
    extract_request_text,
    is_comment_creation_request,
    parse_thread_observations,
    parse_voyager_feed,
    text_matches_staged,
)

T0 = datetime(2026, 8, 15, 10, 0, 0, tzinfo=timezone.utc)


# ═══════════════════════════════════════════════════════════════════════
# Synthetic fixtures
# ═══════════════════════════════════════════════════════════════════════

VOYAGER_FEED_JSON = {
    "data": {
        "*elements": [
            "urn:li:fsd_updateV2:(urn:li:activity:1234567890,ENTITY_FEED,EMPTY,DEFAULT,false)"
        ]
    },
    "included": [
        {
            "entityUrn": "urn:li:fsd_updateV2:(urn:li:activity:1234567890,ENTITY_FEED,EMPTY,DEFAULT,false)",
            "$type": "com.linkedin.voyager.feed.render.UpdateV2",
            "actor": {
                "com.linkedin.voyager.feed.MemberActor": {
                    "entityUrn": "urn:li:fsd_memberActor:abc123",
                    "name": "Dana Whitfield",
                    "headline": "VP Product @ Relay",
                    "connectionDegree": "2ND",
                }
            },
            "commentary": {
                "text": "We shipped the new pipeline today. It was brutal. #shipping #data"
            },
            "publishedAt": 1723627200000,  # 2024-08-14T12:00:00Z
            "socialDetail": {
                "totalSocialActivityCounts": {
                    "numLikes": 184,
                    "numComments": 23,
                }
            },
        },
        {
            "entityUrn": "urn:li:fsd_updateV2:(urn:li:activity:9876543210,ENTITY_FEED,EMPTY,DEFAULT,false)",
            "$type": "com.linkedin.voyager.feed.render.UpdateV2",
            "actor": {
                "com.linkedin.voyager.feed.MemberActor": {
                    "entityUrn": "urn:li:fsd_memberActor:def456",
                    "name": "Malik Greene",
                    "headline": "Founder @ Northwind",
                    "connectionDegree": "1ST",
                }
            },
            "commentary": {
                "text": "Hot take: most AI agents are just cron jobs. #ai #agents"
            },
            "publishedAt": 1723623600000,
            "socialDetail": {
                "totalSocialActivityCounts": {
                    "numLikes": 310,
                    "numComments": 47,
                }
            },
        },
    ],
}

COMMENT_CREATION_RESPONSE_BODY = json.dumps({
    "id": "urn:li:comment:(urn:li:activity:1234567890,7234567890123456789)",
}).encode()

COMMENT_CREATION_REQUEST_BODY = json.dumps({
    "commentary": {"text": "Great post — what made you commit to now?"},
}).encode()

THREAD_JSON = {
    "data": {
        "*elements": [
            "urn:li:comment:(urn:li:activity:1234567890,1111111111111111111)",
            "urn:li:comment:(urn:li:activity:1234567890,2222222222222222222)",
            "urn:li:comment:(urn:li:activity:1234567890,3333333333333333333)",
        ]
    },
    "included": [
        {
            "entityUrn": "urn:li:comment:(urn:li:activity:1234567890,1111111111111111111)",
            "$type": "com.linkedin.voyager.feed.render.CommentV2",
            "actor": {
                "com.linkedin.voyager.feed.MemberActor": {
                    "entityUrn": "urn:li:fsd_memberActor:poster001",
                    "name": "Dana Whitfield",
                }
            },
            "commentary": {"text": "Thanks for asking!"},
            "parentComment": "urn:li:comment:(urn:li:activity:1234567890,0)",
        },
        {
            "entityUrn": "urn:li:comment:(urn:li:activity:1234567890,2222222222222222222)",
            "$type": "com.linkedin.voyager.feed.render.CommentV2",
            "actor": {
                "com.linkedin.voyager.feed.MemberActor": {
                    "entityUrn": "urn:li:fsd_memberActor:other002",
                    "name": "Random Person",
                }
            },
            "commentary": {"text": "Great insight!"},
            "parentComment": "urn:li:comment:(urn:li:activity:1234567890,0)",
        },
        {
            "entityUrn": "urn:li:comment:(urn:li:activity:1234567890,3333333333333333333)",
            "$type": "com.linkedin.voyager.feed.render.CommentV2",
            "actor": {
                "com.linkedin.voyager.feed.MemberActor": {
                    "entityUrn": "urn:li:fsd_memberActor:poster001",
                    "name": "Dana Whitfield",
                }
            },
            "commentary": {"text": "Follow-up from the poster"},
            "parentComment": "urn:li:comment:(urn:li:activity:1234567890,0)",
        },
    ],
    "socialDetail": {
        "totalSocialActivityCounts": {
            "numLikes": 5,
            "numComments": 3,
        }
    },
}


# ── stub driver ────────────────────────────────────────────────────────

class StubRequest:
    """Minimal selenium-wire request stub."""
    def __init__(self, method, url, body=b"", response=None):
        self.method = method
        self.url = url
        self.body = body
        self.response = response


class StubResponse:
    def __init__(self, body=b"", status_code=200):
        self.body = body
        self.status_code = status_code


class StubDriver:
    """Minimal driver stub — every method is a no-op or raises."""
    def __init__(self):
        self.requests: list = []
        self.response_interceptor = None
        self._scripts: list[str] = []
        self._elements: list = []

    def find_elements(self, by, selector):
        return self._elements

    def execute_script(self, script, *args):
        self._scripts.append(script)
        return None

    def get(self, url):
        pass

    def quit(self):
        pass


class RaisingDriver:
    """Every method raises — degradation test."""
    def __getattr__(self, name):
        def boom(*a, **kw):
            raise RuntimeError(f"{name} exploded")
        return boom


# ═══════════════════════════════════════════════════════════════════════
# (a) Voyager feed parsing → Post
# ═══════════════════════════════════════════════════════════════════════

class TestVoyagerFeedParsing:

    def test_parse_two_posts(self):
        posts = parse_voyager_feed(VOYAGER_FEED_JSON)
        assert len(posts) == 2

    def test_first_post_fields(self):
        posts = parse_voyager_feed(VOYAGER_FEED_JSON)
        p = posts[0]
        assert p.author == "Dana Whitfield"
        assert p.author_id == "abc123"
        assert p.headline == "VP Product @ Relay"
        assert p.degree == "2nd"
        assert "shipped" in p.text.lower()
        assert p.reactions == 184
        assert p.comments == 23

    def test_post_id_is_urn(self):
        posts = parse_voyager_feed(VOYAGER_FEED_JSON)
        assert posts[0].id == "urn:li:activity:1234567890"
        # The URN may come from the entityUrn or the element URN
        assert "1234567890" in posts[0].id

    def test_hashtags_extracted(self):
        posts = parse_voyager_feed(VOYAGER_FEED_JSON)
        assert "#shipping" in posts[0].hashtags
        assert "#data" in posts[0].hashtags

    def test_degree_normalization(self):
        posts = parse_voyager_feed(VOYAGER_FEED_JSON)
        assert posts[0].degree == "2nd"
        assert posts[1].degree == "1st"

    def test_second_post(self):
        posts = parse_voyager_feed(VOYAGER_FEED_JSON)
        p = posts[1]
        assert p.author == "Malik Greene"
        assert p.comments == 47

    def test_empty_data_returns_empty(self):
        assert parse_voyager_feed({}) == []
        assert parse_voyager_feed({"data": {}, "included": []}) == []

    def test_malformed_included_skipped(self):
        data = {"data": {"*elements": []}, "included": [{"bad": "data"}]}
        assert parse_voyager_feed(data) == []

    def test_feed_update_wrapper_shape(self):
        """Alternative shape: FeedUpdate wrapping an UpdateV2."""
        data = {
            "data": {"*elements": ["urn:li:fsd_updateV2:(urn:li:activity:99)"]},
            "included": [
                {
                    "entityUrn": "urn:li:fsd_updateV2:(urn:li:activity:99)",
                    "$type": "com.linkedin.voyager.feed.render.FeedUpdate",
                    "updateV2": {
                        "entityUrn": "urn:li:activity:99",
                        "actor": {
                            "com.linkedin.voyager.feed.MemberActor": {
                                "entityUrn": "urn:li:fsd_memberActor:x",
                                "name": "Test Author",
                                "headline": "Head",
                                "connectionDegree": "3RD",
                            }
                        },
                        "commentary": {"text": "Hello world"},
                        "publishedAt": 1723627200000,
                        "socialDetail": {"totalSocialActivityCounts": {"numLikes": 1, "numComments": 0}},
                    },
                }
            ],
        }
        posts = parse_voyager_feed(data)
        assert len(posts) == 1
        assert posts[0].author == "Test Author"

    def test_default_mood_seniority(self):
        """Parsed posts get neutral defaults for mood/seniority."""
        posts = parse_voyager_feed(VOYAGER_FEED_JSON)
        assert posts[0].mood == "asking"
        assert posts[0].seniority == "ic"

    def test_timestamp_conversion(self):
        posts = parse_voyager_feed(VOYAGER_FEED_JSON)
        assert posts[0].posted_at.tzinfo is not None
        assert posts[0].posted_at.year >= 2024


# ═══════════════════════════════════════════════════════════════════════
# (b) Comment-request matching  (the hinge)
# ═══════════════════════════════════════════════════════════════════════

class TestCommentRequestMatching:

    def _make_comment_request(
        self,
        request_text="Great post!",
        response_urn="urn:li:comment:(urn:li:activity:123,456)",
        url="https://www.linkedin.com/voyager/api/feed/comments",
    ):
        resp = StubResponse(body=json.dumps({"id": response_urn}).encode())
        req = StubRequest(
            method="POST",
            url=url,
            body=json.dumps({"commentary": {"text": request_text}}).encode(),
            response=resp,
        )
        return req

    def test_positive_match(self):
        req = self._make_comment_request()
        assert is_comment_creation_request(req) is True

    def test_get_method_rejected(self):
        req = StubRequest("GET", "https://linkedin.com/voyager/api/comments",
                          response=StubResponse(b'{"id":"urn:li:comment:1"}'))
        assert is_comment_creation_request(req) is False

    def test_no_comment_in_url_rejected(self):
        req = StubRequest("POST", "https://linkedin.com/voyager/api/feed",
                          response=StubResponse(b'{"id":"urn:li:comment:1"}'))
        assert is_comment_creation_request(req) is False

    def test_no_comment_urn_in_response_rejected(self):
        resp = StubResponse(body=b'{"id":"urn:li:activity:123"}')
        req = StubRequest("POST", "https://linkedin.com/voyager/api/comments",
                          response=resp)
        assert is_comment_creation_request(req) is False

    def test_no_response_rejected(self):
        req = StubRequest("POST", "https://linkedin.com/voyager/api/comments",
                          response=None)
        assert is_comment_creation_request(req) is False

    def test_url_encoded_urn(self):
        resp = StubResponse(body=b'{"id":"urn:li%3Acomment:(urn:li%3Aactivity:1,2)"}')
        req = StubRequest("POST", "https://linkedin.com/voyager/api/comments",
                          response=resp)
        assert is_comment_creation_request(req) is True

    def test_extract_urn_json(self):
        req = self._make_comment_request(response_urn="urn:li:comment:(urn:li:activity:999,888)")
        assert extract_comment_urn(req) == "urn:li:comment:(urn:li:activity:999,888)"

    def test_extract_urn_regex_fallback(self):
        resp = StubResponse(body=b'{"other":"urn:li:comment:(urn:li:activity:1,2)"}')
        req = StubRequest("POST", "url", b"", resp)
        assert extract_comment_urn(req) == "urn:li:comment:(urn:li:activity:1,2)"

    def test_extract_urn_none_when_absent(self):
        resp = StubResponse(body=b'{"id":"something-else"}')
        req = StubRequest("POST", "url", b"", resp)
        assert extract_comment_urn(req) is None

    def test_extract_request_text_json(self):
        req = self._make_comment_request(request_text="Hello there!")
        assert extract_request_text(req) == "Hello there!"

    def test_extract_request_text_nested(self):
        body = json.dumps({"message": {"text": "Nested text"}}).encode()
        req = StubRequest("POST", "url", body)
        assert extract_request_text(req) == "Nested text"

    def test_text_matches_staged_exact(self):
        assert text_matches_staged("Hello world", "Hello world") is True

    def test_text_matches_staged_whitespace(self):
        assert text_matches_staged("Hello  world", "Hello world") is True

    def test_text_matches_staged_subset(self):
        # "Hello" and "world" are 2/2 words = 100%
        assert text_matches_staged("Hello world extra", "Hello world") is True

    def test_text_matches_staged_different(self):
        assert text_matches_staged("Completely different text", "Hello world") is False

    def test_text_matches_staged_empty_staged(self):
        """Empty staged text always matches (user might have cleared it)."""
        assert text_matches_staged("anything", "") is True

    def test_edited_text_captured(self):
        """When the human edits, final_text differs from staged text."""
        req = self._make_comment_request(request_text="Edited by human")
        text = extract_request_text(req)
        assert text == "Edited by human"
        assert text != "Original staged text"


# ═══════════════════════════════════════════════════════════════════════
# (c) Observation builder from thread fixture
# ═══════════════════════════════════════════════════════════════════════

class TestThreadObservations:

    def test_replies_counted(self):
        """Three comments in fixture → 2 replies to our comment (excluding ours)."""
        our_urn = "urn:li:comment:(urn:li:activity:1234567890,1111111111111111111)"
        obs = parse_thread_observations(THREAD_JSON, [our_urn], "urn:li:fsd_memberActor:poster001")
        assert obs[our_urn]["replies"] == 2

    def test_poster_replied_detected(self):
        """Poster's URN appears among repliers → poster_replied = True."""
        our_urn = "urn:li:comment:(urn:li:activity:1234567890,1111111111111111111)"
        obs = parse_thread_observations(THREAD_JSON, [our_urn], "urn:li:fsd_memberActor:poster001")
        assert obs[our_urn]["poster_replied"] is True

    def test_poster_not_among_repliers(self):
        """Different poster URN → poster_replied = False."""
        our_urn = "urn:li:comment:(urn:li:activity:1234567890,1111111111111111111)"
        obs = parse_thread_observations(THREAD_JSON, [our_urn], "urn:li:fsd_memberActor:DIFFERENT")
        # The poster is NOT among repliers (different URN)
        assert obs[our_urn]["poster_replied"] is False

    def test_reactions_extracted(self):
        our_urn = "urn:li:comment:(urn:li:activity:1234567890,1111111111111111111)"
        obs = parse_thread_observations(THREAD_JSON, [our_urn], "")
        assert obs[our_urn]["reactions"] == 5

    def test_multiple_refs_same_post(self):
        """Two refs on the same post → both get observations."""
        ref1 = "urn:li:comment:(urn:li:activity:1234567890,1111111111111111111)"
        ref2 = "urn:li:comment:(urn:li:activity:1234567890,2222222222222222222)"
        obs = parse_thread_observations(THREAD_JSON, [ref1, ref2], "")
        assert ref1 in obs
        assert ref2 in obs

    def test_missing_ref_gets_defaults(self):
        """Ref not in thread → defaults (0 replies, etc.)."""
        missing = "urn:li:comment:(urn:li:activity:1234567890,MISSING)"
        obs = parse_thread_observations(THREAD_JSON, [missing], "")
        assert obs[missing]["replies"] == 0
        assert obs[missing]["poster_replied"] is False

    def test_empty_thread_data(self):
        our_urn = "urn:li:comment:1"
        obs = parse_thread_observations({}, [our_urn], "")
        assert obs[our_urn]["replies"] == 0

    def test_empty_comment_list(self):
        obs = parse_thread_observations(THREAD_JSON, [], "")
        assert obs == {}


# ═══════════════════════════════════════════════════════════════════════
# (d) Mood/seniority classifier
# ═══════════════════════════════════════════════════════════════════════

class TestMoodClassifier:

    def _sample_post(self) -> Post:
        return Post(
            id="urn:li:activity:123",
            author="Test Author",
            author_id="abc",
            headline="CTO @ Acme",
            text="We shipped the pipeline today. It was brutal.",
            posted_at=T0,
            degree="2nd",
            seniority="ic",
            mood="asking",
            hashtags=(),
            reactions=0,
            comments=0,
        )

    def test_defaults_when_no_classifier(self):
        post = self._sample_post()
        result = classify_mood_seniority(post, classifier=None)
        assert result == {"mood": "asking", "seniority": "ic"}

    def test_classifier_called_with_correct_args(self):
        post = self._sample_post()
        calls = []

        def fake_classifier(system, user, schema, fallback):
            calls.append({"system": system, "user": user, "schema": schema, "fallback": fallback})
            return SimpleNamespace(data={"mood": "venting", "seniority": "cto"})

        result = classify_mood_seniority(post, classifier=fake_classifier)
        assert result == {"mood": "venting", "seniority": "cto"}
        assert len(calls) == 1
        assert "Classify" in calls[0]["user"]
        assert "CTO" in calls[0]["user"]
        assert calls[0]["schema"] == {
            "type": "object",
            "properties": {
                "mood": {"type": "string"},
                "seniority": {"type": "string"},
            },
            "required": ["mood", "seniority"],
        }

    def test_classifier_failure_returns_defaults(self):
        post = self._sample_post()

        def boom(*a, **kw):
            raise RuntimeError("LLM down")

        result = classify_mood_seniority(post, classifier=boom)
        assert result == {"mood": "asking", "seniority": "ic"}

    def test_invalid_mood_clamped(self):
        post = self._sample_post()

        def bad_classifier(*a, **kw):
            return SimpleNamespace(data={"mood": "invalid", "seniority": "ceo"})

        result = classify_mood_seniority(post, classifier=bad_classifier)
        assert result["mood"] == "asking"
        assert result["seniority"] == "ic"

    def test_valid_moods_accepted(self):
        post = self._sample_post()
        for mood in ("venting", "asking", "announcement", "celebrating"):
            def make_c(m):
                def c(*a, **kw):
                    return SimpleNamespace(data={"mood": m, "seniority": "vp"})
                return c
            result = classify_mood_seniority(post, classifier=make_c(mood))
            assert result["mood"] == mood

    def test_valid_seniority_accepted(self):
        post = self._sample_post()
        for sen in ("cto", "vp", "head", "ic"):
            def make_c(s):
                def c(*a, **kw):
                    return SimpleNamespace(data={"mood": "asking", "seniority": s})
                return c
            result = classify_mood_seniority(post, classifier=make_c(sen))
            assert result["seniority"] == sen


# ═══════════════════════════════════════════════════════════════════════
# (e) Mood cache
# ═══════════════════════════════════════════════════════════════════════

class TestMoodCache:

    def test_cache_roundtrip(self, tmp_path):
        from agent.surfaces.live import _save_mood_cache, _load_mood_cache
        cache = {"post1": {"mood": "venting", "seniority": "cto"}}
        path = tmp_path / "cache.json"
        _save_mood_cache(path, cache)
        loaded = _load_mood_cache(path)
        assert loaded == cache

    def test_cache_atomic_write(self, tmp_path):
        from agent.surfaces.live import _save_mood_cache
        path = tmp_path / "cache.json"
        _save_mood_cache(path, {"a": {"mood": "asking"}})
        assert path.exists()
        # No leftover temp files
        tmp_files = list(tmp_path.glob(".cache*"))
        assert len(tmp_files) == 0

    def test_load_missing_file(self, tmp_path):
        from agent.surfaces.live import _load_mood_cache
        assert _load_mood_cache(tmp_path / "nonexistent.json") == {}

    def test_load_corrupt_file(self, tmp_path):
        from agent.surfaces.live import _load_mood_cache
        path = tmp_path / "bad.json"
        path.write_text("NOT JSON{{{")
        assert _load_mood_cache(path) == {}


# ═══════════════════════════════════════════════════════════════════════
# (f) Overlay state assembly
# ═══════════════════════════════════════════════════════════════════════

class TestOverlayState:

    def _sample_draft(self) -> Draft:
        return Draft(
            post_id="p1", text="Hello!", tactic="insight",
            objective="Get reply", rationale="Test",
            playbook_version=7, axes_used={"segment": "seg-1"},
        )

    def test_full_state(self):
        pb = {"version": 7, "segments": []}
        act = [{"kind": "sent", "at": "2026-08-15T10:00:00Z"}]
        draft = self._sample_draft()
        state = build_overlay_state(pb, act, draft, badge="live", demo=False)
        assert state["badge"] == "live"
        assert state["demo"] is False
        assert state["playbook"] == pb
        assert state["activity"] == act
        assert state["draft"]["post_id"] == "p1"
        assert state["draft"]["text"] == "Hello!"
        assert state["draft"]["tactic"] == "insight"
        assert state["draft"]["playbook_version"] == 7

    def test_minimal_state(self):
        state = build_overlay_state(None, None, None)
        assert state == {"badge": "live", "demo": False, "note": "",
                         "draft": None}

    def test_note_is_carried_to_the_panel(self):
        state = build_overlay_state(None, None, None, note="Learned: X — redrafted.")
        assert state["note"] == "Learned: X — redrafted."

    def test_demo_badge(self):
        state = build_overlay_state(None, None, None, badge="demo", demo=True)
        assert state["badge"] == "demo"
        assert state["demo"] is True

    def test_draft_axes_copied(self):
        draft = Draft(
            post_id="p1", text="x", tactic="t", objective="o",
            rationale="r", playbook_version=1, axes_used={"a": "b"},
        )
        state = build_overlay_state(None, None, draft)
        assert state["draft"]["axes_used"] == {"a": "b"}
        # Ensure it's a copy, not a reference
        state["draft"]["axes_used"]["a"] = "CHANGED"
        assert draft.axes_used["a"] == "b"

    def _sample_post(self) -> Post:
        return Post(
            id="p1", author="Dana Whitfield", author_id="abc",
            headline="VP Product @ Relay", text="Body", posted_at=T0,
            degree="2nd", seniority="cto", mood="venting",
            hashtags=(), reactions=1, comments=1,
        )

    def test_post_adds_target(self):
        draft = self._sample_draft()
        state = build_overlay_state(None, None, draft, post=self._sample_post())
        assert state["draft"]["target"] == "Dana Whitfield — VP Product @ Relay"

    def test_post_target_falls_back_to_author(self):
        post = Post(
            id="p1", author="Dana Whitfield", author_id="abc",
            headline="", text="Body", posted_at=T0,
            degree="2nd", seniority="cto", mood="venting",
            hashtags=(), reactions=1, comments=1,
        )
        draft = self._sample_draft()
        state = build_overlay_state(None, None, draft, post=post)
        assert state["draft"]["target"] == "Dana Whitfield"

    def test_rules_applied_and_why_lines(self):
        draft = self._sample_draft()
        state = build_overlay_state(
            None, None, draft,
            rules_applied=["sty-1", "sty-3"],
            why_lines=["segment=mood=venting: 11/32 — 34% (≥21% at 90%)"],
        )
        assert state["draft"]["rules_applied"] == ["sty-1", "sty-3"]
        assert state["draft"]["why_lines"] == [
            "segment=mood=venting: 11/32 — 34% (≥21% at 90%)"
        ]
        assert "target" not in state["draft"]

    def test_backward_compat_without_kwargs(self):
        draft = self._sample_draft()
        state = build_overlay_state(None, None, draft)
        assert "target" not in state["draft"]
        assert "rules_applied" not in state["draft"]
        assert "why_lines" not in state["draft"]


# ═══════════════════════════════════════════════════════════════════════
# (g) Degradation — driver stub whose every method raises
# ═══════════════════════════════════════════════════════════════════════

class TestDegradation:

    def _raising_surface(self, tmp_path) -> LiveLinkedInSurface:
        driver = RaisingDriver()
        return LiveLinkedInSurface(
            driver,
            user_data_dir=tmp_path / "chrome",
            mood_cache_path=tmp_path / "mood.json",
        )

    def test_list_opportunities_never_raises(self, tmp_path):
        surface = self._raising_surface(tmp_path)
        assert surface.list_opportunities(10) == []

    def test_stage_comment_never_raises(self, tmp_path):
        surface = self._raising_surface(tmp_path)
        draft = surface.stage_comment("post-1", "Hello")
        assert draft.post_id == "post-1"
        assert draft.text == "Hello"

    def test_confirm_sent_never_raises(self, tmp_path):
        surface = self._raising_surface(tmp_path)
        draft = Draft(
            post_id="p1", text="x", tactic="t", objective="o",
            rationale="r", playbook_version=1, axes_used={},
        )
        assert surface.confirm_sent(draft, timeout_s=0.01) is None

    def test_observe_never_raises(self, tmp_path):
        surface = self._raising_surface(tmp_path)
        ref = CommentRef(
            id="ref1", post_id="p1", sent_at=T0,
            draft=Draft(post_id="p1", text="x", tactic="t", objective="o",
                        rationale="r", playbook_version=1, axes_used={}),
            final_text="x",
        )
        result = surface.observe([ref])
        assert len(result) == 1
        assert result[0].resolved is False

    def test_now_never_raises(self, tmp_path):
        surface = self._raising_surface(tmp_path)
        # now() should still work since it doesn't touch the driver
        now = surface.now()
        assert now.tzinfo is not None

    def test_inject_overlay_never_raises(self, tmp_path):
        surface = self._raising_surface(tmp_path)
        surface.inject_overlay()  # should not raise

    def test_drain_overlay_queue_returns_empty(self, tmp_path):
        surface = self._raising_surface(tmp_path)
        assert surface.drain_overlay_queue() == []

    def test_update_overlay_never_raises(self, tmp_path):
        surface = self._raising_surface(tmp_path)
        surface.update_overlay(playbook={}, activity=[], draft=None)


# ═══════════════════════════════════════════════════════════════════════
# (h) LiveLinkedInSurface with StubDriver — integration-style
# ═══════════════════════════════════════════════════════════════════════

class TestLiveSurfaceWithStub:

    def test_pause_resume(self, tmp_path):
        driver = StubDriver()
        surface = LiveLinkedInSurface(driver, user_data_dir=tmp_path / "chrome")
        assert not surface._stop_event.is_set()
        surface.pause_polling()
        assert surface._stop_event.is_set()
        surface.resume_polling()
        assert not surface._stop_event.is_set()

    def test_feed_responses_populated_then_consumed(self, tmp_path):
        driver = StubDriver()
        surface = LiveLinkedInSurface(driver, user_data_dir=tmp_path / "chrome")
        surface._feed_responses.append(VOYAGER_FEED_JSON)
        posts = surface.list_opportunities(10)
        assert len(posts) == 2
        # Responses should be cleared after consumption
        assert surface._feed_responses == []

    def test_drain_queue_calls_execute_script(self, tmp_path):
        driver = StubDriver()
        surface = LiveLinkedInSurface(driver, user_data_dir=tmp_path / "chrome")
        surface.drain_overlay_queue()
        assert any("__sonar_q" in s for s in driver._scripts)

    def test_overlay_update_calls_execute_script(self, tmp_path):
        driver = StubDriver()
        surface = LiveLinkedInSurface(driver, user_data_dir=tmp_path / "chrome")
        surface.update_overlay(playbook={"v": 1}, activity=[], draft=None)
        assert any("SonarOverlay" in s for s in driver._scripts)

    def test_interceptor_is_set(self, tmp_path):
        driver = StubDriver()
        surface = LiveLinkedInSurface(driver, user_data_dir=tmp_path / "chrome")
        assert driver.response_interceptor is not None

    def test_stage_comment_returns_draft(self, tmp_path):
        driver = StubDriver()
        surface = LiveLinkedInSurface(driver, user_data_dir=tmp_path / "chrome")
        draft = surface.stage_comment("urn:li:activity:123", "Hello!")
        assert draft.post_id == "urn:li:activity:123"
        assert draft.text == "Hello!"


# ═══════════════════════════════════════════════════════════════════════
# (i) agent.live module imports cleanly
# ═══════════════════════════════════════════════════════════════════════

class TestLiveModuleImport:

    def test_import_parse_args(self):
        from agent.live import parse_args
        args = parse_args(["--user-data-dir", "/tmp/test", "--fast", "--timeout", "30"])
        assert args.user_data_dir == "/tmp/test"
        assert args.fast is True
        assert args.timeout == 30.0

    def test_default_args(self):
        from agent.live import parse_args
        args = parse_args([])
        assert args.user_data_dir == "state/chrome_profile"
        assert args.fast is False
        assert args.timeout == 120.0
        assert args.mood_cache == "state/mood_cache.json"

    def test_verbose_flag(self):
        from agent.live import parse_args
        args = parse_args(["-v"])
        assert args.verbose is True

    def test_import_all_helpers(self):
        """All public names are importable."""
        from agent.surfaces.live import (
            LiveLinkedInSurface,
            parse_voyager_feed,
            is_comment_creation_request,
            extract_comment_urn,
            extract_request_text,
            text_matches_staged,
            parse_thread_observations,
            classify_mood_seniority,
            build_overlay_state,
            create_driver,
        )
        assert LiveLinkedInSurface is not None
        assert callable(parse_voyager_feed)


# ═══════════════════════════════════════════════════════════════════════
# (j) confirm_sent timeout → None (integration with StubDriver)
# ═══════════════════════════════════════════════════════════════════════

class TestConfirmSentTimeout:

    def test_timeout_returns_none(self, tmp_path):
        driver = StubDriver()
        surface = LiveLinkedInSurface(driver, user_data_dir=tmp_path / "chrome")
        draft = Draft(
            post_id="p1", text="Hello", tactic="insight",
            objective="", rationale="", playbook_version=1, axes_used={},
        )
        result = surface.confirm_sent(draft, timeout_s=0.05)
        assert result is None

    def test_matching_request_returns_ref(self, tmp_path):
        """Requests injected via a thread during the polling window."""
        driver = StubDriver()
        surface = LiveLinkedInSurface(driver, user_data_dir=tmp_path / "chrome")

        resp = StubResponse(body=json.dumps({"id": "urn:li:comment:(urn:li:activity:1,2)"}).encode())
        req = StubRequest(
            method="POST",
            url="https://www.linkedin.com/voyager/api/feed/comments",
            body=json.dumps({"commentary": {"text": "Hello"}}).encode(),
            response=resp,
        )

        def inject():
            import time
            time.sleep(0.05)  # Give confirm_sent time to enter its loop
            surface._comment_requests.append(req)

        t = threading.Thread(target=inject)
        t.start()

        draft = Draft(
            post_id="p1", text="Hello", tactic="insight",
            objective="", rationale="", playbook_version=1, axes_used={},
        )
        result = surface.confirm_sent(draft, timeout_s=2.0)
        t.join()
        assert result is not None
        assert result.id == "urn:li:comment:(urn:li:activity:1,2)"
        assert result.post_id == "p1"
        assert result.final_text == "Hello"

    def test_edited_text_reflected(self, tmp_path):
        """Human edited the text → final_text differs from draft.text."""
        driver = StubDriver()
        surface = LiveLinkedInSurface(driver, user_data_dir=tmp_path / "chrome")

        resp = StubResponse(body=json.dumps({"id": "urn:li:comment:1"}).encode())
        req = StubRequest(
            method="POST",
            url="https://www.linkedin.com/voyager/api/feed/comments",
            body=json.dumps({"commentary": {"text": "Edited by human!"}}).encode(),
            response=resp,
        )

        def inject():
            import time
            time.sleep(0.05)
            surface._comment_requests.append(req)

        t = threading.Thread(target=inject)
        t.start()

        draft = Draft(
            post_id="p1", text="Original draft", tactic="insight",
            objective="", rationale="", playbook_version=1, axes_used={},
        )
        result = surface.confirm_sent(draft, timeout_s=2.0)
        t.join()
        assert result is not None
        assert result.final_text == "Edited by human!"
        assert result.final_text != draft.text  # edit channel signal


# ═══════════════════════════════════════════════════════════════════════
# (k) build_overlay_state edge cases
# ═══════════════════════════════════════════════════════════════════════

class TestOverlayStateEdge:

    def test_playbook_none_excluded(self):
        state = build_overlay_state(None, [], None)
        assert "playbook" not in state

    def test_activity_none_excluded(self):
        state = build_overlay_state({}, None, None)
        assert "activity" not in state

    def test_draft_none_is_sent_as_null_not_omitted(self):
        """Omitting the key meant the panel could never clear a draft.

        The overlay treats `undefined` as "unchanged", so after a Discard the
        draft card stayed on screen forever. `None` is an instruction to clear.
        """
        state = build_overlay_state({}, [], None)
        assert "draft" in state
        assert state["draft"] is None


# ═══════════════════════════════════════════════════════════════════════
# (k) _is_voyager_feed_url — real URLs captured from a live 2026 feed
# ═══════════════════════════════════════════════════════════════════════

class TestVoyagerFeedUrlFilter:
    """The naive filter accepted static JS and every nav call; these are the
    actual URLs from a diagnostic run that exposed it."""

    NOT_FEED = [
        "https://platform.linkedin.com/litms/allowlist/voyager-web-feed",
        "https://platform.linkedin.com/litms/utag/voyager-web-feed/utag.js?cb=1786811400000",
        "https://www.linkedin.com/voyager/api/graphql?includeWebMetadata=true&variables=()"
        "&queryId=voyagerFeedDashGlobalNavs.5e79c576bb4203",
        "https://www.linkedin.com/voyager/api/graphql?includeWebMetadata=true"
        "&queryId=voyagerFeedDashThirdPartyIdSyncs.e9d3044f7ad311ff3595",
        "https://www.linkedin.com/voyager/api/voyagerMessagingGraphQL/graphql"
        "?queryId=messengerConversations.0d5e6781bbee71c3",
        "https://www.linkedin.com/voyager/api/voyagerIdentityDashNotificationCards",
        "https://www.linkedin.com/voyager/api/voyagerSegmentsDashChameleonConfig",
        "https://www.linkedin.com/voyager/api/me",
    ]
    IS_FEED = [
        "https://www.linkedin.com/voyager/api/graphql?includeWebMetadata=true"
        "&variables=(count:10,start:0)&queryId=voyagerFeedDashMainFeed.abc123",
        "https://www.linkedin.com/voyager/api/feed/updatesV2?count=20",
    ]

    @pytest.mark.parametrize("url", NOT_FEED)
    def test_rejects_non_feed(self, url):
        assert not _is_voyager_feed_url(url), f"must reject {url}"

    @pytest.mark.parametrize("url", IS_FEED)
    def test_accepts_real_feed(self, url):
        assert _is_voyager_feed_url(url), f"must accept {url}"

    def test_still_excludes_comments(self):
        assert not _is_voyager_feed_url(
            "https://www.linkedin.com/voyager/api/graphql"
            "?queryId=voyagerFeedDashMainFeedComments.x"
        )


# ═══════════════════════════════════════════════════════════════════════
# (l) post_from_material — LinkedIn's hashed-class frontend
#
# Classes are build-hashed (_4f351207…), so extraction keys off semantics:
# urns in componentkey/id attributes, /in/<slug> links, aria-label counts.
# This material is shaped from a real captured card.
# ═══════════════════════════════════════════════════════════════════════

MATERIAL = {
    "urn": "urn:li:activity:7494007324412645376",
    "height": 340,
    "role": "listitem",
    "lines": [
        "Mitchell Hashimoto",
        "Mitchell Hashimoto",
        "Co-founder of Superlogical. Prev: Co-founder of HashiCorp.",
        "19h",
        "•",
        "Ghostty 1.2 is out today and I could not be happier. #terminal #opensource",
        "298",
        "15 comments",
    ],
    "profiles": [{"slug": "mitchellh", "text": "Mitchell Hashimoto"}],
    "labels": ["298 reactions", "15 comments", "Mitchell Hashimoto is a 2nd degree connection"],
}


class TestPostFromMaterial:

    def test_identity_fields(self):
        p = LiveLinkedInSurface.post_from_material(MATERIAL)
        assert p.id == "urn:li:activity:7494007324412645376"
        assert p.author == "Mitchell Hashimoto"
        assert p.author_id == "mitchellh"
        assert p.degree == "2nd"

    def test_headline_skips_duplicate_author_and_age(self):
        p = LiveLinkedInSurface.post_from_material(MATERIAL)
        assert p.headline.startswith("Co-founder of Superlogical")

    def test_body_is_the_post_not_the_headline(self):
        p = LiveLinkedInSurface.post_from_material(MATERIAL)
        assert "Ghostty 1.2" in p.text
        assert p.hashtags == ("#terminal", "#opensource")

    def test_counts_come_from_aria_labels(self):
        p = LiveLinkedInSurface.post_from_material(MATERIAL)
        assert p.reactions == 298
        assert p.comments == 15

    def test_age_parsed_from_stamp(self):
        p = LiveLinkedInSurface.post_from_material(MATERIAL)
        age_h = (datetime.now(timezone.utc) - p.posted_at).total_seconds() / 3600
        assert 18.9 < age_h < 19.1

    def test_empty_material_returns_none(self):
        assert LiveLinkedInSurface.post_from_material({}) is None
        assert LiveLinkedInSurface.post_from_material({"lines": ["x"]}) is None

    def test_missing_fields_degrade_not_crash(self):
        p = LiveLinkedInSurface.post_from_material(
            {"urn": "urn:li:activity:1", "lines": [], "profiles": [], "labels": []}
        )
        assert p.author == "Unknown" and p.reactions == 0 and p.degree == "3rd"

    @pytest.mark.parametrize("stamp,hours", [
        ("19h", 19), ("2d", 48), ("45m", 0.75), ("1w", 168), ("3 hours ago", 3),
    ])
    def test_age_stamp_variants(self, stamp, hours):
        p = LiveLinkedInSurface.post_from_material(
            {"urn": "urn:li:activity:1", "lines": ["A", stamp, "body text here"],
             "profiles": [], "labels": []}
        )
        got = (datetime.now(timezone.utc) - p.posted_at).total_seconds() / 3600
        assert abs(got - hours) < 0.05

    def test_notification_payload_is_not_parsed_as_posts(self):
        """The notifications response has the same {data:{*elements}} shape and
        produced 10 phantom posts before the urn guard."""
        notif = {
            "data": {"*elements": ["urn:li:fsd_card:1", "urn:li:fsd_card:2"]},
            "included": [
                {"entityUrn": "urn:li:fsd_card:1", "$type": "com.linkedin.voyager.dash.notifications.Card"},
                {"entityUrn": "urn:li:fsd_card:2", "$type": "com.linkedin.voyager.dash.notifications.Card"},
            ],
        }
        assert parse_voyager_feed(notif) == []
