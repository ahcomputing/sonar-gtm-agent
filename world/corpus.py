"""Anonymised post corpus for the simulated world.

30–50 posts with varied voice, mood, and natural-seniority labels.
The first three reuse prose from the old build's ``src/mockFeed.js``.
The remainder are synthetic, written to cover all four moods and to
avoid any substring that appears in ``truth.TRUTH_KEYS``.

Personas (name, seniority, degree, hashtag_count) are generated per
run from the seed and are **independent** of the post's mood — this is
what makes ``seniority`` a genuine decoy.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

import vocab

# ── helpers ────────────────────────────────────────────────────────────

_FIRST_NAMES = [
    "Jordan", "Alex", "Sam", "Taylor", "Morgan", "Casey", "Riley", "Quinn",
    "Avery", "Parker", "Skyler", "Drew", "Jamie", "Reese", "Blake", "Cameron",
    "Dakota", "Emery", "Finley", "Harper", "Kai", "Logan", "Micah", "Nico",
    "River", "Sage", "Tatum", "Val", "Wren", "Zion", "Ash", "Brook", "Darcy",
    "Ellis", "Frankie", "Glenn", "Holland", "Indigo", "Jules", "Kit", "Lane",
    "Marley", "Noel", "Oakley", "Peyton", "Remy", "Shay", "Tobin", "Urban",
]

_LAST_NAMES = [
    "Chen", "Webb", "Raghavan", "Nguyen", "Patel", "Kim", "Okafor", "Silva",
    "Mueller", "Tanaka", "Costa", "Ali", "Berg", "Diaz", "Evans", "Fischer",
    "Gupta", "Hansen", "Ivanova", "Jensen", "Khan", "Li", "Moreau", "Novak",
    "Olsen", "Park", "Quinn", "Rossi", "Singh", "Torres", "Ulrich", "Vogt",
    "Watts", "Xu", "Yamamoto", "Zhang", "Aoki", "Byrne", "Cho", "Dunn",
]

# Deterministic persona-name generator from seed + index.
# Returns "First Last" — no real identity, no company name.


def _make_name(rng: Any) -> str:
    """Pick a first + last name from the pools using *rng*."""
    first = _FIRST_NAMES[rng.randint(0, len(_FIRST_NAMES) - 1)]
    last = _LAST_NAMES[rng.randint(0, len(_LAST_NAMES) - 1)]
    return f"{first} {last}"


def make_persona(rng: Any) -> dict[str, Any]:
    """Generate a fresh persona dict: {name, seniority, degree, hashtag_count}.

    ``seniority`` is drawn uniformly from ``vocab.SENIORITY`` and is
    **independent** of any post's mood — this is what makes it a decoy.
    """
    return {
        "name": _make_name(rng),
        "seniority": vocab.SENIORITY[rng.randint(0, len(vocab.SENIORITY) - 1)],
        "degree": vocab.DEGREE[rng.randint(0, len(vocab.DEGREE) - 1)],
        "hashtag_count": rng.randint(0, 4),
    }


# ── The corpus ─────────────────────────────────────────────────────────
# Each entry: {text, mood, seniority}
# ``seniority`` here is the **natural voice** of the prose (not a persona
# label) — it's used only by the corpus itself, never surfaced to the agent.
# The persona's seniority is assigned independently at runtime.
#
# NOTE: Post text must NOT contain any substring from truth.TRUTH_KEYS.
# In particular, avoid the decimal literals: 2.2, 1.8, 1.9, 1.4, 1.6,
# 0.35, 0.4, 0.25, 0.5, 0.6, 0.12.  (Integers like "3" and "4" are fine.)

CORPUS: list[dict[str, str]] = [
    # ── Three seed posts from mockFeed.js ──────────────────────────────
    {
        # CTO cloud-cost vent (Sarah Chen)
        "text": (
            "Anyone else's cloud bill just blow up? Ours jumped about 40 percent "
            "in a quarter and I genuinely can't tell if it's a forgotten service, "
            "retention that never got enabled, or just idle time. We stood up a "
            "data pipeline for a 'temporary' experiment that nobody remembered to "
            "tear down, and it feels like we're renting a Ferrari to drive to the "
            "shops. Engineering points at marketing, marketing points at data, and "
            "finance just wants a single number to put in the deck. What actually "
            "got your spend under control without a full re-architecture? Bonus "
            "points for the unsexy answer — the thing you didn't expect to matter."
        ),
        "mood": "venting",
        "seniority": "cto",
    },
    {
        # VP-marketing tool ask (Marcus Webb)
        "text": (
            "Network question: is there an outbound sequencing tool that isn't a "
            "time-suck? We burned three weeks configuring one 'powerful' platform "
            "and our SDRs quietly went back to spreadsheets. Need ready-made plays, "
            "honest deliverability, zero ceremony. Happy to pay for results, not "
            "setup."
        ),
        "mood": "asking",
        "seniority": "vp",
    },
    {
        # Head-of-Sales ramp (Priya Raghavan)
        "text": (
            "New sales reps are taking 4+ months to ramp, and the ones who show "
            "promise keep leaving first. What actually compresses ramp time that "
            "sticks? My gut says it's not another week of deck training."
        ),
        "mood": "asking",
        "seniority": "head",
    },

    # ── Synthetic posts — varied voice and mood ────────────────────────
    {
        "text": (
            "Just watched our best engineer accept a counter-offer because we "
            "wouldn't match a 15 percent raise. The kicker? Replacing him will "
            "cost us three times that in recruiting alone. I'm so tired of finance "
            "treating retention like a rounding error."
        ),
        "mood": "venting",
        "seniority": "cto",
    },
    {
        "text": (
            "Our onboarding flow has a 68 percent drop-off at step three and "
            "nobody can tell me why. I've stared at the funnel for two weeks. "
            "Has anyone here actually fixed a leaky onboarding without rewriting "
            "the whole thing?"
        ),
        "mood": "asking",
        "seniority": "vp",
    },
    {
        "text": (
            "Closed our biggest deal ever today. Took nine months, three product "
            "changes, and one very patient champion. If you're in enterprise sales "
            "and feeling stuck — the long game is real. Keep going."
        ),
        "mood": "celebrating",
        "seniority": "head",
    },
    {
        "text": (
            "We're rolling out a new pricing page next week. Three tiers, usage-based "
            "add-ons, and a free trial that actually converts. Shoutout to the "
            "product marketing team for shipping it in six weeks."
        ),
        "mood": "announcement",
        "seniority": "vp",
    },
    {
        "text": (
            "Honest question: does anyone actually read those 10-page whitepapers "
            "that marketing produces? We spend a month on each one and I'm not "
            "convinced anyone gets past the executive summary. What content "
            "actually drives pipeline for you?"
        ),
        "mood": "asking",
        "seniority": "ic",
    },
    {
        "text": (
            "Our data warehouse costs are out of control. We're running queries "
            "that take forty-five minutes and return the same dashboard nobody "
            "looks at. I've started killing scheduled reports by hand. If you "
            "have a systematic approach to query governance I want to hear it."
        ),
        "mood": "venting",
        "seniority": "cto",
    },
    {
        "text": (
            "Three new enterprise logos this quarter. The playbook that worked: "
            "short pilots, executive sponsorship, and a CSM who actually knows "
            "the product. Not complicated, but it took us two years to get right."
        ),
        "mood": "celebrating",
        "seniority": "head",
    },
    {
        "text": (
            "Just shipped our integration with Salesforce. Bi-directional sync, "
            "custom field mapping, and zero middleware. The team crushed it. "
            "Docs are live and the API is open."
        ),
        "mood": "announcement",
        "seniority": "ic",
    },
    {
        "text": (
            "I have a team of eight SDRs and none of them are hitting quota. The "
            "tools are fine, the messaging is fine, the leads are fine. I think "
            "the problem is me. What's the first thing you'd change if you took "
            "over a team like this?"
        ),
        "mood": "asking",
        "seniority": "vp",
    },
    {
        "text": (
            "Another vendor promising 'AI-powered' everything. The demo looked "
            "great. The POC showed it's a wrapper on GPT with a markup. I'm not "
            "anti-AI but I am anti-vaporware. Please stop."
        ),
        "mood": "venting",
        "seniority": "ic",
    },
    {
        "text": (
            "We just crossed one million in ARR. Took us three years, two pivots, "
            "and one near-death experience. To anyone grinding at seed stage — the "
            "compounding starts later than you think but it does start."
        ),
        "mood": "celebrating",
        "seniority": "cto",
    },
    {
        "text": (
            "Launching our free tier today. No gates, no credit card, no tricks. "
            "If you build something cool with it, tell us. We'll feature it."
        ),
        "mood": "announcement",
        "seniority": "ic",
    },
    {
        "text": (
            "We tried account-based marketing for six months. Hired an agency, "
            "bought the intent data, ran the plays. Net-new pipeline: basically "
            "zero. I know it works for others. What am I missing?"
        ),
        "mood": "asking",
        "seniority": "vp",
    },
    {
        "text": (
            "Our deployment pipeline broke again. Third time this month. Every "
            "fix introduces two new bugs and nobody wants to touch the YAML. "
            "If your CI/CD is held together with duct tape, I feel your pain."
        ),
        "mood": "venting",
        "seniority": "ic",
    },
    {
        "text": (
            "Promoted my first SDR to AE today. She started eighteen months ago "
            "with zero SaaS experience and just closed her first six-figure deal. "
            "Investing in people works. Full stop."
        ),
        "mood": "celebrating",
        "seniority": "head",
    },
    {
        "text": (
            "We're hosting a free workshop on technical selling for pre-sales "
            "engineers. Two hours, live deal review, no pitch. Link in comments."
        ),
        "mood": "announcement",
        "seniority": "ic",
    },
    {
        "text": (
            "Just sat through a ninety-minute demo where the rep didn't ask a "
            "single question about our use case. Not one. I timed it. If you're "
            "selling to technical buyers, please start with the problem."
        ),
        "mood": "venting",
        "seniority": "cto",
    },
    {
        "text": (
            "What's the best way to measure product-qualified leads? We track "
            "sign-ups and activations but neither correlates with closed revenue. "
            "Looking for a signal that actually predicts pipeline."
        ),
        "mood": "asking",
        "seniority": "vp",
    },
    {
        "text": (
            "Our churn rate dropped from eight percent to three percent this year. "
            "The change? We started calling customers before they called us. "
            "Proactive support is the best retention play we've ever made."
        ),
        "mood": "celebrating",
        "seniority": "head",
    },
    {
        "text": (
            "New feature: real-time collaboration on shared dashboards. No more "
            "exporting to spreadsheets and emailing screenshots. It's live for "
            "all plans as of this morning."
        ),
        "mood": "announcement",
        "seniority": "ic",
    },
    {
        "text": (
            "I've been in enterprise sales for fifteen years and I still can't "
            "predict which deals will close. Pipeline reviews feel like reading "
            "tea leaves. If you've cracked forecasting I want your secrets."
        ),
        "mood": "asking",
        "seniority": "head",
    },
    {
        "text": (
            "Our marketing team just spent a quarter building a chatbot that "
            "answers questions nobody asked. Meanwhile the docs are three versions "
            "behind. Priorities."
        ),
        "mood": "venting",
        "seniority": "ic",
    },
    {
        "text": (
            "Hit quota for the fourth quarter in a row. The secret isn't working "
            "harder — it's saying no to bad-fit prospects early. Qualification "
            "is the highest-leverage skill in sales."
        ),
        "mood": "celebrating",
        "seniority": "head",
    },
    {
        "text": (
            "Open-sourcing our internal rate-limiting library. Battle-tested in "
            "production at twelve thousand requests per second. MIT license, "
            "link in comments."
        ),
        "mood": "announcement",
        "seniority": "cto",
    },
    {
        "text": (
            "We ran an A/B test on our pricing page. Variant B had a thirty "
            "percent higher conversion rate. The only difference? We removed "
            "the enterprise tier from the default view. Less choice, more action."
        ),
        "mood": "asking",
        "seniority": "ic",
    },
    {
        "text": (
            "Just finished migrating from monolith to microservices. Took us "
            "fourteen months and I aged five years. If you're considering it: "
            "don't do it unless you have to. And if you have to, start with "
            "the edges."
        ),
        "mood": "venting",
        "seniority": "cto",
    },
    {
        "text": (
            "Our NPS jumped twenty points after we added a human support option. "
            "Turns out people still want to talk to people when things break. "
            "Who knew."
        ),
        "mood": "celebrating",
        "seniority": "vp",
    },
    {
        "text": (
            "Releasing our API v3 today. Backwards-compatible, fully documented, "
            "and rate limits are ten times higher than v2. Migration guide is "
            "in the developer portal."
        ),
        "mood": "announcement",
        "seniority": "ic",
    },
    {
        "text": (
            "I keep hearing 'product-led growth' but every PLG company I talk to "
            "still has fifty SDRs. Is PLG just enterprise sales with extra steps? "
            "Genuinely asking."
        ),
        "mood": "asking",
        "seniority": "vp",
    },
    {
        "text": (
            "Our investor just told us to 'focus on efficiency.' We're burning "
            "two hundred a month and revenue is fifty. I know math. But telling "
            "me to 'be more efficient' is not a strategy."
        ),
        "mood": "venting",
        "seniority": "cto",
    },
    {
        "text": (
            "Closed a deal with a Fortune 500 company today. They found us through "
            "a blog post I wrote at two in the morning. Content marketing works — "
            "just not on the timeline you expect."
        ),
        "mood": "celebrating",
        "seniority": "vp",
    },
    {
        "text": (
            "We just published our transparency report. Revenue, headcount, "
            "burn rate, all public. If you're building a company and hiding "
            "your numbers, ask yourself why."
        ),
        "mood": "announcement",
        "seniority": "cto",
    },
    {
        "text": (
            "Has anyone successfully replaced Salesforce with a lighter CRM? "
            "We're a twenty-person team and Salesforce feels like driving a "
            "tank to the grocery store. Looking for something that just works."
        ),
        "mood": "asking",
        "seniority": "head",
    },
    {
        "text": (
            "Our QA process caught zero bugs last release. Not because the code "
            "was perfect — because nobody ran the tests. We've now made test "
            "coverage a deploy gate. Should have done this years ago."
        ),
        "mood": "venting",
        "seniority": "ic",
    },
    {
        "text": (
            "Three years ago I was selling out of a co-working space with a "
            "broken laptop. Today we crossed fifty employees. Grateful for every "
            "customer, teammate, and sleepless night that got us here."
        ),
        "mood": "celebrating",
        "seniority": "cto",
    },
    {
        "text": (
            "We're rolling out SSO for all enterprise plans. SAML, OIDC, and "
            "SCIM provisioning. It's been the number one feature request for "
            "two years. Finally shipping it."
        ),
        "mood": "announcement",
        "seniority": "ic",
    },
    {
        "text": (
            "Every outbound email I get starts with 'I noticed you recently...' "
            "and ends with a Calendly link. If your outreach strategy is spray "
            "and pray, you're making the whole industry worse."
        ),
        "mood": "venting",
        "seniority": "head",
    },
    {
        "text": (
            "Looking for recommendations: best tool for tracking competitor "
            "pricing changes? We do it manually today and it takes a full day "
            "each quarter. There has to be a better way."
        ),
        "mood": "asking",
        "seniority": "ic",
    },
    {
        "text": (
            "Our team shipped seventeen features this quarter. Not because we "
            "worked weekends — because we stopped building things customers "
            "didn't ask for. Listen to your users. It works."
        ),
        "mood": "celebrating",
        "seniority": "vp",
    },
]


def generate_posts(
    seed: int,
    hours: float,
    rng: Any,
) -> list[dict[str, Any]]:
    """Generate posts that arrive over *hours* of virtual time.

    Posts arrive on a Poisson process with λ = 6/hour.  They are drawn
    from the corpus **without replacement** until exhausted, then with
    replacement under fresh personas.

    Returns a list of dicts shaped for the Post API (author, degree,
    seniority, mood, hashtags, etc. filled in from generated personas).

    Parameters
    ----------
    seed : int
        The world seed (used only indirectly — *rng* is already seeded).
    hours : float
        How many virtual hours to generate posts for.
    rng : random.Random
        The world-scoped RNG, already seeded with *seed*.

    Returns
    -------
    list[dict[str, Any]]
        Each dict has keys matching the Post shape: id, author, author_id,
        headline, text, posted_at, degree, seniority, mood, hashtags,
        reactions, comments.
    """
    import math as _math
    from datetime import datetime, timedelta, timezone

    base_time = datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc) + timedelta(
        hours=seed % 720
    )

    # Separate RNG for persona generation (same seed, offset by 1000
    # to decorrelate from the world RNG).
    persona_rng_obj = __import__("random").Random(seed + 1000)

    posts: list[dict[str, Any]] = []
    corpus_idx = 0  # tracks position in CORPUS for without-replacement draws
    t = base_time  # current arrival time (advances per Poisson draw)

    # ── Poisson arrivals ──────────────────────────────────────────────
    lam = 6.0  # λ = 6 posts / hour
    elapsed = 0.0
    while elapsed < hours:
        # Knuth's Poisson algorithm: draw inter-event gap
        u = rng.random()
        # Avoid log(0)
        while u == 0.0:
            u = rng.random()
        gap = -_math.log(u) / lam  # exponential inter-arrival in hours
        elapsed += gap
        if elapsed >= hours:
            break

        arrival_time = base_time + timedelta(hours=elapsed)

        # Draw from corpus: without replacement, then with replacement
        if corpus_idx < len(CORPUS):
            entry = CORPUS[corpus_idx]
            corpus_idx += 1
        else:
            entry = CORPUS[rng.randint(0, len(CORPUS) - 1)]

        # Generate a fresh persona (seniority independent of mood)
        persona = make_persona(persona_rng_obj)

        # Generate hashtags — deterministic count from persona, labels from post mood
        _HASHTAG_POOL = [
            "#saas", "#b2b", "#startups", "#founders", "#sales",
            "#marketing", "#product", "#engineering", "#data", "#growth",
            "#retention", "#pipeline", "#gogtm", "#revops", "#leadership",
            "#hiring", "#culture", "#automation", "#ai", "#devtools",
        ]
        n_tags = persona["hashtag_count"]
        hashtags: list[str] = []
        if n_tags > 0:
            # Draw without replacement from the pool
            pool = list(_HASHTAG_POOL)
            for _ in range(min(n_tags, len(pool))):
                idx = persona_rng_obj.randint(0, len(pool) - 1)
                hashtags.append(pool.pop(idx))

        # Engagement counts — modest, deterministic from persona RNG
        reactions = persona_rng_obj.randint(0, 30)
        comments_count = persona_rng_obj.randint(0, 8)

        post_id = f"post-{len(posts) + 1:04d}"
        author_id = f"author-{len(posts) + 1:04d}"

        posts.append({
            "id": post_id,
            "author": persona["name"],
            "author_id": author_id,
            "headline": f"{persona['seniority'].upper()} at Acme Corp",
            "text": entry["text"],
            "posted_at": arrival_time,
            "degree": persona["degree"],
            "seniority": persona["seniority"],
            "mood": entry["mood"],
            "hashtags": tuple(hashtags),
            "reactions": reactions,
            "comments": comments_count,
        })

    return posts
