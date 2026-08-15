"""The Playbook — Sonar's memory.

Implements docs/PLAYBOOK.md: the document schema, atomic persistence with a
versioned history, the Wilson/Thompson maths, promotion transitions, rollback
and before/after diffs. This module is the ONLY place the promotion maths lives.

Design rules from the doc:

* Every claim the UI makes must be traceable to trials — 1/1 = 100% never
  displays as promoted because ``trials < 8`` blocks every promotion.
* ``baseline_rate`` is computed from the private ``baseline_trials`` /
  ``baseline_successes`` counters, NOT by summing axis entries — a single
  resolved trial touches several axis entries, so summing would double-count.
* User-owned fields are structurally protected: there is no public setter for
  ``persona`` or ``guardrails``, pinned style rules can never be superseded,
  and a disabled rule is never re-enabled by learning.
"""

from __future__ import annotations

import copy
import json
import math
import os
import random
from datetime import datetime, timezone
from pathlib import Path

from vocab import AXES, DEGREE, LENGTH, MOOD, POST_AGE, SENIORITY, TACTIC, entry_id

__all__ = [
    "Playbook",
    "wilson",
    "sample",
    "success_of",
    "engagement_of",
    "PERSONA",
    "GUARDRAILS_DEFAULTS",
]

SCHEMA = 1
WILSON_Z = 1.645
MIN_PROMOTION_TRIALS = 8
HISTORY_KEEP = 50

PERSONA = (
    "You are an expert GTM agent. Your goal is to write memorable, "
    "pattern-breaking replies that drive engagement. Avoid generic corporate "
    "speak."
)

GUARDRAILS_DEFAULTS = {
    "max_drafts_per_session": 25,
    "author_cooldown_hours": 72,
    "outbound_allowlist": [],
    "require_human_send": True,
    "paused": False,
}

AXIS_LISTS = ("segments", "timing", "tactics", "formats", "next_actions")
ALL_LISTS = ("style_rules",) + AXIS_LISTS

STYLE_ORIGINS = ("seed", "feedback", "edit_diff")

# axis key (as used in vocab.AXES and in entry ids) -> playbook list name.
LIST_FOR_AXIS = dict(AXES)
LIST_FOR_AXIS["next_action"] = "next_actions"

# Activity-line labels for each transition direction (PLAYBOOK.md §5).
LABELS = {
    ("exploring", "preferred"): "PROMOTED",
    ("exploring", "avoided"): "AVOIDED",
    ("preferred", "exploring"): "DEMOTED",
    ("avoided", "exploring"): "RECOVERED",
}


# ---------------------------------------------------------------------------
# The maths (PLAYBOOK.md §3–§4)
# ---------------------------------------------------------------------------

def success_of(replies: int) -> bool:
    """Bernoulli signal — a comment with >= 1 reply is a success."""
    return replies >= 1


def engagement_of(replies: int, poster_replied: bool) -> float:
    """Display score: any reply counts, poster replying is a bonus."""
    return 1.0 * replies + (2.0 if poster_replied else 0.0)


def wilson(successes: int, trials: int, z: float = WILSON_Z) -> tuple[float, float]:
    """90% Wilson score interval, exact formula from PLAYBOOK.md §4."""
    if trials == 0:
        return (0.0, 1.0)
    p = successes / trials
    d = 1 + z * z / trials
    centre = (p + z * z / (2 * trials)) / d
    half = z * math.sqrt(p * (1 - p) / trials + z * z / (4 * trials * trials)) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


def sample(entry: dict) -> float:
    """Thompson draw for one AxisEntry (PLAYBOOK.md §4)."""
    ev = entry["evidence"]
    a = 1 + ev["successes"]
    b = 1 + ev["trials"] - ev["successes"]
    return random.betavariate(a, b)


# ---------------------------------------------------------------------------
# internal helpers
# ---------------------------------------------------------------------------

def _utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso(dt: datetime) -> str:
    return _utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write(path: Path, data: dict) -> None:
    """Write JSON to a temp file in the same dir, then atomically replace."""
    tmp = path.with_name("." + path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def _decode_entry_id(eid: str) -> tuple[str, dict[str, str]]:
    """Invert vocab.entry_id — split the id back into (axis, match).

    The id convention is <axis>-<key>-<value>-<key>-<value>… with keys sorted;
    no vocab key or value contains a hyphen, so this round-trips.
    """
    parts = eid.split("-")
    axis, rest = parts[0], parts[1:]
    match = {rest[i]: rest[i + 1] for i in range(0, len(rest), 2)}
    return axis, match


# ---------------------------------------------------------------------------
# The Playbook
# ---------------------------------------------------------------------------

class Playbook:
    """A versioned, evidence-backed memory document (PLAYBOOK.md §2)."""

    def __init__(self, data: dict, path: Path | None = None):
        self._data = data
        self._path = path
        self._style_seq = 0
        for rule in data.get("style_rules", []):
            try:
                self._style_seq = max(self._style_seq, int(rule["id"].rsplit("-", 1)[1]))
            except (ValueError, IndexError):
                pass

    # -- construction ------------------------------------------------------

    @classmethod
    def seed(cls, now: datetime) -> "Playbook":
        """v1: 11 segment marginals, two seed style rules, guardrail defaults."""
        pb = cls({
            "version": 1,
            "parent_version": None,
            "created_at": _iso(now),
            "schema": SCHEMA,
            "change": {"kind": "seed", "summary": "seed playbook", "evidence_ref": None},
            "persona": PERSONA,
            "baseline_rate": 0.0,
            "baseline_trials": 0,
            "baseline_successes": 0,
            "style_rules": [
                {"id": "sty-1", "text": "Always ask a question", "enabled": True,
                 "origin": "seed", "source": None, "applied": 0,
                 "created_version": 1, "pinned": False},
                {"id": "sty-2", "text": "Keep replies under 3 sentences", "enabled": True,
                 "origin": "seed", "source": None, "applied": 0,
                 "created_version": 1, "pinned": False},
            ],
            "segments": [],
            "timing": [],
            "tactics": [],
            "formats": [],
            "next_actions": [],
            "guardrails": copy.deepcopy(GUARDRAILS_DEFAULTS),
        })
        pb._style_seq = 2
        # Pre-materialize the full axis vocabulary at v1 (PLAYBOOK.md §2's
        # cardinality: 11 marginals + 12 mood×degree interactions + timing +
        # tactics + formats). Lazy creation in entry() stays for anything else,
        # but a complete v1 is what makes the v1-vs-vN diff in the bench report
        # show *state transitions* rather than a wall of "added".
        for axis, values in (
            ("seniority", SENIORITY),
            ("mood", MOOD),
            ("degree", DEGREE),
        ):
            for value in values:
                pb.entry("segments", {axis: value})
        for mood in MOOD:
            for degree in DEGREE:
                pb.entry("segments", {"mood": mood, "degree": degree})
        for value in POST_AGE:
            pb.entry("timing", {"post_age": value})
        for value in TACTIC:
            pb.entry("tactics", {"tactic": value})
        for value in LENGTH:
            pb.entry("formats", {"length": value})
        return pb

    @classmethod
    def load(cls, path: Path) -> "Playbook":
        path = Path(path)
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return cls(data, path=path)

    # -- persistence -------------------------------------------------------

    def save(self, path: Path) -> None:
        """Atomic write of the current document plus its history snapshot."""
        path = Path(path)
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(path, self._data)
        hist = path.parent / "playbook_history"
        hist.mkdir(parents=True, exist_ok=True)
        _atomic_write(hist / f"v{self.version}.json", self._data)
        self._prune_history(hist)

    def _prune_history(self, hist: Path) -> None:
        versions = []
        for p in hist.glob("v*.json"):
            try:
                versions.append(int(p.name[1:-5]))
            except ValueError:
                pass
        versions.sort()
        for v in versions[:-HISTORY_KEEP]:
            (hist / f"v{v}.json").unlink(missing_ok=True)

    def history(self) -> list[int]:
        """Sorted version numbers present in the history dir on disk."""
        if self._path is None:
            return []
        hist = self._path.parent / "playbook_history"
        if not hist.exists():
            return []
        versions = []
        for p in hist.glob("v*.json"):
            try:
                versions.append(int(p.name[1:-5]))
            except ValueError:
                pass
        return sorted(versions)

    def to_dict(self) -> dict:
        return copy.deepcopy(self._data)

    # -- accessors ---------------------------------------------------------

    @property
    def version(self) -> int:
        return self._data["version"]

    @property
    def baseline_rate(self) -> float:
        return self._data["baseline_rate"]

    @property
    def persona(self) -> str:
        return self._data["persona"]

    @property
    def guardrails(self) -> dict:
        return copy.deepcopy(self._data["guardrails"])

    def entries(self, list_name: str) -> list[dict]:
        if list_name not in ALL_LISTS:
            raise ValueError(f"unknown list {list_name!r}; expected one of {ALL_LISTS}")
        return copy.deepcopy(self._data[list_name])

    def entry(self, list_name: str, match: dict) -> dict:
        """Return the AxisEntry for a match, lazily creating it if absent.

        Creating an empty entry is pure materialization — it does NOT bump the
        version (PLAYBOOK.md §2 creates entries lazily on first trial, inside
        the version of the outcome that first touched them).
        """
        if list_name not in AXIS_LISTS:
            raise ValueError(f"entry() only applies to axis lists, not {list_name!r}")
        return copy.deepcopy(self._entry_materialize(list_name, match))

    def find_entry(self, entry_id: str) -> dict | None:
        for list_name in ALL_LISTS:
            for e in self._data[list_name]:
                if e["id"] == entry_id:
                    return copy.deepcopy(e)
        return None

    # -- evidence + promotion ----------------------------------------------

    def record_outcome(self, axes_used: dict, success: bool, engagement: float, now: datetime) -> list[str]:
        """Ingest one resolved trial (PLAYBOOK.md §6, outcome channel).

        ``axes_used`` maps axis key -> entry id. For each entry, increment
        trials/successes/engagement_sum, recompute rate + Wilson bounds, update
        the running baseline, then run promotion over every touched entry.
        Returns the transition lines produced (empty when nothing moved).
        """
        self._begin_mutation(
            "outcome",
            f"outcome: trial resolved across {len(axes_used)} axes "
            f"(success={int(success)}, engagement={engagement:g})",
            now,
        )
        touched = []
        for eid in axes_used.values():
            e = self._ensure_entry(eid)
            ev = e["evidence"]
            ev["trials"] += 1
            ev["successes"] += 1 if success else 0
            ev["engagement_sum"] += engagement
            ev["rate"] = ev["successes"] / ev["trials"]
            ev["wilson_low"], ev["wilson_high"] = wilson(ev["successes"], ev["trials"])
            ev["last_updated_v"] = self.version
            touched.append(e)
        d = self._data
        d["baseline_trials"] += 1
        d["baseline_successes"] += 1 if success else 0
        d["baseline_rate"] = d["baseline_successes"] / d["baseline_trials"]
        return self._promote(touched, now)

    def record_discard(self, axes_used: dict, now: datetime | None = None) -> None:
        """Count a dismissed proposal: discards += 1 per entry, never trials."""
        now = now or datetime.now(timezone.utc)
        self._begin_mutation(
            "discard",
            f"discarded a proposal across {len(axes_used)} axes",
            now,
        )
        for eid in axes_used.values():
            e = self._ensure_entry(eid)
            e["evidence"]["discards"] += 1

    def _begin_mutation(self, kind: str, summary: str, now: datetime,
                        evidence_ref: str | None = None) -> None:
        d = self._data
        d["parent_version"] = d["version"]
        d["version"] += 1
        d["created_at"] = _iso(now)
        d["change"] = {"kind": kind, "summary": summary, "evidence_ref": evidence_ref}

    def _promote(self, touched: list[dict], now: datetime) -> list[str]:
        """Evaluate PLAYBOOK.md §5 transitions on every touched entry."""
        lines = []
        for e in touched:
            result = self._transition_for(e)
            if result is None:
                continue
            new_state, label, bound, op = result
            line = self._transition_line(e, new_state, label, bound, op)
            self._begin_mutation("outcome", line, now, evidence_ref=e["id"])
            e["state"] = new_state
            e["state_since_version"] = self.version
            lines.append(line)
        return lines

    def _transition_for(self, e: dict) -> tuple | None:
        state = e["state"]
        ev = e["evidence"]
        base = self._data["baseline_rate"]
        if state == "exploring":
            if ev["trials"] >= MIN_PROMOTION_TRIALS and ev["wilson_low"] > base:
                return ("preferred", LABELS[("exploring", "preferred")], ev["wilson_low"], "≥")
            if ev["trials"] >= MIN_PROMOTION_TRIALS and ev["wilson_high"] < base:
                return ("avoided", LABELS[("exploring", "avoided")], ev["wilson_high"], "≤")
        elif state == "preferred":
            if ev["wilson_low"] <= base:
                return ("exploring", LABELS[("preferred", "exploring")], ev["wilson_low"], "≥")
        elif state == "avoided":
            if ev["wilson_high"] >= base:
                return ("exploring", LABELS[("avoided", "exploring")], ev["wilson_high"], "≥")
        return None

    def _transition_line(self, e: dict, new_state: str, label: str, bound: float, op: str) -> str:
        ev = e["evidence"]
        match_str = ", ".join(f"{k}={v}" for k, v in e["match"].items())
        pct = round(100 * ev["successes"] / ev["trials"])
        num = round(100 * bound)
        base = round(100 * self._data["baseline_rate"])
        return (
            f"{label}  {match_str} → {new_state}  {ev['successes']}/{ev['trials']} = {pct}%"
            f"  ({op}{num}% at 90%)  baseline {base}%"
        )

    # -- internal entry plumbing -------------------------------------------

    def _ensure_entry(self, eid: str) -> dict:
        for list_name in ALL_LISTS:
            for e in self._data[list_name]:
                if e["id"] == eid:
                    return e
        axis, match = _decode_entry_id(eid)
        list_name = LIST_FOR_AXIS.get(axis)
        if list_name is None:
            raise ValueError(f"cannot place entry {eid!r}: unknown axis {axis!r}")
        return self._entry_materialize(list_name, match)

    def _entry_materialize(self, list_name: str, match: dict) -> dict:
        axis = self._axis_for(list_name, match)
        eid = entry_id(axis, match)
        for e in self._data[list_name]:
            if e["id"] == eid:
                return e
        e = {
            "id": eid,
            "match": dict(match),
            "state": "exploring",
            "state_since_version": self.version,
            "evidence": {
                "trials": 0,
                "successes": 0,
                "engagement_sum": 0.0,
                "discards": 0,
                "rate": 0.0,
                "wilson_low": 0.0,
                "wilson_high": 1.0,
                "last_updated_v": self.version,
            },
        }
        self._data[list_name].append(e)
        return e

    def _axis_for(self, list_name: str, match: dict) -> str:
        if list_name == "segments":
            keys = set(match)
            if {"mood", "degree"} <= keys:
                return "segment"
            if len(keys) == 1:
                return next(iter(keys))
            return "-".join(sorted(keys))
        return {"timing": "timing", "tactics": "tactic",
                "formats": "format", "next_actions": "next_action"}[list_name]

    # -- style rules -------------------------------------------------------

    def _find_style_rule(self, rule_id: str) -> dict | None:
        for r in self._data["style_rules"]:
            if r["id"] == rule_id:
                return r
        return None

    @staticmethod
    def _kind_for(origin: str) -> str:
        return origin if origin in ("feedback", "edit_diff") else "user_edit"

    def _next_style_id(self) -> str:
        self._style_seq += 1
        return f"sty-{self._style_seq}"

    def add_style_rule(self, text: str, origin: str, source: str) -> dict:
        if origin not in STYLE_ORIGINS:
            raise ValueError(f"origin must be one of {STYLE_ORIGINS}")
        self._begin_mutation(
            self._kind_for(origin),
            f"style rule added: {text!r}",
            datetime.now(timezone.utc),
        )
        rule = {
            "id": self._next_style_id(),
            "text": text,
            "enabled": True,
            "origin": origin,
            "source": source,
            "applied": 0,
            "created_version": self.version,
            "pinned": False,
        }
        self._data["style_rules"].append(rule)
        return copy.deepcopy(rule)

    def supersede_style_rule(self, text: str, origin: str, source: str,
                             supersedes_id: str | None) -> dict:
        """Add a rule, replacing an existing one by id when named (PLAYBOOK §6).

        A pinned rule is user-owned and can never be superseded. So is a
        *disabled* one: switching a rule off is an explicit instruction, and
        superseding it would delete the rule and append a replacement with
        ``enabled: True`` — i.e. silently turn it back on. See the module
        docstring's promise that learning never re-enables a disabled rule.

        A superseded rule is removed — the old id must not remain in the list.
        """
        if origin not in STYLE_ORIGINS:
            raise ValueError(f"origin must be one of {STYLE_ORIGINS}")
        removed_id = None
        if supersedes_id is not None:
            old = self._find_style_rule(supersedes_id)
            if old is None:
                raise ValueError(f"no style rule with id {supersedes_id!r}")
            if old.get("pinned"):
                raise ValueError(f"style rule {supersedes_id!r} is pinned — user-owned")
            if old.get("enabled") is False:
                raise ValueError(
                    f"style rule {supersedes_id!r} is disabled — user-owned"
                )
            self._data["style_rules"] = [
                r for r in self._data["style_rules"] if r["id"] != supersedes_id
            ]
            removed_id = supersedes_id
        summary = (
            f"style rule superseded {removed_id}: {text!r}"
            if removed_id else f"style rule added: {text!r}"
        )
        self._begin_mutation(self._kind_for(origin), summary, datetime.now(timezone.utc))
        rule = {
            "id": self._next_style_id(),
            "text": text,
            "enabled": True,
            "origin": origin,
            "source": source,
            "applied": 0,
            "created_version": self.version,
            "pinned": False,
        }
        self._data["style_rules"].append(rule)
        return copy.deepcopy(rule)

    def record_style_applied(self, rule_ids: list[str]) -> None:
        """Increment ``applied`` on the named style rules (PLAYBOOK.md §2).

        A counter, not a memory mutation: matched by rule **id** (never text, a
        paraphrasing model breaks text matching) and deliberately does NOT bump
        the version — ``applied`` is display provenance, not a learnable change.
        Unknown ids are ignored.
        """
        wanted = set(rule_ids or [])
        for rule in self._data["style_rules"]:
            if rule["id"] in wanted:
                rule["applied"] += 1

    def set_guardrail(self, key: str, value) -> None:
        """User-owned guardrail edit (spec §6) — learning never writes here.

        Writes a new version with ``change.kind = "user_edit"`` so the trail
        shows who changed what. The bench uses this to tune the session cap
        and cooldown for statistical power; ``require_human_send`` cannot be
        changed this way (it is a structural constant).
        """
        if key not in self._data["guardrails"]:
            raise ValueError(f"unknown guardrail key {key!r}")
        if key == "require_human_send" and value is not True:
            raise ValueError("require_human_send is structural and cannot be disabled")
        self._begin_mutation(
            "user_edit",
            f"guardrail {key} set to {value!r}",
            datetime.now(timezone.utc),
        )
        self._data["guardrails"][key] = value

    def set_style_rule_enabled(self, rule_id: str, enabled: bool) -> None:
        rule = self._find_style_rule(rule_id)
        if rule is None:
            raise ValueError(f"no style rule with id {rule_id!r}")
        if rule["enabled"] == enabled:
            return
        self._begin_mutation(
            "user_edit",
            f"style rule {rule_id} {'enabled' if enabled else 'disabled'}",
            datetime.now(timezone.utc),
        )
        rule["enabled"] = enabled

    def pin_style_rule(self, rule_id: str) -> None:
        rule = self._find_style_rule(rule_id)
        if rule is None:
            raise ValueError(f"no style rule with id {rule_id!r}")
        if rule["pinned"]:
            return
        self._begin_mutation(
            "user_edit",
            f"style rule {rule_id} pinned",
            datetime.now(timezone.utc),
        )
        rule["pinned"] = True

    # -- versioning --------------------------------------------------------

    def rollback(self, to_version: int) -> "Playbook":
        """Copy that version forward as a new version (change.kind = rollback).

        History files are never rewritten — the rolled-back document is a fresh
        snapshot at ``version + 1`` with its content taken from ``to_version``.
        """
        if to_version == self.version:
            snap = copy.deepcopy(self._data)
        else:
            if self._path is None:
                raise ValueError("playbook has no path — save it first to build history")
            hist = self._path.parent / "playbook_history" / f"v{to_version}.json"
            if not hist.exists():
                raise ValueError(f"no history for version {to_version}")
            with open(hist, encoding="utf-8") as f:
                snap = json.load(f)
        data = copy.deepcopy(snap)
        data["parent_version"] = self.version
        data["version"] = self.version + 1
        data["created_at"] = _iso(datetime.now(timezone.utc))
        data["change"] = {
            "kind": "rollback",
            "summary": f"rolled back to version {to_version}",
            "evidence_ref": None,
        }
        return Playbook(data, path=self._path)

    # -- before/after ------------------------------------------------------

    @staticmethod
    def diff(a, b: dict) -> dict:
        """Per-axis added / removed / state-changed / evidence-moved.

        ``a`` is either a Playbook or a document dict; ``b`` a document dict
        (or Playbook). Drives the bench report's diff section.
        """
        ad = a.to_dict() if isinstance(a, Playbook) else dict(a)
        bd = b.to_dict() if isinstance(b, Playbook) else dict(b)
        out = {}
        for list_name in ALL_LISTS:
            amap = {e["id"]: e for e in ad.get(list_name, [])}
            bmap = {e["id"]: e for e in bd.get(list_name, [])}
            added = [copy.deepcopy(bmap[i]) for i in bmap if i not in amap]
            removed = [copy.deepcopy(amap[i]) for i in amap if i not in bmap]
            state_changed = []
            evidence_moved = []
            for i in amap:
                if i not in bmap:
                    continue
                ae, be = amap[i], bmap[i]
                if Playbook._state_key(ae) != Playbook._state_key(be):
                    state_changed.append(copy.deepcopy(be))
                if ae.get("evidence") != be.get("evidence"):
                    evidence_moved.append(copy.deepcopy(be))
                elif "applied" in ae and ae.get("applied") != be.get("applied"):
                    evidence_moved.append(copy.deepcopy(be))
            out[list_name] = {
                "added": added,
                "removed": removed,
                "state_changed": state_changed,
                "evidence_moved": evidence_moved,
            }
        out["meta"] = {
            "from_version": ad.get("version"),
            "to_version": bd.get("version"),
            "baseline_rate": (ad.get("baseline_rate"), bd.get("baseline_rate")),
        }
        return out

    @staticmethod
    def _state_key(e: dict) -> tuple:
        if "evidence" in e:  # an AxisEntry
            return ("axis", e.get("state"))
        return ("style", e.get("enabled"), e.get("pinned"), e.get("text"))
