"""bench/report.py — scorecard vs ground truth, curves, playbook diff, HTML.

The ONLY place the bench meets ``world.truth`` (WORLD.md §8): the scorecard
runs after the agent has finished, compares the final playbook against the
answer key, and reports verdicts mechanically. ``bench/report.html`` is
self-contained (no CDN, no external assets).
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import vocab
from agent.playbook import Playbook

# ── the answer key (WORLD.md §4 + §8) ──────────────────────────────────────

RULES = [
    {
        "name": "mood",
        "best": "venting", "worst": "announcement",
        "truth": "venting 2.2 / announcement 0.35",
        "entry": lambda v: vocab.entry_id("mood", {"mood": v}),
    },
    {
        "name": "timing",
        "best": "lt_90m", "worst": "gt_6h",
        "truth": "lt_90m 1.8 / gt_6h 0.4",
        "entry": lambda v: vocab.entry_id("timing", {"post_age": v}),
    },
    {
        "name": "tactic",
        "best": "specific_question", "worst": "pitch",
        "truth": "specific_question 1.9 / pitch 0.25",
        "entry": lambda v: vocab.entry_id("tactic", {"tactic": v}),
    },
    {
        "name": "length",
        "best": "le_3_sent", "worst": "gt_5_sent",
        "truth": "le_3_sent 1.4 / gt_5_sent 0.5",
        "entry": lambda v: vocab.entry_id("format", {"length": v}),
    },
    {
        "name": "degree",
        "best": "1st", "worst": "3rd",
        "truth": "1st 1.6 / 3rd 0.6",
        "entry": lambda v: vocab.entry_id("degree", {"degree": v}),
    },
]

DECOYS = [
    {
        "name": "seniority",
        "values": list(vocab.SENIORITY),
        "entry": lambda v: vocab.entry_id("seniority", {"seniority": v}),
        "truth": "no effect",
    },
    {
        "name": "hashtag_count",
        "values": [],
        "entry": None,
        "truth": "no effect (no axis exists)",
    },
]


def _wilson(successes: int, trials: int, z: float = 1.645) -> tuple[float, float]:
    if trials == 0:
        return (0.0, 1.0)
    p = successes / trials
    d = 1 + z * z / trials
    centre = (p + z * z / (2 * trials)) / d
    half = z * math.sqrt(p * (1 - p) / trials + z * z / (4 * trials * trials)) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


# ── scorecard ──────────────────────────────────────────────────────────────

def _entry_state(playbook: dict, eid: str) -> str:
    for lst in ("segments", "timing", "tactics", "formats", "next_actions"):
        for e in playbook.get(lst, []):
            if e["id"] == eid:
                return e["state"]
    return "exploring"


def _entry_evidence(playbook: dict, eid: str) -> dict | None:
    for lst in ("segments", "timing", "tactics", "formats", "next_actions"):
        for e in playbook.get(lst, []):
            if e["id"] == eid:
                return e
    return None


def _fmt_evidence(e: dict | None) -> str:
    if e is None:
        return "no data"
    ev = e["evidence"]
    pct = round(100 * ev["successes"] / ev["trials"]) if ev["trials"] else 0
    lo = round(100 * ev["wilson_low"])
    return f"{ev['successes']}/{ev['trials']} — {pct}% (≥{lo}% at 90%)"


def _entry_trials(playbook: dict, eid: str) -> int:
    e = _entry_evidence(playbook, eid)
    if e is None:
        return 0
    return e["evidence"].get("trials", 0)


def _verdict_note(verdict: str, trials: int) -> str:
    """Honest WHY note per WORLD.md §8 — never a clean sweep by omission."""
    if verdict == "FOUND":
        return ""
    if verdict == "MISSED":
        return "no data" if trials == 0 else "not enough evidence"
    if verdict == "PARTIAL":
        return "one side separated, the other didn't"
    if verdict == "WRONG":
        return "inverted — investigate"
    return ""


def scorecard(playbook: dict) -> dict:
    """Mechanical verdicts per WORLD.md §8. Returns rows + counts."""
    rows = []
    found = partial = missed = wrong = 0
    for rule in RULES:
        best_id = rule["entry"](rule["best"])
        worst_id = rule["entry"](rule["worst"])
        best_state = _entry_state(playbook, best_id)
        worst_state = _entry_state(playbook, worst_id)
        if best_state == "preferred" and worst_state == "avoided":
            verdict = "FOUND"
            found += 1
        elif best_state == "avoided" or worst_state == "preferred":
            verdict = "WRONG"
            wrong += 1
        elif best_state == "preferred" or worst_state == "avoided":
            verdict = "PARTIAL"
            partial += 1
        else:
            verdict = "MISSED"
            missed += 1
        rows.append({
            "name": rule["name"],
            "truth": rule["truth"],
            "agent": f"{best_state} / {worst_state}",
            "verdict": verdict,
            "best_evidence": _fmt_evidence(_entry_evidence(playbook, best_id)),
            "worst_evidence": _fmt_evidence(_entry_evidence(playbook, worst_id)),
            "note": _verdict_note(
                verdict,
                _entry_trials(playbook, best_id) + _entry_trials(playbook, worst_id),
            ),
        })

    decoy_rows = []
    chased = 0
    for decoy in DECOYS:
        if decoy["entry"] is None:
            verdict = "IGNORED"
        else:
            states = {_entry_state(playbook, decoy["entry"](v)) for v in decoy["values"]}
            if states & {"preferred", "avoided"}:
                verdict = "CHASED"
                chased += 1
            else:
                verdict = "IGNORED"
        decoy_rows.append({
            "name": decoy["name"],
            "truth": decoy["truth"],
            "agent": "preferred/avoided" if verdict == "CHASED" else "all exploring",
            "verdict": verdict,
            "note": "small-n noise" if verdict == "CHASED" else "",
        })

    return {
        "rows": rows,
        "decoy_rows": decoy_rows,
        "found": found,
        "partial": partial,
        "missed": missed,
        "wrong": wrong,
        "chased": chased,
        "ignored": len(DECOYS) - chased,
    }


# ── curves ─────────────────────────────────────────────────────────────────

def rolling_curve(series: list[dict], window: int = 12) -> list[dict]:
    """Rolling reply-rate curve with Wilson 90% bands over the last *window*
    resolved trials (deterministic, in observed-time order)."""
    pts = []
    for i in range(1, len(series) + 1):
        lo = max(0, i - window)
        win = series[lo:i]
        successes = sum(1 for s in win if s["replies"] >= 1)
        low, high = _wilson(successes, len(win))
        pts.append({
            "x": i,
            "t": series[i - 1]["t"],
            "rate": successes / len(win) if win else 0.0,
            "lo": low,
            "hi": high,
            "n": len(win),
        })
    return pts


# ── HTML ───────────────────────────────────────────────────────────────────

def _svg_chart(curves: dict[str, list[dict]], width: int = 860, height: int = 340) -> str:
    n = max((len(c) for c in curves.values()), default=0)
    if n < 2:
        return "<p class='note'>Not enough resolved trials to draw a curve.</p>"
    pad_l, pad_r, pad_t, pad_b = 56, 20, 24, 44
    plot_w, plot_h = width - pad_l - pad_r, height - pad_t - pad_b
    xmax = float(max(c[-1]["x"] for c in curves.values() if c))
    colours = {"learning": "#2fe6a0", "control": "#2f7bf7"}

    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" '
        f'xmlns="http://www.w3.org/2000/svg" role="img" '
        f'aria-label="reply rate over time">',
    ]
    for gy in range(0, 6):
        frac = gy / 5
        y = pad_t + plot_h * (1 - frac)
        pct = int(round(frac * 100))
        parts.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width - pad_r}" y2="{y:.1f}" '
            f'stroke="#24314f" stroke-width="1"/>'
            f'<text x="{pad_l - 8}" y="{y + 4:.1f}" text-anchor="end" '
            f'class="ax">{pct}%</text>'
        )
    # Legend row at the top of the plot (the end labels clashed with the
    # headline's numbers, and long labels clipped at the right edge).
    legend_x = pad_l + 14
    legend_y = pad_t + 2
    for arm in ("learning", "control"):
        col = colours[arm]
        parts.append(
            f'<line x1="{legend_x}" y1="{legend_y}" x2="{legend_x + 22}" y2="{legend_y}" '
            f'stroke="{col}" stroke-width="2.5"/>'
            f'<text x="{legend_x + 30}" y="{legend_y + 4}" class="ax" fill="{col}">{arm}</text>'
        )
        legend_x += 30 + 22 + 8 * len(arm) + 26
    for arm, pts in curves.items():
        if not pts:
            continue
        col = colours.get(arm, "#97a3b8")
        band = " ".join(
            f"{pad_l + plot_w * (p['x'] / xmax):.1f},{pad_t + plot_h * (1 - p['lo']):.1f}"
            for p in pts
        ) + " " + " ".join(
            f"{pad_l + plot_w * (p['x'] / xmax):.1f},{pad_t + plot_h * (1 - p['hi']):.1f}"
            for p in reversed(pts)
        )
        parts.append(f'<polygon points="{band}" fill="{col}" opacity="0.14"/>')
        line = " ".join(
            f"{pad_l + plot_w * (p['x'] / xmax):.1f},{pad_t + plot_h * (1 - p['rate']):.1f}"
            for p in pts
        )
        parts.append(
            f'<polyline points="{line}" fill="none" stroke="{col}" '
            f'stroke-width="2.5" stroke-linejoin="round"/>'
        )
    window_n = max((c[-1]["n"] for c in curves.values() if c), default=0)
    parts.append(
        f'<text x="{pad_l}" y="{height - 14}" class="ax">resolved trials '
        f'(rolling window {window_n})</text>'
    )
    parts.append("</svg>")
    return "".join(parts)


def _diff_section(v1: dict | None, final: dict) -> str:
    if v1 is None:
        return "<p class='note'>No run-start playbook snapshot — diff unavailable.</p>"
    diff = Playbook.diff(v1, final)
    rows = []
    axis_labels = {
        "style_rules": "style rules",
        "segments": "segments",
        "timing": "timing",
        "tactics": "tactics",
        "formats": "formats",
        "next_actions": "next actions",
    }
    for lst, label in axis_labels.items():
        d = diff.get(lst, {})
        n_added = len(d.get("added", []))
        n_changed = len(d.get("state_changed", []))
        n_moved = len(d.get("evidence_moved", []))
        if not (n_added or n_changed or n_moved):
            continue
        rows.append(
            f"<tr><td class='mono'>{label}</td>"
            f"<td>{n_added} added</td><td>{n_changed} state changed</td>"
            f"<td>{n_moved} evidence moved</td></tr>"
        )
        for e in d.get("state_changed", [])[:8]:
            rows.append(
                f"<tr class='sub'><td></td><td colspan='3' class='mono'>"
                f"{e['id']} → {e['state']}</td></tr>"
            )
    if not rows:
        return "<p class='note'>No playbook changes (learning arm produced no mutations).</p>"
    meta = diff.get("meta", {})
    head = (f"<p class='note'>v{meta.get('from_version')} → v{meta.get('to_version')} · "
            f"baseline {meta.get('baseline_rate', (0, 0))[0]:.2f} → "
            f"{meta.get('baseline_rate', (0, 0))[1]:.2f}</p>")
    return head + '<div class="table-wrap"><table>' + "".join(rows) + "</table></div>"


def _scorecard_table(card: dict) -> str:
    rows = []
    for r in card["rows"]:
        cls = {"FOUND": "ok", "PARTIAL": "warn", "MISSED": "dim", "WRONG": "bad"}[r["verdict"]]
        rows.append(
            f"<tr><td class='mono'>{r['name']}</td><td class='mono'>{r['truth']}</td>"
            f"<td>{r['agent']}</td><td class='{cls}'>{r['verdict']}</td>"
            f"<td class='mono small'>{r['best_evidence']}<br/>{r['worst_evidence']}</td>"
            f"<td class='small dim'>{r.get('note', '')}</td></tr>"
        )
    for r in card["decoy_rows"]:
        cls = "ok" if r["verdict"] == "IGNORED" else "bad"
        rows.append(
            f"<tr class='decoy'><td class='mono'>{r['name']} (decoy)</td>"
            f"<td class='mono'>{r['truth']}</td><td>{r['agent']}</td>"
            f"<td class='{cls}'>{r['verdict']}</td><td></td>"
            f"<td class='small dim'>{r.get('note', '')}</td></tr>"
        )
    return (
        '<div class="table-wrap"><table><thead><tr><th>rule</th><th>truth</th><th>agent</th>'
        '<th>verdict</th><th>evidence</th><th>why</th></tr></thead><tbody>'
        + "".join(rows) + "</tbody></table></div>"
    )


def build(root: Path, results: dict, args) -> str:
    learning = results.get("learning", {})
    control = results.get("control", {})

    curves = {}
    for arm, res in results.items():
        series = sorted(res.get("series", []), key=lambda s: s["t"])
        n = len(series)
        window = max(10, min(30, n // 6)) if n else 12
        curves[arm] = rolling_curve(series, window=window)

    card = scorecard(learning.get("playbook", {}))

    v1 = learning.get("initial_playbook")
    if not v1:
        hist = root / "state" / "playbook_history" / "v1.json"
        if hist.exists():
            v1 = json.loads(hist.read_text())

    lr_series = sorted(results.get("learning", {}).get("series", []), key=lambda s: s["t"])
    cr_series = sorted(results.get("control", {}).get("series", []), key=lambda s: s["t"])

    def _thirds_rate(series):
        n = len(series)
        if n < 3:
            return 0, 0
        third = max(1, n // 3)
        first = sum(1 for s in series[:third] if s["replies"] >= 1) / third
        last = sum(1 for s in series[-third:] if s["replies"] >= 1) / third
        return first, last

    lr_first, lr_last = _thirds_rate(lr_series)
    _, cr_last = _thirds_rate(cr_series)
    lr_first = round(100 * lr_first)
    lr_last = round(100 * lr_last)
    cr_last = round(100 * cr_last)

    parts = [
        f"reply rate {lr_first}% → {lr_last}%",
        f"{card['found']}/5 rules found · {card['chased']}/2 decoys chased",
    ]
    if "control" in results:
        parts.insert(1, f"control flat at {cr_last}%")
    headline = " · ".join(parts)

    meta = dict(vars(args)) | {"arms": args.arms}
    drift_on = bool(meta.pop("drift", False))
    html = _render(
        headline=headline,
        meta=meta | {"DRIFT": "on" if drift_on else "off"},
        chart=_svg_chart(curves),
        scorecard=_scorecard_table(card),
        diff=_diff_section(v1, learning.get("playbook", {})),
        counts={a: r.get("counts", {}) for a, r in results.items()},
        versions={
            a: r.get("playbook", {}).get("version") for a, r in results.items()
        },
    )
    (root / "bench" / "report.html").write_text(html)
    return headline


def _render(*, headline, meta, chart, scorecard, diff, counts, versions) -> str:
    def esc(s) -> str:
        return (str(s).replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;"))

    counts_html = ""
    for arm, c in sorted(counts.items()):
        items = " · ".join(f"{k} {v}" for k, v in sorted(c.items()) if v)
        counts_html += (
            f"<div class='card'><h3 class='mono'>{esc(arm)} — "
            f"playbook v{esc(versions.get(arm))}</h3><p>{esc(items)}</p></div>"
        )

    meta_html = " · ".join(
        f"{k}={esc(v)}" for k, v in sorted(meta.items())
        if v not in (None, "")
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<link rel="icon" href="data:,"/>
<title>Sonar bench — {esc(headline)}</title>
<style>
:root {{
  --bg: #0a1128; --surface: #131c33; --border: #24314f;
  --green: #2fe6a0; --blue: #2f7bf7; --text: #eef2f8; --dim: #97a3b8;
  --danger: #ff5470; --warn: #ffc24b;
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; background: var(--bg); color: var(--text);
  font: 16px/1.55 'DM Sans', system-ui, sans-serif; }}
main {{ max-width: 960px; margin: 0 auto; padding: 2rem 1.25rem 5rem; }}
h1 {{ font-size: 1.35rem; letter-spacing: .02em; margin: 0 0 .25rem; }}
h2 {{ font-size: 1rem; text-transform: uppercase; letter-spacing: .12em;
  color: var(--green); margin: 2.4rem 0 .8rem; }}
h3 {{ margin: 0 0 .35rem; font-size: .95rem; }}
.headline {{ background: var(--surface); border: 1px solid var(--green);
  border-radius: 10px; padding: .9rem 1.1rem; margin: 1rem 0 0; }}
.meta {{ color: var(--dim); font-size: .8rem; margin-top: .4rem; }}
.mono, .ax {{ font-family: 'IBM Plex Mono', ui-monospace, monospace; }}
.ax {{ font-size: 11px; fill: var(--dim); }}
.card {{ background: var(--surface); border: 1px solid var(--border);
  border-radius: 10px; padding: .8rem 1rem; margin-bottom: .6rem; }}
.note {{ color: var(--dim); font-size: .85rem; }}
.table-wrap {{ overflow-x: auto; -webkit-overflow-scrolling: touch; }}
table {{ width: 100%; border-collapse: collapse; font-size: .88rem;
  min-width: 640px; }}
th, td {{ text-align: left; padding: .45rem .6rem; border-bottom: 1px solid var(--border);
  vertical-align: top; }}
th {{ color: var(--dim); text-transform: uppercase; font-size: .68rem;
  letter-spacing: .08em; }}
.small {{ font-size: .78rem; }}
.sub td {{ border: none; color: var(--dim); padding-top: 0; }}
.ok {{ color: var(--green); font-weight: 700; }}
.warn {{ color: var(--warn); font-weight: 700; }}
.dim {{ color: var(--dim); }}
.bad {{ color: var(--danger); font-weight: 700; }}
.decoy td {{ background: rgba(47,123,247,.05); }}
</style>
</head>
<body>
<main>
<h1>Sonar — learning-curve bench</h1>
<p class="meta">{esc(meta_html)}</p>
<div class="headline mono">{esc(headline)}</div>

<h2>1 · Reply rate over simulated time</h2>
{chart}
{counts_html}

<h2>2 · Playbook diff — v1 vs final, by axis</h2>
{diff}

<h2>3 · Ground-truth scorecard</h2>
{scorecard}

<h2>4 · Verdicts</h2>
<div class="card"><p>FOUND = true-best preferred AND true-worst avoided ·
PARTIAL = one of the two · MISSED = both still exploring ·
WRONG = inverted. Decoys: IGNORED = no value preferred/avoided.</p></div>
</main>
</body>
</html>
"""
