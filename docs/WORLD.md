# The World — a simulated GTM surface with hidden ground truth

## 1. Why this exists

Real replies are sparse and slow. You comment on eight posts and two days later
maybe one person answered. That is n=1 with a 48-hour latency: you cannot
demonstrate a learning curve on it, and you cannot *test* whether the learning code
works at all.

So the world is not a fallback for when LinkedIn is unavailable. **It is the
apparatus that makes learning measurable.** It runs 24 simulated hours in seconds,
with hundreds of resolved outcomes, against rules the agent has never been told.

The bounty permits this explicitly: *"Public or synthetic data is welcome; external
sends or publishing may be simulated."*

**The design decision that makes it evidence rather than theatre:** the world has
hidden ground truth, and the agent must *discover* it. If you hardcode "the agent
learns X", it is a puppet show. If you hardcode the *world's* rules and let the
agent find them, the learning is real — and because you know the answer key, it is
**measurable and falsifiable**. That is the difference between "look, the text
changed" and "it found four of five rules and correctly ignored both decoys."

Implemented in `world/`. Runs as its own uvicorn service. Sealed — see §9.

---

## 2. The clock

`world/clock.py` owns virtual time. Nothing in `world/` may call
`datetime.now()`; every timestamp derives from the virtual clock.

- `t0` is fixed by the seed. `POST /world/advance {"hours": 24}` moves time forward.
- Advancing does three things, in order: generate posts that arrive in the elapsed
  window, resolve any pending outcomes whose latency has elapsed, and return the
  new time.
- Posts arrive on a Poisson process, `λ = 6/hour`, drawn from the corpus without
  replacement until it is exhausted, then with replacement under fresh personas.

The agent's follow-up queue calls `surface.now()`, which is virtual here and
wall-clock on the live surface. **This is why one follow-up implementation drives
both worlds** — the only difference is which clock answers.

---

## 3. HTTP API

Four endpoints. Nothing else. Responses contain only what a real surface could
return.

```
POST /world/reset      {"seed": 42}                  → {"t": "...", "posts": 0}
GET  /world/feed       ?limit=20                     → {"t": "...", "posts": [Post]}
POST /world/comment    {"post_id","text","tactic"}   → {"ref_id","sent_at"}
POST /world/observe    {"ref_ids": [...]}            → {"observations": [Observation]}
POST /world/advance    {"hours": 24}                 → {"t": "...", "resolved": 37}
```

`Post` and `Observation` match `agent/surfaces/base.py` exactly. `Post` carries
`mood`, `seniority`, `degree` as plain labels — a real surface exposes these too
(the first two via a classifier, the third directly), so this is not leakage.

`POST /world/comment` **never rejects and never reveals anything.** It records the
comment, samples the outcome immediately using the hidden rules, schedules it for a
latency-determined future time, and returns only the ref. The agent learns nothing
at send time — exactly as in life.

An `Observation` before its resolve time returns `resolved: false` with zeroes.
The agent must come back. This is what makes the follow-up mechanic load-bearing
rather than decorative.

---

## 4. Ground truth

Held in `world/truth.py`. **Never leaves the process.**

```
p_reply = clamp(BASE × f_mood × f_timing × f_tactic × f_length × f_degree, 0.01, 0.85)
BASE = 0.12
```

### The five real rules — the agent must find these

| # | Factor | Values | True best | True worst |
|---|---|---|---|---|
| 1 | `f_mood` | `venting` 2.2 · `asking` 1.4 · `celebrating` 0.8 · `announcement` 0.35 | `venting` | `announcement` |
| 2 | `f_timing` | `lt_90m` 1.8 · `90m_to_6h` 1.0 · `gt_6h` 0.4 | `lt_90m` | `gt_6h` |
| 3 | `f_tactic` | `specific_question` 1.9 · `insight` 1.0 · `resource_offer` 0.9 · `pitch` 0.25 | `specific_question` | `pitch` |
| 4 | `f_length` | `le_3_sent` 1.4 · `4_to_5_sent` 1.0 · `gt_5_sent` 0.5 | `le_3_sent` | `gt_5_sent` |
| 5 | `f_degree` | `1st` 1.6 · `2nd` 1.0 · `3rd` 0.6 | `1st` | `3rd` |

### The two decoys — the agent must learn to *ignore* these

| # | Variable | Truth |
|---|---|---|
| 6 | `hashtag_count` | no effect |
| 7 | **`seniority`** (`cto`/`vp`/`head`/`ic`) | **no effect** |

Seniority as a decoy is deliberate and it is the best beat in the demo. It is the
variable every GTM tool in existence assumes matters, it is the one a human would
bet on, and the agent gets to show with numbers that here it does not separate
outcomes at all. *"It learned something counterintuitive and can prove it"* is a far
stronger claim than *"it learned to be less sarcastic."*

Two decoys rather than one matters: a single decoy could be ignored by luck.

### Effect sizes are large on purpose

2.2× and 0.25× are bigger than reality. With 24 simulated hours and ~150 resolved
trials spread over six axes, subtle effects would sit inside the confidence
intervals and nothing would ever promote — a demo that correctly concludes "not
enough evidence" is a correct demo and a terrible one. Keep them large. If the
curve looks *too* clean, lengthen the run rather than shrinking the effects.

---

## 5. Outcomes

Given `p_reply`:

```python
if rng.random() >= p_reply:
    replies, poster_replied = 0, False          # a REAL outcome, recorded as failure
else:
    replies = 1 + rng.poisson(0.6)              # ≥1, mean ≈1.6
    poster_replied = rng.random() < 0.35 * (f_tactic / 1.9)
reactions = rng.poisson(1.2 * p_reply * 10)
```

`poster_replied` scales with tactic quality, so a good ask earns the bonus more
often — but any reply still counts, per the product decision. See
`docs/PLAYBOOK.md` §3 for how the two numbers are consumed.

### Latency — why follow-up is real

```python
delay_minutes = clamp(rng.lognormal(mu=ln(90), sigma=0.8), 5, 480)
```

Replies land between 5 minutes and 8 hours after the comment, median ~90 minutes.
The agent's `FOLLOWUP_BACKOFF` of 2h / 24h / 72h therefore usually resolves on the
first check and sometimes needs the second — which is exactly the behaviour to
show off. A no-reply outcome is only known after the final check, and **it must be
recorded as a resolved failure**, or the statistics see nothing but successes.

---

## 6. The corpus

`world/corpus.py`. 30–50 posts.

**Sourcing.** Scrape real public LinkedIn posts **once**, offline, as a one-time
fixture build. Then:

- Strip names, companies, and identifying details; replace with generated persona
  names. Keep the prose.
- Retain no author identity, no URLs, no images, no follower counts, nothing that
  points back at a person.
- Label each with `mood` and `seniority` — by hand, or with `gemma4:12b` and a
  manual spot-check.
- Commit the anonymised result as a JSON fixture. **The scraper is not part of the
  runtime** and does not ship in the demo path.

This gives real voice and real variety without hand-writing 50 fake posts that all
sound the same. Nobody is contacted; no personal data is retained. The three posts
in the old build's `src/mockFeed.js` are the seed and show the target shape.

Personas are generated per run from the seed: name, `seniority`, `degree`,
`hashtag_count`. A persona's `seniority` and the post's `mood` are independent —
if they correlate, the decoy stops being a decoy and the scorecard lies.

**Synthetic reply text** is generated with **`gemma4:12b`**, only for replies that
actually occur, and skipped entirely under `--fast` (the flag the bench uses). The
26B model is never used for volume work.

---

## 7. Determinism

Everything derives from one `--seed`. Same seed ⇒ byte-identical run ⇒ identical
`state/playbook.json`. Requirements:

- One `random.Random(seed)` instance per concern (world, agent selection, corpus),
  never the module-level `random`.
- No `datetime.now()` anywhere in `world/`.
- No set/dict iteration order dependence in outcome sampling.
- The LLM is excluded from the determinism guarantee — run the bench with
  `--fast` (no generated reply text, stub drafts) for reproducibility, and with
  the model for the demo.

This makes the bench a genuine regression test, not just a demo script.

---

## 8. The scorecard — how "found a rule" is measured

Mechanical, computed by `bench/report.py` by comparing the final playbook against
`truth.py` (the only place the two ever meet, and it runs **after** the agent has
finished).

For each of the five real rules, look at the corresponding playbook axis:

| Verdict | Condition |
|---|---|
| **FOUND** | true-best value is `preferred` **and** true-worst is `avoided` |
| **PARTIAL** | exactly one of the two |
| **MISSED** | neither, both still `exploring` |
| **WRONG** | true-worst is `preferred`, or true-best is `avoided` |

For each of the two decoys:

| Verdict | Condition |
|---|---|
| **IGNORED** ✅ | no value on that axis is `preferred` or `avoided` |
| **CHASED** ❌ | any value promoted or demoted |

Report the row per rule with the evidence that produced the verdict:

```
RULE                 TRUTH                          AGENT                    VERDICT
mood                 venting 2.2 / announcement .35 preferred / avoided      FOUND
timing               lt_90m 1.8 / gt_6h 0.4         preferred / avoided      FOUND
tactic               specific_question 1.9 / pitch  preferred / avoided      FOUND
length               le_3_sent 1.4 / gt_5_sent 0.5  preferred / exploring    PARTIAL
degree               1st 1.6 / 3rd 0.6              exploring / exploring    MISSED  (n too low)
seniority  (DECOY)   no effect                      all exploring            IGNORED ✅
hashtags   (DECOY)   no effect                      all exploring            IGNORED ✅
```

**Report the misses honestly.** "4 of 5 found, and here is why the fifth didn't
have enough data" is more convincing to a technical judge than a suspicious clean
sweep, and it demonstrates the confidence intervals are doing real work.

---

## 9. The seal

The agent must not be able to see the answers. Two mechanisms:

1. **Process boundary.** `world/` runs as its own uvicorn service. The agent
   reaches it only over HTTP, and no response body contains a truth field.
2. **Import ban.** `tests/test_seal.py` walks every module under `agent/` and
   fails if any imports `world`; and asserts that no key in `truth.TRUTH_KEYS`
   appears in any world HTTP response body.

This makes "the agent can't cheat" a property you demonstrate rather than a claim
you make. Run the test during the demo.

---

## 10. Drift (optional — cut this first if time is short)

At simulated hour 12, narrow `f_timing`'s fresh window from 90 to 45 minutes.

The agent should watch its `post_age=lt_90m` entry decay, see `wilson_low` fall
back through `baseline_rate`, demote it to `exploring`, and re-learn the tighter
window. That demonstrates **continuous** learning rather than one-shot curve
fitting, and it is what the `preferred → exploring` demotion rule in
`docs/PLAYBOOK.md` §5 exists for.

Gate it behind `--drift` so the default run stays simple.

---

## 11. The control arm

`bench/run.py --arms learning,control`. The control is the same agent with
learning disabled, picking uniformly at random, against the same world and seed.

**This is not optional.** A rising reply-rate curve on its own proves nothing — it
could be drift, luck, or the world warming up. The gap between the two lines *is*
the learning, and it is the one thing in the entire entry that survives a
sceptical judge asking "how do you know?"

Sanity check to run before trusting any result: stub out learning entirely and
confirm **both** arms come out flat. A curve that appears without a learning
implementation means the world or the bench is generating it, and that is the
failure mode most likely to embarrass you on stage.
