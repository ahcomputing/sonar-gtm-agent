#!/usr/bin/env python3
"""agent/live.py — CLI entry for the live LinkedIn surface.

    ./venv/bin/python -m agent.live
    ./venv/bin/python -m agent.live --user-data-dir state/chrome_profile --fast

You log in by hand once — no credential ever touches this code.
The agent is propose-only: irreversible outbound actions require a human
keystroke, by construction — there is no code path that sends.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import drafting, learning, scoring
from agent.activity import Activity
from agent.core import SonarAgent
from agent.followups import FOLLOWUP_BACKOFF, FollowUps
from agent.guardrails import Guardrails
from agent.playbook import Playbook
from agent.surfaces.base import Draft, Post
from agent.surfaces.live import (
    LiveLinkedInSurface,
    classify_mood_seniority,
    create_driver,
    is_comment_creation_request,
    extract_comment_urn,
    extract_request_text,
    text_matches_staged,
    parse_thread_observations,
    build_overlay_state,
)

log = logging.getLogger("sonar.live.cli")

# Events that must be handled by the main loop, not by _handle_event,
# because they change which draft is on screen.
LOOP_OWNED_EVENTS = frozenset({"draft_for_post", "instruct", "discard", "send",
                               "set_objective"})

BANNER = r"""
╔══════════════════════════════════════════════════════════════╗
║  Sonar — propose-only GTM agent · live surface              ║
║                                                              ║
║  POSITION: irreversible outbound actions require a human     ║
║  keystroke, by construction — there is no code path that     ║
║  sends.  Every draft is a proposal; YOU press Enter.         ║
║                                                              ║
║  Log in by hand once — no credentials touch this code.       ║
║  Chrome runs with a persistent profile so your session       ║
║  survives between runs.                                      ║
║                                                              ║
║  KILL SWITCH: set guardrails.paused = true in the playbook   ║
║  or close this terminal. All waits check the stop flag in    ║
║  ~200 ms increments so pausing is immediate.                 ║
╚══════════════════════════════════════════════════════════════╝
"""


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Sonar live LinkedIn surface")
    p.add_argument(
        "--user-data-dir", default="state/chrome_profile",
        help="Persistent Chrome profile dir (default: state/chrome_profile)",
    )
    p.add_argument(
        "--fast", action=argparse.BooleanOptionalAction, default=False,
        help="Stub drafts (no LLM). --no-fast uses the configured Ollama host.",
    )
    p.add_argument(
        "--timeout", type=float, default=120.0,
        help="Seconds to wait for the human to press Enter (default: 120).",
    )
    p.add_argument(
        "--mood-cache", default="state/mood_cache.json",
        help="Path to mood/seniority cache file.",
    )
    p.add_argument(
        "--auto", action=argparse.BooleanOptionalAction, default=False,
        help="Let the agent pick posts itself. Off by default: drafts are "
             "triggered by the per-card Sonar button so you stay in control.",
    )
    p.add_argument("--verbose", "-v", action="store_true")
    return p.parse_args(argv)


def _make_classifier():
    """Return a sync wrapper around ``llm_server.client.chat_json``."""
    try:
        from llm_server.client import chat_json, VOLUME_MODEL

        def _classify(system, user, schema, fallback):
            return asyncio.run(chat_json(
                system=system, user=user, schema=schema,
                fallback=fallback, model=VOLUME_MODEL,
                timeout=30, retry_timeout=20,
            ))
        return _classify
    except Exception:
        return None


def _enabled_style_rule_ids(playbook: Playbook) -> list[str]:
    """Ids of the style rules that were enabled at draft time."""
    try:
        return [r["id"] for r in playbook.entries("style_rules") if r.get("enabled")]
    except Exception:
        return []


def _latest_proposal(activity: Activity) -> dict | None:
    """The newest ``proposed`` activity record, or None."""
    for item in activity.items():
        if item.get("kind") == "proposed":
            return item
    return None


def _draft_from_proposal(record: dict, playbook: Playbook) -> Draft | None:
    """Rebuild a Draft from a ``proposed`` activity record.

    The live loop never sees the in-memory Draft object (it lives inside
    ``agent.core.tick``), so the activity trail — the audit record — is the
    source of truth for what was proposed. The tactic is resolved back from the
    entry id; objective/rationale are the LLM's private text and are not
    persisted, so they stay empty on this path.
    """
    post_id = record.get("post_id")
    text = record.get("draft_text")
    if not post_id or not text:
        return None
    axes = dict(record.get("axes_used") or {})
    tactic = ""
    tactic_id = axes.get("tactic")
    if tactic_id:
        entry = playbook.find_entry(tactic_id)
        if entry is not None:
            tactic = (entry.get("match") or {}).get("tactic", "") or tactic
    return Draft(
        post_id=post_id,
        text=text,
        tactic=tactic,
        objective="",
        rationale="",
        playbook_version=record.get("playbook_version", 0),
        axes_used=axes,
    )


def draft_for_post(
    post_id: str,
    surface: LiveLinkedInSurface,
    playbook: Playbook,
    activity: Activity,
    rng: random.Random,
    *,
    fast: bool,
    objective: str = "",
) -> tuple[Draft | None, Post | None]:
    """Score, draft and stage a reply for one specific post, on demand.

    This is the per-card Sonar button's path.  It reuses the same scoring and
    drafting the tick loop uses, so the draft is not a special case — the only
    difference is that the human chose the post instead of Thompson sampling.
    Staging types into the box and stops; sending is still the human's Enter.
    """
    post = surface.read_post(post_id)
    if post is None:
        activity.log("status", text=f"couldn't read post {post_id}")
        return None, None

    try:
        _picked, axes = scoring.pick([post], playbook, rng, surface.now())
    except Exception:
        log.debug("scoring failed for %s", post_id, exc_info=True)
        axes = {}
    if not axes:
        activity.log("status", text=f"no axes scored for {post_id}")
        return None, post

    try:
        draft = drafting.compose(post, playbook, axes, fast=fast,
                                 objective=objective)
    except Exception:
        log.debug("compose failed for %s", post_id, exc_info=True)
        activity.log("status", text=f"couldn't draft for {post_id}")
        return None, post

    activity.log(
        "proposed",
        draft_text=draft.text,
        post_id=draft.post_id,
        playbook_version=draft.playbook_version,
        axes_used=draft.axes_used,
        author=post.author,
        tactic=draft.tactic,
    )
    try:
        surface.stage_comment(post.id, draft.text)
    except Exception:
        log.debug("staging failed for %s", post_id, exc_info=True)
    return draft, post


def learn_and_redraft(
    feedback: str,
    post_id: str,
    surface: LiveLinkedInSurface,
    playbook: Playbook,
    activity: Activity,
    rng: random.Random,
    *,
    fast: bool,
) -> tuple[Draft | None, Post | None, str]:
    """Induce a rule from *feedback*, then redraft the same post with it.

    The button has always said "Learn & redraft" but only ever did the first
    half — the rule landed in the playbook and the draft on screen stayed as it
    was, so the instruction appeared to do nothing.  Returns the new draft, its
    post, and a human-readable note for the overlay.
    """
    if fast:
        return None, None, "Instruct needs the model — restart without --fast."

    try:
        rule = asyncio.run(learning.ingest_feedback(playbook, feedback))
    except Exception:
        log.debug("ingest_feedback failed", exc_info=True)
        rule = None

    if rule is None:
        activity.log("promotion", text=f"no rule induced from: {feedback!r}")
        return None, None, "No rule induced — try phrasing it as an instruction."

    note = f"Learned: {rule['text']}"
    activity.log("promotion", text=f"{note} (from your instruction)")

    draft, post = draft_for_post(
        post_id, surface, playbook, activity, rng, fast=fast,
    )
    if draft is None:
        return None, None, note + " — but the redraft failed."
    return draft, post, note + " — redrafted."


def await_send(
    draft: Draft,
    post: Post,
    surface: LiveLinkedInSurface,
    playbook: Playbook,
    activity: Activity,
    followups: FollowUps,
    *,
    timeout_s: float,
) -> bool:
    """Watch for the human's Enter on an already-staged draft.

    Mirrors ``core.tick`` steps 6–8 for the button-driven path: a real send is
    recorded, an edit feeds the learning channel, and a follow-up is scheduled
    so the outcome comes back hours later.  Returns True if a send was seen.
    """
    try:
        ref = surface.confirm_sent(draft, timeout_s=timeout_s)
    except Exception:
        log.debug("confirm_sent failed for %s", draft.post_id, exc_info=True)
        ref = None

    if ref is None:
        learning.ingest_discard(playbook, draft)
        activity.log("discarded", obj=draft, author=post.author,
                     tactic=draft.tactic)
        return False

    if ref.final_text != draft.text and learning.is_prose(ref.final_text):
        try:
            asyncio.run(learning.ingest_edit(playbook, draft, ref.final_text))
        except Exception:
            pass
        activity.log("edited", obj=ref, author=post.author)

    try:
        followups.schedule(ref, due_at=surface.now() + FOLLOWUP_BACKOFF[0])
    except Exception:
        log.debug("follow-up scheduling failed", exc_info=True)

    activity.log("sent", obj=ref, author_id=post.author_id,
                 author=post.author, tactic=draft.tactic)
    return True


def _handle_event(
    event: dict,
    surface: LiveLinkedInSurface,
    playbook: Playbook,
    activity: Activity,
    learning_module,
) -> None:
    """Process a single overlay-queue event."""
    etype = event.get("type", "")
    post_id = event.get("post_id", "")

    if etype == "clear_activity":
        # The old Clear was view-only: it emptied the JS array and the next
        # state push put all 100 rows straight back. Archive the trail on disk
        # so clearing means something, and the audit record still survives.
        try:
            archived = activity.archive()
            activity.log("status", text=f"activity archived ({archived} records)")
        except Exception:
            log.debug("archive failed", exc_info=True)

    elif etype == "toggle_rule":
        # The overlay emits this from the style-rule switch; without a handler
        # the toggle flipped visually and then sprang back on the next push.
        rule_id = event.get("rule_id")
        enabled = bool(event.get("enabled"))
        rule = playbook._find_style_rule(rule_id) if rule_id else None
        if rule is not None:
            rule["enabled"] = enabled
            state = "enabled" if enabled else "disabled"
            activity.log("promotion", text=f"style rule {rule_id} {state} by you")

    elif etype == "edit":
        # Text edited in the panel before sending — the highest-signal channel.
        activity.log("edited", text=f"Edited draft for {post_id}")

    elif etype == "discard":
        activity.log("discarded", text=f"Discarded draft for {post_id}")

    elif etype == "send":
        # The send was already confirmed via interception; this is a report.
        activity.log("sent", text=f"Sent reply to {post_id}")

    elif etype == "playbook_edit":
        # Overlay playbook edits are user-owned — apply them.
        field = event.get("field", "")
        rule_id = event.get("rule_id")
        axis_id = event.get("axis_id")
        patch = event.get("patch", {})
        if field == "style_rules" and rule_id:
            if patch.get("deleted"):
                # Remove from playbook
                rules = playbook._data.get("style_rules", [])
                playbook._data["style_rules"] = [r for r in rules if r["id"] != rule_id]
            else:
                rule = playbook._find_style_rule(rule_id)
                if rule:
                    for k, v in patch.items():
                        if k != "deleted":
                            rule[k] = v
        elif axis_id:
            for entry in playbook._data.get(field, []):
                if entry.get("id") == axis_id:
                    for k, v in patch.items():
                        entry[k] = v


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )

    print(BANNER)

    # ── Create driver ───────────────────────────────────────────────────
    user_data_dir = Path(args.user_data_dir)
    user_data_dir.mkdir(parents=True, exist_ok=True)

    log.info("Starting Chrome with profile %s", user_data_dir)
    try:
        driver = create_driver(user_data_dir)
    except Exception as exc:
        log.error("Failed to start Chrome: %s", exc)
        print(f"\nERROR: Could not start Chrome: {exc}", file=sys.stderr)
        print("Make sure Chrome and chromedriver are installed.", file=sys.stderr)
        return 1

    # ── Create surface ──────────────────────────────────────────────────
    classifier = None if args.fast else _make_classifier()
    surface = LiveLinkedInSurface(
        driver,
        user_data_dir=user_data_dir,
        mood_cache_path=args.mood_cache,
        classifier=classifier,
    )

    # ── Navigate to LinkedIn ────────────────────────────────────────────
    log.info("Navigating to LinkedIn feed...")
    try:
        driver.get("https://www.linkedin.com/feed/")
    except Exception:
        log.warning("Could not navigate to LinkedIn feed")

    # ── Load or create playbook ─────────────────────────────────────────
    playbook_path = ROOT / "state" / "playbook.json"
    if playbook_path.exists():
        log.info("Loading playbook from %s", playbook_path)
        playbook = Playbook.load(playbook_path)
    else:
        log.info("Creating seed playbook")
        playbook = Playbook.seed(datetime.now(timezone.utc))

    # ── Create agent components ─────────────────────────────────────────
    state_dir = ROOT / "state"
    state_dir.mkdir(parents=True, exist_ok=True)

    activity = Activity(state_dir / "activity.jsonl")
    followups = FollowUps(state_dir / "follow_ups.json")
    guardrails = Guardrails(playbook, activity)

    rng = random.Random(0)
    agent = SonarAgent(
        surface, playbook, activity, followups, guardrails,
        rng=rng,
        fast=args.fast,
        confirm_timeout_s=args.timeout,
        playbook_path=playbook_path,
    )

    # ── Inject overlay ──────────────────────────────────────────────────
    log.info("Injecting Sonar overlay...")
    surface.inject_overlay()

    # ── Main loop ───────────────────────────────────────────────────────
    print("\n✓ Sonar is running.  Browse LinkedIn normally.")
    if args.auto:
        print("  AUTO: the agent picks posts itself and stages drafts.")
    else:
        print("  Click the green SONAR button on any feed card to draft a reply")
        print("  for that post.  It types into the box — you press Enter.")
    print("  Ctrl+C to exit.\n")

    # The activity trail is the audit record of what was proposed. Track the
    # newest proposal so a fresh draft surfaces in the overlay's Draft card.
    _start_proposal = _latest_proposal(activity)
    last_proposal_key = (
        (_start_proposal.get("at"), _start_proposal.get("post_id"))
        if _start_proposal else None
    )
    current_draft: Draft | None = None
    current_post: Post | None = None

    learning_module = __import__("agent.learning", fromlist=["ingest_feedback"])
    nonlocal_state: dict = {}   # last pushed overlay signature
    pending_events: list[dict] = []   # queued by _pump during a blocked wait
    overlay_note: dict = {"text": ""}   # transient message for the panel

    def _refresh_overlay() -> None:
        """Re-inject if a navigation dropped it, then push current state.

        Also runs from ``surface.on_wait`` while ``confirm_sent`` blocks, so
        the panel stays live for the whole time the human is deciding.
        """
        try:
            surface.inject_overlay()
        except Exception:
            log.debug("overlay injection failed", exc_info=True)
        try:
            why_lines = None
            if current_draft is not None:
                why_lines = scoring.explain(
                    current_post, current_draft.axes_used, playbook
                )
            # Only push when something actually changed.  The loop runs at 5 Hz
            # and a push rebuilds the panel, which was resetting scroll position
            # and knocking focus out of the editor mid-keystroke.
            sig = (
                playbook.version,
                len(activity.items()),
                current_draft.text if current_draft else None,
                current_draft.post_id if current_draft else None,
                tuple(_enabled_style_rule_ids(playbook)),
                overlay_note["text"],
            )
            nonlocal_state["sig"], prev = sig, nonlocal_state.get("sig")
            if sig == prev:
                return
            surface.update_overlay(
                playbook=playbook.to_dict(),
                activity=activity.items()[:100],
                draft=current_draft,
                post=current_post,
                rules_applied=_enabled_style_rule_ids(playbook),
                why_lines=why_lines,
                note=overlay_note["text"],
            )
        except Exception:
            log.debug("overlay update failed", exc_info=True)

    def _pump() -> None:
        """Drain overlay events + refresh, callable from inside a blocked tick.

        Events the main loop owns (a new draft request, an instruction, a
        discard) cannot be handled here — they need to assign current_draft,
        which lives in main's scope.  Previously they were passed to
        _handle_event, which has no branch for them, so clicking SONAR on a
        second post while a draft was staged silently dropped the click and
        nothing loaded.  Queue them instead, and cancel the in-flight wait so
        the loop gets back to them immediately rather than after --timeout.
        """
        try:
            for evt in surface.drain_overlay_queue():
                if evt.get("type") in LOOP_OWNED_EVENTS:
                    pending_events.append(evt)
                    surface.cancel_wait()
                else:
                    _handle_event(evt, surface, playbook, activity, learning_module)
        except Exception:
            log.debug("overlay event drain failed", exc_info=True)
        _refresh_overlay()

    surface.on_wait = _pump

    try:
        while True:
            # Drain overlay events
            events = pending_events[:] + surface.drain_overlay_queue()
            pending_events.clear()
            for evt in events:
                if evt.get("type") in ("discard", "send"):
                    # Owned by the loop because it clears what is on screen.
                    if evt.get("type") == "discard":
                        if current_draft is not None:
                            learning.ingest_discard(playbook, current_draft)
                        activity.log(
                            "discarded",
                            post_id=evt.get("post_id", ""),
                            author=current_post.author if current_post else None,
                            text="Discarded — counted as negative evidence.",
                        )
                        # Take the abandoned text out of LinkedIn's box too;
                        # leaving it there invites an accidental Enter.
                        try:
                            surface.clear_comment(evt.get("post_id", ""))
                        except Exception:
                            log.debug("clearing box failed", exc_info=True)
                    else:
                        activity.log("sent", post_id=evt.get("post_id", ""),
                                     text="Reported sent from the panel.")
                    current_draft = current_post = None
                    overlay_note["text"] = ""
                    try:
                        playbook.save(playbook_path)
                    except Exception:
                        pass
                    _refresh_overlay()
                    continue

                if evt.get("type") == "set_objective":
                    # The human overrode what the reply is FOR. That is a
                    # different instruction from a style note, so it redrafts
                    # against the new intent rather than just relabelling.
                    obj = (evt.get("objective") or "").strip()
                    pid = evt.get("post_id", "") or (
                        current_draft.post_id if current_draft else "")
                    if not obj or not pid:
                        continue
                    log.info("objective set: %r", obj)
                    d, p = draft_for_post(
                        pid, surface, playbook, activity, rng,
                        fast=args.fast, objective=obj,
                    )
                    if d is not None:
                        current_draft, current_post = d, p
                        overlay_note["text"] = "Objective: " + obj
                        _refresh_overlay()
                        await_send(d, p, surface, playbook, activity, followups,
                                   timeout_s=args.timeout)
                        current_draft = current_post = None
                    _refresh_overlay()
                    continue

                if evt.get("type") == "instruct":
                    fb = (evt.get("feedback") or "").strip()
                    pid = evt.get("post_id", "") or (
                        current_draft.post_id if current_draft else "")
                    if not fb:
                        continue
                    log.info("instruct: %r", fb)
                    d, p, note = learn_and_redraft(
                        fb, pid, surface, playbook, activity, rng,
                        fast=args.fast,
                    )
                    overlay_note["text"] = note
                    if d is not None:
                        current_draft, current_post = d, p
                    try:
                        playbook.save(playbook_path)
                    except Exception:
                        pass
                    _refresh_overlay()
                    if d is not None:
                        log.info("redrafted — press Enter on LinkedIn to send")
                        await_send(
                            d, p, surface, playbook, activity, followups,
                            timeout_s=args.timeout,
                        )
                        current_draft = current_post = None
                        _refresh_overlay()
                    continue

                if evt.get("type") == "draft_for_post":
                    pid = evt.get("post_id", "")
                    log.info("draft requested for %s", pid)
                    d, p = draft_for_post(
                        pid, surface, playbook, activity, rng, fast=args.fast,
                    )
                    if d is not None:
                        current_draft, current_post = d, p
                        _refresh_overlay()
                        log.info("staged — press Enter on LinkedIn to send")
                        await_send(
                            d, p, surface, playbook, activity, followups,
                            timeout_s=args.timeout,
                        )
                        current_draft = current_post = None
                    proposal = _latest_proposal(activity)
                    last_proposal_key = (
                        (proposal.get("at"), proposal.get("post_id"))
                        if proposal else last_proposal_key
                    )
                    try:
                        playbook.save(playbook_path)
                        followups.save()
                    except Exception:
                        pass
                    _refresh_overlay()
                    continue

                _handle_event(evt, surface, playbook, activity, learning_module)
                if evt.get("type") in ("send", "discard"):
                    current_draft = None
                    current_post = None
                    _consumed = _latest_proposal(activity)
                    last_proposal_key = (
                        (_consumed.get("at"), _consumed.get("post_id"))
                        if _consumed else None
                    )
                try:
                    playbook.save(playbook_path)
                except Exception:
                    pass

            # Tick the agent.  Without --auto this only drains follow-ups.
            try:
                status = agent.tick(propose=args.auto)
                if status:
                    log.info("tick: %s", status)
            except Exception:
                log.debug("tick failed", exc_info=True)

            # A fresh proposal → rebuild the enriched Draft card.
            try:
                proposal = _latest_proposal(activity)
                if proposal is not None:
                    key = (proposal.get("at"), proposal.get("post_id"))
                    if key != last_proposal_key:
                        last_proposal_key = key
                        current_draft = _draft_from_proposal(proposal, playbook)
                        current_post = surface.last_post(proposal.get("post_id", ""))
            except Exception:
                log.debug("proposal tracking failed", exc_info=True)

            # Re-inject if a navigation dropped it, then push state.
            _refresh_overlay()

            time.sleep(0.2)

    except KeyboardInterrupt:
        print("\n\nShutting down (Ctrl+C)...")

    finally:
        surface.quit()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
