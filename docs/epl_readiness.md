# EPL — readiness report and the site prompt

*Status at build completion (E0–E5 done). Kickoff: **2026-08-21 19:00Z**
(FPL GW1 deadline 17:30Z). The engine is live-but-quiet until then.*

## 1. What the system is doing RIGHT NOW (pre-season)

The EPL niche is registered and scanning on every cycle alongside MLB and the
WNBA. Because there are no fixtures yet, each scan is intentionally cheap and
produces nothing:

| Step | Behaviour today | Behaviour from Aug 21 |
|---|---|---|
| Slate read | ESPN `eng.1` returns 0 matches for today → the loop exits early | the matchday's fixtures |
| Squad build | not reached (no matches) | one FPL read per scan: 558 players, availability + rates |
| Angle build | nothing built | per-match props for eligible players |
| Publishing | nothing published | early reads → firmed at the line → voided at T−60 if never priced |
| Board / feed | an empty `epl` board + snapshot | the live matchday board |
| Settlement | nothing pending | ESPN box → graded ledger → receipts |
| Learning loops | run, find zero settled rows, store an empty report | fill from matchday 1 |
| Marketing / Discord | **OFF** (`epl_marketing_enabled = False`) | stays off until quality is proven |

So the honest summary: **it is wired, warm, and silent.** The value of it
running now is that any plumbing error surfaces in the logs *before* there is
a real slate, and the FPL prior-season rates are already readable, so the
model is not cold on day one.

**One thing to expect on Aug 21:** props post on US books around match week,
so the first matchday may publish few or even zero FIRMED angles. That is the
firm-or-void contract working, not a failure. Re-run the odds probe on match
week to freeze the real menu:

```
python scripts/probe_epl_data.py --date 20260821 --odds
```

## 2. The prop menu (modeled; offered-set confirmed at match week)

| Prop | Model shape |
|---|---|
| Shots on target | per-90 rate × expected minutes × opponent env × game script |
| Shots | same |
| Anytime goalscorer | Poisson zero-tail at 1+, with a penalty-taker λ bump |
| Assists | same counting shape (the noisiest — priced accordingly) |
| Goalkeeper saves | opponent shots-on-target generated × his stopped share × workload |

Predictability ranking the engine itself computes (structural priors):
saves 0.84 > shots 0.77 > SOT 0.73 > goalscorer 0.63 > assists 0.49.

## 3. Guarantees that hold on day one

- **Firm-up cutoff T−60**: past kickoff − 60 min, every published angle is
  either firmed (a real market line priced it) or invalidated. `n_early → 0`.
- **Unfirmed is never graded** — an early read cannot produce a receipt.
- **A player who never features is VOIDED**, never scored a fabricated zero.
  (ESPN's soccer feed has no minutes field, so this rides on `appearances`.)
- **Postponed is terminal**: state `postponed`, `purchasable: false`, every
  angle invalidated, with a reason and a stable first-seen timestamp.
- **Isolated learning**: EPL's ledger cannot dilute MLB's or the WNBA's.
- **Both learning dials OFF** until EPL's own verdicts stabilise.

## 4. Upgrading the model later (the seam that matters)

New prop ideas — "keeper claims per opponent cross", "defender clearances vs
a long-ball side", "midfielder tackles vs a possession team" — are **one entry
in `niches/soccer/prop_specs.py`**: a `PropSpec` with its own λ builder, its
game-script family (`attack` or `saves`), and the positions it applies to.
The thesis, the niche, staging, the feed contract, and all three learning
loops are untouched by construction (pinned by a test). Add the stat's
vocabulary in `labels.py` and its settlement key, and the new prop inherits
grading, receipts, attribution, the data audit, and the firm-up guarantees
automatically.

If a new idea needs a new INPUT (e.g. opponent crosses per match), add the
field to `PropInputs` once and every future spec can read it.

## 5. Site prompt — EPL, gated to two accounts

> **A third sport is live on the engine feed: `GET /feed?sport=epl`
> (Premier League).** It is the same document shape you already render for
> MLB and WNBA — same `games[]`, `angles[]`, `results[]`, `track_record`,
> `platform_stats`, same `n_angles` / `n_confirmed` / `n_early` /
> `n_featured` counts, same firmness fields (`calibrated_prob`, `firmed_at`),
> same postponed contract. No new field shapes.
>
> **Access: gate the EPL tab to exactly two accounts** — `ayeplys444@gmail.com`
> and my brother's account — exactly how WNBA debuted. Nobody else should see
> the tab, the slate, or any EPL angle while the model builds its record. Do
> not add it to public navigation, marketing pages, or the homepage stat bar
> copy.
>
> **What to build:**
> 1. An EPL tab/route behind that two-account gate, reusing the existing
>    sport-switch component (`?sport=epl`).
> 2. Bet-type labels for the five props: "Player Shots on Target", "Player
>    Shots", "Anytime Goalscorer", "Player Assists", "Goalkeeper Saves".
>    The goalscorer prop is a yes/no `at_least` call (threshold 1) — render it
>    like MLB's home-run prop, not as an over/under line.
> 3. Soccer wording: "kickoff" not "first pitch" (the field is still
>    `first_pitch` in the payload — do not expect a rename), "match" not
>    "game", "starting XI" where you show what an early read is waiting on
>    (`pending` may contain `starting_xi`).
> 4. One new driver chip may appear: `game_script` ("Game script"). Render it
>    with the existing chip component; no special handling.
> 5. **Expect a small or empty board at first.** EPL kicks off 2026-08-21, and
>    US books post player props close to match week, so early matchdays may
>    show few firmed picks or none. Render the honest zero — do not fall back
>    to placeholder content.
>
> **Unchanged guarantees you can rely on:** past kickoff − 60 minutes every
> angle is firmed or invalidated (`n_early` → 0); a graded angle is always
> firmed; a postponed match is `purchasable: false` with all angles
> invalidated; and `platform_stats` totals now include EPL automatically.
>
> Produce a short plan + tests for the gate (verify a third, non-gated
> account cannot reach EPL data by any route, including a direct URL) and
> report back when it's live.

## 6. Remaining before matchday

1. **Match-week odds probe** (`--odds`) to freeze the offered prop menu and
   confirm US book coverage. This is the only genuinely open question.
2. Optional: `DISCORD_WEBHOOK_EPL` if you want a channel ready (marketing
   stays off regardless; the weekly self-audit posts to the SYSTEM channel).
3. Watch the first matchday's logs, then the first weekly autopsy.
