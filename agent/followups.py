"""Follow-up queue — the agent's return visits.

Implements spec.md §4 step 5 and §4's tick pseudocode: schedule a return
visit after sending, reschedule with exponential backoff when the
observation is not yet resolved, and close after the final backoff step.

A comment with zero replies after 72 h is a resolved failure — not a missing
datapoint.  The caller (core.py) records it before calling ``close``.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent.surfaces.base import CommentRef, Draft

__all__ = ["FollowUps", "FOLLOWUP_BACKOFF"]

# PLAYBOOK.md §4 + spec.md §4: after the third check the ref is closed.
FOLLOWUP_BACKOFF = [
    timedelta(hours=2),
    timedelta(hours=24),
    timedelta(hours=72),
]


def _utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso(dt: datetime) -> str:
    return _utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(s: str) -> datetime:
    """Parse an ISO 8601 string, handling both 'Z' and '+00:00' suffixes."""
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1]
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _ref_to_dict(ref: CommentRef) -> dict:
    """Serialize a CommentRef (and its nested Draft) to a JSON-safe dict."""
    return {
        "id": ref.id,
        "post_id": ref.post_id,
        "sent_at": _iso(ref.sent_at),
        "draft": {
            "post_id": ref.draft.post_id,
            "text": ref.draft.text,
            "tactic": ref.draft.tactic,
            "objective": ref.draft.objective,
            "rationale": ref.draft.rationale,
            "playbook_version": ref.draft.playbook_version,
            "axes_used": dict(ref.draft.axes_used),
        },
        "final_text": ref.final_text,
    }


def _ref_from_dict(d: dict) -> CommentRef:
    """Reconstruct a CommentRef from its serialized dict."""
    dd = d["draft"]
    draft = Draft(
        post_id=dd["post_id"],
        text=dd["text"],
        tactic=dd["tactic"],
        objective=dd["objective"],
        rationale=dd["rationale"],
        playbook_version=dd["playbook_version"],
        axes_used=dict(dd["axes_used"]),
    )
    return CommentRef(
        id=d["id"],
        post_id=d["post_id"],
        sent_at=_parse_iso(d["sent_at"]),
        draft=draft,
        final_text=d["final_text"],
    )


class FollowUps:
    """Persistent follow-up queue with exponential backoff.

    State is persisted to ``state/follow_ups.json`` (atomic temp+os.replace).
    Each tracked comment ref has a ``backoff_index`` that advances through
    ``FOLLOWUP_BACKOFF`` on each reschedule.  Past the last step, the ref is
    closed (returns False from ``reschedule``) — the caller records the
    final zero-reply outcome before closing.
    """

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._state: dict[str, dict] = {}  # ref_id → entry
        self._load()

    # -- persistence -------------------------------------------------------

    def _load(self) -> None:
        if self._path.exists():
            with open(self._path, encoding="utf-8") as f:
                data = json.load(f)
            self._state = {k: v for k, v in data.items()}

    def save(self) -> None:
        """Atomic write: temp file in same dir, then os.replace."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name("." + self._path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._state, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, self._path)

    # -- query -------------------------------------------------------------

    def due(self, now: datetime) -> list[CommentRef]:
        """Return refs whose ``due_at`` has passed, sorted by due time ascending."""
        now = _utc(now)
        due_items = []
        for entry in self._state.values():
            due_at = _parse_iso(entry["due_at"])
            if due_at <= now:
                due_items.append((due_at, entry))
        due_items.sort(key=lambda x: x[0])
        return [_ref_from_dict(e["ref"]) for _, e in due_items]

    # -- mutation ----------------------------------------------------------

    def schedule(self, ref: CommentRef, due_at: datetime) -> None:
        """Schedule a return visit for *ref* at *due_at*."""
        self._state[ref.id] = {
            "ref": _ref_to_dict(ref),
            "due_at": _iso(due_at),
            "backoff_index": 0,
        }
        self.save()

    def close(self, ref_id: str) -> None:
        """Remove a ref from the queue (observation resolved)."""
        self._state.pop(ref_id, None)
        self.save()

    def reschedule(self, ref_id: str) -> bool:
        """Advance to the next backoff step.

        Returns True if rescheduled, False if past the last step (the ref is
        closed instead).  The caller records the zero-reply failure before
        calling this when the result is False.
        """
        entry = self._state.get(ref_id)
        if entry is None:
            return False
        idx = entry["backoff_index"] + 1
        if idx >= len(FOLLOWUP_BACKOFF):
            # Past the last step — close it.
            self.close(ref_id)
            return False
        entry["backoff_index"] = idx
        old_due = _parse_iso(entry["due_at"])
        entry["due_at"] = _iso(old_due + FOLLOWUP_BACKOFF[idx])
        self.save()
        return True
