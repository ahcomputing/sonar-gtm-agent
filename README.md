# Sonar — a self-improving GTM agent

A **browser co-pilot for LinkedIn**. You browse normally; Sonar rides along.
For each post in your feed it decides whether the person is worth engaging,
drafts a reply with a stated objective, and shows you why. **You** edit and
press send — the agent never sends anything. It then remembers the thread,
comes back hours later to read what actually happened, and folds that outcome
into a playbook that changes *who it targets, when it comments, what kind of
ask it makes, and what it does next*.

An agent that learns what *sounds* right is a copywriting assistant. Sonar
learns what *works*, because every action it proposes has a measurable
objective and it goes back to check.

## Propose-only, by construction

Irreversible outbound actions require a human keystroke — **there is no code
path that sends.** The live surface types your draft into LinkedIn's real
comment box and stops; it *confirms* the send by observing the Voyager request
your Enter key produced, so it gets a precise machine-readable record of what
you actually did — including your edits — without ever pressing the button
itself. `require_human_send` is not a setting that could be switched off; it is
a structural fact (asserted in `agent/guardrails.py`).

Other guardrails, all user-owned in the playbook's `guardrails` block:
per-author cooldown (72h), session draft cap (25), kill switch (checked at the
top of every tick and inside every wait), and an outbound allowlist that ships
empty and must be consulted by any future outbound path. Every proposal lands
in `state/activity.jsonl` — an append-only trail of
`proposed | edited | sent | discarded | observed | promotion`.

## Architecture

```
agent/            the tick loop: score → draft → stage → confirm
                  → schedule follow-up → observe → learn → next
  core.py         the loop (spec §4)          playbook.py   memory + versioning
  scoring.py      Thompson sampling           learning.py   4 feedback channels
  drafting.py     LLM drafts + stubs          guardrails.py cooldowns, caps, kill switch
  followups.py    the due-queue               activity.py   the audit trail
  surfaces/base.py   the Surface ABC + data contracts
  surfaces/sim.py    HTTP client for the world
  surfaces/live.py   selenium-wire + Voyager interception + shadow-DOM overlay
world/            SEALED simulated LinkedIn: FastAPI, virtual clock, hidden
                  ground truth, 1000× speed. The agent never sees the answers
                  (process boundary + import ban — tests/test_seal.py).
llm_server/       Ollama proxy (gemma4:26b drafts/induction, gemma4:12b volume)
overlay/          injected shadow-DOM UI: draft card, playbook, activity
bench/            the learning-curve harness with a control arm
state/            playbook.json, activity.jsonl, follow_ups.json (+ history)
```

The follow-up and outcome code is written once and runs identically in both
worlds — only `surface.now()` differs (virtual vs wall clock).

## Setup

```bash
python3 -m venv venv
./venv/bin/pip install -r requirements.txt   # pins blinker==1.7.0 — required
./venv/bin/python -m pytest tests/           # 227 tests
```

Models on the Ollama host (`http://localhost:11434`): `gemma4:26b` (drafts, rule
induction) and `gemma4:12b` (mood/seniority classification, volume). The bench
defaults to `--fast` (stub drafts, no LLM) so it is reproducible and offline;
use the model for the live surface and the demo run.

## The bench — proof of learning

```bash
./venv/bin/python bench/run.py --hours 24 --seed 42 --arms learning,control --fast
xdg-open bench/report.html
```

Runs 24 simulated hours against the sealed world, twice: the learning agent,
and a **control arm** — the same agent with learning disabled, picking
uniformly at random against the same world and seed. The gap between the two
curves *is* the learning; the control is what survives "how do you know?".
The report (`bench/report.html`, self-contained, no CDN) shows:

1. reply rate over simulated time, learning vs control, with Wilson 90% bands
2. the playbook diff — v1 vs final, grouped by axis, with the promotion lines
3. the **ground-truth scorecard**: five real rules, two decoys, scored
   mechanically against the hidden answer key
4. a headline line

Determinism: `--fast` with the same seed twice gives a byte-identical
`state/playbook.json` (regression-tested in `tests/test_bench.py`). The sanity
check that catches a fake curve: `--no-learning` makes **both** arms flat.

The world has hidden ground truth (`world/truth.py`): five factors that move
reply probability (mood, timing, tactic, length, degree) and two decoys
(seniority, hashtags). The agent discovers them through outcomes — it is never
told. The seal keeps it honest: `world/` runs as its own process, no response
body contains a truth key, and `tests/test_seal.py` walks `agent/` and fails on
any import of `world`.

## Live mode

```bash
./venv/bin/python -m agent.live
```

Chrome opens with a persistent profile (`state/chrome_profile`) — **log in by
hand, once.** No credential ever touches the code, and there is no login
automation. The overlay appears on the feed; posts are scored and drafted with
an objective and a "Why I chose this" card. Edit and press send yourself: the
activity trail records `edited` then `sent` with the real comment URN, and
hours later the follow-up queue revisits the thread and records the outcome.

Reading your own comment's public thread is observation of your own data. The
feed is read through the Voyager API responses selenium-wire sees go past —
the same data LinkedIn's front end receives. Every selector and interception
has a failure path that produces "couldn't read this post" and continues: a
DOM change never crashes the loop.

## The four learning channels

| Channel | Trigger | Writes |
|---|---|---|
| `feedback` | you type in "Instruct AI…" | style rules |
| `edit_diff` | your sent text differs from the draft | style rules |
| `discard` | you dismissed the proposal | counted negative evidence |
| `outcome` | a follow-up resolved | segments / timing / tactics / formats |

Only `outcome` is statistical. Promotion needs ≥8 resolved trials and a Wilson
90% bound clear of the running baseline — `1/1 = 100%` can never be displayed
as learned. The playbook is versioned (50 snapshots), rollbackable, and
editable — your edits are user-owned and survive learning.

## Demo beat (4 minutes)

1. **Live** — overlay scores a real post, drafts with objective + "why", you
   edit and send, trail shows `edited` then `sent` with the URN.
2. **Follow-up** — a thread from earlier, revisited: replies recorded, and the
   playbook version bump it caused.
3. **Sim** — `bench/run.py --hours 48 --seed 42` — the curve climbs, control
   stays flat.
4. **The reveal** — playbook before/after, then the scorecard: rules found,
   and the decoys it correctly ignored — including seniority, the variable
   every GTM tool assumes matters.
5. **Guardrails** — kill switch, cooldowns, and the fact that no send path
   exists anywhere in the codebase.
