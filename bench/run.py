#!/usr/bin/env python3
"""bench/run.py — the learning-curve harness with a control arm (spec §8).

    ./venv/bin/python bench/run.py --hours 24 --seed 42 --arms learning,control

The control arm is the same agent with learning disabled, picking uniformly
at random, against the same world and the same seed. The gap between the two
curves IS the learning.

Determinism (WORLD.md §7): with ``--fast``, the same seed produces a
byte-identical ``state/playbook.json`` for the learning arm — the LLM is
excluded from the guarantee. Wall-clock time never enters a decision.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import vocab
from agent import learning, scoring
from agent.activity import Activity
from agent.core import SonarAgent
from agent.followups import FollowUps
from agent.guardrails import Guardrails
from agent.playbook import Playbook
from agent.surfaces.sim import SimulatedSurface

DEFAULT_PORT = 8765
TAIL_HOURS_MIN = 24      # max outcome latency is 8h; 24h tail resolves everything
TAIL_STEP_HOURS = 2
TAIL_MAX_STEPS = 40


# ── helpers ────────────────────────────────────────────────────────────────

def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _spawn_world(port: int) -> subprocess.Popen:
    return subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "world.server:app",
            "--host", "127.0.0.1", "--port", str(port),
            "--log-level", "warning",
        ],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _wait_ready(surface: SimulatedSurface, seed: int, attempts: int = 100) -> None:
    for _ in range(attempts):
        try:
            surface.reset(seed)
            return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("world server did not become ready")


def _clear_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


# ── the control arm ────────────────────────────────────────────────────────

def _uniform_pick(posts, playbook, rng, now):
    """Control arm: uniform random choice over the filtered posts."""
    if not posts:
        return None, {}
    post = rng.choice(posts)
    age_bucket = scoring.post_age_bucket(now - post.posted_at)
    tactic = rng.choice(vocab.TACTIC)
    length = rng.choice(vocab.LENGTH)
    axes = {
        "seniority": vocab.entry_id("seniority", {"seniority": post.seniority}),
        "mood": vocab.entry_id("mood", {"mood": post.mood}),
        "degree": vocab.entry_id("degree", {"degree": post.degree}),
        "segment": vocab.entry_id("segment", {"mood": post.mood, "degree": post.degree}),
        "timing": vocab.entry_id("timing", {"post_age": age_bucket}),
        "tactic": vocab.entry_id("tactic", {"tactic": tactic}),
        "format": vocab.entry_id("format", {"length": length}),
    }
    return post, axes


def _disable_learning(agent: SonarAgent, rng: random.Random) -> None:
    """Same agent, learning disabled, uniform-random selection (WORLD.md §11)."""
    agent_module = __import__("agent", fromlist=["scoring", "learning"])
    agent_module.scoring.pick = _uniform_pick
    agent_module.learning.ingest_outcome = lambda pb, obs, draft: []
    agent_module.learning.ingest_discard = lambda pb, draft: None


# ── one arm ────────────────────────────────────────────────────────────────

def run_arm(
    surface: SimulatedSurface,
    seed: int,
    arm: str,
    *,
    hours: int,
    fast: bool,
    learning_on: bool,
    drift: bool,
    ticks_per_hour: int,
    state_dir: Path,
) -> dict:
    surface.reset(seed)
    t0 = surface.now()

    playbook = Playbook.seed(t0)
    initial_playbook = playbook.to_dict()   # v1 snapshot for the before/after diff
    # Bench tuning (user-owned guardrails, spec §6): the live defaults cap a
    # session at 25 proposals with a 72h per-author cooldown — right for real
    # people, too few trials for statistical power in 24 simulated hours. The
    # sim contacts nobody, so the bench raises the cap and shortens the
    # cooldown; the demo narrative keeps the live defaults.
    playbook.set_guardrail("max_drafts_per_session", 250)
    playbook.set_guardrail("author_cooldown_hours", 6)
    activity = Activity(state_dir / "activity.jsonl")
    followups = FollowUps(state_dir / "follow_ups.json")
    guardrails = Guardrails(playbook, activity)
    rng = random.Random(seed * 1000 + (1 if learning_on else 0))

    agent = SonarAgent(
        surface, playbook, activity, followups, guardrails,
        rng=rng, fast=fast, confirm_timeout_s=0.05,
        playbook_path=state_dir / "playbook.json",
    )
    if not learning_on:
        _disable_learning(agent, rng)

    # ── the run: advance 1h, then tick ─────────────────────────────────
    for hour in range(hours):
        surface.advance(1, drift=drift and hour >= hours // 2)
        for _ in range(ticks_per_hour):
            agent.tick()

    # ── tail: drain every scheduled follow-up to resolution ────────────
    # Drain-only: exhaust the proposal budget so ticks stop proposing and
    # only resolve outcomes (the horizon has ended; no new actions).
    playbook.set_guardrail("max_drafts_per_session", guardrails.proposals_made)
    tail_advanced = 0.0
    for _ in range(TAIL_MAX_STEPS):
        surface.advance(TAIL_STEP_HOURS)
        tail_advanced += TAIL_STEP_HOURS
        for _ in range(ticks_per_hour):
            agent.tick()
        if tail_advanced >= TAIL_HOURS_MIN and not followups.due(surface.now()):
            break

    # ── metrics: resolved outcomes keyed by SEND time (the agent's quality
    #    progression), not observation time — the +2h/+24h backoff would
    #    otherwise mix late-resolving early comments into the tail.
    sent_by_ref: dict[str, str] = {}
    for rec in activity.items():
        if rec.get("kind") == "sent" and rec.get("ref_id"):
            sent_by_ref[rec["ref_id"]] = rec.get("sent_at") or rec.get("at")
    series = []
    for rec in reversed(activity.items()):
        if rec.get("kind") == "observed" and rec.get("ref_id") in sent_by_ref:
            series.append({
                "t": sent_by_ref[rec["ref_id"]],
                "replies": int(rec.get("replies") or 0),
                "poster_replied": bool(rec.get("poster_replied")),
            })
    series.sort(key=lambda s: s["t"])
    kinds = [r.get("kind") for r in activity.items()]
    return {
        "arm": arm,
        "seed": seed,
        "hours": hours,
        "drift": drift,
        "learning_on": learning_on,
        "initial_playbook": initial_playbook,
        "playbook": playbook.to_dict(),
        "series": series,
        "counts": {
            "proposed": kinds.count("proposed"),
            "sent": kinds.count("sent"),
            "edited": kinds.count("edited"),
            "discarded": kinds.count("discarded"),
            "observed": kinds.count("observed"),
            "promotions": kinds.count("promotion"),
        },
    }


# ── CLI ────────────────────────────────────────────────────────────────────

def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Sonar learning-curve bench")
    p.add_argument("--hours", type=int, default=24)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--arms", default="learning,control",
                   help="comma-separated: learning,control")
    p.add_argument("--fast", action=argparse.BooleanOptionalAction, default=True,
                   help="stub drafts, no LLM (deterministic). --no-fast uses the configured Ollama host")
    p.add_argument("--no-learning", action="store_true",
                   help="both arms run as control (flat-curve sanity check)")
    p.add_argument("--drift", action="store_true",
                   help="WORLD.md §10: narrow the fresh window mid-run")
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--ticks-per-hour", type=int, default=6)
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    arms = [a.strip() for a in args.arms.split(",") if a.strip()]

    port = args.port or _free_port()
    surface = SimulatedSurface(base_url=f"http://127.0.0.1:{port}")

    proc = _spawn_world(port)
    try:
        _wait_ready(surface, args.seed)

        results = {}
        for arm in arms:
            state_dir = ROOT / "state" / "bench" / arm
            _clear_dir(state_dir)
            learning_on = (arm == "learning") and not args.no_learning
            results[arm] = run_arm(
                surface, args.seed, arm,
                hours=args.hours, fast=args.fast, learning_on=learning_on,
                drift=args.drift, ticks_per_hour=args.ticks_per_hour,
                state_dir=state_dir,
            )

        # persist per-arm outputs for the report
        out_root = ROOT / "bench" / "out"
        for arm, res in results.items():
            out_dir = out_root / arm
            _clear_dir(out_dir)
            (out_dir / "metrics.json").write_text(
                json.dumps(res, indent=2, sort_keys=True) + "\n")
            src_state = ROOT / "state" / "bench" / arm
            for name in ("activity.jsonl", "follow_ups.json"):
                if (src_state / name).exists():
                    shutil.copy(src_state / name, out_dir / name)
            hist = src_state / "playbook_history"
            if hist.exists():
                shutil.copytree(hist, out_dir / "playbook_history")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    from bench import report
    headline = report.build(ROOT, results, args)

    print(headline)
    if args.fast:
        print("DETERMINISM: --fast run; same seed twice => byte-identical "
              "state/playbook.json (learning arm)")
    else:
        print("DETERMINISM: LLM enabled — reproducibility NOT guaranteed "
              "(re-run with --fast)")
    print(f"report: bench/report.html")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
