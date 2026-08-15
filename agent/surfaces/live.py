"""Live LinkedIn surface — selenium-wire + Chrome + overlay injection.

Implements the ``Surface`` ABC against a real LinkedIn session.  Chrome runs
with a persistent ``user-data-dir`` so the login survives between runs — you
log in by hand once; no credential ever touches this code.

Feed reading uses Voyager API interception (selenium-wire sees responses go
past).  DOM reading is the fallback only.  ``confirm_sent`` observes the human's
actual Enter keystroke by intercepting LinkedIn's Voyager ``POST`` to the
comments endpoint — zero automated sending, and a precise machine-readable
record of what the human actually did, including their edits.

Every selector and every interception has a failure path that produces a neutral
value and continues.  A DOM change must never crash the tick loop.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from agent.surfaces.base import CommentRef, Draft, Observation, Post, Surface

__all__ = [
    "LiveLinkedInSurface",
    "parse_voyager_feed",
    "is_comment_creation_request",
    "extract_comment_urn",
    "extract_request_text",
    "text_matches_staged",
    "parse_thread_observations",
    "classify_mood_seniority",
    "build_overlay_state",
    "create_driver",
]

log = logging.getLogger("sonar.live")

# ── constants ──────────────────────────────────────────────────────────

DEFAULT_MOOD = "asking"
DEFAULT_SENIORITY = "ic"
DEGREE_MAP = {"1ST": "1st", "2ND": "2nd", "3RD": "3rd",
              "FIRST": "1st", "SECOND": "2nd", "THIRD": "3rd"}
VALID_MOODS = frozenset({"venting", "asking", "announcement", "celebrating"})
VALID_SENIORITY = frozenset({"cto", "vp", "head", "ic"})

MOOD_CLASSIFICATION_SYSTEM = (
    "You classify LinkedIn posts by the author's mood and seniority level. "
    "Return ONLY JSON."
)
MOOD_CLASSIFICATION_USER = (
    "Classify this LinkedIn post.\n"
    "Author: {author}\nHeadline: {headline}\nPost: {text}\n\n"
    'Return JSON with keys "mood" (one of "venting", "asking", '
    '"announcement", "celebrating") and "seniority" (one of "cto", "vp", '
    '"head", "ic").'
)
MOOD_CLASSIFICATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "mood": {"type": "string"},
        "seniority": {"type": "string"},
    },
    "required": ["mood", "seniority"],
}


# ── tiny helpers ───────────────────────────────────────────────────────

def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _decode_body(body: Any) -> str:
    if body is None:
        return ""
    if isinstance(body, bytes):
        return body.decode("utf-8", errors="replace")
    return str(body)


def _response_text(response: Any) -> str:
    """Decode a selenium-wire response body to text.

    selenium-wire hands back the body exactly as it came off the wire, still
    gzip/brotli compressed — LinkedIn serves ``br`` — so a naive utf-8 decode
    yields binary noise and every ``json.loads`` fails.  This consults
    Content-Encoding and inflates first, falling back to the raw bytes when
    there is no encoding (or when a stub object has none of this machinery).
    """
    if response is None:
        return ""
    body = getattr(response, "body", b"")
    if not body:
        return ""
    encoding = ""
    try:
        headers = getattr(response, "headers", None)
        if headers is not None:
            encoding = (headers.get("Content-Encoding") or "").strip()
    except Exception:
        encoding = ""
    if encoding and encoding.lower() != "identity":
        try:
            from seleniumwire.utils import decode as sw_decode

            body = sw_decode(body, encoding)
        except Exception:
            log.debug("Could not decode %s body", encoding, exc_info=True)
    return _decode_body(body)


def _extract_hashtags(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"#\w+", text))


# "19h", "2d", "3 weeks ago", "1mo •" — LinkedIn's relative age stamps.
_AGE_RE = re.compile(
    r"(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours|"
    r"d|day|days|w|wk|wks|week|weeks|mo|month|months|y|yr|yrs|year|years)"
    r"\b(?:\s*(?:ago|•))?",
    re.I,
)
_AGE_UNITS = {
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
    "w": 604800, "wk": 604800, "wks": 604800, "week": 604800, "weeks": 604800,
    "mo": 2592000, "month": 2592000, "months": 2592000,
    "y": 31536000, "yr": 31536000, "yrs": 31536000,
    "year": 31536000, "years": 31536000,
}
_CHROME_WORDS = frozenset({
    "follow", "following", "connect", "message", "•", "promoted",
    "see more", "…see more", "load more comments",
})


def _parse_age(text: str):
    """"19h" → ``timedelta(hours=19)``.  ``None`` when the line is not an age."""
    m = _AGE_RE.fullmatch(text.strip())
    if m is None:
        return None
    try:
        from datetime import timedelta

        return timedelta(seconds=int(m.group(1)) * _AGE_UNITS[m.group(2).lower()])
    except Exception:
        return None


def _count_from_labels(labels: list[str], keywords: tuple[str, ...]) -> int:
    """Pull a count out of aria-labels like "298 reactions" / "15 comments"."""
    for label in labels:
        lo = label.lower()
        if any(k in lo for k in keywords):
            m = re.search(r"([\d,]+)", label)
            if m:
                try:
                    return int(m.group(1).replace(",", ""))
                except ValueError:
                    continue
    return 0


def _normalize_degree(raw: str) -> str:
    return DEGREE_MAP.get(str(raw).upper().strip(), str(raw).lower())


def _deep_get(obj: Any, *keys: str, default: Any = None) -> Any:
    for key in keys:
        if isinstance(obj, dict):
            obj = obj.get(key, default)
        else:
            return default
    return obj


def _find_included_by_type(data: dict, type_fragment: str) -> list[dict]:
    results: list[dict] = []
    for item in data.get("included", []):
        item_type = item.get("$type", "")
        if type_fragment in item_type:
            results.append(item)
    return results


def _find_included_by_urn(data: dict, urn: str) -> dict | None:
    for item in data.get("included", []):
        if item.get("entityUrn") == urn:
            return item
    return None


def _extract_text(field: Any) -> str:
    """Extract plain text from various Voyager text-field shapes."""
    if isinstance(field, str):
        return field
    if isinstance(field, dict):
        for key in ("text", "value", "content"):
            if key in field:
                val = field[key]
                if isinstance(val, str):
                    return val
                if isinstance(val, dict):
                    return _extract_text(val)
        for key in field:
            if "Text" in key and isinstance(field[key], dict):
                return _extract_text(field[key])
    return str(field) if field else ""


# LinkedIn's current web app ships hashed CSS class names (``_4f351207``,
# ``_479a3dfc``…) that change every build, so class-based selectors are dead on
# arrival.  What *is* stable is semantics: the activity urn appears in a
# ``componentkey``/``id``/``data-id`` attribute, cards are ``role="listitem"``,
# member links are ``/in/<slug>``, and counts sit in aria-labels.  Everything
# below keys off those instead of styling.
CARD_SELECTOR = (
    "[componentkey*='urn:li:activity'], [id*='urn:li:activity'], "
    "[data-id^='urn:li:activity'], [data-urn^='urn:li:activity'], "
    ".feed-shared-update-v2, .update-v2, div.fie-impression-container"
)
POST_URN_RE = r"urn:li:(?:activity|share|ugcPost):\d+"

# Shared JS: find the card root for a urn.  Several nested elements carry the
# same urn, so take the tallest, then climb to the enclosing list item — that
# is the whole post, header through social counts.
FIND_CARD_JS_FN = r"""
function sonarFindCard(urn) {
  var best = null;
  var all = document.querySelectorAll('[componentkey],[id],[data-id],[data-urn],[href]');
  for (var i = 0; i < all.length; i++) {
    var e = all[i], hit = false;
    for (var j = 0; j < e.attributes.length; j++) {
      if ((e.attributes[j].value || '').indexOf(urn) !== -1) { hit = true; break; }
    }
    if (!hit) continue;
    if (!best || e.offsetHeight > best.offsetHeight) best = e;
  }
  if (!best) return null;
  var li = best.closest('[role="listitem"]');
  // Prefer the tallest listitem ancestor: the innermost one is often just the
  // actor block, not the post.
  var node = li || best, top = node;
  while (node && node !== document.body) {
    if (node.getAttribute && node.getAttribute('role') === 'listitem'
        && node.offsetHeight > top.offsetHeight) top = node;
    node = node.parentElement;
  }
  return top;
}
"""

# Injected once per mount.  Puts a Sonar button on each card and pushes a
# draft_for_post event when one is clicked.  Re-runs safely — cards carry a
# __sonarHooked flag.
# Styles for the in-page button.  It lives in LinkedIn's DOM, not the shadow
# root, so it cannot use the overlay stylesheet — and inline cssText cannot
# express :hover or keyframes.  A single <style> in the page head can.
AFFORDANCE_CSS = """
.sonar-affordance{display:inline-flex;align-items:center;gap:6px;
  padding:6px 14px;border-radius:999px;cursor:pointer;
  border:1px solid #2fe6a0;background:#0a1128;color:#2fe6a0;
  font:600 12px/1 system-ui,-apple-system,sans-serif;letter-spacing:.06em;
  text-transform:uppercase;vertical-align:middle;
  transition:background .15s ease,box-shadow .15s ease,transform .1s ease;}
.sonar-affordance:hover{background:#132a3f;box-shadow:0 0 0 3px rgba(47,230,160,.18);}
.sonar-affordance:active{transform:translateY(1px);}
.sonar-affordance:disabled{cursor:default;opacity:.85;}
.sonar-affordance svg{width:13px;height:13px;flex:none;}
.sonar-affordance-dot{width:7px;height:7px;border-radius:50%;background:#2fe6a0;
  animation:sonar-pulse 1s ease-in-out infinite;}
@keyframes sonar-pulse{0%,100%{opacity:1;}50%{opacity:.25;}}
.sonar-affordance-float{position:absolute;top:10px;right:52px;z-index:20;}
"""

FEED_OBSERVER_JS = FIND_CARD_JS_FN + r"""
if (typeof SonarOverlay !== 'undefined') {
  var URN_RE = /urn:li:(?:activity|ugcPost|share):\d+/;
  window.__sonarFindCard = sonarFindCard;

  if (!document.getElementById('sonar-affordance-css')) {
    var st = document.createElement('style');
    st.id = 'sonar-affordance-css';
    st.textContent = arguments[0];
    document.head.appendChild(st);
  }

  var SPARK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor"'
    + ' stroke-width="2" stroke-linecap="round" stroke-linejoin="round"'
    + ' aria-hidden="true"><path d="M12 3l1.9 5.8L20 10.7l-5.1 1.9L13 18l-1.9-5.4'
    + 'L6 10.7l5.1-1.9Z"/></svg>';

  function setIdle(btn) {
    btn.disabled = false;
    btn.innerHTML = SPARK + '<span>Sonar</span>';
  }
  function setBusy(btn) {
    btn.disabled = true;
    btn.innerHTML = '<span class="sonar-affordance-dot"></span><span>Drafting…</span>';
  }

  /* Anchor the button where the user actually is.  Pinned to the top-right of
     the card it sat above the fold of a long post while the user was down at
     the comment box.  The comment editor only exists after the panel is
     opened, so placement is re-evaluated on every sweep. */
  function anchorFor(card) {
    var box = card.querySelector('[contenteditable="true"]');
    if (box) return { node: box, mode: 'before' };
    var btns = card.querySelectorAll('button[aria-label]');
    for (var i = 0; i < btns.length; i++) {
      if (/comment/i.test(btns[i].getAttribute('aria-label') || '')) {
        return { node: btns[i], mode: 'after' };
      }
    }
    return { node: card, mode: 'float' };
  }

  function place(card, btn) {
    var a = anchorFor(card);
    var key = a.mode + ':' + (a.node.id || a.node.tagName) + ':'
            + (a.node.getAttribute && a.node.getAttribute('aria-label') || '');
    if (btn.__sonarAnchor === key && btn.isConnected) return;
    btn.__sonarAnchor = key;
    btn.classList.toggle('sonar-affordance-float', a.mode === 'float');
    if (a.mode === 'float') {
      if (getComputedStyle(card).position === 'static') card.style.position = 'relative';
      card.appendChild(btn);
    } else if (a.mode === 'before') {
      a.node.parentNode.insertBefore(btn, a.node);
    } else {
      a.node.parentNode.insertBefore(btn, a.node.nextSibling);
    }
  }

  function attach(urn) {
    var card = sonarFindCard(urn);
    if (!card) return;
    var btn = card.__sonarBtn;
    if (!btn) {
      btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'sonar-affordance';
      btn.setAttribute('data-sonar', '');
      btn.setAttribute('aria-label', 'Draft a Sonar reply for this post');
      setIdle(btn);
      btn.addEventListener('click', function (e) {
        e.preventDefault(); e.stopPropagation();
        setBusy(btn);
        SonarOverlay.emit({ type: 'draft_for_post', post_id: urn });
        SonarOverlay.open();
        setTimeout(function () { setIdle(btn); }, 25000);
      });
      card.__sonarBtn = btn;
    }
    place(card, btn);
  }

  function sweep() {
    var seen = {};
    document.querySelectorAll('[componentkey],[id],[data-id],[data-urn]').forEach(function (e) {
      for (var i = 0; i < e.attributes.length; i++) {
        var m = URN_RE.exec(e.attributes[i].value || '');
        if (m) { if (!seen[m[0]]) { seen[m[0]] = 1; attach(m[0]); } break; }
      }
    });
  }

  if (window.__sonarObs) window.__sonarObs.disconnect();
  var pending = null;
  window.__sonarObs = new MutationObserver(function () {
    // The feed mutates constantly; coalesce so a sweep is not run per node.
    if (pending) return;
    pending = setTimeout(function () { pending = null; sweep(); }, 250);
  });
  window.__sonarObs.observe(document.body, { childList: true, subtree: true });
  sweep();
}
"""


# Returns raw material for one card rather than finished fields: the visible
# text lines, member links, aria-labels and time text.  Assembling a Post from
# that happens in Python, where it can be tested and iterated on without a
# browser round-trip.
READ_CARD_JS = FIND_CARD_JS_FN + r"""
var urn = arguments[0];
var card = sonarFindCard(urn);
if (!card) return null;

var lines = (card.innerText || '').split('\n')
  .map(function (s) { return s.trim(); })
  .filter(function (s) { return s.length > 0; });

var profiles = [];
card.querySelectorAll('a[href*="/in/"]').forEach(function (a) {
  var m = /\/in\/([^\/?#]+)/.exec(a.getAttribute('href') || '');
  if (m) profiles.push({ slug: m[1], text: (a.innerText || '').trim().split('\n')[0] });
});

var labels = [];
card.querySelectorAll('button,[aria-label]').forEach(function (b) {
  var l = b.getAttribute('aria-label');
  if (l) labels.push(l);
});

return {
  urn: urn,
  height: card.offsetHeight,
  role: card.getAttribute('role') || '',
  lines: lines.slice(0, 40),
  profiles: profiles.slice(0, 6),
  labels: labels.slice(0, 30)
};
"""

# Enumerates every post currently rendered, newest-first in DOM order.
LIST_CARDS_JS = r"""
var URN = /urn:li:(?:activity|ugcPost|share):\d+/;
var seen = {}, out = [];
document.querySelectorAll('[componentkey],[id],[data-id],[data-urn]').forEach(function (e) {
  for (var i = 0; i < e.attributes.length; i++) {
    var m = URN.exec(e.attributes[i].value || '');
    if (m) {
      if (!seen[m[0]]) { seen[m[0]] = 1; out.push(m[0]); }
      break;
    }
  }
});
return out;
"""

# LinkedIn's feed scrolls <main>, not the document — window.scrollBy and
# scrollingElement.scrollTop both do nothing (html scrollHeight == clientHeight).
SCROLL_FEED_JS = r"""
var px = arguments[0] || 1200;
var best = null;
document.querySelectorAll('main,div,section').forEach(function (e) {
  if (e.scrollHeight > e.clientHeight + 300) {
    var s = getComputedStyle(e);
    if (/auto|scroll/.test(s.overflowY)) {
      if (!best || e.scrollHeight > best.scrollHeight) best = e;
    }
  }
});
var target = best || document.scrollingElement || document.documentElement;
var before = target.scrollTop;
target.scrollTop = before + px;
return { before: before, after: target.scrollTop, max: target.scrollHeight,
         tag: target.tagName.toLowerCase() };
"""


# GraphQL queryIds that carry actual feed updates.  Matched case-insensitively
# against the query string; LinkedIn appends a build hash after the dot
# (``voyagerFeedDashMainFeed.5e79c576…``) so we match the prefix only.
FEED_QUERY_IDS = (
    "feeddashmainfeed",
    "feeddashupdates",
    "feeddashprofileupdates",
)
# queryIds that also live under /voyager/api/ and also say "feed", but carry
# navigation chrome, ad tracking and messaging rather than posts.
NOT_FEED_MARKERS = (
    "globalnav", "thirdpartyidsync", "messaging", "notification",
    "chameleon", "mysettings", "lego", "awaystatus", "mailbox",
    "featureaccess", "identitydashprofiles", "jobseeker", "coachdash",
)


def _is_voyager_feed_url(url: str) -> bool:
    """True only for Voyager calls that actually carry feed updates.

    Deliberately strict.  The naive "voyager and feed in the url" test also
    accepts ``platform.linkedin.com/litms/utag/voyager-web-feed/utag.js`` — a
    static analytics script — and every nav/ad-sync GraphQL call, which is
    what made the first diagnostic run come back with four useless hits.
    """
    lo = url.lower()
    if "/voyager/api/" not in lo:
        return False
    if "comment" in lo or any(m in lo for m in NOT_FEED_MARKERS):
        return False
    if any(q in lo for q in FEED_QUERY_IDS):
        return True
    # Pre-GraphQL REST shape, still served in some builds.
    return "feed/updates" in lo or "identitydashprofileupdates" in lo


def _is_voyager_comment_url(url: str) -> bool:
    lo = url.lower()
    return "voyager" in lo and "comment" in lo


# ═══════════════════════════════════════════════════════════════════════
# Voyager feed → Post
# ═══════════════════════════════════════════════════════════════════════

def parse_voyager_feed(data: dict) -> list[Post]:
    """Parse a Voyager feed response into ``Post`` dataclasses.

    Tolerant: tries multiple response shapes, returns ``[]`` on any failure.
    """
    posts: list[Post] = []
    try:
        # Strategy 1: UpdateV2 entities
        for update in _find_included_by_type(data, "UpdateV2"):
            p = _parse_update_v2(update, data)
            if p:
                posts.append(p)
        # Strategy 2: FeedUpdate wrappers
        if not posts:
            for fu in _find_included_by_type(data, "FeedUpdate"):
                inner = fu.get("updateV2", fu)
                p = _parse_update_v2(inner, data)
                if p:
                    posts.append(p)
        # Strategy 3: resolve *elements URNs
        if not posts:
            for urn in _deep_get(data, "data", "*elements", default=[]):
                entity = _find_included_by_urn(data, urn)
                if entity:
                    p = _parse_update_v2(entity, data)
                    if p:
                        posts.append(p)
    except Exception:
        log.debug("Voyager feed parse failed", exc_info=True)
    return posts


def _parse_update_v2(update: dict, _full: dict) -> Post | None:
    try:
        raw_urn = update.get("entityUrn", "") or update.get("updateMetadata", {}).get("urn", "")
        if not raw_urn:
            return None
        # Extract the inner activity/share URN from fsd_updateV2 wrappers
        m = re.search(r"(urn:li:(?:activity|share|ugcPost):\d+)", raw_urn)
        # Guard against non-feed collections.  The notifications payload is
        # also {data:{*elements}, included:[…]} with 10 "Card" entities, and
        # strategy 3 happily turned those into 10 phantom posts.
        if m is None and "Update" not in str(update.get("$type", "")):
            return None
        urn = m.group(1) if m else raw_urn

        actor = update.get("actor", {})
        member = actor.get("com.linkedin.voyager.feed.MemberActor", actor)
        author_name = _extract_text(member.get("name", ""))
        author_headline = _extract_text(member.get("headline", ""))
        author_urn = member.get("entityUrn", "")
        author_id = author_urn.split(":")[-1] if author_urn else urn.split(":")[-1]
        degree = _normalize_degree(member.get("connectionDegree", "3RD"))

        text = _extract_text(update.get("commentary", {}))

        ts = update.get("publishedAt", 0)
        if isinstance(ts, (int, float)) and ts > 1e12:
            posted_at = datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
        elif isinstance(ts, (int, float)) and ts > 0:
            posted_at = datetime.fromtimestamp(ts, tz=timezone.utc)
        else:
            posted_at = _utc_now()

        social = update.get("socialDetail", {})
        counts = social.get("totalSocialActivityCounts", {})
        reactions = int(counts.get("numLikes", 0))
        comments = int(counts.get("numComments", 0))

        return Post(
            id=urn, author=author_name or "Unknown", author_id=author_id,
            headline=author_headline or "", text=text or "",
            posted_at=posted_at, degree=degree,
            seniority=DEFAULT_SENIORITY, mood=DEFAULT_MOOD,
            hashtags=_extract_hashtags(text or ""),
            reactions=reactions, comments=comments,
        )
    except Exception:
        return None


# ═══════════════════════════════════════════════════════════════════════
# Comment-request matching  (the hinge — spec §10)
# ═══════════════════════════════════════════════════════════════════════

# LinkedIn's SDUI layer POSTs for *reads* too — opening a comment panel fires
# ``…comments.fetchComment``.  Matching those recorded a send that never
# happened and pushed the reply payload into the learning loop.
NOT_CREATE_MARKERS = (
    "fetch", "get", "render", "sortorder", "load", "list", "count", "seen",
)


def is_comment_creation_request(request: Any) -> bool:
    """Whether *request* is the human actually creating a comment.

    A POST whose URL merely mentions "comment" is not enough: the feed's
    server-driven-UI layer POSTs to fetch comments as well, and treating a read
    as a send is worse than missing one — it fabricates an audit record and
    corrupts the playbook.
    """
    if getattr(request, "method", "").upper() != "POST":
        return False
    url = getattr(request, "url", "")
    lo = url.lower()
    if "comment" not in lo:
        return False
    if any(m in lo for m in NOT_CREATE_MARKERS):
        return False
    resp = getattr(request, "response", None)
    if resp is None:
        return False
    body = _response_text(resp)
    return "urn:li:comment" in body or "urn:li%3Acomment" in body


def extract_comment_urn(request: Any) -> str | None:
    """Extract the comment URN from a creation response (JSON or regex)."""
    resp = getattr(request, "response", None)
    if resp is None:
        return None
    raw = _response_text(resp)
    try:
        d = json.loads(raw)
        for key in ("id", "entityUrn"):
            val = str(d.get(key, ""))
            if "urn:li:comment" in val or "urn:li%3Acomment" in val:
                return val.replace("%3A", ":")
    except (json.JSONDecodeError, AttributeError):
        pass
    for pat in (r"urn:li:comment[^\s\"'\\}]+", r"urn:li%3Acomment[^\s\"'\\}]+"):
        m = re.search(pat, raw)
        if m:
            return m.group(0).replace("%3A", ":")
    return None


def extract_request_text(request: Any) -> str:
    """Extract the human's comment text from the Voyager POST body.

    Returns ``""`` when the text cannot be located.  It emphatically does NOT
    fall back to returning the raw body: that body is a JSON payload, and it
    used to flow into ``CommentRef.final_text`` → "the human edited the draft"
    → ``learning.ingest_edit(before=<prose>, after=<JSON blob>)``, from which
    the induction model concluded the user wanted replies written as raw
    technical payloads.  Callers treat "" as "no edit detected"
    (``_build_comment_ref`` falls back to the draft text).
    """
    body = _decode_body(getattr(request, "body", ""))
    try:
        d = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return ""
    paths = [
        ("commentary",), ("message",), ("text",),
        ("commentary", "text"), ("message", "text"),
        # Current Voyager comment-create shapes.
        ("comment", "text"), ("value", "text"),
        ("commentary", "values"), ("message", "attributedText", "text"),
        ("commentary", "attributedText", "text"),
    ]
    for path in paths:
        v: Any = d
        for k in path:
            v = v.get(k) if isinstance(v, dict) else None
            if v is None:
                break
        if isinstance(v, str) and v.strip():
            return v
    return ""


def text_matches_staged(request_text: str, staged_text: str) -> bool:
    """Loose match: handles encoding / whitespace differences."""
    if not staged_text:
        return True
    norm_body = " ".join(request_text.split())
    norm_staged = " ".join(staged_text.split())
    if norm_staged in norm_body:
        return True
    # ≥ 80 % word overlap
    staged_words = set(norm_staged.lower().split())
    body_lo = norm_body.lower()
    if staged_words and sum(1 for w in staged_words if w in body_lo) / len(staged_words) >= 0.8:
        return True
    return False


# ═══════════════════════════════════════════════════════════════════════
# Thread / observation parsing
# ═══════════════════════════════════════════════════════════════════════

def parse_thread_observations(
    thread_data: dict,
    comment_urns: list[str],
    poster_author_urn: str,
) -> dict[str, dict[str, Any]]:
    """Parse a Voyager thread response → per-comment observation data.

    Returns ``{ref_urn: {"replies": int, "poster_replied": bool, "reactions": int}}``.
    """
    result: dict[str, dict[str, Any]] = {}
    try:
        all_comments: list[dict] = []
        for item in thread_data.get("included", []):
            itype = item.get("$type", "")
            urn = item.get("entityUrn", "")
            if "Comment" in itype or "comment" in urn.lower():
                all_comments.append(item)

        # Also walk *elements to find comments referenced by URN
        elem_urns = _deep_get(thread_data, "data", "*elements", default=[])
        for eurn in elem_urns:
            entity = _find_included_by_urn(thread_data, eurn)
            if entity and entity not in all_comments:
                all_comments.append(entity)

        for ref_urn in comment_urns:
            replies = 0
            poster_replied = False
            # Check if our comment exists in the thread
            our_comment = None
            for c in all_comments:
                if c.get("entityUrn", "") == ref_urn:
                    our_comment = c
                    break
            # Only count replies if we found our comment in the thread
            if our_comment is not None:
                for c in all_comments:
                    c_urn = c.get("entityUrn", "")
                    # Skip our own comment
                    if c_urn == ref_urn:
                        continue
                    # Get actor URN
                    actor = c.get("actor", {})
                    actor_urn = ""
                    for v in actor.values():
                        if isinstance(v, dict):
                            actor_urn = v.get("entityUrn", "") or actor_urn
                    if not actor_urn:
                        actor_urn = actor.get("entityUrn", "")
                    # Count as reply
                    replies += 1
                    # Check if the poster is among repliers
                    if poster_author_urn and poster_author_urn in actor_urn:
                        poster_replied = True

            social = thread_data.get("socialDetail", {})
            counts = social.get("totalSocialActivityCounts", {})
            reactions = int(counts.get("numLikes", 0))

            result[ref_urn] = {
                "replies": replies,
                "poster_replied": poster_replied,
                "reactions": reactions,
            }
    except Exception:
        log.debug("Thread observation parse failed", exc_info=True)

    for urn in comment_urns:
        result.setdefault(urn, {"replies": 0, "poster_replied": False, "reactions": 0})
    return result


# ═══════════════════════════════════════════════════════════════════════
# Mood / seniority classification
# ═══════════════════════════════════════════════════════════════════════

def classify_mood_seniority(
    post: Post,
    classifier: Callable | None = None,
) -> dict[str, str]:
    """Classify mood + seniority.  *classifier* is ``chat_json``-compatible.

    Falls back to neutral defaults on any failure.
    """
    defaults = {"mood": DEFAULT_MOOD, "seniority": DEFAULT_SENIORITY}
    if classifier is None:
        return defaults
    try:
        result = classifier(
            system=MOOD_CLASSIFICATION_SYSTEM,
            user=MOOD_CLASSIFICATION_USER.format(
                author=post.author, headline=post.headline,
                text=post.text[:500],
            ),
            schema=MOOD_CLASSIFICATION_SCHEMA,
            fallback=defaults,
        )
        # chat_json returns LLMResult; its .data is the parsed JSON
        data = getattr(result, "data", result)
        if isinstance(data, dict):
            mood = data.get("mood", DEFAULT_MOOD)
            sen = data.get("seniority", DEFAULT_SENIORITY)
            return {
                "mood": mood if mood in VALID_MOODS else DEFAULT_MOOD,
                "seniority": sen if sen in VALID_SENIORITY else DEFAULT_SENIORITY,
            }
    except Exception:
        log.debug("Mood classification failed", exc_info=True)
    return defaults


# ═══════════════════════════════════════════════════════════════════════
# Mood cache  (atomic writes)
# ═══════════════════════════════════════════════════════════════════════

def _load_mood_cache(path: Path) -> dict[str, dict]:
    try:
        if path.exists():
            with open(path, encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def _save_mood_cache(path: Path, cache: dict[str, dict]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name("." + path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except Exception:
        pass


# ═══════════════════════════════════════════════════════════════════════
# Overlay state assembly
# ═══════════════════════════════════════════════════════════════════════

def build_overlay_state(
    playbook: dict | None,
    activity: list[dict] | None,
    draft: Draft | None,
    *,
    badge: str = "live",
    demo: bool = False,
    post: Post | None = None,
    why_lines: list[str] | None = None,
    rules_applied: list[str] | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Build the state dict consumed by ``SonarOverlay.update()``.

    *post*, *why_lines*, and *rules_applied* enrich the Draft card: the
    targeted person (``post.author`` + headline), the per-axis evidence lines
    from ``scoring.explain``, and the style-rule ids that were applied when
    the draft was composed.
    """
    state: dict[str, Any] = {"badge": badge, "demo": demo, "note": note}
    if playbook is not None:
        state["playbook"] = playbook
    if activity is not None:
        state["activity"] = activity
    # Always send the key. Omitting it meant the panel could never be told a
    # draft is gone: the JS treats `undefined` as "unchanged", so after a
    # Discard the card stayed on screen forever.  `None` is an instruction.
    state["draft"] = None
    if draft is not None:
        draft_state: dict[str, Any] = {
            "post_id": draft.post_id,
            "text": draft.text,
            "tactic": draft.tactic,
            "objective": draft.objective,
            "rationale": draft.rationale,
            "playbook_version": draft.playbook_version,
            "axes_used": dict(draft.axes_used),
        }
        if post is not None:
            if post.headline:
                draft_state["target"] = f"{post.author} — {post.headline}"
            else:
                draft_state["target"] = f"{post.author}"
        if why_lines is not None:
            draft_state["why_lines"] = list(why_lines)
        if rules_applied is not None:
            draft_state["rules_applied"] = list(rules_applied)
        state["draft"] = draft_state
    return state


# ═══════════════════════════════════════════════════════════════════════
# LiveLinkedInSurface
# ═══════════════════════════════════════════════════════════════════════

class LiveLinkedInSurface(Surface):
    """Chrome via selenium-wire with a persistent ``user-data-dir``.

    Parameters
    ----------
    driver
        A ``seleniumwire.webdriver.Chrome`` instance.
    user_data_dir
        Path to the persistent Chrome profile directory.
    mood_cache_path
        Path to ``state/mood_cache.json`` (atomic writes).
    classifier
        A ``chat_json``-compatible callable for mood/seniority classification.
    """

    def __init__(
        self,
        driver: Any,
        *,
        user_data_dir: str | Path,
        mood_cache_path: str | Path | None = None,
        classifier: Callable | None = None,
    ) -> None:
        self._driver = driver
        self._user_data_dir = Path(user_data_dir)
        self._mood_cache_path = (
            Path(mood_cache_path) if mood_cache_path else Path("state/mood_cache.json")
        )
        self._classifier = classifier
        self._stop_event = threading.Event()
        # Distinct from the kill switch: cancels the *current* wait for the
        # human's Enter without pausing the surface, so a Discard or a click on
        # another post takes effect immediately instead of after the timeout.
        self._cancel_wait = threading.Event()
        self._mood_cache: dict[str, dict] = _load_mood_cache(self._mood_cache_path)

        # interceptor buffers (written by the proxy thread, read by the main thread)
        self._feed_responses: list[dict] = []
        self._comment_requests: list[Any] = []
        self._thread_responses: list[dict] = []  # {"url": ..., "data": ...}
        self._all_requests_lock = threading.Lock()

        # most recent parsed feed posts — lets the live loop resolve a staged
        # post's author/headline when building the overlay draft card.
        self._last_posts: list[Post] = []

        # Posts already staged this session.  The author cooldown only covers
        # comments that were actually *sent*, so without this a post the human
        # declined comes straight back round on the next tick, forever.
        self._staged_post_ids: set[str] = set()

        self._overlay_injected = False

        # Pumped once per poll iteration while ``confirm_sent`` is blocked, so
        # the overlay keeps drawing and stays clickable during the (up to
        # ``--timeout``-second) wait for the human's Enter keystroke.
        self.on_wait: Callable[[], None] | None = None

        self._setup_interceptor()

    # ── selenium-wire interceptor ───────────────────────────────────────

    def _setup_interceptor(self) -> None:
        surface = self  # capture for closure

        def _interceptor(request: Any, response: Any) -> None:
            try:
                url = getattr(request, "url", "")
                method = getattr(request, "method", "").upper()

                if _is_voyager_feed_url(url):
                    try:
                        data = json.loads(_response_text(response))
                        surface._feed_responses.append(data)
                    except Exception:
                        pass

                if method == "POST" and "comment" in url.lower():
                    with surface._all_requests_lock:
                        surface._comment_requests.append(request)

                if _is_voyager_comment_url(url):
                    try:
                        data = json.loads(_response_text(response))
                        surface._thread_responses.append({"url": url, "data": data})
                    except Exception:
                        pass
            except Exception:
                pass  # interceptor must never crash

        try:
            self._driver.response_interceptor = _interceptor
        except Exception:
            log.debug("Could not set response interceptor", exc_info=True)

    # ── kill-switch-aware waits ─────────────────────────────────────────

    def _interruptible_wait(self, seconds: float) -> bool:
        """Wait *seconds* in ~200 ms increments; return True if stopped."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self._stop_event.wait(0.2):
                return True
        return False

    def _poll_until(
        self,
        predicate: Callable,
        timeout_s: float,
        interval: float = 0.2,
    ) -> Any:
        """Poll *predicate()* until truthy or timeout; check stop_event."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self._stop_event.wait(interval):
                return None
            try:
                result = predicate()
                if result:
                    return result
            except Exception:
                pass
        return None

    # ── pause / resume ──────────────────────────────────────────────────

    def cancel_wait(self) -> None:
        """Abort the in-flight ``confirm_sent`` without pausing the surface."""
        self._cancel_wait.set()

    def pause_polling(self) -> None:
        self._stop_event.set()

    def resume_polling(self) -> None:
        self._stop_event.clear()

    # ── Surface.now() ───────────────────────────────────────────────────

    def now(self) -> datetime:
        return _utc_now()

    # ── Surface.list_opportunities() ────────────────────────────────────

    def list_opportunities(self, limit: int) -> list[Post]:
        try:
            if self._feed_responses:
                latest = self._feed_responses[-1]
                posts = parse_voyager_feed(latest)
                if posts:
                    self._feed_responses.clear()
                    posts = [self._enrich_post(p) for p in posts]
                    self._last_posts = posts
                    return self._unstaged(posts)[:limit]
            posts = self._fallback_read_feed()
            if posts:
                self._last_posts = posts
            return self._unstaged(posts)[:limit]
        except Exception:
            log.debug("list_opportunities failed", exc_info=True)
            return []

    @staticmethod
    def post_from_material(material: dict) -> Post | None:
        """Assemble a ``Post`` from the raw card material read out of the DOM.

        Pure and browser-free so it can be tested against captured fixtures.
        The layout it assumes is the one LinkedIn actually renders:

            Mitchell Hashimoto            <- author (often duplicated)
            Co-founder of Superlogical…   <- headline
            19h                           <- age
            <post body, the longest line>
            298 · 15 comments             <- counts, also in aria-labels
        """
        if not material:
            return None
        urn = material.get("urn") or ""
        if not urn:
            return None
        lines = [str(x) for x in (material.get("lines") or [])]
        profiles = material.get("profiles") or []
        labels = [str(x) for x in (material.get("labels") or [])]

        author = ""
        for p in profiles:
            if (p.get("text") or "").strip():
                author = p["text"].strip()
                break
        if not author and lines:
            author = lines[0]
        author_id = (profiles[0].get("slug") if profiles else "") or ""

        # Headline: first line after the author that is not a repeat, not an
        # age stamp, and not a bare status word.
        headline = ""
        seen_author = False
        for ln in lines[:8]:
            if ln == author:
                seen_author = True
                continue
            if not seen_author:
                continue
            if _AGE_RE.fullmatch(ln) or ln.lower() in _CHROME_WORDS:
                continue
            headline = ln
            break

        # Body: the longest line that is not the headline.
        body = ""
        for ln in sorted(lines, key=len, reverse=True):
            if ln != headline and len(ln) > len(body):
                body = ln
                break

        posted_at = _utc_now()
        for ln in lines[:8]:
            delta = _parse_age(ln)
            if delta is not None:
                posted_at = _utc_now() - delta
                break

        degree = "3rd"
        for ln in lines[:8] + labels:
            m = re.search(r"\b(1st|2nd|3rd)\b", ln, re.I)
            if m:
                degree = m.group(1).lower()
                break

        reactions = _count_from_labels(labels, ("reaction", "like"))
        comments = _count_from_labels(labels, ("comment",))

        return Post(
            id=urn, author=author or "Unknown",
            author_id=author_id or urn.split(":")[-1],
            headline=headline, text=body, posted_at=posted_at,
            degree=_normalize_degree(degree),
            seniority=DEFAULT_SENIORITY, mood=DEFAULT_MOOD,
            hashtags=_extract_hashtags(body),
            reactions=reactions, comments=comments,
        )

    def list_rendered_post_ids(self) -> list[str]:
        """Activity urns for every post currently rendered, in DOM order."""
        try:
            ids = self._driver.execute_script(LIST_CARDS_JS)
            return [str(i) for i in ids] if isinstance(ids, list) else []
        except Exception:
            log.debug("list_rendered_post_ids failed", exc_info=True)
            return []

    def scroll_feed(self, px: int = 1200) -> dict:
        """Scroll the feed's own container.  Returns before/after scrollTop."""
        try:
            return self._driver.execute_script(SCROLL_FEED_JS, px) or {}
        except Exception:
            return {}

    def read_post(self, post_id: str) -> Post | None:
        """Resolve *post_id* to a ``Post``, preferring already-parsed feed data.

        Falls back to reading the card out of the DOM, which is the path the
        per-card Sonar button relies on — it must work even when the Voyager
        feed parser returns nothing.
        """
        cached = self.last_post(post_id)
        if cached is not None:
            return cached
        material = self._read_card_from_dom(post_id)
        post = self.post_from_material(material or {})
        if post is None:
            return None
        post = self._enrich_post(post)
        self._last_posts = [p for p in self._last_posts if p.id != post_id] + [post]
        return post

    def _read_card_from_dom(self, post_id: str) -> dict | None:
        """Scrape one feed card's visible fields.  ``None`` if not found."""
        try:
            return self._driver.execute_script(READ_CARD_JS, post_id)
        except Exception:
            log.debug("_read_card_from_dom failed for %s", post_id, exc_info=True)
            return None

    def _unstaged(self, posts: list[Post]) -> list[Post]:
        """Drop posts already staged this session (see ``_staged_post_ids``)."""
        return [p for p in posts if p.id not in self._staged_post_ids]

    def last_post(self, post_id: str) -> Post | None:
        """Return the most recently parsed ``Post`` with *post_id*, if any."""
        for p in self._last_posts:
            if p.id == post_id:
                return p
        return None

    def _enrich_post(self, post: Post) -> Post:
        """Add cached or classified mood/seniority."""
        mood, sen = self._classify_post(post)
        return Post(
            id=post.id, author=post.author, author_id=post.author_id,
            headline=post.headline, text=post.text, posted_at=post.posted_at,
            degree=post.degree, seniority=sen, mood=mood,
            hashtags=post.hashtags, reactions=post.reactions,
            comments=post.comments,
        )

    def _classify_post(self, post: Post) -> tuple[str, str]:
        key = post.id
        if key in self._mood_cache:
            c = self._mood_cache[key]
            return c.get("mood", DEFAULT_MOOD), c.get("seniority", DEFAULT_SENIORITY)
        result = classify_mood_seniority(post, self._classifier)
        self._mood_cache[key] = result
        _save_mood_cache(self._mood_cache_path, self._mood_cache)
        return result["mood"], result["seniority"]

    def _fallback_read_feed(self) -> list[Post]:
        """Read the rendered feed straight from the DOM.

        No longer a fallback in practice: LinkedIn's current build serves the
        first page of posts inside the app shell and never issues a
        ``FeedDashMainFeed`` call we can intercept, so this is the primary
        path.  Returns ``[]`` on any failure.
        """
        posts: list[Post] = []
        try:
            for urn in self.list_rendered_post_ids()[:20]:
                try:
                    material = self._read_card_from_dom(urn)
                    post = self.post_from_material(material or {})
                    if post is not None:
                        posts.append(self._enrich_post(post))
                except Exception:
                    continue
        except Exception:
            return []
        return posts

    def _parse_dom_card(self, card: Any) -> Post | None:
        try:
            urn = card.get_attribute("data-urn") or card.get_attribute("id") or ""
            if not urn:
                return None

            def _sel(css: str) -> str:
                try:
                    return card.find_element("css selector", css).text.strip()
                except Exception:
                    return ""

            author = _sel(".feed-shared-actor__name, .update-components-actor__name")
            headline = _sel(".feed-shared-actor__description, .update-components-actor__description")
            text = _sel(".feed-shared-text, .update-components-text, .feed-shared-update-v2__description")

            def _count(css: str) -> int:
                try:
                    raw = card.find_element("css selector", css).text
                    return int(re.sub(r"[^\d]", "", raw) or 0)
                except Exception:
                    return 0

            reactions = _count(".social-counts-reactions__count, .social-details-social-counts__reactions-count")
            comments = _count(".social-counts-comments__count, .social-details-social-counts__comments-count")

            return Post(
                id=urn, author=author or "Unknown",
                author_id=urn.split(":")[-1] if urn else "",
                headline=headline or "", text=text or "",
                posted_at=_utc_now(), degree="3rd",
                seniority=DEFAULT_SENIORITY, mood=DEFAULT_MOOD,
                hashtags=_extract_hashtags(text),
                reactions=reactions, comments=comments,
            )
        except Exception:
            return None

    # ── Surface.stage_comment() ─────────────────────────────────────────

    def stage_comment(self, post_id: str, text: str) -> Draft:
        """Type *text* into the real comment box — does NOT send."""
        try:
            box = self._find_comment_box(post_id)
            if box is not None:
                self._clear_box(box)
                box.send_keys(text)
            else:
                log.warning("Could not find comment box for %s", post_id)
        except Exception:
            log.debug("stage_comment failed for %s", post_id, exc_info=True)

        self._staged_post_ids.add(post_id)

        return Draft(
            post_id=post_id, text=text, tactic="", objective="",
            rationale="", playbook_version=0, axes_used={},
        )

    @staticmethod
    def _clear_box(box: Any) -> None:
        """Empty the comment box.

        ``WebElement.clear()`` raises ``InvalidElementStateException`` on a
        contenteditable — which LinkedIn's Quill box is — so select-all +
        delete is the path that actually works.  Both are best-effort: a full
        box is recoverable, a draft that never got typed is not.
        """
        try:
            box.clear()
            return
        except Exception:
            pass
        try:
            from selenium.webdriver.common.keys import Keys

            box.send_keys(Keys.CONTROL, "a")
            box.send_keys(Keys.DELETE)
        except Exception:
            log.debug("Could not clear comment box", exc_info=True)

    def clear_comment(self, post_id: str) -> None:
        """Empty the comment box for *post_id*.

        Used on Discard: the draft was typed into LinkedIn's box, so dismissing
        it in the panel has to remove it from the page too. Leaving abandoned
        text sitting in a live comment box is how an accidental Enter becomes a
        published reply.
        """
        try:
            box = self._find_comment_box(post_id)
            if box is not None:
                self._clear_box(box)
        except Exception:
            log.debug("clear_comment failed for %s", post_id, exc_info=True)
        self._staged_post_ids.discard(post_id)

    def _find_comment_box(self, post_id: str) -> Any:
        """Find the comment input for *post_id*.  Returns element or None."""
        selectors = [
            f'[data-urn="{post_id}"] [contenteditable="true"]',
            f'[data-urn="{post_id}"] .comments-comment-box__input',
            f'[data-urn="{post_id}"] .ql-editor',
            f'[id="{post_id}"] [contenteditable="true"]',
            # Broader fallback (first visible)
            '.comments-comment-box__input [contenteditable="true"]',
            '.comment-box [contenteditable="true"]',
        ]
        for sel in selectors:
            try:
                for el in self._driver.find_elements("css selector", sel):
                    try:
                        if el.is_displayed():
                            return el
                    except Exception:
                        continue
            except Exception:
                continue
        return None

    # ── Surface.confirm_sent() ──────────────────────────────────────────

    def confirm_sent(self, draft: Draft, timeout_s: float) -> CommentRef | None:
        """Wait for the human to press Enter.

        Polls selenium-wire's captured requests for a comment-creation POST.
        Returns a ``CommentRef`` (with the human's actual text, which may
        differ from the draft) or ``None`` on timeout.
        """
        with self._all_requests_lock:
            self._comment_requests.clear()
        self._cancel_wait.clear()
        try:
            del self._driver.requests
        except Exception:
            pass

        deadline = time.monotonic() + timeout_s

        while time.monotonic() < deadline:
            if self._stop_event.wait(0.2):
                return None
            if self._cancel_wait.is_set():
                return None

            # Check intercepted requests
            with self._all_requests_lock:
                snapshot = list(self._comment_requests)
            for req in snapshot:
                if self._is_our_send(req, draft):
                    return self._build_comment_ref(req, draft)

            # Fallback: check driver.requests directly
            try:
                for req in list(self._driver.requests):
                    if self._is_our_send(req, draft):
                        return self._build_comment_ref(req, draft)
            except Exception:
                pass

            # Keep the overlay alive while we block here.
            if self.on_wait is not None:
                try:
                    self.on_wait()
                except Exception:
                    log.debug("on_wait hook failed", exc_info=True)

        return None

    @staticmethod
    def _is_our_send(request: Any, draft: Draft) -> bool:
        """A comment-create POST that actually carries comment text.

        The discriminator is *presence of comment text*, deliberately not
        similarity to the draft.  A server-driven-UI ``fetchComment`` POST has
        no text field, so it yields "" and is rejected — that is the phantom
        send.  But the human is free to delete the draft and write something
        completely different, and that total rewrite is the most valuable
        signal the edit channel ever gets; gating on ``text_matches_staged``
        here would throw it away.
        """
        if not is_comment_creation_request(request):
            return False
        return bool(extract_request_text(request))

    def _build_comment_ref(self, request: Any, draft: Draft) -> CommentRef | None:
        try:
            urn = extract_comment_urn(request)
            if not urn:
                urn = f"comment:{draft.post_id}:{int(time.time())}"
            final = extract_request_text(request) or draft.text
            return CommentRef(
                id=urn, post_id=draft.post_id, sent_at=_utc_now(),
                draft=draft, final_text=final,
            )
        except Exception:
            log.debug("_build_comment_ref failed", exc_info=True)
            return None

    # ── Surface.observe() ───────────────────────────────────────────────

    def observe(self, refs: list[CommentRef]) -> list[Observation]:
        if not refs:
            return []
        observations: list[Observation] = []
        by_post: dict[str, list[CommentRef]] = {}
        for ref in refs:
            by_post.setdefault(ref.post_id, []).append(ref)

        for post_id, post_refs in by_post.items():
            try:
                obs_map = self._observe_post(post_id, post_refs)
            except Exception:
                log.debug("observe failed for %s", post_id, exc_info=True)
                obs_map = {}
            now = _utc_now()
            for ref in post_refs:
                obs = obs_map.get(ref.id)
                observations.append(obs if obs else Observation(
                    ref_id=ref.id, observed_at=now,
                    replies=0, poster_replied=False,
                    reactions=0, resolved=False,
                ))
        return observations

    def _observe_post(
        self, post_id: str, refs: list[CommentRef],
    ) -> dict[str, Observation]:
        post_url = self._post_url(post_id)
        if not post_url:
            return {}

        self._thread_responses.clear()
        try:
            self._driver.get(post_url)
        except Exception:
            return {}

        thread_data = self._poll_until(
            lambda: self._find_thread_data(post_id), timeout_s=5.0,
        )

        if thread_data is None:
            return self._observe_post_dom(post_id, refs)

        # Resolve poster author URN from the thread's own post metadata
        poster_urn = self._extract_poster_urn(thread_data, post_id)

        comment_urns = [r.id for r in refs]
        obs_data = parse_thread_observations(thread_data, comment_urns, poster_urn)

        now = _utc_now()
        result: dict[str, Observation] = {}
        for ref in refs:
            d = obs_data.get(ref.id, {})
            result[ref.id] = Observation(
                ref_id=ref.id, observed_at=now,
                replies=d.get("replies", 0),
                poster_replied=d.get("poster_replied", False),
                reactions=d.get("reactions", 0),
                resolved=True,
            )
        return result

    def _observe_post_dom(
        self, post_id: str, refs: list[CommentRef],
    ) -> dict[str, Observation]:
        now = _utc_now()
        result: dict[str, Observation] = {}
        for ref in refs:
            try:
                els = self._driver.find_elements(
                    "css selector",
                    ".comments-comment-item, .comment-list__comment",
                )
                result[ref.id] = Observation(
                    ref_id=ref.id, observed_at=now,
                    replies=len(els), poster_replied=False,
                    reactions=0, resolved=True,
                )
            except Exception:
                result[ref.id] = Observation(
                    ref_id=ref.id, observed_at=now,
                    replies=0, poster_replied=False,
                    reactions=0, resolved=False,
                )
        return result

    def _find_thread_data(self, post_id: str) -> dict | None:
        for resp in self._thread_responses:
            data = resp.get("data", {})
            if post_id in resp.get("url", "") or post_id in json.dumps(data):
                return data
        return None

    def _extract_poster_urn(self, thread_data: dict, post_id: str) -> str:
        """Try to find the original poster's actor URN from included data."""
        for item in thread_data.get("included", []):
            urn = item.get("entityUrn", "")
            if post_id in urn and "comment" not in urn.lower():
                actor = item.get("actor", {})
                for v in actor.values():
                    if isinstance(v, dict):
                        return v.get("entityUrn", "")
                return actor.get("entityUrn", "")
        return ""

    @staticmethod
    def _post_url(post_id: str) -> str | None:
        if "urn:li:activity:" in post_id or "urn:li:share:" in post_id:
            return f"https://www.linkedin.com/feed/update/{post_id}"
        return None

    # ── Overlay injection ───────────────────────────────────────────────

    def _overlay_present(self) -> bool:
        """True when the overlay is still mounted in the *current* document.

        A navigation (the login redirect, or ``observe``'s trip to a post
        permalink) tears down the page and takes the overlay with it, so the
        answer has to come from the live DOM rather than a latched flag.
        """
        try:
            return bool(self._driver.execute_script(
                "var h = document.getElementById('sonar-host');"
                "return !!(h && h.shadowRoot && typeof SonarOverlay !== 'undefined');"
            ))
        except Exception:
            return False

    def inject_overlay(self) -> None:
        if self._overlay_injected and self._overlay_present():
            return
        self._overlay_injected = False
        try:
            overlay_dir = Path(__file__).resolve().parent.parent.parent / "overlay"
            js_path = overlay_dir / "sonar.js"
            if not js_path.exists():
                log.warning("Overlay JS not found at %s", js_path)
                return

            js_code = js_path.read_text(encoding="utf-8")

            # A host that survived from a previous mount already has a shadow
            # root attached; attachShadow would throw on it.  Start clean.
            self._driver.execute_script(
                "var old = document.getElementById('sonar-host');"
                "if (old) old.remove();"
                "var h = document.createElement('div');"
                "h.id = 'sonar-host';"
                "document.body.appendChild(h);"
            )
            self._driver.execute_script(js_code)
            self._driver.execute_script(
                "if (typeof SonarOverlay !== 'undefined')"
                "  SonarOverlay.mount(document.getElementById('sonar-host'));"
            )
            self._overlay_injected = True
            log.info("Overlay injected")
            self._attach_feed_observer()
        except Exception:
            log.debug("inject_overlay failed", exc_info=True)

    def _attach_feed_observer(self) -> None:
        """Put a "Sonar" button on every feed card.

        Clicking one emits ``{"type": "draft_for_post", "post_id": ...}`` onto
        the queue, which the CLI turns into a draft for *that* post.  The post
        id comes off the card itself (``data-id``/``data-urn``, or any activity
        urn nested inside it), so this path does not depend on the Voyager feed
        parser at all.
        """
        try:
            self._driver.execute_script(FEED_OBSERVER_JS, AFFORDANCE_CSS)
        except Exception:
            log.debug("attach feed observer failed", exc_info=True)

    # ── Overlay queue drain ─────────────────────────────────────────────

    def drain_overlay_queue(self) -> list[dict]:
        try:
            events = self._driver.execute_script(
                "var q = window.__sonar_q || [];"
                "window.__sonar_q = [];"
                "return q;"
            )
            return events if isinstance(events, list) else []
        except Exception:
            return []

    # ── Overlay state update ────────────────────────────────────────────

    def update_overlay(
        self,
        playbook: dict | None = None,
        activity: list[dict] | None = None,
        draft: Draft | None = None,
        *,
        post: Post | None = None,
        why_lines: list[str] | None = None,
        rules_applied: list[str] | None = None,
        note: str = "",
    ) -> None:
        try:
            state = build_overlay_state(
                playbook, activity, draft, badge="live", demo=False,
                post=post, why_lines=why_lines, rules_applied=rules_applied,
                note=note,
            )
            self._driver.execute_script(
                "if (typeof SonarOverlay !== 'undefined') SonarOverlay.update(arguments[0]);",
                state,
            )
        except Exception:
            pass

    # ── Cleanup ─────────────────────────────────────────────────────────

    def quit(self) -> None:
        try:
            self._driver.quit()
        except Exception:
            pass


# ═══════════════════════════════════════════════════════════════════════
# Driver factory
# ═══════════════════════════════════════════════════════════════════════

def create_driver(
    user_data_dir: str | Path,
    *,
    headless: bool = False,
    storage_max: int = 500,
) -> Any:
    """Create a selenium-wire Chrome driver with a persistent profile.

    Uses ``seleniumwire.webdriver.Chrome`` so all HTTP traffic is visible.
    """
    from seleniumwire import webdriver as sw_webdriver
    from selenium.webdriver.chrome.options import Options

    options = Options()
    options.add_argument(f"--user-data-dir={user_data_dir}")
    if headless:
        options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-blink-features=AutomationControlled")

    # By default selenium-wire spools every request *and response body* to
    # disk.  A multi-hour LinkedIn session is a lot of bodies, and none of them
    # matter once the interceptor has read them — so keep a small in-memory
    # ring buffer instead.  ``confirm_sent`` only ever looks at the last few
    # seconds of traffic, so 500 is generous.
    sw_options = {
        "request_storage": "memory",
        "request_storage_max_size": storage_max,
    }
    return sw_webdriver.Chrome(options=options, seleniumwire_options=sw_options)
