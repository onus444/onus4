# Parlay Bay site upgrade — preliminary (early) angles

**Give this file to the site-side AI (Fable).** It describes an **additive,
v1-compatible** upgrade to the `output_feed` contract. Copy the refreshed
`output_feed/CONTRACT.md` and `output_feed/feed.example.json` into the Parlay Bay
repo alongside this note; nothing you already built breaks.

## What changed (and what did NOT)

The engine now publishes a game's **lineup-independent** angle — today that's
**pitcher strikeouts**, built entirely from the confirmed probable starter —
**early**, hours before first pitch, labelled **`preliminary`**. When lineups
confirm, that same angle **matures in place to `final`** under the **same
`angle_id`**. Lineup-dependent angles (all batter props) still only appear at
`final`, exactly as before.

**This is a timing/presentation change, not a data-quality change.** It is the
same modeled angle, the same math, shown earlier and labelled honestly. Concrete
guarantees the engine still makes:

- `feed_version` is still **`1`**. Every new field is additive. If you ignore all
  of them, the site behaves exactly as it does today.
- An angle is **graded / sold as "confident" / entered into the track record ONLY
  once `final`.** A preliminary call never touches the ledger, `track_record`, or
  the confidence stats. The "confident play" bar is unchanged.
- `angle_id` is still stable and permanent. A preliminary angle has exactly one
  allowed transition — mature in place to `final` (fields may sharpen slightly on
  that single step). A buyer who unlocked it **keeps the exact angle**.

## New fields

### On each `Angle` (`GET /feed` → `angles[]`, and `GET /games/{pk}/angles`)
| field | meaning |
|---|---|
| `stage` | `"preliminary"` (early call) or `"final"` (confirmed call). Old rows = `"final"`. |
| `pending` | list of what a preliminary call still awaits: `"confirmed_lineup"` (opposing lineup may refine the projection), `"market_line"` (no consensus line priced yet). `[]` when final. |
| `caveat` | plain-language banner for a preliminary call (ready to render as-is). `null` when final. |
| `invalidated` | `true` if the subject fell out after publish (e.g. scratched starter). |
| `invalidated_reason` / `invalidated_at` | why + when (else `null`). |

### On each `Game` (`GET /feed` → `games[]`)
| field | meaning |
|---|---|
| `stage` | `"preliminary"` if the game still has an early call in it, else `"final"`, else `null` (no angles). |
| `pending` | union of what the game's preliminary angles await. |
| `invalidated_angle_ids` | `angle_id`s in this game that have been struck dead. |
| `purchasable` | now **`true` the moment an honest angle exists (preliminary OR final)** — so the unlock button lights up earlier. Still driven by this one bool. |
| `n_angles` | count of **active** (non-invalidated) angles. |
| `n_confirmed` | active angles a real market line has firmed (calibrated). Integer when the durable store is wired, else `null` → fall back to `n_angles`. |
| `n_early` | active angles that are still early reads (no line yet). Integer or `null`, same as above. **Invariant: `n_confirmed + n_early == n_angles`** whenever both are non-null. Lead the card with `n_confirmed` so a big pre-tip early-read count reads honestly. |
| `n_featured` | the ONE honest "picks" count: active angles that are priced (`calibrated_prob != null`), not a `pass` grade, and not a `skip` pick'em tier — exactly the featured cards the game page renders. Integer or `null`. **Invariant: `n_featured <= n_confirmed <= n_angles`.** `0` is valid (a game of only passes/early reads). This is the slate "picks" number; `n_confirmed`/`n_angles` are secondary fallbacks. |
| `postponed_reason` | short human phrase (e.g. `"Postponed - Weather"`) when we have one, else `null`; meaningful only when `state === "postponed"`. `null` means use your own copy. |
| `postponed_at` | ISO-8601 UTC timestamp we first saw the game postponed (stable across scans); present when `state === "postponed"`, else `null`. |

Postponed contract (both sports): a postponed game returns `state: "postponed"`,
`purchasable: false`, and every angle it published comes back `invalidated: true`
(with an `invalidated_reason` mentioning the postponement). MLB sends the same
fields — `n_confirmed == n_angles` once its lines are up.

## What to build on the site

1. **Preliminary badge.** When `angle.stage === "preliminary"`, render an "Early
   call" / "Preliminary" badge and show `angle.caveat`. Optionally translate
   `pending` into chips ("Lineup pending", "Line pending"). When `stage ===
   "final"`, render exactly as you do today (no badge).

2. **Game card.** Use `game.stage` to badge the game ("Early pitcher angles live"
   vs "Confirmed"). `purchasable` already flips true earlier — no logic change
   needed to light the unlock button sooner; it just happens.

3. **Maturation is automatic.** Because the `angle_id` is stable, an angle a user
   unlocked while preliminary will simply re-fetch as `stage: "final"` later from
   `GET /games/{pk}/angles`. No migration, no re-purchase, no special handling —
   just re-render whatever the route returns. If you cache angle bodies, key the
   cache by `angle_id` and refresh on view so the matured (final) copy shows.

4. **Invalidation (buyer protection).** When `angle.invalidated === true`, render
   it struck-through with `invalidated_reason` (e.g. "Starter scratched"). It
   won't count toward `n_angles`/`purchasable`, but the id is still returned (and
   listed in the game's `invalidated_angle_ids`) so a prior buyer sees the honest
   update rather than a silently-vanished angle. Consider a small "we'll credit
   this" nicety in your token layer if a purchased game's only angle invalidates —
   your call; the engine just tells you the truth.

## How to message it to users (positioning)

Lead with the honesty, because that's the product's moat: *"Pitcher angles now
drop hours earlier as **preliminary** calls — same analysis, we just show it as
soon as the starter is locked, and it firms up automatically when lineups post.
Batter angles still wait for confirmed lineups."* Do **not** frame preliminary as
"lower quality" — it isn't. It's the same call, earlier, clearly labelled, and it
grades only once final so the track record stays clean.

## Verify against the sample

`feed.example.json` now includes two `preliminary` pitcher-strikeout angles (game
`776541`) with `pending`/`caveat`, and both games carry the new game-level keys.
Build your rendering against that file offline, then point `FEED_BASE_URL` at the
live route.
