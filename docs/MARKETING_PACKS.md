# Marketing packs — daily X content in Discord

Every day the engine posts a **marketing batch** to the MLB Discord channel:
ready-to-post X (Twitter) content for the picks it's most sure of, each with a
Gemini image prompt. That night, the same picks' outcomes come back as
**receipts**. You just copy, generate the image, and post.

## What lands, and when (Central time)
- **~11:00am CT — the picks batch.** A header card, then up to a dozen cards.
  Each card has two tap-to-copy blocks: the **X post** and a **Gemini image
  prompt** (same on-brand look all day). Picks lean toward the bet types the
  system has proven best at (usually strikeouts), spread across 2–3+ games so
  they're parlay legs, and every one is a game a viewer can unlock on the site
  right now.
- **That night — receipts.** As each posted pick's game finishes, its outcome
  posts as a receipt card (clearly a win or a miss — we post them all). Ready for
  your next-morning "here's how yesterday's card baked" posts.

You pick which ones to actually post. Nothing auto-posts to X.

## Fire a batch on demand (the phone link)
Don't want to wait for 11am? Tap this link (save it / bookmark it on your phone):

```
https://<your-feed>.up.railway.app/marketing/run?key=<OUTPUT_FEED_API_KEY>
```

It posts a batch **right now** for the games **about to start** (first pitch still
ahead), and registers those picks so their receipts follow tonight — same as the
scheduled batch. The link just leaves a note; the batch lands in your Discord
channel within a few minutes (next scan). Tap it as often as you like — picks
already posted today never repeat, and if there's nothing bakeable yet it replies
with a friendly "oven's still warming" note so you know it worked. (The feed only
writes a signal file; it never touches the database.)

## Setup
Just set the MLB Discord webhook on Railway (you already have this):
`DISCORD_WEBHOOK_MLB`. That channel is now **marketing-only** — the old
operational pings (slate preview, props-ready, now-live) no longer go there.

## Knobs (config defaults, all optional)
| Setting | Default | Meaning |
|---|---|---|
| `mlb_marketing_enabled` | `True` | master on/off |
| `mlb_discord_marketing_only` | `True` | MLB channel is marketing-only (flip `False` to restore the operational alerts alongside) |
| `mlb_marketing_send_hour_ct` | `11` | hour (CT) the picks batch fires |
| `mlb_marketing_batch_size` | `12` | max picks per batch |
| `mlb_marketing_per_game_cap` | `4` | max picks from one game (forces spread) |
| `mlb_marketing_min_confidence` | `0.55` | only market picks at/above this confidence |

## Re-voicing
All copy (voice, CTA, image themes, templates) lives in
`niches/mlb/marketing/brand.py` — edit that one file to change the whole feed's
voice or visuals; no logic changes needed.
