# output_feed contract — v1 (FROZEN)

This is the portable interface between the onus4 engine and a consumer product
(Parlay Bay). **Copy this file and `feed.example.json` into the consumer repo**;
together they are the complete, self-sufficient spec — the consumer needs no
engine code and no running engine to build against them (develop against the
example JSON, then point `FEED_BASE_URL` at the live route at deploy).

The golden rule: **a consumer reads this contract and nothing else.** It never
imports an engine module and never opens the engine database. The engine pushes;
the consumer reads. The engine may change any internal at will as long as this
contract holds.

## Transport — the read-only HTTP route

Run `output_feed.create_app(memory_db_path)` (a small FastAPI app) as its own
process on the engine box, behind the operator's reverse proxy. It opens the
engine DB **read-only** — there is no write path.

**Auth.** When the engine sets `OUTPUT_FEED_API_KEY`, every route except
`/health` requires a matching **`X-API-Key`** request header. The consumer sends
this header on its server-side fetches; it is the shared secret that stops the
world from fetching the **paid** angles directly and bypassing the paywall.
(Entitlement — which *user* paid for which game — remains the consumer's job;
this key only gates machine-to-machine access to the engine.) If the key is
unset, the app is open (local/mock dev). Endpoints:

| Method & path | Returns |
|---|---|
| `GET /feed` | The current `output_feed_v1` document (below). |
| `GET /games/{game_pk}/angles` | One game's published angles — the token-unlock unit: `{ "game_pk", "disclaimer", "angles": [Angle, …] }`. 404 when the game has no published angles. |
| `GET /games/{game_pk}/results` | One game's settled RECEIPTS (accuracy grading): `{ "game_pk", "disclaimer", "results": [Result, …] }`. An empty list is meaningful (game not settled yet) — always 200. |
| `GET /health` | `{ "ok", "feed_version", "generated_at", "n_games" }` — liveness + freshness. |

The consumer's backend fetches these server-side, caches them, and overlays its
own token/entitlement layer. The reveal/billing unit is `game_pk`; individual
angle provenance is `angle_id` (stable + immutable).

## The `output_feed_v1` document (`GET /feed`)

See `feed.example.json` for a full realistic instance. Shape:

```
{
  "feed_version": 1,                  // pin this; see Versioning
  "generated_at": <epoch seconds>,
  "date_ct": "YYYY-MM-DD",            // Central-time slate date
  "disclaimer": "...",                // MUST render adjacent to every angle
  "scan": { "last_scan_at": <epoch|null>, "scan_interval_seconds": <int|null> },
  "throughput": {                     // free-tier "how much analyzed today" + health
    "games_in_window", "games_with_angles", "games_no_angles",
    "games_finalized", "angles_cached", "angles_published_today",
    "angles_suppressed_total", "angles_suppressed_by_reason": {reason: n},
    "thin_recent", "thin_recent_sample", "empty_cycle": bool, "updated_at"
  },
  "games": [ Game, … ],               // FREE tier
  "angles": [ Angle, … ],             // PAID tier (gate by entitlement per game_pk)
  "results": [ Result, … ],           // FREE tier — rolling settled receipts,
                                      // newest first (capped ~150)
  "track_record": {                   // FREE tier — the trust hook
    "winrates":    [ {market_type, side, games, wins, win_rate}, … ],
    "roi":         [ {market_type, side, bets, wins, win_rate, roi}, … ],
    "calibration": [ {market_type, games, predicted, actual, gap}, … ],
    "projection_accuracy": [          // point-estimate accuracy per type:
      {market_type, games,            //   bias > 0 = projections run HIGH,
       bias, mae}, …                  //   mae = typical miss distance
    ],
    "clv": [                          // closing-line value per type:
      {market_type, bets, avg_clv,    //   avg_clv > 0 = our calls beat the
       beat_close_rate}, …            //   market's closing price on average
    ],
    "by_confidence": [                // hit-rate bucketed by confidence tier:
      {tier, games, wins, hit_rate}   //   "HIGH-confidence calls hit N% over M"
    ],                                //   tiers: high / medium / low
    "suppressed":  { total, by_reason: {reason: n} }
  },
  "bet_type_predictability": [        // what the product leads with
    { market_type, score, tier, structural, empirical, bets }, …
  ]
}
```

### Game (free tier — always visible)
```
{ "game_pk", "home_team", "away_team", "first_pitch",
  "state",                            // pregame | live | final | scheduled
  "home_pitcher", "away_pitcher",
  "intel": ["plain-language what-we-gathered bullets"],
  "n_angles",                         // the TEASE — count of ACTIVE angles, never
                                      //   the angles themselves
  "angles_status", "angles_reason",   // ready / empty ("why not") verdicts
  "purchasable",                      // true = published angles to sell RIGHT NOW
                                      //   (preliminary OR final) — render the
                                      //   unlock button off this one bool
  "stage",                            // "preliminary" | "final" | null  (added v1)
                                      //   preliminary = this game still has an
                                      //   early call in it; final = all confirmed
  "pending": ["confirmed_lineup", …], // what a preliminary game is waiting on (v1)
  "invalidated_angle_ids": [ … ],     // angle_ids since struck dead, e.g. a
                                      //   scratched starter (added v1)
  "results_available" }               // true = settled receipts exist for this game
```
A game never contains the angles themselves or any internal prop rows — only the
count. The angles come from `GET /games/{game_pk}/angles` after a token unlock.

### Result (the receipt — free tier; the trust mechanism)
Accuracy framing, not win/loss bragging: what we projected, the safe line we
called, what actually happened, and how far off the point estimate was.
```
{ "result_id", "angle_id",            // joins 1:1 to the published Angle
  "thesis_ledger_id", "game_pk", "date_ct", "player",
  "market_type", "side", "line", "line_label",
  "projected", "projected_stat",      // e.g. 5.3 "total bases" (null on old rows)
  "actual",                           // the box-score number
  "call_hit",                         // did OUR call (back or fade) win
  "event_hit",                        // did the over/at-least itself happen
  "projection_error",                 // signed: + = projection ran high
  "cleared_by",                       // actual minus the number that settles the
                                      //   bet: + = landed clear of the line
  "note",                             // one readable sentence: "Projected 5.3
                                      //   total bases; called 2+ total bases;
                                      //   he got 3 — cleared by 1."
  "model_prob", "confidence", "settled_at", "published_at" }
```

### Angle (paid tier — behind the token unlock)
```
{ "angle_id",                         // stable, immutable — key reveals to this
  "feed_version", "game_pk", "date_ct", "home_team", "away_team", "first_pitch",
  "player", "player_id", "player_team",
  "market_type", "bet_type_label", "side", "line", "threshold_mode", "line_label",
  "headline", "model_prob",
  "confidence", "confidence_tier",    // high | medium | low
  "strength",                         // strong | lean  (market-aware — see below)
  "market_verdict",                   // +EV | -EV | fair | null (no line)
  "predictability_tier",              // bet-TYPE tier: high | medium | low
  "predictability_score",
  "reasons": ["reasoning bullets"],
  "thesis_ledger_id",
  "validation_gated": true,           // always true — see Guarantees
  "published_at",
  "stage",                            // "final" | "preliminary"        (added v1)
  "pending": ["confirmed_lineup", …], // non-empty only while preliminary (v1)
  "caveat",                           // plain-language preliminary banner, or null
  "invalidated": false,               // true = this call is dead (added v1)
  "invalidated_reason",               // why, when invalidated (else null)
  "invalidated_at" }                  // ISO timestamp, or null
```

`strength` is market-aware: a model-convincing lean is `strong` only when the
market has no line to check OR agrees it's `+EV`. A model-strong lean the market
prices as `-EV` is shown as `strength: "lean"` with `market_verdict: "-EV"` — so
the product never features a play the market fades as "strong."

### Preliminary vs final angles (the two-stage timeline — added, v1-compatible)
The engine publishes a lineup-**independent** angle (today: pitcher strikeouts,
built entirely from the confirmed probable starter) **early**, hours before first
pitch, as a **`preliminary`** call — the *same* modeled angle, shown earlier and
labelled honestly. When lineups confirm it **matures in place to `final`** under
the **same `angle_id`** (the projection may sharpen slightly; the call stands).
Lineup-**dependent** angles (all batter props) still appear only at `final`.

This is a timing/presentation feature, **not** a data-quality change:
- **`stage: "preliminary"`** → render an "early call" badge and show `caveat` +
  `pending`. `pending` values: `confirmed_lineup` (opposing lineup may refine the
  projection), `market_line` (no consensus line priced onto it yet).
- **`stage: "final"`** → `pending` is `[]`, `caveat` is `null` — the confirmed
  call. Old v1 rows and every settled angle are `final`.
- **`invalidated: true`** → the subject fell out after publish (e.g. a scratched
  starter). Render the angle struck-through with `invalidated_reason`; it no
  longer counts toward `n_angles`/`purchasable`, but the id is still returned (and
  listed in the game's `invalidated_angle_ids`) so a prior buyer sees the honest
  update. An angle is **only ever graded once `final`** — a preliminary call is
  never sold as "confident" or entered into the track record.

Consumers that ignore these keys keep working unchanged: a preliminary angle is a
normal, honest angle that simply also carries a stage badge.

## Two surfaces, two lifetimes (important)
- **`GET /feed` is a rolling, capped window** — today's games, `results` (≈150
  newest), and `track_record` reflect a recent window and churn as time passes.
  Its job is "the system is live and has been hitting lately," not an archive.
- **`GET /games/{pk}/angles` and `GET /games/{pk}/results` are the PERMANENT
  per-game record.** They read the durable append-only store, fully decoupled
  from the `/feed` window: for **any** `game_pk` ever published they return the
  angles + settled results **forever**, long after that game leaves `/feed`.
  This is the "unlock once, yours forever" backbone — bind reveals to `game_pk`
  / `angle_id` and re-fetch these routes at any time. Nothing but an operator's
  explicit full niche wipe ever removes these rows; there is no time-based
  pruning.

## Guarantees the engine makes
- Every angle in `angles` (and every `GET /games/{pk}/angles` row) passed the
  hard pre-publish gate — `validation_gated` is always `true`. The angles the
  gate suppressed are counted honestly in `track_record.suppressed` /
  `throughput.angles_suppressed_*`.
- A published angle is unique per `(game_pk, player, market_type)`, and its
  `angle_id` **never changes or is reused** — safe to key reveals and billing to
  it. A **`final`** angle is fully immutable. A **`preliminary`** angle has
  exactly one permitted transition: it **matures in place to `final`** under the
  same `angle_id` (its modeled fields may refine on that single transition) — a
  buyer keeps the exact angle they unlocked. Once `final`, it never changes.
- Every angle is **graded only when `final`**. A preliminary call is feed-only —
  never entered into the ledger, the track record, or the confidence stats — so
  the "confident play" quality bar is exactly what it always was.
- `games[]` carries today's **full** slate at all hours (state `scheduled` early,
  `pregame`/`live`/`final` later); `purchasable` is the single honest "we have a
  published angle to sell right now" signal — true the moment an honest angle
  exists (preliminary or final), false when a game's only angles are invalidated.
  `results_available` flips true once a game's receipts exist.

## Versioning
Pin `feed_version`. Additive fields (new keys) do NOT bump the version — tolerate
unknown keys. Renames, removals, or semantic changes bump it, and a v2 publishes
under a new `output_feed_v2` state key + route alongside v1 during migration.
