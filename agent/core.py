"""The tick loop — Sonar's core agent (spec §4).

Implements the full cycle:
    guard check → drain follow-ups → score → draft → stage → confirm
    → schedule → observe outcomes → learn

Deterministic given the caller's ``rng``; no module-level random state,
no ``datetime.now()``.  Every surface call is wrapped so a failure
degrades gracefully — the tick never crashes.
"""

from __future__ import annotations

import asyncio
import random
from pathlib import Path

from agent import drafting, learning, scoring
from agent.activity import Activity
from agent.followups import FOLLOWUP_BACKOFF, FollowUps
from agent.guardrails import Guardrails
from agent.playbook import Playbook
from agent.surfaces.base import CommentRef, Draft, Observation

__all__ = ["SonarAgent"]


class SonarAgent:
    """The core agent that drives the tick loop.

    Parameters
    ----------
    surface : Surface
        The surface to operate on (live or simulated).
    playbook : Playbook
        The agent's evolving memory.
    activity : Activity
        Append-only audit trail.
    followups : FollowUps
        Persistent follow-up queue.
    guardrails : Guardrails
        Cooldowns, caps, kill switch.
    rng : random.Random, optional
        Injected RNG for deterministic selection (default ``Random(0)``).
    fast : bool
        If True, use stub drafts (no LLM).
    confirm_timeout_s : float
        Timeout for ``surface.confirm_sent``.
    playbook_path : Path | str | None
        If set, the playbook is saved here after every mutation.
    """

    def __init__(
        self,
        surface,
        playbook: Playbook,
        activity: Activity,
        followups: FollowUps,
        guardrails: Guardrails,
        *,
        rng: random.Random | None = None,
        fast: bool = False,
        confirm_timeout_s: float = 5.0,
        playbook_path: Path | str | None = None,
    ) -> None:
        self._surface = surface
        self._playbook = playbook
        self._activity = activity
        self._followups = followups
        self._guardrails = guardrails
        self._rng = rng if rng is not None else random.Random(0)
        self._fast = fast
        self._confirm_timeout_s = confirm_timeout_s
        self._playbook_path: Path | None = (
            Path(playbook_path) if playbook_path is not None else None
        )

    # -- public helpers for the caller ------------------------------------

    def set_playbook_path(self, path: Path | str) -> None:
        """Set (or change) the path where the playbook is persisted."""
        self._playbook_path = Path(path)

    # -- the tick ----------------------------------------------------------

    def tick(self, *, propose: bool = True) -> str | None:
        """Execute one tick of the agent loop.

        Returns a short status string (e.g. ``"observed 2 · proposed post-7"``)
        or ``None`` when paused or nothing happened.

        With *propose* False the tick still drains and observes follow-ups but
        picks no new post — the live CLI uses this so the agent does not stage
        drafts underneath a human who is driving with the per-card button.
        """
        surface = self._surface
        playbook = self._playbook
        activity = self._activity
        followups = self._followups

        # 0. Guard: paused check — always first.
        if self._guardrails.paused():
            return None

        observed_count = 0

        # 0b. Get current time (used throughout this tick).
        try:
            now = surface.now()
        except Exception:
            return None

        # ── 1. Drain due follow-ups ────────────────────────────────────
        try:
            due = followups.due(now)
        except Exception:
            due = []

        for f in due:
            # Observe this follow-up.
            try:
                observations = surface.observe([f])
                if not observations:
                    activity.log(
                        "status",
                        text=f"empty observation for follow-up {f.id}",
                    )
                    continue
                obs = observations[0]
            except Exception:
                activity.log(
                    "status",
                    text=f"couldn't observe follow-up {f.id}",
                )
                continue

            if obs.resolved:
                # Outcome resolved — ingest it.
                transitions = learning.ingest_outcome(playbook, obs, f.draft)
                for t in transitions:
                    activity.log("promotion", text=t)
                activity.log(
                    "observed",
                    obj=obs,
                    post_id=f.post_id,
                    ref_id=f.id,
                    replies=obs.replies,
                    tactic=f.draft.tactic,
                )
                try:
                    followups.close(f.id)
                except Exception:
                    pass
                observed_count += 1
            else:
                # Not yet resolved — reschedule.
                try:
                    rescheduled = followups.reschedule(f.id)
                except Exception:
                    rescheduled = True  # conservative: assume rescheduled

                if not rescheduled:
                    # Final backoff step exhausted — record zero-reply failure.
                    zero_obs = self._build_zero_reply_obs(f)
                    transitions = learning.ingest_outcome(
                        playbook, zero_obs, f.draft
                    )
                    for t in transitions:
                        activity.log("promotion", text=t)
                    activity.log(
                        "observed",
                        obj=zero_obs,
                        post_id=f.post_id,
                        ref_id=f.id,
                        replies=0,
                        tactic=f.draft.tactic,
                    )
                    observed_count += 1

        # Save state after drain (playbook may have been mutated).
        try:
            followups.save()
        except Exception:
            pass
        self._save_state()

        # ── 2. Find the next best action ───────────────────────────────
        if not propose:
            return self._build_status(observed_count, None)

        try:
            posts = surface.list_opportunities(limit=20)
        except Exception:
            activity.log("status", text="couldn't list opportunities")
            return self._build_status(observed_count, None)

        try:
            now = surface.now()
        except Exception:
            return self._build_status(observed_count, None)

        posts = self._guardrails.filter(posts, now)

        try:
            post, axes = scoring.pick(posts, playbook, self._rng, now)
        except Exception:
            return self._build_status(observed_count, None)

        if post is None:
            return self._build_status(observed_count, None)

        # ── 3. Compose draft ───────────────────────────────────────────
        try:
            draft = drafting.compose(
                post, playbook, axes, fast=self._fast
            )
        except Exception:
            activity.log(
                "status",
                text=f"couldn't draft for {post.id}",
            )
            return self._build_status(observed_count, None)

        # ── 4. Record proposal + log ───────────────────────────────────
        self._guardrails.record_proposal()
        activity.log(
            "proposed",
            draft_text=draft.text,
            post_id=draft.post_id,
            playbook_version=draft.playbook_version,
            axes_used=draft.axes_used,
            author=post.author,
            tactic=draft.tactic,
        )

        # ── 5. Stage comment (never sends) ─────────────────────────────
        try:
            surface.stage_comment(post.id, draft.text)
        except Exception:
            activity.log(
                "status",
                text=f"couldn't stage comment for {post.id}",
            )
            return self._build_status(observed_count, draft)

        # ── 6. Confirm send (human presses Enter) ──────────────────────
        try:
            ref = surface.confirm_sent(
                draft, timeout_s=self._confirm_timeout_s
            )
        except Exception:
            ref = None

        if ref is None:
            # User dismissed — negative evidence.
            learning.ingest_discard(playbook, draft)
            activity.log("discarded", obj=draft, author=post.author,
                         tactic=draft.tactic)
            self._save_state()
            return self._build_status(observed_count, draft)

        # ── 7. Edit channel (highest signal) ───────────────────────────
        # Only a real, human-looking edit counts.  An unparsed Voyager body
        # used to land here as raw JSON and poison the playbook.
        if (ref.final_text != draft.text
                and learning.is_prose(ref.final_text)):
            try:
                asyncio.run(
                    learning.ingest_edit(playbook, draft, ref.final_text)
                )
            except Exception:
                pass  # never raise from the edit channel
            activity.log("edited", obj=ref, author=post.author,
                         tactic=draft.tactic)

        # ── 8. Schedule follow-up ──────────────────────────────────────
        try:
            followups.schedule(ref, due_at=now + FOLLOWUP_BACKOFF[0])
        except Exception:
            pass

        activity.log("sent", obj=ref, author_id=post.author_id,
                     author=post.author, tactic=draft.tactic)

        # ── 9. Save state ──────────────────────────────────────────────
        self._save_state()

        return self._build_status(observed_count, draft)

    # -- internal helpers -------------------------------------------------

    def _save_state(self) -> None:
        """Persist playbook (if path set), followups."""
        if self._playbook_path is not None:
            try:
                self._playbook.save(self._playbook_path)
            except Exception:
                pass
        try:
            self._followups.save()
        except Exception:
            pass

    def _build_zero_reply_obs(self, ref: CommentRef) -> Observation:
        """Construct a resolved observation with zero replies for a
        final-backoff failure."""
        return Observation(
            ref_id=ref.id,
            observed_at=self._surface.now(),
            replies=0,
            poster_replied=False,
            reactions=0,
            resolved=True,
        )

    @staticmethod
    def _build_status(observed: int, draft: Draft | None) -> str | None:
        """Short human-readable status string for the tick result."""
        parts: list[str] = []
        if observed:
            parts.append(f"observed {observed}")
        if draft is not None:
            parts.append(f"proposed {draft.post_id}")
        return " · ".join(parts) if parts else None
