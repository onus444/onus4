# Fabricating-fallback audit — MLB and WNBA

*Read-only sweep against CLAUDE.md RULE 1. Nothing changed. Findings ranked by
whether a wrong value says "we don't know" or says something false about a
named person.*

## Headline

**WNBA is essentially clean.** It was built with the abstain discipline
already: every rate, minutes projection and variance estimate returns `None`
on a thin sample and the models decline to publish. Two cosmetic truthiness
checks, nothing that fabricates.

**MLB is clean on RATES and leaky on WORKLOAD.** Every model correctly
abstains when it has no rate for the player (`k9`, `hr_rate`, `hit_rate` …) —
that is the important half, and it means MLB never had soccer's "same number
for every player at this position" problem. What it does substitute is
**playing time**: how many innings a pitcher will throw, how many plate
appearances a batter will get. Those are still specific claims about named
people built from league constants.

The single most convincing piece of evidence that these are bugs rather than
decisions: **two sibling models handle the identical input differently.**

| | missing `ip_per_start` |
|---|---|
| `models/pitcher_outs.py` | returns `None` → **model abstains**, logs "no workload for X" |
| `models/pitcher_strikeouts.py` | substitutes **5.3 IP** and prices anyway |

Same data, same pitcher, same slate, opposite policies. `pitcher_outs` was
written later and is the pattern to copy.

---

## MLB findings

### F1 — `DEFAULT_IP_PER_START = 5.3` substituted for a named pitcher  **HIGH**

`niches/mlb/models/pitcher_strikeouts.py:175-185`

```python
def _expected_ip(metadata, ip_per_start) -> float:
    raw = metadata.get("expected_ip")
    if raw is None:
        raw = ip_per_start
    try:
        ip = float(raw) if raw is not None else DEFAULT_IP_PER_START
    except (TypeError, ValueError):
        ip = DEFAULT_IP_PER_START
    return max(_MIN_IP, min(_MAX_IP, ip))
```

It feeds the projection directly — `lam = k9 * (expected_ip / 9.0) * …` — so
a swingman who goes 3 innings and an ace who goes 7 are both asserted at 5.3.
RULE 1 test: if 5.3 is wrong, it says something false about *this pitcher's
outing*, not "we don't know".

**Partial mitigation already present:** the confidence block records
`"expected_ip": metadata.get("expected_ip") is not None or ip_per_start is not
None`, so a substituted workload lowers the published confidence. The
degradation is visible — it just isn't refused.

### F2 — the same 5.3 again, one layer up  **HIGH**

`niches/mlb/workload.py:73` — `_project_ip` returns `_DEFAULT_IP, False` when
a pitcher has no recorded starts at all (a debutant, a callup, a cold feed).

### F3 — a 0.0-IP disaster start reads as a normal one  **HIGH (real bug)**

`niches/mlb/workload.py:75`

```python
short = sum(1 for s in starts[-3:] if (s.get("ip") or 99) < 4.0)
```

A pitcher pulled after 0 outs has `ip = 0.0`. `0.0 or 99` → **99**, which is
not `< 4.0`, so the worst possible outing is invisible to opener detection.
One line up, `ips = [float(s["ip"]) for s in starts if s.get("ip")]` drops
that same start from the average entirely — so a pitcher who got shelled
projects *better* than he actually is.

This is RULE 1 corollary 4 exactly: `0` and `None` are different. It produces
wrong numbers today, independent of any policy question.

*(`workload.py:43`'s `sum(s.get("ip") or 0 …)` is the same idiom but benign —
`0 or 0` is still 0.)*

### F4 — `DEFAULT_PA_PER_GAME = 4.1` across five batter models  **MEDIUM**

`player_home_run.py:78`, `player_walks.py:89`, `player_hits.py:79`,
`player_total_bases.py:93`, `player_hits_runs_rbis.py:80` — all identical:

```python
pa = float(metadata.get("expected_pa") or DEFAULT_PA_PER_GAME)
```

Two separate problems in one line:

1. **Truthiness.** A genuine `expected_pa` of `0.0` becomes 4.1.
2. **The assumption itself.** With no posted lineup, a bench bat or a platoon
   player is priced as a mid-order regular.

**Why this is MEDIUM and not HIGH.** The *rate* is always real — the model
abstains outright if it has no HR/hit rate for the man. Only his playing time
is assumed, the spread of plausible values is narrow (3.9–4.8 across the whole
order), and `lineup.is_scratched` already abstains on a **confirmed** scratch.
So the error is bounded in a way soccer's shot rate was not. It is still a
claim about a named person, and it still deserves a decision.

### F5 — unreadable batting slot → 4.1 PA  **LOW**

`niches/mlb/lineup.py:73,75` — `_ORDER_PA.get(int(entry.get("order") or 0),
_DEFAULT_PA)`. He *is* in the posted order, but if the slot is missing he gets
the generic number rather than abstaining. Narrow, but the same shape.

### F6 — generational suffixes are deliberately merged  **LOW / latent**

`niches/mlb/player_names.py` strips `jr`, `sr`, `ii`, `iii`, `iv`, `v` so
"Ronald Acuña Jr." and "Ronald Acuña" resolve together — which is the point,
and correct for the common case. It also means a father and son would collide.
No live MLB collision today (Guerrero Sr., Tatis Sr. are retired), so this is
latent rather than active.

**Note:** `niches/soccer/identity.py` has the identical treatment in
`_PARTICLES`. Same latent risk, same shape, and worth deciding once for both.

### MLB — what is already correct

Worth stating, because it is most of the surface area:

- **Every model abstains on a missing player rate.** `k9`, `hr_rate`,
  `hit_rate` all `return None` with a logged reason. This is the big one.
- `statcast_enrichment.py` — every factor path ends at `return 1.0` when the
  profile is unavailable. The `_LEAGUE_*` constants are ratio *denominators*
  (`barrel / _LEAGUE_BARREL`), which is the legitimate use.
- `stolen_base_enrichment.py`, `pitch_mix.py`, `weather.py`, `park_factors.py`
  — same pattern, all neutral on missing.
- `thesis_baselines.py` — shrinks a realized rate toward the v1 default by
  sample size, and it is a *baseline for the edge reference*, not a claim
  about a player. Legitimate.
- `matchup_history.py` — shrink with `K`. Legitimate.
- `identity.py` / `player_names.py` — a curated canonical crosswalk with exact
  matching. No fuzzy matching, no partial matching, no guessing.
- `models/pitcher_outs.py` — abstains on missing workload. **The template.**

---

## WNBA findings

### W1 — variance floor when a player's own spread is unknown  **ACCEPTABLE**

`niches/basketball/models.py:62` — `_effective_sd` uses `_MIN_SD_FRAC * mean`
when `sd is None`.

I judge this compliant, and want to say why rather than just wave it through:
the floor is derived from **the player's own mean**, not from a league table,
and it errs toward a *wider* distribution — more uncertainty, not false
precision. `own_variance` is also already reported in the confidence
components, so the degradation is visible. Degrade, not fabricate.

### W2 — truthiness on a numeric league average  **LOW**

`niches/basketball/stat_env.py:87` — `if not league or val is None: return 1.0`.
A league average of `0.0` would be read as missing. Benign in practice
(league-average points/rebounds/assists/threes are never zero) but it is the
wrong check next to a correct `val is None` on the same line.

Same idiom at `thesis.py:220`, `float(script.get("pace_f") or 1.0)` — also
benign, since the fallback is a neutral 1.0.

### WNBA — what is already correct

This niche is the good example in the codebase:

- `minutes.project_minutes` — `None` below 3 played games. The docstring even
  says "abstaining (None) when there's nothing real to project from".
- `minutes.per_minute_rate` — two floors (games *and* total minutes), `None`
  below either.
- `minutes.stat_stddev` — `None` below 5 games.
- `thesis._stat_angle` — `if rate is None: return None`, first thing it does.
- `stat_env`, `splits.home_away_factor`, `schedule_context`, `usage_shift` —
  every one returns a neutral **1.0** on a thin or missing sample, never a
  magnitude.
- DNPs are excluded from rates deliberately (a 0-minute game is availability
  information, not rotation information) — a correct distinction.

---

## Suggested fix order, when you want it

1. **F3** — a real bug producing wrong numbers now, no policy call needed.
2. **F1 + F2** — make `pitcher_strikeouts` abstain like `pitcher_outs` already
   does. The template exists; this is mostly deletion.
3. **F4** — needs your call. Abstaining every batter prop until lineups post
   would cut MLB's early-read volume substantially. The middle option is to
   abstain only when the player isn't an established regular, using the
   playing-time history we already store.
4. **F5, F6, W2** — minor; F6 is a decision to make once for both sports.

The audit found nothing in either sport as severe as soccer's positional-rate
substitution. MLB's leaks are all about *playing time*; the *rates* — the part
that actually says "this is what kind of player he is" — were already honest
in both.
