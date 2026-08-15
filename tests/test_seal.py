"""The seal — enforce that the agent cannot see ground truth (spec §7).

Three checks:
1. **Import ban (agent → world):** walk every .py under ``agent/`` with
   ``ast`` and fail if any module imports ``world``.
2. **Import ban (agent/llm_server → world.truth):** same walk, fail if
   any module under ``agent/`` or ``llm_server/`` imports ``world.truth``.
   (The bench *may* import ``world.truth`` post-hoc — WORLD.md §8.)
3. **Response scrubbing:** call every world endpoint, serialize each
   response to a JSON string, and fail if any ``truth.TRUTH_KEYS``
   substring appears.
4. **World → agent ban:** walk every .py under ``world/`` and fail if
   any module imports ``agent``.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from world.server import app
from world.truth import TRUTH_KEYS

# ── paths ──────────────────────────────────────────────────────────────

_ROOT = Path(__file__).resolve().parent.parent
_AGENT_DIR = _ROOT / "agent"
_LLM_DIR = _ROOT / "llm_server"
_WORLD_DIR = _ROOT / "world"


# ── helpers ────────────────────────────────────────────────────────────


def _collect_imports(
    directory: Path,
) -> list[tuple[str, int, str]]:
    """Walk *directory* and return ``(file, lineno, description)`` for
    every ``import`` or ``from ... import`` statement."""
    hits: list[tuple[str, int, str]] = []
    for py in sorted(directory.rglob("*.py")):
        try:
            source = py.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(py))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    hits.append((str(py), node.lineno, f"import {alias.name}"))
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                hits.append((str(py), node.lineno, f"from {mod} import ..."))
    return hits


def _imports_matching(
    directory: Path, target: str
) -> list[tuple[str, int, str]]:
    """Return imports from *directory* whose module name starts with or
    equals *target* (``"world"`` matches ``world``, ``world.truth``,
    ``world.server``, etc.)."""
    hits: list[tuple[str, int, str]] = []
    for filepath, lineno, desc in _collect_imports(directory):
        # Parse the module name out of the description string.
        if desc.startswith("import "):
            mod = desc[len("import "):].split()[0]
        elif desc.startswith("from "):
            mod = desc[len("from "):].split()[0]
        else:
            continue
        if mod == target or mod.startswith(target + "."):
            hits.append((filepath, lineno, desc))
    return hits


# ── 1. Import ban: agent/ must not import world ────────────────────────


def test_agent_does_not_import_world():
    """Every .py under agent/ must be free of ``import world``."""
    violations = _imports_matching(_AGENT_DIR, "world")
    assert violations == [], (
        "agent/ modules import world (forbidden by spec §7):\n"
        + "\n".join(f"  {f}:{ln}  {d}" for f, ln, d in violations)
    )


# ── 2. Import ban: agent/ and llm_server/ must not import world.truth ──


def test_agent_does_not_import_world_truth():
    """agent/ must not import ``world.truth`` (redundant with #1 but
    explicit for the bench scorecard argument)."""
    violations = _imports_matching(_AGENT_DIR, "world")
    assert violations == []


def test_llm_server_does_not_import_world():
    """llm_server/ must not import any ``world`` module."""
    violations = _imports_matching(_LLM_DIR, "world")
    assert violations == [], (
        "llm_server/ modules import world (forbidden):\n"
        + "\n".join(f"  {f}:{ln}  {d}" for f, ln, d in violations)
    )


# ── 3. Response scrubbing — no TRUTH_KEYS in any HTTP response ─────────


@pytest.fixture()
def client():
    return TestClient(app, raise_server_exceptions=True)


def _call_all_endpoints(client: TestClient) -> list[str]:
    """Exercise every world endpoint and return response bodies as JSON
    strings."""
    bodies: list[str] = []

    # POST /world/reset
    r = client.post("/world/reset", json={"seed": 42})
    assert r.status_code == 200
    bodies.append(json.dumps(r.json()))

    # POST /world/advance
    r = client.post("/world/advance", json={"hours": 12})
    assert r.status_code == 200
    bodies.append(json.dumps(r.json()))

    # GET /world/feed
    r = client.get("/world/feed", params={"limit": 50})
    assert r.status_code == 200
    bodies.append(json.dumps(r.json()))

    # POST /world/comment + POST /world/observe
    feed = client.get("/world/feed", params={"limit": 5}).json()
    if feed.get("posts"):
        pid = feed["posts"][0]["id"]
        r = client.post(
            "/world/comment",
            json={"post_id": pid, "text": "Short question?", "tactic": "insight"},
        )
        assert r.status_code == 200
        bodies.append(json.dumps(r.json()))
        ref_id = r.json()["ref_id"]

        # Observe (before resolve — resolved=False)
        r = client.post("/world/observe", json={"ref_ids": [ref_id]})
        assert r.status_code == 200
        bodies.append(json.dumps(r.json()))

        # Advance enough to resolve, then observe again
        client.post("/world/advance", json={"hours": 12})
        r = client.post("/world/observe", json={"ref_ids": [ref_id]})
        assert r.status_code == 200
        bodies.append(json.dumps(r.json()))

    return bodies


def test_no_truth_keys_in_any_response(client):
    """No HTTP response body may contain any TRUTH_KEYS substring."""
    bodies = _call_all_endpoints(client)
    for i, body_str in enumerate(bodies):
        for key in TRUTH_KEYS:
            assert key not in body_str, (
                f"TRUTH_KEY {key!r} leaked in response body #{i}: "
                f"...{body_str[max(0, body_str.index(key) - 30):body_str.index(key) + len(key) + 30]}..."
            )


def test_truth_keys_subset_is_meaningful():
    """Sanity: TRUTH_KEYS is non-empty and contains expected keys."""
    assert len(TRUTH_KEYS) > 5
    assert "f_mood" in TRUTH_KEYS
    assert "0.25" in TRUTH_KEYS  # pitch multiplier
    assert "p_reply" in TRUTH_KEYS


# ── 4. Import ban: world/ must not import agent ────────────────────────


def test_world_does_not_import_agent():
    """Every .py under world/ must be free of ``import agent``."""
    violations = _imports_matching(_WORLD_DIR, "agent")
    assert violations == [], (
        "world/ modules import agent (forbidden):\n"
        + "\n".join(f"  {f}:{ln}  {d}" for f, ln, d in violations)
    )
