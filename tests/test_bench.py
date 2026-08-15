"""Tests for the bench harness.

These spawn the world as a subprocess via ``bench/run.py`` and assert the
properties that make the entry credible (spec §8, §13, WORLD.md §7, §11):

  * same seed twice => byte-identical state (determinism)
  * the learning arm beats the control arm by a wide margin
  * learning disabled => both arms flat (no fake curve)
  * the report renders with the scorecard
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _run_bench(*args: str, timeout: int = 900) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "bench/run.py", *args],
        cwd=ROOT, capture_output=True, text=True, timeout=timeout,
    )


def _rates() -> dict[str, dict]:
    out = {}
    for arm in ("learning", "control"):
        m = json.loads((ROOT / "bench" / "out" / arm / "metrics.json").read_text())
        s = sorted(m["series"], key=lambda x: x["t"])
        n = len(s)
        third = max(1, n // 3)
        out[arm] = {
            "n": n,
            "overall": sum(1 for x in s if x["replies"] >= 1) / n if n else 0.0,
            "last_third": sum(1 for x in s[-third:] if x["replies"] >= 1) / third if n else 0.0,
        }
    return out


def test_bench_deterministic():
    snapshots = []
    for _ in range(2):
        proc = _run_bench("--hours", "12", "--seed", "42", "--arms", "learning,control", "--fast")
        assert proc.returncode == 0, proc.stderr[-2000:]
        snapshots.append((ROOT / "state" / "bench" / "learning" / "playbook.json").read_bytes())
    assert snapshots[0] == snapshots[1], "same seed must give byte-identical state"


def test_learning_beats_control():
    proc = _run_bench("--hours", "24", "--seed", "42", "--arms", "learning,control", "--fast")
    assert proc.returncode == 0, proc.stderr[-2000:]
    rates = _rates()
    assert rates["learning"]["n"] > 50, "expected substantial resolved trials"
    assert rates["learning"]["last_third"] > rates["control"]["last_third"] + 0.10, (
        "learning must beat control by a wide margin: "
        f"{rates['learning']['last_third']:.2f} vs {rates['control']['last_third']:.2f}"
    )

    lr_pb = json.loads((ROOT / "state" / "bench" / "learning" / "playbook.json").read_text())
    ctrl_pb = json.loads((ROOT / "bench" / "out" / "control" / "metrics.json").read_text())
    assert lr_pb["version"] > 5, "learning arm playbook must mutate"
    assert ctrl_pb["playbook"]["baseline_trials"] == 0, (
        "control arm learning must be disabled (no outcome ingestion)"
    )
    assert ctrl_pb["playbook"]["version"] <= 4, (
        "control arm playbook only changes via bench-tuning guardrail edits"
    )

    report = (ROOT / "bench" / "report.html").read_text()
    assert "scorecard" in report and "learning" in report and "control" in report
    assert "found" in report.lower()


def test_drift_run():
    """--drift narrows the fresh window (WORLD.md §10) and the report says so.

    The world process is dead by the time we assert, so we read the artifacts:
    the learning arm's activity must show the preferred→exploring DEMOTED path
    firing, and the report meta must carry the DRIFT marker.
    """
    proc = _run_bench("--hours", "12", "--seed", "42", "--arms", "learning",
                      "--fast", "--drift")
    assert proc.returncode == 0, proc.stderr[-2000:]

    report = (ROOT / "bench" / "report.html").read_text()
    assert "DRIFT=on" in report, "report meta must mark the drift run"

    activity = (ROOT / "state" / "bench" / "learning" / "activity.jsonl").read_text()
    assert "DEMOTED" in activity, (
        "drift must decay a promoted entry and fire the preferred→exploring "
        "demotion path (seed 42 produces it; the non-drift run does not)"
    )

    pb = json.loads((ROOT / "state" / "bench" / "learning" / "playbook.json").read_text())
    timing = {e["id"]: e["evidence"]["trials"] for e in pb["timing"]}
    assert timing.get("timing-post_age-90m_to_6h", 0) >= 1, (
        "narrowed fresh window must age some posts into the 90m_to_6h bucket"
    )


def test_no_learning_flat():
    proc = _run_bench("--hours", "12", "--seed", "42", "--arms", "learning,control",
                      "--fast", "--no-learning")
    assert proc.returncode == 0, proc.stderr[-2000:]
    rates = _rates()
    assert abs(rates["learning"]["last_third"] - rates["control"]["last_third"]) <= 0.10, (
        "with learning stubbed both arms must be flat and similar: "
        f"{rates['learning']['last_third']:.2f} vs {rates['control']['last_third']:.2f}"
    )
    assert "0/5 rules found" in proc.stdout, "stubbed learning must not find rules"
