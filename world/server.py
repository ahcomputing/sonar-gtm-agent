"""FastAPI server for the simulated world.

Five handlers, four endpoints (reset+advance share the same path shape
per WORLD.md §3).  The world is **sealed**: no HTTP response body
contains any string from ``truth.TRUTH_KEYS``.

Endpoints
---------
POST /world/reset      {"seed"}          → {"t", "posts": 0}
GET  /world/feed       ?limit=20         → {"t", "posts": [Post]}
POST /world/comment    {"post_id","text","tactic"} → {"ref_id","sent_at"}
POST /world/observe    {"ref_ids"}       → {"observations": [Observation]}
POST /world/advance    {"hours"}         → {"t", "resolved"}
"""

from __future__ import annotations

import math
import random
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import FastAPI, Query
from pydantic import BaseModel

from world.clock import Clock
from world.corpus import CORPUS, make_persona
from world.truth import (
    F_TACTIC,
    clamp,
    p_reply as _p_reply_fn,
)

# ── Pydantic response models ──────────────────────────────────────────


class PostOut(BaseModel):
    """Shape matches ``agent/surfaces/base.Post`` exactly."""

    id: str
    author: str
    author_id: str
    headline: str
    text: str
    posted_at: str  # ISO 8601
    degree: str
    seniority: str
    mood: str
    hashtags: list[str]
    reactions: int
    comments: int


class ObservationOut(BaseModel):
    ref_id: str
    observed_at: str  # ISO 8601
    replies: int
    poster_replied: bool
    reactions: int
    resolved: bool


class ResetResponse(BaseModel):
    t: str
    posts: int


class FeedResponse(BaseModel):
    t: str
    posts: list[PostOut]


class CommentResponse(BaseModel):
    ref_id: str
    sent_at: str


class ObserveResponse(BaseModel):
    observations: list[ObservationOut]


class AdvanceResponse(BaseModel):
    t: str
    resolved: int


# ── World state (module-level, reset on /world/reset) ──────────────────


class _PendingComment:
    """A comment whose outcome has been sampled but not yet observed."""

    __slots__ = (
        "ref_id",
        "post_id",
        "sent_at",
        "resolve_at",
        "replies",
        "poster_replied",
        "reactions",
        "resolved",
    )

    def __init__(
        self,
        ref_id: str,
        post_id: str,
        sent_at: datetime,
        resolve_at: datetime,
        replies: int,
        poster_replied: bool,
        reactions: int,
    ) -> None:
        self.ref_id = ref_id
        self.post_id = post_id
        self.sent_at = sent_at
        self.resolve_at = resolve_at
        self.replies = replies
        self.poster_replied = poster_replied
        self.reactions = reactions
        self.resolved = False


class _WorldState:
    __slots__ = (
        "clock", "world_rng", "persona_rng", "posts",
        "pending", "base_time", "corpus_idx", "post_counter", "drift",
    )

    def __init__(self, seed: int) -> None:
        self.clock = Clock(seed)
        self.world_rng = random.Random(seed)
        self.persona_rng = random.Random(seed + 1000)
        self.posts: list[dict[str, Any]] = []
        self.pending: list[_PendingComment] = []
        self.base_time = self.clock.now
        self.corpus_idx: int = 0   # tracks without-replacement position in CORPUS
        self.post_counter: int = 0  # monotonic post id counter
        self.drift: bool = False    # WORLD.md §10: fresh window narrows 90m -> 45m


_state: _WorldState | None = None


def _get_state() -> _WorldState:
    if _state is None:
        raise RuntimeError("World not initialised — call POST /world/reset first.")
    return _state


# ── Poisson sampler (Knuth's algorithm, no numpy) ─────────────────────


def _poisson(rng: random.Random, lam: float) -> int:
    """Draw from Poisson(*lam*) using Knuth's algorithm."""
    if lam <= 0:
        return 0
    L = math.exp(-lam)
    k = 0
    p = 1.0
    while p > L:
        k += 1
        p *= rng.random()
    return k - 1


# ── Bucket helpers ─────────────────────────────────────────────────────


def _post_age_bucket(posted_at: datetime, sent_at: datetime,
                     drift: bool = False) -> str:
    """Map the age of a post at comment time to a vocab label.

    WORLD.md §10 (optional drift): when active, the fresh window narrows from
    90 to 45 minutes — comments on posts 45-90 minutes old are no longer
    "fresh" and the agent must re-learn the tighter window.
    """
    delta_minutes = (sent_at - posted_at).total_seconds() / 60.0
    fresh_limit = 45.0 if drift else 90.0
    if delta_minutes < fresh_limit:
        return "lt_90m"
    elif delta_minutes <= 360:
        return "90m_to_6h"
    else:
        return "gt_6h"


def _length_bucket(text: str) -> str:
    """Derive the length-bucket label from comment text."""
    # Count sentences by splitting on . ! ?
    count = 0
    for ch in text:
        if ch in ".!?":
            count += 1
    if count == 0:
        count = 1
    if count <= 3:
        return "le_3_sent"
    elif count <= 5:
        return "4_to_5_sent"
    else:
        return "gt_5_sent"


# ── Post generation ────────────────────────────────────────────────────

_HASHTAG_POOL = [
    "#saas", "#b2b", "#startups", "#founders", "#sales",
    "#marketing", "#product", "#engineering", "#data", "#growth",
    "#retention", "#pipeline", "#gogtm", "#revops", "#leadership",
    "#hiring", "#culture", "#automation", "#ai", "#devtools",
]


def _generate_posts(
    rng: random.Random,
    persona_rng: random.Random,
    base_time: datetime,
    hours: float,
    start_idx: int,
    start_counter: int,
) -> tuple[list[dict[str, Any]], int, int]:
    """Generate posts arriving over *hours* of virtual time.

    Posts arrive on a Poisson process with λ = 6/hour, drawn from
    ``corpus.CORPUS`` without replacement until exhausted, then with
    replacement under fresh personas.

    Parameters
    ----------
    rng : random.Random
        The world-scoped RNG (already seeded).
    persona_rng : random.Random
        RNG for persona generation (seed + 1000).
    base_time : datetime
        The virtual time t0 from which elapsed hours are measured.
    hours : float
        Duration of the arrival window.
    start_idx : int
        Index into CORPUS for without-replacement drawing.
    start_counter : int
        Starting value for the monotonic post id counter.

    Returns
    -------
    tuple[list[dict[str, Any]], int, int]
        (posts, new_corpus_idx, new_post_counter).
    """
    posts: list[dict[str, Any]] = []
    corpus_pos = start_idx
    elapsed = 0.0
    lam = 6.0
    post_counter = start_counter

    while True:
        # Exponential inter-arrival time
        u = 1.0 - rng.random()  # (0, 1] — avoids log(0)
        gap = -math.log(u) / lam
        elapsed += gap
        if elapsed >= hours:
            break

        arrival_time = base_time + timedelta(hours=elapsed)

        # Draw from corpus: without replacement then with replacement
        if corpus_pos < len(CORPUS):
            entry = CORPUS[corpus_pos]
            corpus_pos += 1
        else:
            entry = CORPUS[rng.randint(0, len(CORPUS) - 1)]

        # Fresh persona (seniority independent of mood — key decoy property)
        persona = make_persona(persona_rng)

        # Hashtags: deterministic count from persona
        n_tags = persona["hashtag_count"]
        hashtags: list[str] = []
        if n_tags > 0:
            pool = list(_HASHTAG_POOL)
            for _ in range(min(n_tags, len(pool))):
                idx = persona_rng.randint(0, len(pool) - 1)
                hashtags.append(pool.pop(idx))

        # Engagement counts (modest, deterministic)
        reactions_count = persona_rng.randint(0, 30)
        comments_count = persona_rng.randint(0, 8)

        post_counter += 1
        post_id = f"post-{post_counter:04d}"
        author_id = f"author-{post_counter:04d}"

        posts.append({
            "id": post_id,
            "author": persona["name"],
            "author_id": author_id,
            "headline": f"{persona['seniority'].upper()} at Acme Corp",
            "text": entry["text"],
            "posted_at": arrival_time,
            "degree": persona["degree"],
            "seniority": persona["seniority"],
            "mood": entry["mood"],
            "hashtags": tuple(hashtags),
            "reactions": reactions_count,
            "comments": comments_count,
        })

    return posts, corpus_pos, post_counter


# ── FastAPI app ────────────────────────────────────────────────────────

app = FastAPI(title="Sonar World", version="0.1.0")


def _iso(dt: datetime) -> str:
    """ISO 8601 format truncated to whole seconds.

    Microsecond-precision timestamps leak substrings like ``0.6`` or ``0.12``
    that collide with ``truth.TRUTH_KEYS``.  Truncating to seconds keeps
    timestamps unambiguous and seal-safe.
    """
    return dt.replace(microsecond=0).isoformat()


@app.post("/world/reset", response_model=ResetResponse)
def reset(body: dict[str, Any]) -> ResetResponse:
    """Reset the world with a new seed.  All state is wiped."""
    global _state
    seed = int(body["seed"])
    _state = _WorldState(seed)
    return ResetResponse(
        t=_iso(_state.clock.now),
        posts=0,
    )


@app.get("/world/feed", response_model=FeedResponse)
def feed(limit: int = Query(default=20, ge=1)) -> FeedResponse:
    """Return the most recent posts up to *limit*.

    Posts are returned newest-first (reverse chronological).
    """
    st = _get_state()
    # Only posts whose posted_at <= now
    available = [p for p in st.posts if p["posted_at"] <= st.clock.now]
    # Newest first
    available.sort(key=lambda p: p["posted_at"], reverse=True)
    top = available[:limit]

    post_outs: list[PostOut] = []
    for p in top:
        post_outs.append(PostOut(
            id=p["id"],
            author=p["author"],
            author_id=p["author_id"],
            headline=p["headline"],
            text=p["text"],
            posted_at=_iso(p["posted_at"]),
            degree=p["degree"],
            seniority=p["seniority"],
            mood=p["mood"],
            hashtags=list(p["hashtags"]),
            reactions=p["reactions"],
            comments=p["comments"],
        ))
    return FeedResponse(t=_iso(st.clock.now), posts=post_outs)


@app.post("/world/comment", response_model=CommentResponse)
def comment(body: dict[str, Any]) -> CommentResponse:
    """Record a comment and sample its outcome immediately.

    Returns only the ref_id and sent_at — exactly as a real surface
    would.  The outcome is scheduled for a latency-determined future
    time and will surface via /world/observe once resolved.
    """
    st = _get_state()
    post_id: str = body["post_id"]
    text: str = body["text"]
    tactic: str = body["tactic"]
    # Normalize unknown tactics to "insight" — comment never rejects
    if tactic not in F_TACTIC:
        tactic = "insight"
    sent_at = st.clock.now

    # Find the post
    post: dict[str, Any] | None = None
    for p in st.posts:
        if p["id"] == post_id:
            post = p
            break
    if post is None:
        # Comment on a non-existent post — never rejects, just records
        post = {
            "id": post_id,
            "author": "Unknown",
            "author_id": "unknown",
            "headline": "Unknown",
            "text": "",
            "posted_at": sent_at,
            "degree": "2nd",
            "seniority": "ic",
            "mood": "asking",
            "hashtags": (),
            "reactions": 0,
            "comments": 0,
        }

    # Derive axes from context
    post_age = _post_age_bucket(post["posted_at"], sent_at, st.drift)
    length = _length_bucket(text)
    degree = post["degree"]
    mood = post["mood"]

    # Compute reply probability (the hidden ground truth)
    prob = _p_reply_fn(mood, post_age, tactic, length, degree)

    # ── Sample outcome NOW (hidden from the agent) ────────────────────
    rng = st.world_rng
    if rng.random() >= prob:
        replies = 0
        poster_replied = False
    else:
        replies = 1 + _poisson(rng, 0.6)
        # poster_replied scales with tactic quality
        poster_replied = rng.random() < 0.35 * (F_TACTIC[tactic] / 1.9)
    reactions = _poisson(rng, 1.2 * prob * 10)

    # Latency: lognormal, median ~90 min, range [5, 480] min
    latency_minutes = clamp(
        rng.lognormvariate(math.log(90), 0.8),
        5.0,
        480.0,
    )
    resolve_at = sent_at + timedelta(minutes=latency_minutes)

    ref_id = f"ref-{len(st.pending) + 1:06d}"
    st.pending.append(_PendingComment(
        ref_id=ref_id,
        post_id=post_id,
        sent_at=sent_at,
        resolve_at=resolve_at,
        replies=replies,
        poster_replied=poster_replied,
        reactions=reactions,
    ))

    return CommentResponse(
        ref_id=ref_id,
        sent_at=_iso(sent_at),
    )


@app.post("/world/observe", response_model=ObserveResponse)
def observe(body: dict[str, Any]) -> ObserveResponse:
    """Observe the outcomes of previously submitted comments.

    Before the resolve time the observation returns ``resolved: False``
    with zeroed counters.  The agent must come back later — this is
    what makes the follow-up mechanic load-bearing.
    """
    st = _get_state()
    ref_ids: list[str] = body["ref_ids"]
    now = st.clock.now

    # Index pending comments by ref_id
    pending_by_ref: dict[str, _PendingComment] = {}
    for pc in st.pending:
        pending_by_ref[pc.ref_id] = pc

    observations: list[ObservationOut] = []
    for rid in ref_ids:
        pc = pending_by_ref.get(rid)
        if pc is None:
            # Unknown ref — return a resolved-false stub
            observations.append(ObservationOut(
                ref_id=rid,
                observed_at=_iso(now),
                replies=0,
                poster_replied=False,
                reactions=0,
                resolved=False,
            ))
            continue

        if now >= pc.resolve_at:
            # Latency has elapsed — reveal the outcome
            # NOTE: synthetic reply text is not in the Observation contract
            # and is skipped (see WORLD.md §6 — only generated under --fast
            # with the LLM, not in the base sim).
            observations.append(ObservationOut(
                ref_id=pc.ref_id,
                observed_at=_iso(now),
                replies=pc.replies,
                poster_replied=pc.poster_replied,
                reactions=pc.reactions,
                resolved=True,
            ))
        else:
            # Too early — resolved=False, counters zeroed
            observations.append(ObservationOut(
                ref_id=pc.ref_id,
                observed_at=_iso(now),
                replies=0,
                poster_replied=False,
                reactions=0,
                resolved=False,
            ))

    return ObserveResponse(observations=observations)


@app.post("/world/advance", response_model=AdvanceResponse)
def advance(body: dict[str, Any]) -> AdvanceResponse:
    """Advance the virtual clock.

    Three things happen, in order:
    1. Generate posts that arrive in the elapsed window.
    2. Resolve pending outcomes whose latency has elapsed.
    3. Return the new time and the count of newly resolved comments.
    """
    st = _get_state()
    hours: float = float(body["hours"])
    if hours < 0:
        hours = 0.0
    if body.get("drift") and not st.drift:
        st.drift = True

    # 1. Generate new posts in the elapsed window
    new_posts, new_corpus_idx, new_counter = _generate_posts(
        rng=st.world_rng,
        persona_rng=st.persona_rng,
        base_time=st.clock.now,
        hours=hours,
        start_idx=st.corpus_idx,
        start_counter=st.post_counter,
    )
    st.posts.extend(new_posts)
    st.corpus_idx = new_corpus_idx
    st.post_counter = new_counter

    # 2. Advance the clock
    st.clock.advance(hours)

    # 3. Resolve pending outcomes whose latency has elapsed
    newly_resolved = 0
    for pc in st.pending:
        if not pc.resolved and st.clock.now >= pc.resolve_at:
            pc.resolved = True
            newly_resolved += 1

    return AdvanceResponse(
        t=_iso(st.clock.now),
        resolved=newly_resolved,
    )
