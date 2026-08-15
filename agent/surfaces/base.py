"""The Surface interface and the four data contracts.

This is the shared language between the agent core and every surface (live or
simulated). The world implements the same shapes over HTTP; only
``surface.now()`` differs between wall-clock (live) and virtual (sim) time.

These dataclasses are frozen so a draft/observation can never be mutated in
place after it is handed across a boundary — the activity trail depends on
recording what was actually proposed, not what a later stage decided to
remember.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime

__all__ = ["Post", "Draft", "CommentRef", "Observation", "Surface"]


@dataclass(frozen=True)
class Post:
    id: str                 # stable per surface; Voyager URN when live
    author: str             # display name (live) or persona id (sim)
    author_id: str          # for the per-author cooldown
    headline: str
    text: str
    posted_at: datetime     # surface time
    degree: str             # "1st" | "2nd" | "3rd"
    seniority: str          # "cto" | "vp" | "head" | "ic"
    mood: str               # "venting" | "asking" | "announcement" | "celebrating"
    hashtags: tuple[str, ...]
    reactions: int
    comments: int


@dataclass(frozen=True)
class Draft:
    post_id: str
    text: str
    tactic: str             # see PLAYBOOK vocabulary
    objective: str          # what this is trying to CAUSE, one line
    rationale: str          # why this person, why now, why this ask
    playbook_version: int
    axes_used: dict         # {"segment": "seg-...", "timing": "tim-...", ...}


@dataclass(frozen=True)
class CommentRef:
    id: str                 # comment URN (live) or sim id
    post_id: str
    sent_at: datetime
    draft: Draft            # what was proposed
    final_text: str         # what the human actually sent — may differ


@dataclass(frozen=True)
class Observation:
    ref_id: str
    observed_at: datetime
    replies: int
    poster_replied: bool
    reactions: int
    resolved: bool          # False = too early, check again later


class Surface(ABC):
    """The one interface the agent core talks to.

    ``stage_comment`` never sends. Live, it types into LinkedIn's real comment
    box and stops; sim, it holds the text pending. ``confirm_sent`` observes the
    human's actual send (or times out), and ``observe`` reads outcomes back.
    """

    @abstractmethod
    def now(self) -> datetime: ...

    @abstractmethod
    def list_opportunities(self, limit: int) -> list[Post]: ...

    @abstractmethod
    def stage_comment(self, post_id: str, text: str) -> Draft: ...

    @abstractmethod
    def confirm_sent(self, draft: Draft, timeout_s: float) -> CommentRef | None: ...

    @abstractmethod
    def observe(self, refs: list[CommentRef]) -> list[Observation]: ...
