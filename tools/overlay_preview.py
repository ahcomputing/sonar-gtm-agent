#!/usr/bin/env python3
"""tools/overlay_preview.py — mount the overlay without LinkedIn.

Opens a mock feed page with the same shape as the real one (hashed class names,
``componentkey`` attributes carrying activity urns, ``role="listitem"`` cards)
and mounts Sonar against it with sample state.  Lets the panel and the per-card
button be checked in seconds instead of logging into LinkedIn and waiting for a
draft.

    ./venv/bin/python -m tools.overlay_preview            # opens a window
    ./venv/bin/python -m tools.overlay_preview --headless # asserts + exits
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.playbook import Playbook  # noqa: E402
from agent.surfaces.base import Draft, Post  # noqa: E402
from agent.surfaces.live import LiveLinkedInSurface, create_driver  # noqa: E402

MOCK_CARDS = [
    ("urn:li:activity:7494007324412645376", "mitchellh", "Mitchell Hashimoto",
     "Co-founder of Superlogical. Prev: Co-founder of HashiCorp.", "19h",
     "Ghostty 1.2 is out today and I could not be happier about it. "
     "#terminal #opensource", "298", "15", "2nd"),
    ("urn:li:activity:7493852509275426816", "eordax", "Eduardo Ordax",
     "AI GTM Lead @ AWS", "2d",
     "This 1-hour Stanford lecture will teach you more about AI engineering "
     "than 100 random AI courses.", "1,204", "87", "3rd"),
    ("urn:li:activity:7493700000000000000", "speterman", "Scott Peterman",
     "Principal Network Engineer", "6d",
     "I spent that day creating a game, but it was not writing code. I think "
     "we need to internalize how LLMs are becoming part of our workflows.",
     "97", "3", "3rd"),
]

CARD_HTML = """
  <div role="listitem" class="_4bbf76d5 bea75dff b8e4fbe7 _405d8c3c"
       componentkey="expanded_{urn}">
    <div class="_4f351207 _479a3dfc _68ecd4f0" componentkey="auto-{urn}">
      <a href="https://www.linkedin.com/in/{slug}/" class="b33e7afb bd9f301c">{name}</a>
      <p class="_18f99264 _5809fef9">{headline}</p>
      <span class="_745ed96f">{age}</span>
      <div class="_936fc210 fd098410">{body}</div>
      <div class="_52d122d4">
        <button aria-label="{reactions} reactions">{reactions}</button>
        <button aria-label="{comments} comments">{comments}</button>
      </div>
      <span aria-label="{name} is a {degree} degree connection">· {degree}</span>
      <div class="_3ddc3e36"><div contenteditable="true"
           aria-label="Add a comment">Add a comment…</div></div>
    </div>
  </div>
"""

PAGE = """<html><head><title>Mock feed</title>
<style>
 body{{margin:0;background:#f4f2ee;font:15px/1.5 system-ui,sans-serif;}}
 main{{height:100vh;overflow-y:auto;padding:16px;box-sizing:border-box;}}
 [role=listitem]{{background:#fff;border:1px solid #e0dfdc;border-radius:10px;
   padding:14px 16px;margin:0 auto 12px;max-width:560px;}}
 a{{font-weight:600;color:#0a66c2;text-decoration:none;display:block;}}
 p{{margin:2px 0;color:#666;font-size:13px;}}
 [contenteditable]{{border:1px solid #d0cfcc;border-radius:20px;padding:8px 14px;
   margin-top:10px;color:#888;}}
 button{{background:none;border:none;color:#666;font-size:13px;cursor:pointer;}}
</style></head><body><main>{cards}</main></body></html>
"""


def _sample_activity(now: datetime) -> list[dict]:
    def at(mins: int) -> str:
        return (now - timedelta(minutes=mins)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return [
        {"at": at(1), "kind": "proposed", "post_id": MOCK_CARDS[0][0],
         "author": "Mitchell Hashimoto", "tactic": "insight",
         "draft_text": "The terminal renaissance is real. What pushed you to "
                       "rebuild the renderer rather than patch it?",
         "playbook_version": 4,
         "axes_used": {"tactic": "tactic-tactic-insight", "mood": "mood-mood-announcement"}},
        {"at": at(6), "kind": "sent", "post_id": MOCK_CARDS[1][0],
         "author": "Eduardo Ordax", "tactic": "question",
         "text": "Which part of the lecture changed how you'd teach it?",
         "ref_id": "urn:li:comment:(urn:li:activity:749385,1)"},
        {"at": at(9), "kind": "edited", "post_id": MOCK_CARDS[1][0],
         "author": "Eduardo Ordax", "tactic": "question",
         "text": "Which part of the lecture changed how you'd teach it?"},
        {"at": at(40), "kind": "observed", "post_id": MOCK_CARDS[1][0],
         "tactic": "question", "replies": 2, "poster_replied": True,
         "ref_id": "urn:li:comment:(urn:li:activity:749385,1)", "resolved": True},
        {"at": at(41), "kind": "promotion",
         "text": "tactic=question PROMOTED exploring→preferred: 4/6 — 67% (≥21% at 90%)"},
        {"at": at(70), "kind": "discarded", "post_id": MOCK_CARDS[2][0],
         "author": "Scott Peterman", "tactic": "pitch",
         "text": "Discarded — counted as negative evidence."},
        {"at": at(95), "kind": "observed", "post_id": MOCK_CARDS[2][0],
         "tactic": "pitch", "replies": 0, "poster_replied": False,
         "ref_id": "urn:li:comment:(urn:li:activity:749370,2)", "resolved": True},
    ]


def _sample_draft() -> tuple[Draft, Post]:
    now = datetime.now(timezone.utc)
    post = Post(
        id=MOCK_CARDS[0][0], author="Mitchell Hashimoto", author_id="mitchellh",
        headline="Co-founder of Superlogical. Prev: Co-founder of HashiCorp.",
        text=MOCK_CARDS[0][5], posted_at=now - timedelta(hours=19),
        degree="2nd", seniority="cto", mood="announcement",
        hashtags=("#terminal", "#opensource"), reactions=298, comments=15,
    )
    draft = Draft(
        post_id=post.id,
        text="The terminal renaissance is real. What pushed you to rebuild the "
             "renderer rather than patch it?",
        tactic="insight", objective="Open a technical conversation.",
        rationale="Announcement from a CTO-level builder; insight beats pitch.",
        playbook_version=4,
        axes_used={"tactic": "tactic-tactic-insight",
                   "mood": "mood-mood-announcement",
                   "degree": "degree-degree-2nd"},
    )
    return draft, post


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--headless", action="store_true",
                    help="Assert the panel rendered, then exit.")
    ap.add_argument("--seconds", type=float, default=900.0,
                    help="How long to leave the window open (default 900).")
    args = ap.parse_args(argv)

    scratch = ROOT / "state" / "preview"
    scratch.mkdir(parents=True, exist_ok=True)
    page = scratch / "mock_feed.html"
    cards = "".join(
        CARD_HTML.format(urn=u, slug=s, name=n, headline=h, age=a,
                         body=b, reactions=r, comments=c, degree=d)
        for (u, s, n, h, a, b, r, c, d) in MOCK_CARDS
    )
    page.write_text(PAGE.format(cards=cards), encoding="utf-8")

    driver = create_driver(scratch / "profile", headless=args.headless)
    try:
        surface = LiveLinkedInSurface(driver, user_data_dir=scratch / "profile")
        driver.get(page.as_uri())
        time.sleep(1.0)
        surface.inject_overlay()

        pb_path = ROOT / "state" / "playbook.json"
        pb = (Playbook.load(pb_path) if pb_path.exists()
              else Playbook.seed(datetime.now(timezone.utc)))
        draft, post = _sample_draft()
        surface.update_overlay(
            playbook=pb.to_dict(),
            activity=_sample_activity(datetime.now(timezone.utc)),
            draft=draft, post=post,
            rules_applied=[r["id"] for r in pb.entries("style_rules")
                           if r.get("enabled")],
            why_lines=["tactic=insight: 4/6 — 67% (≥21% at 90%)",
                       "mood=announcement: 2/3 — 67% (≥13% at 90%)",
                       "degree=2nd: 5/9 — 56% (≥28% at 90%)"],
            note="",
        )

        checks = driver.execute_script("""
        var r = document.getElementById('sonar-host').shadowRoot;
        function n(s){ return r.querySelectorAll(s).length; }
        var vis = Array.prototype.map.call(
            r.querySelectorAll('.activity-text,.activity-quote'),
            function(e){ return e.textContent; }).join(' ');
        return {
          mounted: !!r,
          sonarButtons: document.querySelectorAll('.sonar-affordance').length,
          draftCard: n('.sonar-draft-card'),
          activityRows: n('.activity-row'),
          filters: n('.activity-filter'),
          details: n('.activity-details'),
          jsonLeak: /\\{\"|\\$type|urn:li:comment/.test(vis)
        };
        """)
        print(json.dumps(checks, indent=2))

        if args.headless:
            ok = (checks["sonarButtons"] == len(MOCK_CARDS)
                  and checks["draftCard"] == 1
                  and checks["filters"] == 3
                  and not checks["jsonLeak"])
            print("PASS" if ok else "FAIL")
            return 0 if ok else 1

        print(f"\nPreview open at {page}. Ctrl+C to close.")
        deadline = time.monotonic() + args.seconds
        while time.monotonic() < deadline:
            time.sleep(0.5)
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
