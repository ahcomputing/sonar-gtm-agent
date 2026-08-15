"""The overlay stylesheet exists twice and must not drift.

A shadow root cannot load a <link>, so overlay/sonar.css also ships as a string
literal inside overlay/sonar.js. Hand-editing both has already failed twice —
once they silently diverged (a layout fix landed only in the copy that is not
used at runtime), and once a rule containing a double quote terminated the JS
literal and broke the file. overlay/sonar.css is the source of truth;
tools/build_overlay.py regenerates the embedded copy.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

from tools.build_overlay import build, current_embedded, minify  # noqa: E402


def test_embedded_css_matches_source():
    assert current_embedded() == build(), (
        "overlay/sonar.js is out of sync with overlay/sonar.css — run "
        "./venv/bin/python -m tools.build_overlay"
    )


def test_check_mode_exits_zero_when_in_sync():
    proc = subprocess.run(
        [sys.executable, "-m", "tools.build_overlay", "--check"],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr


def test_embedded_literal_is_parseable():
    """A stray quote in the CSS used to break out of the JS string."""
    assert current_embedded() is not None


def test_minify_preserves_quoted_content():
    css = '.a::before { content: "\\25b8 "; color: red; }'
    assert '"\\25b8 "' in minify(css)


def test_minify_strips_comments_and_whitespace():
    out = minify("/* note */\n.a  {  color :  red ;  }\n")
    assert out == ".a{color:red}"


def test_key_rules_present_in_embedded_copy():
    css = current_embedded() or ""
    # The wrap fix that stopped playbook rule text rendering one char per line.
    assert "flex:1 1 11rem" in css
    # The collapse rail and the activity panel additions.
    assert ".sonar-collapsed" in css
    assert ".activity-filter" in css
    assert ".activity-json" in css
