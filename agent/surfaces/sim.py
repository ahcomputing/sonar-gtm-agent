"""Simulated surface — HTTP client for the world server.

Implements the Surface ABC against ``world/server.py``.  Every method has a
failure path that raises ``SurfaceError`` or returns None/[] — the tick loop
must never crash on a surface failure.

The sim's "human" always sends as-drafted (``confirm_sent`` returns a
``CommentRef`` with ``final_text == draft.text``).  ``stage_comment`` is a
no-op store — it never sends HTTP.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

import requests

from agent.surfaces.base import (
    CommentRef,
    Draft,
    Observation,
    Post,
    Surface,
)

__all__ = ["SimulatedSurface", "SurfaceError"]


class SurfaceError(Exception):
    """Raised when the simulated surface cannot fulfil a request."""


def _ensure_utc(dt: datetime) -> datetime:
    """Return a UTC-aware datetime."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_iso(s: str) -> datetime:
    """Parse ISO 8601 string to a UTC-aware datetime.

    Handles both 'Z' and '+00:00' suffixes, as well as bare naive strings.
    """
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    return _ensure_utc(dt)


def _post_from_json(d: dict) -> Post:
    """Map a world-feed JSON dict to the frozen Post dataclass."""
    return Post(
        id=d["id"],
        author=d["author"],
        author_id=d["author_id"],
        headline=d["headline"],
        text=d["text"],
        posted_at=_parse_iso(d["posted_at"]),
        degree=d["degree"],
        seniority=d["seniority"],
        mood=d["mood"],
        hashtags=tuple(d.get("hashtags", [])),
        reactions=int(d.get("reactions", 0)),
        comments=int(d.get("comments", 0)),
    )


def _observation_from_json(d: dict) -> Observation:
    """Map a world-observe JSON dict to the frozen Observation dataclass."""
    return Observation(
        ref_id=d["ref_id"],
        observed_at=_parse_iso(d["observed_at"]),
        replies=int(d.get("replies", 0)),
        poster_replied=bool(d.get("poster_replied", False)),
        reactions=int(d.get("reactions", 0)),
        resolved=bool(d.get("resolved", False)),
    )


class SimulatedSurface(Surface):
    """HTTP client for the world server, implementing the Surface interface.

    Parameters
    ----------
    base_url : str
        Root URL of the world server (default ``http://127.0.0.1:8765``).
    timeout : float
        Default HTTP timeout in seconds for all requests.
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8765",
        timeout: float = 5.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._session = requests.Session()
        # Pending staged comments: post_id → text (never sent over HTTP)
        self._pending: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Surface.now()
    # ------------------------------------------------------------------

    def now(self) -> datetime:
        """Current virtual time by querying the world feed.

        Uses ``GET /world/feed?limit=1`` and parses the ``t`` field.
        Raises ``SurfaceError`` on any HTTP failure.
        """
        try:
            resp = self._session.get(
                f"{self._base_url}/world/feed",
                params={"limit": 1},
                timeout=self._timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            return _parse_iso(data["t"])
        except Exception as exc:
            raise SurfaceError(f"now() failed: {exc}") from exc

    # ------------------------------------------------------------------
    # Surface.list_opportunities()
    # ------------------------------------------------------------------

    def list_opportunities(self, limit: int) -> list[Post]:
        """Fetch up to *limit* posts from the world feed.

        Returns an empty list on HTTP failure (degrades gracefully).
        """
        try:
            resp = self._session.get(
                f"{self._base_url}/world/feed",
                params={"limit": limit},
                timeout=self._timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            return [_post_from_json(p) for p in data.get("posts", [])]
        except Exception:
            return []

    # ------------------------------------------------------------------
    # Surface.stage_comment()
    # ------------------------------------------------------------------

    def stage_comment(self, post_id: str, text: str) -> Draft:
        """Store the pending text locally — **no HTTP send**.

        Returns a minimal Draft placeholder (the real draft is created by
        the caller before staging).  The stored text is consumed by
        ``confirm_sent``.
        """
        self._pending[post_id] = text
        return Draft(
            post_id=post_id,
            text=text,
            tactic="",
            objective="",
            rationale="",
            playbook_version=0,
            axes_used={},
        )

    # ------------------------------------------------------------------
    # Surface.confirm_sent()
    # ------------------------------------------------------------------

    def confirm_sent(self, draft: Draft, timeout_s: float) -> CommentRef | None:
        """Simulate the human pressing send.

        The sim's "human" always sends as-drafted: POST to
        ``/world/comment`` with the draft's post_id, text, and tactic.
        Returns a ``CommentRef`` with ``final_text == draft.text`` on
        success, or ``None`` on HTTP error.

        ``timeout_s`` is an upper bound only — we sleep at most 50 ms
        to simulate human reaction time.
        """
        time.sleep(min(timeout_s, 0.05))
        try:
            resp = self._session.post(
                f"{self._base_url}/world/comment",
                json={
                    "post_id": draft.post_id,
                    "text": draft.text,
                    "tactic": draft.tactic,
                },
                timeout=self._timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            return CommentRef(
                id=data["ref_id"],
                post_id=draft.post_id,
                sent_at=_parse_iso(data["sent_at"]),
                draft=draft,
                final_text=draft.text,
            )
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Surface.observe()
    # ------------------------------------------------------------------

    def observe(self, refs: list[CommentRef]) -> list[Observation]:
        """Observe the outcomes of previously submitted comments.

        POSTs to ``/world/observe`` with the ref ids.  Returns one
        ``Observation`` per input ref (order preserved).  On HTTP error
        returns an empty list.
        """
        if not refs:
            return []
        try:
            resp = self._session.post(
                f"{self._base_url}/world/observe",
                json={"ref_ids": [r.id for r in refs]},
                timeout=self._timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            return [_observation_from_json(o) for o in data.get("observations", [])]
        except Exception:
            return []

    # ------------------------------------------------------------------
    # Sim-only methods (not on the ABC)
    # ------------------------------------------------------------------

    def reset(self, seed: int) -> None:
        """Reset the world with a new seed.  All state is wiped.

        Raises ``SurfaceError`` on HTTP failure.
        """
        try:
            resp = self._session.post(
                f"{self._base_url}/world/reset",
                json={"seed": seed},
                timeout=self._timeout,
            )
            resp.raise_for_status()
        except Exception as exc:
            raise SurfaceError(f"reset({seed}) failed: {exc}") from exc

    def advance(self, hours: float, drift: bool = False) -> dict:
        """Advance the virtual clock by *hours*.

        Returns the JSON response dict ``{"t": "...", "resolved": N}``.
        ``drift`` (WORLD.md §10) narrows the fresh window from 90 to 45
        minutes — the world records it and the agent must re-learn.
        Raises ``SurfaceError`` on HTTP failure.
        """
        try:
            body: dict = {"hours": hours}
            if drift:
                body["drift"] = True
            resp = self._session.post(
                f"{self._base_url}/world/advance",
                json=body,
                timeout=self._timeout,
            )
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            raise SurfaceError(f"advance({hours}) failed: {exc}") from exc
