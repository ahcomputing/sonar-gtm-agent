#!/usr/bin/env python3
"""tools/build_overlay.py — regenerate sonar.js's embedded stylesheet.

The overlay mounts inside a shadow root, which cannot load a ``<link>``, so the
stylesheet has to ship as a string literal inside ``overlay/sonar.js``
(``SONAR_CSS_FULL``).  That means the same CSS exists twice, and hand-editing
both copies has already gone wrong twice: once they silently drifted, and once
a hand-inserted rule containing a double quote terminated the JS string and
broke the whole file.

``overlay/sonar.css`` is the single source of truth.  This regenerates the
embedded copy from it, escaping via ``json.dumps`` so quotes and backslashes
can never break out of the literal again.

    ./venv/bin/python -m tools.build_overlay          # rewrite sonar.js
    ./venv/bin/python -m tools.build_overlay --check  # verify, exit 1 on drift
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS_PATH = ROOT / "overlay" / "sonar.css"
JS_PATH = ROOT / "overlay" / "sonar.js"

# The generated line, matched from `var SONAR_CSS_FULL = "` to the line's end.
CSS_LINE_RE = re.compile(r'^(\s*)var SONAR_CSS_FULL = ".*";\s*$', re.M)


def minify(css: str) -> str:
    """Squeeze the stylesheet without changing what it means.

    Deliberately conservative: strip comments, collapse runs of whitespace, and
    drop spaces around the punctuation that cannot be part of a value.  No
    reordering, no shorthand rewriting — a cosmetic build step must never
    change rendering.
    """
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)      # comments
    css = re.sub(r"\s+", " ", css)                        # whitespace runs
    css = re.sub(r"\s*([{}:;,>])\s*", r"\1", css)         # around punctuation
    css = re.sub(r";}", "}", css)                         # trailing semicolons
    return css.strip()


def build() -> str:
    return minify(CSS_PATH.read_text(encoding="utf-8"))


def current_embedded() -> str | None:
    js = JS_PATH.read_text(encoding="utf-8")
    m = CSS_LINE_RE.search(js)
    if m is None:
        return None
    line = m.group(0).strip()
    literal = line[len("var SONAR_CSS_FULL = "):].rstrip(";")
    try:
        return json.loads(literal)
    except json.JSONDecodeError:
        return None


def write(css: str) -> bool:
    js = JS_PATH.read_text(encoding="utf-8")
    m = CSS_LINE_RE.search(js)
    if m is None:
        raise SystemExit("Could not find the SONAR_CSS_FULL line in sonar.js")
    indent = m.group(1)
    # json.dumps gives a correctly escaped double-quoted JS string literal.
    new_line = f"{indent}var SONAR_CSS_FULL = {json.dumps(css)};"
    updated = js[:m.start()] + new_line + js[m.end():]
    if updated == js:
        return False
    JS_PATH.write_text(updated, encoding="utf-8")
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true",
                    help="Verify sonar.js matches sonar.css; exit 1 if not.")
    args = ap.parse_args(argv)

    want = build()
    have = current_embedded()

    if args.check:
        if have == want:
            print("overlay CSS in sync")
            return 0
        print("overlay CSS OUT OF SYNC — run: "
              "./venv/bin/python -m tools.build_overlay", file=sys.stderr)
        if have is None:
            print("  (the embedded literal is missing or unparseable)", file=sys.stderr)
        else:
            print(f"  embedded {len(have):,} chars, source {len(want):,} chars",
                  file=sys.stderr)
        return 1

    changed = write(want)
    print(f"{'rewrote' if changed else 'unchanged'}: {JS_PATH.relative_to(ROOT)} "
          f"({len(want):,} chars of CSS from {CSS_PATH.relative_to(ROOT)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
