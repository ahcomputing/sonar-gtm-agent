"""Guardrails — cooldowns, caps, kill switch, allowlist.

Implements spec.md §6: the user-owned guardrail block from the playbook.
Every outbound path is structurally blocked — ``check_outbound`` always
returns False while the allowlist is empty, and ``require_human_send`` is
True by construction (there is no send code path).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from agent.playbook import Playbook

__all__ = ["Guardrails"]


class Guardrails:
    """Per-tick guardrail checks against the playbook's guardrails block.

    Parameters
    ----------
    playbook : Playbook
        Source of guardrail settings (``playbook.guardrails``).
    activity : Activity
        The activity trail, used to look up recent sent author ids for
        the cooldown filter.
    """

    def __init__(self, playbook: Playbook, activity: "Activity") -> None:
        self._playbook = playbook
        self._activity = activity
        self._proposals_this_session = 0

    # -- kill switch --------------------------------------------------------

    def paused(self) -> bool:
        """True when the playbook's kill switch is active."""
        return self._playbook.guardrails.get("paused", False)

    # -- author cooldown ----------------------------------------------------

    def filter(self, posts: list, now: datetime) -> list:
        """Drop posts whose author is in cooldown, then cap at remaining budget.

        Author cooldown: remove any post whose ``author_id`` has a ``sent``
        activity line within ``author_cooldown_hours`` of *now*.
        Cap: return at most ``drafts_remaining()`` posts.
        """
        g = self._playbook.guardrails
        cooldown_hours = g.get("author_cooldown_hours", 72)
        window = timedelta(hours=cooldown_hours)

        recent_authors = self._activity.recent_sent_author_ids(now, window)
        filtered = [p for p in posts if p.author_id not in recent_authors]

        cap = self.drafts_remaining()
        return filtered[:cap]

    # -- session cap --------------------------------------------------------

    def drafts_remaining(self) -> int:
        """How many more proposals this session can produce."""
        g = self._playbook.guardrails
        max_drafts = g.get("max_drafts_per_session", 25)
        return max(0, max_drafts - self._proposals_this_session)

    def record_proposal(self) -> None:
        """Increment the per-session proposal counter.

        Called by core.py after each proposal is staged, so
        ``drafts_remaining`` stays accurate across ticks.
        """
        self._proposals_this_session += 1

    @property
    def proposals_made(self) -> int:
        """Proposals made this session (for the bench's drain-only tail)."""
        return self._proposals_this_session

    # -- outbound allowlist -------------------------------------------------

    def check_outbound(self, kind: str) -> bool:
        """Whether an outbound action of *kind* is permitted.

        Always returns False while ``outbound_allowlist`` is empty — which is
        the default and the intended permanent state. Any future outbound
        path must consult this method.
        """
        allowlist = self._playbook.guardrails.get("outbound_allowlist", [])
        return kind in allowlist

    # -- structural properties (documented, not enforced by this class) -----

    @property
    def require_human_send(self) -> bool:
        """True by construction — no send path exists in the codebase.

        This is a stated position, not a togglable flag. ``live.py`` has no
        send call; ``stage_comment`` types and stops. The property exists so
        code can assert it and so the README can point at the assertion.
        """
        return True
