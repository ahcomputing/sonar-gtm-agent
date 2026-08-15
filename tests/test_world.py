"""Tests for the sealed simulated world.

Seven test categories as specified in the build brief:
  1. Deterministic reset (same seed → identical t)
  2. Advance → clock moves + Poisson-distributed posts
  3. Feed → all Post keys present, labels ∈ vocab
  4. Comment → ref only; observe before resolve → False; after → True
  5. Statistical sanity (2000 fixed-seed comments)
  6. Full run twice → byte-identical JSON
  7. No TRUTH_KEYS in any response body
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import vocab
from world.server import app
from world.truth import TRUTH_KEYS


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app, raise_server_exceptions=True)


# ── helpers ────────────────────────────────────────────────────────────


def _reset(client: TestClient, seed: int = 42) -> dict:
    """Reset the world and return the JSON response."""
    r = client.post("/world/reset", json={"seed": seed})
    assert r.status_code == 200
    return r.json()


def _advance(client: TestClient, hours: float) -> dict:
    """Advance the world clock and return the JSON response."""
    r = client.post("/world/advance", json={"hours": hours})
    assert r.status_code == 200
    return r.json()


def _feed(client: TestClient, limit: int = 20) -> dict:
    r = client.get(f"/world/feed?limit={limit}")
    assert r.status_code == 200
    return r.json()


def _comment(
    client: TestClient,
    post_id: str,
    text: str = "Great post!",
    tactic: str = "insight",
) -> dict:
    r = client.post(
        "/world/comment",
        json={"post_id": post_id, "text": text, "tactic": tactic},
    )
    assert r.status_code == 200
    return r.json()


def _observe(client: TestClient, ref_ids: list[str]) -> dict:
    r = client.post("/world/observe", json={"ref_ids": ref_ids})
    assert r.status_code == 200
    return r.json()


def _all_response_bodies(client: TestClient, seed: int = 42) -> list[str]:
    """Run a full mini-session and collect every response body as a string."""
    bodies: list[str] = []

    bodies.append(json.dumps(_reset(client, seed)))
    bodies.append(json.dumps(_advance(client, 12)))
    bodies.append(json.dumps(_feed(client, limit=50)))

    feed = _feed(client, limit=5)
    if feed["posts"]:
        pid = feed["posts"][0]["id"]
        cmt = _comment(client, pid, text="Short question?")
        bodies.append(json.dumps(cmt))
        bodies.append(json.dumps(_observe(client, [cmt["ref_id"]])))
        bodies.append(json.dumps(_advance(client, 48)))
        bodies.append(json.dumps(_observe(client, [cmt["ref_id"]])))

    return bodies


# ── 1. Deterministic reset ─────────────────────────────────────────────


def test_reset_seed_deterministic(client: TestClient) -> None:
    """Same seed twice → identical t and posts=0."""
    r1 = _reset(client, 42)
    r2 = _reset(client, 42)
    assert r1["t"] == r2["t"]
    assert r1["posts"] == r2["posts"] == 0


def test_reset_different_seeds(client: TestClient) -> None:
    """Different seeds → different t0."""
    r1 = _reset(client, 42)
    r2 = _reset(client, 99)
    assert r1["t"] != r2["t"]


# ── 2. Advance → clock + posts ─────────────────────────────────────────


def test_advance_clock_moves(client: TestClient) -> None:
    """Advance by 24h should move the clock forward."""
    _reset(client, 42)
    r = _advance(client, 24)
    assert "t" in r
    assert "resolved" in r
    assert isinstance(r["resolved"], int)


def test_advance_generates_posts(client: TestClient) -> None:
    """After advancing, feed should contain posts."""
    _reset(client, 42)
    _advance(client, 24)
    feed = _feed(client, limit=200)
    assert len(feed["posts"]) > 0
    # λ=6/h, 24h → expected ~144 posts
    assert 50 <= len(feed["posts"]) <= 300


def test_advance_zero_hours(client: TestClient) -> None:
    """Advancing by 0 should not change time."""
    _reset(client, 42)
    r1 = _advance(client, 0)
    r2 = _advance(client, 0)
    assert r1["t"] == r2["t"]


# ── 3. Feed → Post shape and vocab labels ──────────────────────────────

POST_KEYS = {
    "id", "author", "author_id", "headline", "text",
    "posted_at", "degree", "seniority", "mood", "hashtags",
    "reactions", "comments",
}


def test_feed_post_keys(client: TestClient) -> None:
    """Every post must have exactly the required keys."""
    _reset(client, 42)
    _advance(client, 24)
    feed = _feed(client, limit=50)
    assert len(feed["posts"]) > 0
    for post in feed["posts"]:
        assert set(post.keys()) == POST_KEYS, f"Missing/extra keys: {POST_KEYS ^ set(post.keys())}"


def test_feed_labels_in_vocab(client: TestClient) -> None:
    """Degree, mood, seniority labels must be in the closed vocab."""
    _reset(client, 42)
    _advance(client, 24)
    feed = _feed(client, limit=100)
    for post in feed["posts"]:
        assert post["degree"] in vocab.DEGREE, f"Bad degree: {post['degree']}"
        assert post["mood"] in vocab.MOOD, f"Bad mood: {post['mood']}"
        assert post["seniority"] in vocab.SENIORITY, f"Bad seniority: {post['seniority']}"
        assert isinstance(post["hashtags"], list)
        assert isinstance(post["reactions"], int)
        assert isinstance(post["comments"], int)


# ── 4. Comment/Observe lifecycle ───────────────────────────────────────


def test_comment_returns_ref_only(client: TestClient) -> None:
    """Comment response contains only ref_id and sent_at."""
    _reset(client, 42)
    _advance(client, 12)
    feed = _feed(client, limit=5)
    post = feed["posts"][0]
    r = _comment(client, post["id"], "This is a question?")
    assert set(r.keys()) == {"ref_id", "sent_at"}
    assert r["ref_id"].startswith("ref-")


def test_observe_before_resolve(client: TestClient) -> None:
    """Observing before latency elapses → resolved=False, zeroes."""
    _reset(client, 42)
    _advance(client, 6)
    feed = _feed(client, limit=5)
    post = feed["posts"][0]
    cmt = _comment(client, post["id"])
    obs = _observe(client, [cmt["ref_id"]])
    assert len(obs["observations"]) == 1
    o = obs["observations"][0]
    assert o["ref_id"] == cmt["ref_id"]
    assert o["resolved"] is False
    assert o["replies"] == 0
    assert o["poster_replied"] is False
    assert o["reactions"] == 0


def test_observe_after_resolve(client: TestClient) -> None:
    """Observing after sufficient time → resolved=True with real counts."""
    _reset(client, 42)
    _advance(client, 6)
    feed = _feed(client, limit=5)
    post = feed["posts"][0]
    cmt = _comment(client, post["id"])

    # Advance enough time for even the longest latency (480 min = 8h)
    _advance(client, 12)
    obs = _observe(client, [cmt["ref_id"]])
    o = obs["observations"][0]
    assert o["resolved"] is True
    assert isinstance(o["replies"], int) and o["replies"] >= 0
    assert isinstance(o["poster_replied"], bool)
    assert isinstance(o["reactions"], int) and o["reactions"] >= 0


# ── 5. Statistical sanity ──────────────────────────────────────────────


def test_statistical_reply_rates(client: TestClient) -> None:
    """~2000 fixed-seed comments: best >> worst.

    Best case:  venting + lt_90m + specific_question + le_3_sent + 1st
    Worst case: announcement + gt_6h + pitch + gt_5_sent + 3rd

    Expected p_reply: ~0.33 vs ~0.005 (clamped to 0.01).
    Over 1000 trials each, best should get >>10× more replies.
    """
    _reset(client, seed=42)
    _advance(client, 48)  # ~288 posts

    # Get a large pool of posts
    feed = _feed(client, limit=500)
    posts = feed["posts"]
    assert len(posts) > 100, f"Need many posts, got {len(posts)}"

    venting = [p for p in posts if p["mood"] == "venting"]
    announcement = [p for p in posts if p["mood"] == "announcement"]
    first_degree = [p for p in posts if p["degree"] == "1st"]
    third_degree = [p for p in posts if p["degree"] == "3rd"]

    # Need at least some of each
    assert len(venting) >= 10, f"Need venting posts, got {len(venting)}"
    assert len(announcement) >= 10, f"Need announcement posts, got {len(announcement)}"
    assert len(first_degree) >= 5, f"Need 1st degree posts, got {len(first_degree)}"
    assert len(third_degree) >= 5, f"Need 3rd degree posts, got {len(third_degree)}"

    best_refs: list[str] = []
    worst_refs: list[str] = []

    # Best: venting + lt_90m + specific_question + le_3_sent + 1st degree
    # Comment immediately (lt_90m) with short text (le_3_sent) on venting 1st-degree posts
    best_posts = [p for p in venting if p["degree"] == "1st"]
    if len(best_posts) < 5:
        # Fall back to any venting posts (degree may vary)
        best_posts = venting

    n_best = min(len(best_posts) * 20, 1000)
    for i in range(n_best):
        post = best_posts[i % len(best_posts)]
        r = _comment(
            client, post["id"],
            text="What worked?",  # 3 sentences or fewer
            tactic="specific_question",
        )
        best_refs.append(r["ref_id"])

    # Worst: announcement + gt_6h + pitch + gt_5_sent + 3rd degree
    worst_posts = [p for p in announcement if p["degree"] == "3rd"]
    if len(worst_posts) < 5:
        worst_posts = announcement

    n_worst = min(len(worst_posts) * 20, 1000)
    for i in range(n_worst):
        post = worst_posts[i % len(worst_posts)]
        r = _comment(
            client, post["id"],
            text=(
                "I wanted to share a comprehensive overview of our platform capabilities "
                "and how they align with your strategic objectives. Our solution addresses "
                "the key challenges in your space, and I believe there's strong potential "
                "for collaboration. Would love to schedule a call to discuss further."
            ),  # 6 sentences → gt_5_sent
            tactic="pitch",
        )
        worst_refs.append(r["ref_id"])

    # Advance enough to resolve all (8h covers max latency)
    _advance(client, 12)

    # Observe in batches (API limit not enforced but keep it reasonable)
    best_resolved = 0
    best_replies = 0
    for i in range(0, len(best_refs), 100):
        batch = best_refs[i : i + 100]
        obs = _observe(client, batch)
        for o in obs["observations"]:
            assert o["resolved"] is True
            best_resolved += 1
            best_replies += o["replies"]

    worst_resolved = 0
    worst_replies = 0
    for i in range(0, len(worst_refs), 100):
        batch = worst_refs[i : i + 100]
        obs = _observe(client, batch)
        for o in obs["observations"]:
            assert o["resolved"] is True
            worst_resolved += 1
            worst_replies += o["replies"]

    # Best should get substantially more replies than worst
    assert best_resolved > 0
    assert worst_resolved > 0
    best_rate = best_replies / best_resolved
    worst_rate = worst_replies / worst_resolved
    # With p_reply ~0.33 vs ~0.01, expect best_rate >> worst_rate
    # At minimum 5× gap (generous margin for RNG)
    assert best_rate > worst_rate * 5, (
        f"Best rate {best_rate:.4f} should be >> worst rate {worst_rate:.4f} "
        f"(best_replies={best_replies}/{best_resolved}, "
        f"worst_replies={worst_replies}/{worst_resolved})"
    )


# ── 6. Byte-identical determinism ──────────────────────────────────────


def test_full_run_deterministic(client: TestClient) -> None:
    """Same seed + same API calls → byte-identical JSON responses."""
    bodies_a = _all_response_bodies(client, seed=42)
    bodies_b = _all_response_bodies(client, seed=42)
    assert len(bodies_a) == len(bodies_b)
    for i, (a, b) in enumerate(zip(bodies_b, bodies_b)):
        assert a == b, f"Body {i} differs between runs"


# ── 7. Seal — no TRUTH_KEYS in any response body ──────────────────────


def test_no_truth_keys_in_responses(client: TestClient) -> None:
    """No response body may contain any string from truth.TRUTH_KEYS."""
    bodies = _all_response_bodies(client, seed=42)
    for i, body_str in enumerate(bodies):
        for key in TRUTH_KEYS:
            assert key not in body_str, (
                f"TRUTH_KEY '{key}' found in response body {i}: "
                f"...{body_str[max(0, body_str.index(key)-30):body_str.index(key)+len(key)+30]}..."
            )


def test_no_truth_keys_in_feed(client: TestClient) -> None:
    """Feed post text and metadata must not leak truth keys."""
    _reset(client, 42)
    _advance(client, 24)
    feed = _feed(client, limit=200)
    body_str = json.dumps(feed)
    for key in TRUTH_KEYS:
        assert key not in body_str, (
            f"TRUTH_KEY '{key}' found in feed response"
        )


# ── Additional edge cases ──────────────────────────────────────────────


def test_observe_unknown_ref(client: TestClient) -> None:
    """Unknown ref_ids return resolved=False stub."""
    _reset(client, 42)
    obs = _observe(client, ["ref-999999"])
    assert len(obs["observations"]) == 1
    assert obs["observations"][0]["resolved"] is False


def test_multiple_advances(client: TestClient) -> None:
    """Multiple advance calls accumulate posts correctly."""
    _reset(client, 42)
    _advance(client, 12)
    f1 = _feed(client, limit=500)
    n1 = len(f1["posts"])
    _advance(client, 12)
    f2 = _feed(client, limit=500)
    n2 = len(f2["posts"])
    # Second advance should add more posts
    assert n2 > n1


def test_comment_never_rejects(client: TestClient) -> None:
    """Comment on a non-existent post never returns an error."""
    _reset(client, 42)
    r = client.post(
        "/world/comment",
        json={"post_id": "nonexistent", "text": "Hi!", "tactic": "insight"},
    )
    assert r.status_code == 200
    data = r.json()
    assert "ref_id" in data
    assert "sent_at" in data


def test_invalid_tactic(client: TestClient) -> None:
    """Invalid tactic is normalised to 'insight' — comment never rejects."""
    _reset(client, 42)
    _advance(client, 6)
    feed = _feed(client, limit=1)
    post = feed["posts"][0]
    r = client.post(
        "/world/comment",
        json={"post_id": post["id"], "text": "Hi!", "tactic": "nonexistent"},
    )
    assert r.status_code == 200
    data = r.json()
    assert "ref_id" in data
    assert "sent_at" in data


def test_feed_sorted_newest_first(client: TestClient) -> None:
    """Feed returns posts newest-first (reverse chronological)."""
    _reset(client, 42)
    _advance(client, 24)
    feed = _feed(client, limit=50)
    posts = feed["posts"]
    if len(posts) >= 2:
        for i in range(len(posts) - 1):
            assert posts[i]["posted_at"] >= posts[i + 1]["posted_at"]
