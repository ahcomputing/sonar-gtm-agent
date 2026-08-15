"""Activity trail — append-only audit log.

Implements spec.md §6: every proposal, edit, send, discard, observation,
and promotion is recorded as a JSON object on its own line in
``state/activity.jsonl``.  The trail is the audit log the bounty asks for
and the data source for the overlay's Activity panel.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

__all__ = ["Activity"]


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


class Activity:
    """Append-only JSONL activity trail.

    Each ``log()`` call appends one JSON line and flushes.  ``items()``
    returns lines newest-first.  ``recent_sent_author_ids()`` is the
    guardrail cooldown's query surface.
    """

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._cache: list[dict] = []
        self._load()

    # -- persistence -------------------------------------------------------

    def _load(self) -> None:
        """Load existing lines into the in-memory cache (newest first)."""
        if not self._path.exists():
            return
        lines: list[dict] = []
        with open(self._path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    lines.append(json.loads(line))
        self._cache = list(reversed(lines))

    # -- write -------------------------------------------------------------

    def log(self, kind: str, obj=None, **fields) -> dict:
        """Append one activity line.

        Parameters
        ----------
        kind : str
            One of: proposed, edited, sent, discarded, observed, promotion.
        obj : optional
            A Draft, CommentRef, or Observation whose attributes are
            extracted into the record.
        **fields
            Additional keyword fields to include verbatim.

        Returns the record dict that was appended.
        """
        now = datetime.now(timezone.utc)
        record: dict = {"at": _iso(now), "kind": kind}

        # Extract common fields from known dataclass types.
        if obj is not None:
            # Draft
            if hasattr(obj, "post_id") and hasattr(obj, "tactic") and hasattr(obj, "playbook_version"):
                record["post_id"] = obj.post_id
                record["tactic"] = obj.tactic
                record["text"] = getattr(obj, "text", None)
                record["playbook_version"] = obj.playbook_version
                record["objective"] = getattr(obj, "objective", None)
                record["rationale"] = getattr(obj, "rationale", None)
                axes = getattr(obj, "axes_used", None)
                if axes is not None:
                    record["axes_used"] = dict(axes)
            # CommentRef
            if hasattr(obj, "id") and hasattr(obj, "sent_at") and hasattr(obj, "draft"):
                record["ref_id"] = obj.id
                record["post_id"] = obj.post_id
                record["sent_at"] = _iso(obj.sent_at)
                record["text"] = obj.final_text
                if hasattr(obj.draft, "axes_used"):
                    record["axes_used"] = dict(obj.draft.axes_used)
                if hasattr(obj.draft, "playbook_version"):
                    record["playbook_version"] = obj.draft.playbook_version
            # Observation
            if hasattr(obj, "ref_id") and hasattr(obj, "replies") and hasattr(obj, "observed_at"):
                record["ref_id"] = obj.ref_id
                record["replies"] = obj.replies
                record["poster_replied"] = obj.poster_replied
                record["observed_at"] = _iso(obj.observed_at)

        # Extra keyword fields.
        for k, v in fields.items():
            if k not in record:
                record[k] = v

        # Append to file + flush.
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, sort_keys=True) + "\n")
            f.flush()

        # Prepend to in-memory cache (newest first).
        self._cache.insert(0, record)
        return record

    # -- query -------------------------------------------------------------

    def items(self) -> list[dict]:
        """All activity records, newest first."""
        return list(self._cache)

    # -- archive -----------------------------------------------------------

    def archive(self) -> int:
        """Move the trail aside and start a fresh one; return records archived.

        The overlay's Clear button only ever emptied its own JavaScript array,
        so the next state push restored every row.  Clearing has to happen at
        the source to mean anything — and because this file *is* the audit
        record, it is moved rather than deleted.
        """
        count = len(self._cache)
        if self._path.exists() and count:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            dest = self._path.parent / f"archive-{stamp}"
            dest.mkdir(parents=True, exist_ok=True)
            self._path.replace(dest / self._path.name)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text("", encoding="utf-8")
        self._cache = []
        return count

    def recent_sent_author_ids(self, now: datetime, window: timedelta) -> set[str]:
        """Author ids with a ``sent`` activity within *window* of *now*.

        Used by ``Guardrails.filter`` for the per-author cooldown.
        """
        now = _utc(now)
        cutoff = now - window
        ids: set[str] = set()
        for record in self._cache:
            if record.get("kind") != "sent":
                continue
            sent_at_str = record.get("sent_at")
            if sent_at_str is None:
                # Fall back to the record's own timestamp.
                sent_at_str = record.get("at")
            if sent_at_str is None:
                continue
            sent_at = _parse_iso(sent_at_str)
            if sent_at >= cutoff:
                author_id = record.get("author_id")
                if author_id is not None:
                    ids.add(author_id)
        return ids
