# Sonar — a self-improving GTM agent

**Build spec.** Companion documents: [`docs/PLAYBOOK.md`](docs/PLAYBOOK.md) (the
agent's memory) and [`docs/WORLD.md`](docs/WORLD.md) (the simulated world). Read
all three before writing code. Where they disagree, PLAYBOOK and WORLD win — this
document describes the system, those two define the contracts.

---

## 1. What this is

Sonar is a **browser co-pilot for LinkedIn**. You browse normally; it rides along.
For each post in your feed it decides whether the person is worth engaging, drafts
a reply with a stated objective, and shows you why. **You** edit and press send —
the agent never sends anything. It then remembers the thread, comes back hours
later to read what actually happened, and folds that outcome into a playbook that
changes **who it targets, when it comments, what kind of ask it makes, and what it
does next**.

### The one-sentence difference from a prompt wrapper

An agent that learns what *sounds* right is a copywriting assistant. Sonar learns
what *works*, because every action it proposes has a measurable objective and it
goes back to check.

### Non-negotiable constraints

1. **Nothing sends automatically.** Every outbound action is a human keystroke.
   This is enforced structurally, not by policy — see §6.
2. **The agent never contacts anyone it wasn't already going to.** It proposes
   replies on posts already in your feed. No DMs, no connection requests, no
   scraping of strangers, no outbound anything.
3. **The agent cannot see the world's ground truth.** Enforced by process
   boundary and by a test — see §7.

---

## 2. How this maps to the bounty

| Rubric line | Weight | Where it's satisfied |
|---|---|---|
| End-to-end GTM impact & execution | 30% | §4 loop: signal → opportunity → action → **observed outcome** → next action. Both surfaces. |
| Quality of the learning loop | 25% | Four learning channels (§5), evidence-backed playbook, control-armed learning curve (§8) |
| Trust, permissions, guardrails | 20% | §6 — human-send-by-construction, cooldowns, caps, kill switch, full activity trail |
| UX and explainability | 15% | Overlay's "Why I chose this" card, playbook provenance, before/after diffs (§9) |
| Technical execution & originality | 10% | Sealed ground truth + control arm; send-confirmation via request interception (§10) |

Named bonuses claimed: proactive scheduling (follow-up queue), experiment
selection (Thompson sampling), editable memory (playbook panel), rollback
(versioned playbook), rate caps (guardrails).

---

## 3. Architecture

The central design move: **the agent core never knows which world it is in.**

```
                    ┌────────────────────────────────────┐
                    │ agent/                             │
                    │   score → draft → stage → confirm  │
                    │   → schedule follow-up → observe   │
                    │   → learn → next                   │
                    └─────────────────┬──────────────────┘
                                      │  Surface interface
                      ┌───────────────┴────────────────┐
              LiveLinkedInSurface              SimulatedSurface
              selenium-wire + injected         world/ — FastAPI,
              shadow-DOM overlay.              virtual clock, hidden
              Human presses send.              ground truth. 1000× speed.
                                      │
                    ┌─────────────────┴──────────────────┐
                    │ llm_server/  Ollama proxy → model host │
                    └────────────────────────────────────┘
```

Consequences worth understanding before you build:

- The follow-up and outcome code is written **once** and runs identically in both
  worlds. Only `surface.now()` differs (virtual vs wall-clock).
- The simulator never has to imitate LinkedIn's DOM. It implements an interface,
  not a website. This is why it is a day of work and not a week.
- The learning loop can be tested headlessly, with no browser, at full speed.

### Layout

```
agent/
  core.py          the tick loop (§4)
  playbook.py      schema, load/save, promotion, versioning, rollback
  scoring.py       opportunity scoring — Thompson sampling over the playbook
  drafting.py      LLM draft + objective + rationale, via llm_server
  learning.py      the four feedback channels → playbook updates
  guardrails.py    cooldowns, caps, kill switch, allowlist
  followups.py     the due-queue
  surfaces/
    base.py        the Surface ABC and the four data contracts
    sim.py         HTTP client for world/
    live.py        selenium-wire + Chrome + overlay injection
world/             SEALED — see docs/WORLD.md
  server.py  truth.py  corpus.py  clock.py
llm_server/        harvested from the old repo, call discipline unchanged
overlay/           injected shadow-DOM UI (JS + CSS)
bench/             run.py, report.html — the learning-curve harness
state/             playbook.json, activity.jsonl, follow_ups.json
tests/
```

### Environment

Pin these **exactly**. A fresh venv resolves `blinker` to 1.9.0, which breaks
selenium-wire with a confusing, slow-to-diagnose failure. 1.7.0 is the version
verified working in `~/Desktop/Experiments/echoes/2.0/venv`.

```
python 3.12.3
selenium==4.38.0
selenium-wire==5.1.0
blinker==1.7.0
requests==2.32.5   urllib3==2.5.0
pyopenssl==25.3.0  cryptography==46.0.3
fastapi>=0.115  uvicorn[standard]>=0.30  pydantic>=2.8  httpx>=0.27
pytest>=8.0
```

Models on the Ollama host (`http://localhost:11434`), both confirmed present:

- **`gemma4:26b`** — the agent's drafts and rule induction. Quality work.
- **`gemma4:12b`** — the world's synthetic reply text. Volume work only.

Never use the 26B for volume; a 24-hour simulation would take hours.

---

## 4. The agent loop

### Data contracts (`agent/surfaces/base.py`)

```python
@dataclass(frozen=True)
class Post:
    id: str                 # stable per surface; Voyager URN when live
    author: str             # display name (live) or persona id (sim)
    author_id: str          # for the per-author cooldown
    headline: str
    text: str
    posted_at: datetime     # surface time
    degree: str             # "1st" | "2nd" | "3rd"
    seniority: str          # "cto" | "vp" | "head" | "ic"
    mood: str               # "venting" | "asking" | "announcement" | "celebrating"
    hashtags: tuple[str, ...]
    reactions: int
    comments: int

@dataclass(frozen=True)
class Draft:
    post_id: str
    text: str
    tactic: str             # see PLAYBOOK vocabulary
    objective: str          # what this is trying to CAUSE, one line
    rationale: str          # why this person, why now, why this ask
    playbook_version: int
    axes_used: dict         # {"segment": "seg-...", "timing": "tim-...", ...}

@dataclass(frozen=True)
class CommentRef:
    id: str                 # comment URN (live) or sim id
    post_id: str
    sent_at: datetime
    draft: Draft            # what was proposed
    final_text: str         # what the human actually sent — may differ

@dataclass(frozen=True)
class Observation:
    ref_id: str
    observed_at: datetime
    replies: int
    poster_replied: bool
    reactions: int
    resolved: bool          # False = too early, check again later
```

`mood` and `seniority` are classified by `gemma4:12b` on the live surface
(cached per post id) and are ground-truth labels in the sim.

### The `Surface` interface

```python
class Surface(ABC):
    def now(self) -> datetime: ...
    def list_opportunities(self, limit: int) -> list[Post]: ...
    def stage_comment(self, post_id: str, text: str) -> Draft: ...
    def confirm_sent(self, draft: Draft, timeout_s: float) -> CommentRef | None: ...
    def observe(self, refs: list[CommentRef]) -> list[Observation]: ...
```

`stage_comment` **never sends**. Live, it types into LinkedIn's real comment box
and stops. Sim, it holds the text pending.

### The tick

```
tick(surface):
    if guardrails.paused: return

    # 1. drain due follow-ups first — outcomes are worth more than new actions
    due = followups.due(surface.now())
    for obs in surface.observe([f.ref for f in due]):
        if obs.resolved:
            learning.ingest_outcome(obs)          # → playbook segments/timing/tactics
            followups.close(obs.ref_id)
            activity.log("observed", obs)
        else:
            followups.reschedule(obs.ref_id)      # next backoff step

    # 2. find the next best action
    posts = surface.list_opportunities(limit=20)
    posts = guardrails.filter(posts)              # cooldowns, caps, kill switch
    post, axes = scoring.pick(posts, playbook)    # Thompson sampling
    if post is None: return

    # 3. propose
    draft = drafting.compose(post, playbook, axes)
    activity.log("proposed", draft)
    surface.stage_comment(post.id, draft.text)

    # 4. wait for the human
    ref = surface.confirm_sent(draft, timeout_s=...)
    if ref is None:
        learning.ingest_discard(draft)            # negative evidence
        activity.log("discarded", draft)
        return
    if ref.final_text != draft.text:
        learning.ingest_edit(draft, ref.final_text)   # highest-signal channel
        activity.log("edited", ref)

    # 5. schedule the return visit
    followups.schedule(ref, due_at=surface.now() + FOLLOWUP_BACKOFF[0])
    activity.log("sent", ref)
```

`FOLLOWUP_BACKOFF = [2h, 24h, 72h]`. After the third check the ref is closed with
whatever was observed. A comment with zero replies after 72h is a *real outcome*,
not a missing one — record it as a failure, or the statistics will only ever see
successes.

---

## 5. Learning

Four channels, all writing to one playbook. Full detail in `docs/PLAYBOOK.md`.

| Channel | Trigger | Writes | Model |
|---|---|---|---|
| `feedback` | user types in "Instruct AI…" | `style_rules` | 26b |
| `edit_diff` | `ref.final_text != draft.text` | `style_rules` | 26b |
| `discard` | user dismissed the proposal | negative evidence on segment + tactic | none |
| `outcome` | a follow-up resolved | `segments`/`timing`/`tactics`/`formats`/`next_actions` | none |

Only `outcome` is statistical. `feedback` and `edit_diff` induce a rule by asking
the model what changed and why. `discard` is a counted signal, not a rule.

The old build had only `feedback`. **`edit_diff` is the cheapest high-value
addition** — the user's edit is the highest-signal correction available and the
previous build threw it away.

---

## 6. Guardrails

Sonar is **Propose-only, and that is a stated position rather than a missing
feature.** Say so in the README: *irreversible outbound actions require a human
keystroke, by construction — there is no code path that sends.*

Config lives in the playbook's `guardrails` block (user-owned, never learned):

| Setting | Default | Effect |
|---|---|---|
| `require_human_send` | `true` | Cannot be disabled from the UI. `live.py` has no send call at all |
| `outbound_allowlist` | `[]` | Ships empty. Any future outbound path must consult it |
| `author_cooldown_hours` | `72` | Never comment on the same person twice inside the window |
| `max_drafts_per_session` | `25` | Hard cap on proposals per run |
| `paused` | `false` | Kill switch, checked at the top of every tick and inside every wait |

The kill switch mirrors `browser_bot.py`'s `stop_event`: checked in every wait, so
stopping is immediate rather than "after the current action."

**Activity trail** (`state/activity.jsonl`, append-only, one JSON object per line):
every proposal recorded with `proposed | edited | sent | discarded | observed`,
the axes that produced it, the playbook version, and the rationale. This is the
audit log the bounty asks for and the data source for the overlay's Activity panel.

---

## 7. The seal

`world/truth.py` holds the hidden rules. Two mechanisms keep the agent honest:

1. **Process boundary.** The world runs as its own uvicorn service. The agent
   talks to it over HTTP and receives only what a real surface would return.
2. **Import ban.** `tests/test_seal.py` walks `agent/` and fails if any module
   imports `world`, or if any world HTTP response contains a key from
   `truth.TRUTH_KEYS`.

This turns "the agent can't cheat" from a claim into a property you can
demonstrate. Show the test passing during the demo.

---

## 8. The bench

```bash
./venv/bin/python bench/run.py --hours 24 --seed 42 --arms learning,control
```

**The control arm is not optional.** It is the same agent with learning disabled,
picking uniformly at random, against the same world and the same seed. Without it
a rising curve proves nothing — it could be drift, luck, or the world warming up.
With it, the gap between the lines *is* the learning, and it survives questioning.

`bench/report.html` — self-contained, no CDN:

1. Reply rate over simulated time, learning vs control, with confidence bands
2. Playbook diff: version 1 vs version N, grouped by axis
3. **Ground-truth scorecard** — see `docs/WORLD.md` §8 for the exact definition of
   "found a rule". Five real rules, two decoys, scored mechanically.
4. Headline line, e.g.
   `reply rate 11% → 34% · control flat at 12% · 4/5 rules found · 0/2 decoys chased`

This report is the demo's centrepiece and the artifact to submit.

---

## 9. The overlay

Injected into the LinkedIn tab via `driver.execute_script`, mounted **inside a
shadow root**. Non-negotiable: LinkedIn's stylesheet will otherwise destroy the
panel, and the panel's CSS will leak into LinkedIn.

A `MutationObserver` on the feed container attaches a "Sonar" affordance to each
post card as it scrolls in, so infinite scroll works for free.

Three panels, harvested from the old build:

- **Draft card** — the reply, the **objective**, and a "Why I chose this" section
  showing target, timing, tactic, rules applied, expected effect, and the
  live/demo badge. This was the strongest asset in the previous build; keep it.
- **Playbook** (from `src/brain.js`) — segments, timing, tactics, next actions,
  style rules. Every entry shows its evidence (`11/32 — 34%, ≥21% at 90%`) and
  provenance. Editable and toggleable; edits are user-owned and survive learning.
- **Activity** (from `src/activity.js`) — the trail, newest first, with status
  chips and the promotion lines.

JS → Python: injected code pushes onto `window.__sonar_q`; Python polls and drains
it every ~200ms. Unglamorous and completely reliable.

Reuse `styles/tokens.css`, `panels.css`, `feed.css` from the old repo verbatim
inside the shadow root.

---

## 10. The live surface

`agent/surfaces/live.py`. Chrome via selenium-wire, with a **persistent
`user-data-dir`** so the login survives between runs. You log in by hand, once.
No credential ever touches the code, and there is no login automation to write.

### Reading the feed

Do **not** scrape the DOM for post content. LinkedIn's front end is backed by the
**Voyager API**; selenium-wire sees those responses go past and they contain
author, headline, degree, post text, timestamp and counts as structured JSON. Same
technique as `browser_bot.py`'s token capture. DOM reading is the fallback only.

### Confirming a send — the hinge of the whole entry

`stage_comment` types the draft into the real comment box and stops.
When the human presses Enter, LinkedIn's own SPA fires a Voyager `POST` to the
comments endpoint. **selenium-wire observes that request and its response, and
that is what confirms the send** — returning the real comment URN.

So: zero automated sending, and a precise machine-readable record of what the
human actually did, including their edits. Lead with this in the README; it is
what makes a genuinely closed loop compatible with "do not contact real people."

### Observing outcomes

The follow-up queue revisits the post URL and reads the comment thread's Voyager
response for reply count, whether the poster is among the repliers, and reactions.
Reading your own comment's public thread is observation of your own data.

### Degradation

Every selector and every interception has a failure path that produces "couldn't
read this post" and continues. **A DOM change must never crash the tick loop.**

---

## 11. Build order

This order is load-bearing. Steps 1–5 need no browser at all, and by the end of
step 5 the rubric is provably satisfied.

1. ~~`spec.md`, `docs/PLAYBOOK.md`, `docs/WORLD.md`~~ ✅
2. `agent/playbook.py` + tests — schema, promotion maths, versioning, rollback
3. `world/` — clock, truth, corpus, HTTP surface
4. `agent/core.py` + `surfaces/sim.py` — the loop, closed, headless, stub drafts
5. `bench/` — learning curve with control arm ← **entry is now scoring**
6. `llm_server/` harvest — real drafts replace the stubs
7. `overlay/` — shadow-DOM UI, developed against the sim
8. `surfaces/live.py` — selenium-wire, injection, send-confirmation, follow-up
9. README + demo recording

If LinkedIn's DOM eats a day in step 8, the entry is already complete. The live
surface is upside, not foundation.

---

## 12. Out of scope — say no to these

No multi-user. No database (JSON files). No real ML (counting outcomes per axis
beats a model here, and it is explainable). No DMs, connection requests, or
anything outbound. No faithful LinkedIn clone — the world implements an interface,
not a website. No Autopilot mode.

---

## 13. Verification

```bash
./venv/bin/python -m pytest tests/
./venv/bin/python bench/run.py --hours 24 --seed 42 --arms learning,control
xdg-open bench/report.html
```

- Learning arm beats control by a wide margin; **both flat when learning is
  stubbed out** — run this sanity check, it catches a fake curve
- Same `--seed` twice ⇒ byte-identical `state/playbook.json`
- `tests/test_seal.py` fails if `agent/` imports `world/`
- Live: `./venv/bin/python -m agent.live` opens Chrome; log in; overlay appears on
  the feed; a post is scored and drafted; edit and send; activity trail shows
  `sent` with a real comment URN; hours later the follow-up records the observation

### Demo beat (4 minutes)

1. **Live** — overlay scores a real post, drafts with objective + "why", you edit
   and send, trail shows `edited` then `sent` with the URN. *(70s)*
2. **Follow-up** — a thread from earlier, revisited: 4 replies, poster among them.
   Show the playbook version bump it caused. *(40s)*
3. **Sim** — run 24 hours. Curve: learning climbs, control flat. *(60s)*
4. **The reveal** — playbook before/after, then unseal the ground truth: 4 of 5
   rules found, and it correctly ignored seniority, the variable every GTM tool
   assumes matters. *(50s)*
5. **Guardrails** — kill switch, cooldowns, and the fact that no send path exists
   in the codebase. *(20s)*
