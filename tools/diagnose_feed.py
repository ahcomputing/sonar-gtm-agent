#!/usr/bin/env python3
"""tools/diagnose_feed.py — find out what Sonar actually sees on the feed.

Read-only.  Nothing is typed, clicked, or sent.

Run 2 established that the feed *does* render (169 activity urns in the raw
HTML) but that no selector matches and no element carries a urn attribute.
So this run stops guessing selectors and instead asks the page directly:

  1. WHERE do the urns live?  Element tag / id / class for each holder.
  2. What does the ancestor chain of a real rendered post look like?
     That chain is the card selector, read off the live page.
  3. Are the urns inside <code> blocks?  LinkedIn server-renders its Voyager
     payload into the HTML, which would mean no API interception is needed.
  4. Why did scrolling do nothing?  scrollY stayed 0 across 8 scrolls, so
     pagination never fired — which is why no MainFeed call was captured.

    ./venv/bin/python -m tools.diagnose_feed
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.surfaces.live import (  # noqa: E402
    _is_voyager_feed_url,
    _response_text,
    create_driver,
    parse_voyager_feed,
)

OUT = ROOT / "state" / "diag"

# ── 1. where do the urns live? ─────────────────────────────────────────
URN_HOLDERS_JS = r"""
var URN = /urn:li:(?:activity|ugcPost|share):\d+/;
var inAttrs = [], inText = [], codes = [];

document.querySelectorAll('*').forEach(function (e) {
  for (var i = 0; i < e.attributes.length; i++) {
    var a = e.attributes[i];
    if (URN.test(a.value)) {
      inAttrs.push(e.tagName.toLowerCase() + ' [' + a.name + '] class="'
                 + (e.className + '').slice(0, 60) + '"');
      break;
    }
  }
  var direct = '';
  for (var j = 0; j < e.childNodes.length; j++) {
    if (e.childNodes[j].nodeType === 3) direct += e.childNodes[j].nodeValue;
  }
  if (URN.test(direct)) {
    inText.push({ tag: e.tagName.toLowerCase(), id: e.id || '',
                  cls: (e.className + '').slice(0, 60), len: direct.length });
  }
});

document.querySelectorAll('code').forEach(function (c) {
  var t = c.textContent || '';
  codes.push({ id: c.id || '(no id)', len: t.length, hasUrn: URN.test(t),
               head: t.slice(0, 90) });
});

return {
  inAttrs: inAttrs.slice(0, 10),
  inTextCount: inText.length,
  inText: inText.slice(0, 12),
  codeCount: codes.length,
  codesWithUrns: codes.filter(function (c) { return c.hasUrn; }).length,
  codes: codes.sort(function (a, b) { return b.len - a.len; }).slice(0, 12)
};
"""

# ── 2. ancestor chain of a genuinely rendered post ─────────────────────
CARD_CHAIN_JS = r"""
var URN = /urn:li:(?:activity|ugcPost|share):\d+/;
// Find visible text that looks like post body copy, then walk up.
var best = null;
var all = document.querySelectorAll('div,article,section,span,p');
for (var i = 0; i < all.length; i++) {
  var e = all[i];
  var t = (e.innerText || '').trim();
  if (t.length > 120 && t.length < 3000 && e.offsetHeight > 40) {
    // smallest element still holding a decent block of prose
    if (!best || t.length < best.len) best = { el: e, len: t.length };
  }
}
if (!best) return { found: false };

var chain = [], node = best.el, depth = 0;
while (node && node !== document.body && depth < 14) {
  var attrs = [];
  for (var k = 0; k < node.attributes.length; k++) {
    var a = node.attributes[k];
    if (a.name === 'class' || a.name === 'style') continue;
    attrs.push(a.name + '=' + a.value.slice(0, 48));
  }
  chain.push({
    depth: depth,
    tag: node.tagName.toLowerCase(),
    cls: (node.className + '').slice(0, 90),
    attrs: attrs.slice(0, 5).join(' '),
    h: node.offsetHeight,
    hasUrn: URN.test(node.outerHTML || '')
  });
  node = node.parentElement;
  depth++;
}
return { found: true, sample: (best.el.innerText || '').slice(0, 160), chain: chain };
"""

# ── 3. what actually scrolls? ──────────────────────────────────────────
SCROLLERS_JS = r"""
var out = [];
var se = document.scrollingElement || document.documentElement;
out.push({ what: 'scrollingElement <' + se.tagName.toLowerCase() + '>',
           scrollHeight: se.scrollHeight, clientHeight: se.clientHeight,
           scrollTop: se.scrollTop });
document.querySelectorAll('div,main,section').forEach(function (e) {
  if (e.scrollHeight > e.clientHeight + 300) {
    var s = getComputedStyle(e);
    if (/auto|scroll/.test(s.overflowY)) {
      out.push({ what: '<' + e.tagName.toLowerCase() + '> class="'
                     + (e.className + '').slice(0, 50) + '"',
                 scrollHeight: e.scrollHeight, clientHeight: e.clientHeight,
                 scrollTop: e.scrollTop });
    }
  }
});
return out.slice(0, 8);
"""

SCROLL_JS = r"""
var se = document.scrollingElement || document.documentElement;
var before = se.scrollTop;
se.scrollTop = se.scrollTop + 1400;
window.dispatchEvent(new Event('scroll'));
return { before: before, after: se.scrollTop, max: se.scrollHeight };
"""


def _query_id(url: str) -> str:
    try:
        qs = parse_qs(urlparse(url).query)
        return (qs.get("queryId") or [""])[0].split(".")[0] or "(none)"
    except Exception:
        return "(unparsed)"


def _wait_for_feed(driver, timeout_s: float = 600.0) -> bool:
    deadline = time.monotonic() + timeout_s
    prompted = False
    while time.monotonic() < deadline:
        try:
            url = driver.current_url
        except Exception:
            return False
        if "/feed" in url and "login" not in url and "checkpoint" not in url:
            return True
        if not prompted:
            print("\n  → Not on the feed yet. Log in by hand in the Chrome window;")
            print("    I'll wait up to 10 minutes. Nothing is typed for you.\n")
            prompted = True
        time.sleep(2)
    return False


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for stale in OUT.glob("*.json"):
        stale.unlink()

    print("Opening Chrome on state/chrome_profile (read-only)…")
    driver = create_driver(ROOT / "state" / "chrome_profile", storage_max=3000)
    try:
        driver.get("https://www.linkedin.com/feed/")
        if not _wait_for_feed(driver):
            print("\nGave up waiting for the feed. Nothing captured.")
            return 1

        print("On the feed. Reloading with a clean capture buffer…")
        del driver.requests
        driver.get("https://www.linkedin.com/feed/")
        time.sleep(9)

        # ── 1 ──────────────────────────────────────────────────────────
        print(f"\n{'=' * 70}\n1. WHERE THE ACTIVITY URNS LIVE\n{'=' * 70}")
        h = driver.execute_script(URN_HOLDERS_JS) or {}
        print(f"  elements with a urn in an ATTRIBUTE : {len(h.get('inAttrs') or [])}")
        for line in (h.get("inAttrs") or []):
            print(f"    {line}")
        print(f"  elements with a urn in DIRECT TEXT  : {h.get('inTextCount')}")
        for it in (h.get("inText") or []):
            print(f"    <{it['tag']}> id={it['id'][:40]!r} len={it['len']:,} "
                  f"class={it['cls']!r}")
        print(f"\n  <code> blocks on the page: {h.get('codeCount')} "
              f"({h.get('codesWithUrns')} contain activity urns)")
        for c in (h.get("codes") or []):
            mark = "URN" if c["hasUrn"] else "   "
            print(f"    [{mark}] {c['len']:>8,}b  id={c['id'][:48]}")
            print(f"           {c['head'][:88]}")

        # ── 2 ──────────────────────────────────────────────────────────
        print(f"\n{'=' * 70}\n2. ANCESTOR CHAIN OF A RENDERED POST\n{'=' * 70}")
        chain = driver.execute_script(CARD_CHAIN_JS) or {}
        if not chain.get("found"):
            print("  No prose-sized element found — the feed may not be rendered.")
        else:
            print(f"  sample text: {chain.get('sample', '')[:150]!r}\n")
            print(f"  {'depth':>5} {'urn':>4} {'h':>5}  tag / class / attrs")
            for row in chain.get("chain", []):
                print(f"  {row['depth']:>5} {'YES' if row['hasUrn'] else '-':>4} "
                      f"{row['h']:>5}  <{row['tag']}> {row['cls']!r}")
                if row["attrs"]:
                    print(f"                     attrs: {row['attrs']}")

        # ── 3 ──────────────────────────────────────────────────────────
        print(f"\n{'=' * 70}\n3. SCROLL CONTAINERS\n{'=' * 70}")
        for s in (driver.execute_script(SCROLLERS_JS) or []):
            print(f"  {s['what']}")
            print(f"     scrollHeight={s['scrollHeight']:,} "
                  f"clientHeight={s['clientHeight']:,} scrollTop={s['scrollTop']}")
        print("\n  Scrolling 8× via scrollingElement (previous run used window.scrollBy,"
              "\n  which never moved — scrollY stayed 0):")
        for i in range(8):
            r = driver.execute_script(SCROLL_JS) or {}
            if i % 2 == 0:
                print(f"    scrollTop {r.get('before')} → {r.get('after')} "
                      f"(max {r.get('max')})")
            time.sleep(2.0)

        # ── 4 ──────────────────────────────────────────────────────────
        voyager = [r for r in driver.requests if "/voyager/api/" in getattr(r, "url", "")]
        print(f"\n{'=' * 70}\n4. API TRAFFIC AFTER A REAL SCROLL "
              f"({len(voyager)} voyager calls of {len(driver.requests)})\n{'=' * 70}")
        decoded = []
        for req in voyager:
            txt = _response_text(getattr(req, "response", None))
            decoded.append((req, txt))
        decoded.sort(key=lambda p: len(p[1]), reverse=True)

        print(f"  {'chars':>9}  {'accepted':<9} queryId")
        for req, txt in decoded[:25]:
            ok = "FEED ✓" if _is_voyager_feed_url(req.url) else "-"
            print(f"  {len(txt):>9,}  {ok:<9} {_query_id(req.url)}")

        print(f"\n{'=' * 70}\n5. PARSER (bodies now brotli/gzip-decoded)\n{'=' * 70}")
        saved = 0
        for req, txt in decoded[:12]:
            try:
                data = json.loads(txt)
            except Exception:
                continue
            qid = _query_id(req.url)
            path = OUT / f"{saved:02d}_{re.sub(r'[^A-Za-z0-9]+', '_', qid)[:40]}.json"
            path.write_text(json.dumps(data, indent=2)[:4_000_000], encoding="utf-8")
            saved += 1
            posts = parse_voyager_feed(data)
            inc = data.get("included", [])
            types = sorted({
                str(it.get("$type", "")).rsplit(".", 1)[-1]
                for it in inc if isinstance(it, dict)
            })
            print(f"\n  {qid} ({len(txt):,} chars)  parse→{len(posts)} posts")
            print(f"    keys: {sorted(data.keys())}  included: {len(inc)}")
            print(f"    $types: {', '.join(types[:10]) or '(none)'}")
            print(f"    saved → {path.relative_to(ROOT)}")
        if not saved:
            print("  Nothing decoded to JSON — report that, it is itself the finding.")

        print(f"\n{'=' * 70}\nDone. Raw bodies in {OUT.relative_to(ROOT)}/ — "
              f"send me this whole output.\n{'=' * 70}")
    finally:
        driver.quit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
