# output_feed — the publication contract (v1)

This package is the ONLY seam between the onus4 analytics engine and any
consumer product (Parlay Bay). The rule is non-negotiable:

> **A consumer never imports an onus4 internal module.** It reads the two
> surfaces this package publishes. The engine pushes; there is no write path
> from a consumer. The engine is free to change internals at will as long as
> this contract holds, and a consumer bug can never touch the engine.

## The portable contract package (what the consumer repo gets)

`CONTRACT.md` (the frozen v1 spec) + `feed.example.json` (a full realistic
sample) are self-sufficient: copy both into the consumer repo and it can build
mock-first with no engine access. `feed.example.json` is generated from
`build_feed`, so it can never drift from the real shape.

## Serving the feed (the engine-side process)

`output_feed.create_app(memory_db_path)` builds the read-only FastAPI route
(`GET /feed`, `GET /games/{game_pk}/angles`, `GET /health`). Run it as its own
long-lived process on the engine box, behind a reverse proxy that terminates
TLS, pointed at the same memory DB the orchestrator writes:

    # via the package entrypoint (reads ONUS4_MEMORY, like the orchestrator/dashboard):
    ONUS4_MEMORY=onus4_memory.sqlite python -m output_feed --port 8090

    # or the installed console command (after `pip install -e '.[dashboard]'`):
    onus4-feed --port 8090

It opens the DB `mode=ro` and has no write path — the consumer's `FEED_BASE_URL`
points at wherever the proxy exposes this (e.g. `https://feed.yourdomain.com`).

## The two read surfaces

1. **`output_feed_angles` (SQLite table, durable, append-only).** Every
   gate-passed angle the engine ever published, keyed on the `(game_pk, player,
   market_type)` identity with a stable `angle_id` — what reveal-state / billing
   keys against and what honest history is rebuilt from. A `final` angle is
   immutable; a `preliminary` angle (a pitcher call published early) has exactly
   one permitted transition — it matures in place to `final` under the same
   `angle_id` (see `stage`/CONTRACT.md). `thesis_ledger_id` links to the engine's
   evidence + settled outcome for the angle (exposed through the track-record
   block, not by letting consumers join engine tables), and is set only once the
   angle is `final` — preliminary calls are never graded.

2. **`output_feed_v1` (system_state key, the current-feed snapshot).** A single
   versioned JSON document refreshed every scan. A consumer's thin API serves
   this directly. Open the memory database read-only (`file:...?mode=ro`, the
   same WAL-safe pattern the dashboard uses) or ship the JSON however you like.

## The v1 document

```
{
  "feed_version": 1,
  "generated_at": <epoch seconds>,
  "date_ct": "YYYY-MM-DD",           // Central-time slate date
  "disclaimer": "...",                // must render adjacent to every angle
  "scan": {                           // free tier: the live-cadence indicator
    "last_scan_at": <epoch>, "scan_interval_seconds": <int|null>
  },
  "games": [ {                        // free tier: today's slate
    "game_pk", "home_team", "away_team", "first_pitch", "state",
    "home_pitcher", "away_pitcher",
    "intel": ["plain-language what-we-gathered bullets"],
    "n_angles",                       // the tease — active count only
    "angles_status", "angles_reason", // ready / empty ("why not") verdicts
    "stage", "pending", "invalidated_angle_ids"  // two-stage timing (CONTRACT.md)
  } ],
  "angles": [ {                       // paid tier: the published angles
    "angle_id",                       // stable — key reveals to this
    "feed_version", "game_pk", "date_ct", "home_team", "away_team",
    "first_pitch", "player", "player_id", "player_team",
    "market_type", "bet_type_label", "side", "line", "threshold_mode",
    "line_label", "headline", "model_prob",
    "confidence", "confidence_tier",  // high / medium / low
    "strength",                       // strong / lean
    "predictability_tier",            // bet-TYPE tier (bet_priority)
    "predictability_score",
    "reasons": ["reasoning bullets"],
    "thesis_ledger_id", "validation_gated": true, "published_at",
    "stage",                          // "final" | "preliminary" (early call)
    "pending", "caveat",              // what a preliminary call awaits + banner
    "invalidated", "invalidated_reason", "invalidated_at"  // buyer protection
  } ],
  "track_record": {                   // free tier: the trust hook
    "winrates":    [per (market_type, side): games, wins, win_rate],
    "roi":         [per (market_type, side): bets, wins, win_rate, roi],
    "calibration": [per market_type: games, predicted, actual, gap],
    "suppressed":  {"total": N, "by_reason": {...}}  // gate honesty counter
  },
  "bet_type_predictability": [        // what the product leads with
    {"market_type", "score", "tier", "structural", "empirical", "bets"}
  ]
}
```

Every angle in `angles` passed the hard pre-publish gate
(`niches/mlb/validation.py::angle_publishable` + the prop-offered check) —
`validation_gated` is always true by construction, and the angles the gate
suppressed are counted honestly in `track_record.suppressed`.

## Versioning

A consumer pins `feed_version`. Additive fields do not bump the version;
renames/removals/semantic changes do, and a v2 would publish under a new
`output_feed_v2` key (the key embeds the version) alongside v1 during
migration.
