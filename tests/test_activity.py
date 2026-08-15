"""Tests for agent/activity.py — valid JSON lines, newest-first, author query."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from agent.activity import Activity
from agent.surfaces.base import CommentRef, Draft

T0 = datetime(2026, 8, 15, 10, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# 1. Valid JSON lines
# ---------------------------------------------------------------------------

def test_log_writes_valid_json_lines(tmp_path):
    path = tmp_path / "activity.jsonl"
    act = Activity(path)
    act.log("proposed", text="Hello", post_id="p1")
    act.log("sent", text="World", post_id="p2")

    with open(path, encoding="utf-8") as f:
        lines = [json.loads(line) for line in f if line.strip()]
    assert len(lines) == 2
    assert lines[0]["kind"] == "proposed"
    assert lines[1]["kind"] == "sent"
    assert "at" in lines[0]
    assert "at" in lines[1]


def test_log_flushes_immediately(tmp_path):
    path = tmp_path / "activity.jsonl"
    act = Activity(path)
    act.log("proposed")

    # Should be readable even without explicit save.
    with open(path, encoding="utf-8") as f:
        content = f.read()
    assert "proposed" in content


# ---------------------------------------------------------------------------
# 2. Newest-first ordering
# ---------------------------------------------------------------------------

def test_items_returns_newest_first(tmp_path):
    path = tmp_path / "activity.jsonl"
    act = Activity(path)
    act.log("proposed")
    act.log("sent")
    act.log("discarded")

    items = act.items()
    assert len(items) == 3
    assert items[0]["kind"] == "discarded"
    assert items[1]["kind"] == "sent"
    assert items[2]["kind"] == "proposed"


def test_items_empty_on_fresh_file(tmp_path):
    path = tmp_path / "activity.jsonl"
    act = Activity(path)
    assert act.items() == []


# ---------------------------------------------------------------------------
# 3. Author query (recent_sent_author_ids)
# ---------------------------------------------------------------------------

def test_recent_sent_author_ids(tmp_path):
    path = tmp_path / "activity.jsonl"
    act = Activity(path)
    now = T0

    act.log("sent", author_id="a1", sent_at=(now - timedelta(hours=1)).isoformat() + "Z")
    act.log("sent", author_id="a2", sent_at=(now - timedelta(hours=50)).isoformat() + "Z")
    act.log("proposed", author_id="a3")

    # Within 72-hour window.
    recent = act.recent_sent_author_ids(now, timedelta(hours=72))
    assert "a1" in recent
    assert "a2" in recent
    assert "a3" not in recent  # "proposed" doesn't count.

    # Tighter window.
    recent = act.recent_sent_author_ids(now, timedelta(hours=2))
    assert "a1" in recent
    assert "a2" not in recent


def test_recent_sent_author_ids_outside_window(tmp_path):
    path = tmp_path / "activity.jsonl"
    act = Activity(path)
    now = T0

    act.log("sent", author_id="a1", sent_at=(now - timedelta(hours=80)).isoformat() + "Z")

    recent = act.recent_sent_author_ids(now, timedelta(hours=72))
    assert "a1" not in recent


def test_recent_sent_author_ids_uses_sent_at_field(tmp_path):
    """The method should prefer sent_at over at for the timestamp."""
    path = tmp_path / "activity.jsonl"
    act = Activity(path)
    now = T0

    # Log with a recent "at" but old "sent_at".
    record = act.log("sent", author_id="a1")
    # Manually set sent_at to an old time in the cache.
    act._cache[0]["sent_at"] = (now - timedelta(hours=100)).isoformat() + "Z"

    recent = act.recent_sent_author_ids(now, timedelta(hours=72))
    assert "a1" not in recent


# ---------------------------------------------------------------------------
# 4. Log with dataclass objects
# ---------------------------------------------------------------------------

def test_log_with_draft(tmp_path):
    path = tmp_path / "activity.jsonl"
    act = Activity(path)

    draft = Draft(
        post_id="p1",
        text="Great post!",
        tactic="insight",
        objective="Get a reply",
        rationale="Relevant topic",
        playbook_version=3,
        axes_used={"mood": "mood-mood-asking"},
    )
    record = act.log("proposed", draft)
    assert record["post_id"] == "p1"
    assert record["tactic"] == "insight"
    assert record["playbook_version"] == 3
    assert record["axes_used"] == {"mood": "mood-mood-asking"}


def test_log_with_comment_ref(tmp_path):
    path = tmp_path / "activity.jsonl"
    act = Activity(path)

    draft = Draft(
        post_id="p1",
        text="Great post!",
        tactic="insight",
        objective="Get a reply",
        rationale="Relevant topic",
        playbook_version=3,
        axes_used={"mood": "mood-mood-asking"},
    )
    ref = CommentRef(
        id="c1",
        post_id="p1",
        sent_at=T0,
        draft=draft,
        final_text="Great post!",
    )
    record = act.log("sent", ref)
    assert record["ref_id"] == "c1"
    assert record["post_id"] == "p1"
    assert record["playbook_version"] == 3


# ---------------------------------------------------------------------------
# 5. Extra fields
# ---------------------------------------------------------------------------

def test_log_extra_fields(tmp_path):
    path = tmp_path / "activity.jsonl"
    act = Activity(path)
    record = act.log("observed", replies=3, poster_replied=True)
    assert record["replies"] == 3
    assert record["poster_replied"] is True


# ---------------------------------------------------------------------------
# 6. Load from existing file
# ---------------------------------------------------------------------------

def test_load_from_existing_file(tmp_path):
    path = tmp_path / "activity.jsonl"
    # Write some lines directly.
    with open(path, "w") as f:
        f.write(json.dumps({"at": "2026-08-15T09:00:00Z", "kind": "proposed"}) + "\n")
        f.write(json.dumps({"at": "2026-08-15T10:00:00Z", "kind": "sent"}) + "\n")

    act = Activity(path)
    items = act.items()
    assert len(items) == 2
    assert items[0]["kind"] == "sent"  # newest first
    assert items[1]["kind"] == "proposed"

    # New log should append.
    act.log("discarded")
    items = act.items()
    assert len(items) == 3
    assert items[0]["kind"] == "discarded"


# ═══════════════════════════════════════════════════════════════════════
# archive() — the overlay's Clear was view-only and sprang back
# ═══════════════════════════════════════════════════════════════════════

class TestArchive:

    def test_archive_empties_the_trail(self, tmp_path):
        act = Activity(tmp_path / "activity.jsonl")
        act.log("proposed", post_id="p1", text="hello")
        act.log("sent", post_id="p1", text="hello")
        assert act.archive() == 2
        assert act.items() == []
        assert (tmp_path / "activity.jsonl").read_text() == ""

    def test_archive_preserves_the_records_on_disk(self, tmp_path):
        act = Activity(tmp_path / "activity.jsonl")
        act.log("proposed", post_id="p1", text="keep me")
        act.archive()
        archived = list(tmp_path.glob("archive-*/activity.jsonl"))
        assert len(archived) == 1
        assert "keep me" in archived[0].read_text()

    def test_reload_after_archive_is_empty(self, tmp_path):
        path = tmp_path / "activity.jsonl"
        act = Activity(path)
        act.log("proposed", post_id="p1")
        act.archive()
        assert Activity(path).items() == []

    def test_archive_on_empty_trail_is_a_noop(self, tmp_path):
        act = Activity(tmp_path / "activity.jsonl")
        assert act.archive() == 0
        assert list(tmp_path.glob("archive-*")) == []

    def test_logging_still_works_after_archive(self, tmp_path):
        act = Activity(tmp_path / "activity.jsonl")
        act.log("proposed", post_id="p1")
        act.archive()
        act.log("proposed", post_id="p2")
        assert [r["post_id"] for r in act.items()] == ["p2"]
