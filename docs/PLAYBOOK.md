# The Playbook — Sonar's memory

The playbook is the agent's memory and the thing that must visibly change for the
entry to count as self-improving. It replaces the previous build's flat list of
style rules.

That flat list was the core weakness: every rule it could ever learn was about
*prose* ("never use sarcasm with C-level"). The bounty requires feedback to change
**targeting, message, channel, timing, or next action**. This schema has a home for
each, and every entry carries the evidence that put it there.

**Governing principle: nothing in the playbook is asserted without a count behind
it.** Any claim the UI makes must be traceable to trials. This is what separates a
learning demo from a puppet show, and it is also what stops `1/1 = 100%` — the
single most credibility-destroying thing a demo can display — from ever appearing.

Implemented by `agent/playbook.py`. Persisted at `state/playbook.json`.

---

## 1. Vocabulary

Fixed and closed. `world/` and `agent/` must agree exactly; a mismatch means the
bench scorecard silently measures nothing.

| Axis | Values | Source |
|---|---|---|
| `seniority` | `cto` · `vp` · `head` · `ic` | post author |
| `mood` | `venting` · `asking` · `announcement` · `celebrating` | post content |
| `degree` | `1st` · `2nd` · `3rd` | connection |
| `post_age` | `lt_90m` · `90m_to_6h` · `gt_6h` | comment time − post time |
| `tactic` | `specific_question` · `insight` · `resource_offer` · `pitch` | the draft's ask |
| `length` | `le_3_sent` · `4_to_5_sent` · `gt_5_sent` | the draft |

On the live surface, `mood` and `seniority` are classified by `gemma4:12b` and
cached per post id. In the sim they are ground-truth labels on the corpus.

---

## 2. Document shape

```jsonc
{
  "version": 7,                       // monotonic, +1 per mutation
  "parent_version": 6,                // null only for version 1
  "created_at": "2026-08-15T10:04:11Z",
  "schema": 1,

  "change": {                         // what produced THIS version
    "kind": "outcome",                // outcome | feedback | edit_diff | discard | user_edit
    "summary": "Promoted cto/venting/2nd → preferred (11/32 = 34%)",
    "evidence_ref": "seg-cto-venting" // id of the entry that moved
  },

  "persona": "You are an expert GTM agent…",   // IMMUTABLE. Learning never writes here.

  "baseline_rate": 0.12,              // running overall success rate; the bar for promotion

  "style_rules":  [ StyleRule ],      // MESSAGE — prose, learned from people
  "segments":     [ AxisEntry ],      // TARGETING — who
  "timing":       [ AxisEntry ],      // TIMING — when
  "tactics":      [ AxisEntry ],      // MESSAGE — what ask
  "formats":      [ AxisEntry ],      // MESSAGE — shape/length, learned from outcomes
  "next_actions": [ AxisEntry ],      // NEXT ACTION — what follows

  "guardrails": {                     // USER-OWNED. Learning never writes here.
    "max_drafts_per_session": 25,
    "author_cooldown_hours": 72,
    "outbound_allowlist": [],
    "require_human_send": true,
    "paused": false
  }
}
```

### `StyleRule`

```jsonc
{
  "id": "sty-3",
  "text": "Keep replies under 3 sentences",
  "enabled": true,                    // user can toggle; learning must respect it
  "origin": "edit_diff",              // seed | feedback | edit_diff
  "source": "user cut the draft from 6 sentences to 2",
  "applied": 14,                      // times this rule shaped a draft
  "created_version": 4,
  "pinned": false                     // user-pinned rules are never removed by learning
}
```

`applied` is incremented when the model reports the rule in `rules_applied`.
**Match on rule `id`, not on rule text.** The previous build matched on exact
text against LLM output, and a 26B model paraphrases — so the counter that made
learning visible read zero on live runs. Have the drafting prompt return the ids
it was given.

### `AxisEntry`

One per value of one axis. Identical shape across `segments`, `timing`,
`tactics`, `formats`, `next_actions`.

`style_rules` and `formats` both concern the message, and the split is
deliberate: a **style rule** is induced from a *person* (feedback or an edit) and
is prose the model is told to follow; a **format entry** is induced from
*outcomes* and is a structural property the agent chooses and measures. "Never be
sarcastic with a CTO" is a style rule. "Replies of three sentences or fewer get
answered more often" is a format entry, and only the second kind can be
discovered without anyone saying anything.

```jsonc
{
  "id": "seg-cto-venting",
  "match": { "seniority": "cto", "mood": "venting", "degree": "2nd" },
  "state": "preferred",               // exploring | preferred | avoided
  "state_since_version": 7,
  "evidence": {
    "trials": 32,                     // proposals that were SENT and resolved
    "successes": 11,                  // resolved with >= 1 reply
    "engagement_sum": 19.0,           // sum of engagement scores (see §3)
    "discards": 4,                    // proposals the user threw away
    "rate": 0.344,                    // successes / trials — display only
    "wilson_low": 0.213,              // 90% lower bound — the number the UI may claim
    "wilson_high": 0.492,
    "last_updated_v": 7
  }
}
```

`match` for `segments` is a conjunction; for the other lists it is a single key —
`{"post_age": "lt_90m"}`, `{"tactic": "pitch"}`, `{"length": "le_3_sent"}`,
`{"when": "poster_replied", "do": "wait_48h_then_connect"}`.

**Segment cardinality.** The full cross-product is 4 × 4 × 3 = 48 segments, which
is too many to fill in 24 simulated hours. Track **marginals plus one interaction**:
every single-key entry (`{"seniority": "cto"}`, `{"mood": "venting"}`, …) plus
`mood × degree`. That is 11 + 12 = 23 entries and it fills fast enough to move.
Create entries lazily on first trial.

---

## 3. Two numbers, two jobs

Success rule: any reply counts, poster replying is a bonus.

```python
success    = observation.replies >= 1                        # Bernoulli — the statistics
engagement = 1.0 * observation.replies + 2.0 * observation.poster_replied   # display, tie-breaks
```

Keeping the learning signal binary is what lets the Beta and Wilson maths stay
honest. The richer score is still accumulated in `engagement_sum` and shown in the
UI, and it breaks ties between two entries with equal success rates.

---

## 4. The maths

Two short functions. Both earn their place.

### Selection — Thompson sampling

For each axis, sample every candidate entry and prefer the highest draw:

```python
def sample(entry) -> float:
    a = 1 + entry.evidence.successes
    b = 1 + entry.evidence.trials - entry.evidence.successes
    return random.betavariate(a, b)
```

This gives explore/exploit for free: untried entries have wide distributions and
still get picked sometimes, and confident winners dominate. It is also explainable
in one sentence — *"we keep sampling the untried options because we aren't sure
about them yet"* — which matters more for the 15% explainability score than any
amount of cleverness.

`scoring.pick()` samples each axis independently, scores each candidate post as
the product of its axes' samples, and returns the highest. Pass the RNG in so the
bench can seed it.

### Display — Wilson lower bound at 90%

```python
def wilson(successes: int, trials: int, z: float = 1.645) -> tuple[float, float]:
    if trials == 0:
        return (0.0, 1.0)
    p = successes / trials
    d = 1 + z*z/trials
    centre = (p + z*z/(2*trials)) / d
    half = z * math.sqrt(p*(1-p)/trials + z*z/(4*trials*trials)) / d
    return (max(0.0, centre - half), min(1.0, centre + half))
```

**The UI may only ever claim `wilson_low`.** Format: `11/32 — 34% (≥21% at 90%)`.

---

## 5. Promotion

Evaluated after every outcome ingestion, per entry:

| Transition | Condition |
|---|---|
| `exploring → preferred` | `trials >= 8` and `wilson_low > baseline_rate` |
| `exploring → avoided` | `trials >= 8` and `wilson_high < baseline_rate` |
| `preferred → exploring` | `wilson_low <= baseline_rate` (evidence decayed — matters under drift) |
| `avoided → exploring` | `wilson_high >= baseline_rate` |

`baseline_rate` is the running overall success rate across all resolved trials.

`avoided` entries are **not** banned. They are heavily down-weighted (multiply the
Thompson sample by 0.15) but still occasionally sampled, so the agent can recover
if the world changes. A hard ban makes drift unrecoverable.

Every transition writes a new playbook version and an activity line:

```
PROMOTED  mood=venting → preferred   11/32 = 34%  (≥21% at 90%)  baseline 12%
AVOIDED   tactic=pitch → avoided      0/12 =  0%  (≤22% at 90%)  baseline 12%
DEMOTED   post_age=lt_90m → exploring  9/41 = 22%  (≥12% at 90%)  baseline 21%
```

Those lines are the "self-improving must change behaviour" evidence. Put them in
the Activity panel *and* the bench report.

---

## 6. The four learning channels

### `outcome` — statistical, no LLM

A follow-up resolves. For each axis value the draft used, increment `trials`,
increment `successes` if `success`, add to `engagement_sum`, recompute `rate` and
Wilson bounds, then run promotion. Update `baseline_rate`.

**A comment with zero replies after the last backoff step is a resolved failure,
not a missing datapoint.** Record it. Otherwise the statistics only ever see
successes and every rate converges to 1.0.

### `edit_diff` — LLM, highest signal

Fires when `ref.final_text != draft.text`. Ask `gemma4:26b` for the *general*
lesson, not a description of the diff:

> System: You compare an AI draft with the human's edited version and extract the
> general writing rule the edit implies. Return ONLY JSON.
> User: BEFORE: … AFTER: … Existing rules: … Return `{"rule": "<one imperative
> sentence, or empty if the edit was cosmetic>", "supersedes": "<rule id or empty>"}`

Empty `rule` ⇒ no change. Cosmetic edits (typos, a name) must not create rules or
the playbook fills with noise within a session. If `supersedes` names an existing
rule, replace it rather than appending — this is how contradictions get resolved.

### `feedback` — LLM

The "Instruct AI…" box. Same induction, same `supersedes` mechanism.

> ⚠️ **Do not repeat the old build's bug.** Its client re-appended every rule the
> model had dropped, so "overwrite on contradiction" never actually overwrote and
> the server's 12-rule cap was defeated. Apply `supersedes` by **id** and let
> removals stand.

### `discard` — counted, no LLM

The user dismissed the proposal without sending. Increment `discards` on each axis
value the draft used. Discards do **not** count as `trials` — the action never
happened, so it has no outcome. They feed selection separately: multiply the
Thompson sample by `0.9 ** discards`, capped at 0.5. A user repeatedly throwing
away pitches to CTOs should shift behaviour before any outcome data exists.

---

## 7. Versioning, rollback, before/after

Every mutation writes a new version with `parent_version` set. Keep the last 50 in
`state/playbook_history/v{n}.json`; write atomically (temp file + `os.replace`) so
a crash mid-write cannot corrupt memory.

- **Rollback** — `playbook.rollback(to_version)` copies that version forward as a
  new version with `change.kind = "rollback"`. History is never rewritten. This is
  a named bounty bonus and it costs almost nothing.
- **Before/after** — `playbook.diff(a, b)` returns per-axis added / removed /
  state-changed / evidence-moved. Drives the bench report's diff section and the
  overlay's "what changed" view. The bounty explicitly asks to *show* a
  before-and-after cycle; this is that.

---

## 8. What the user owns

Learning must never overwrite these:

- `persona`
- `guardrails.*`
- any `StyleRule` with `pinned: true`
- `enabled: false` on a style rule — a disabled rule stays disabled

A user edit writes a version with `change.kind = "user_edit"`, so the trail shows
who changed what. The playbook panel is editable; that is the "editable memory"
bonus.

---

## 9. Worked example

```
v1  seed. baseline 0.00. everything exploring.
v2  outcome: comment on venting CTO post got 2 replies.
      mood=venting        1/1   (no promotion, trials < 8)
      post_age=lt_90m     1/1
      tactic=specific_question 1/1
v6  edit_diff: user cut 6 sentences to 2.
      + sty-4 "Keep replies under 3 sentences" (origin edit_diff)
v11 outcome: 8th resolved trial on mood=venting.
      mood=venting 5/8 = 62%, wilson_low 0.35 > baseline 0.14
      → PROMOTED. change.summary written. Activity line emitted.
v19 outcome: tactic=pitch reaches 0/12, wilson_high 0.22 < baseline 0.19
      → AVOIDED. Thompson weight × 0.15. The agent stops pitching.
v24 outcome: seniority=cto 6/28 = 21% ≈ baseline 20%, CI spans it
      → stays exploring forever. Correct: seniority is a decoy (docs/WORLD.md §4).
```

That last line is the point of the whole design. The agent does not learn that
seniority is a decoy by being told — it learns it by never accumulating evidence
that seniority separates outcomes, and the schema is what lets it *show* that.
