# Deploy onus4 to Railway (permanent 24/7 feed)

Moves the engine off the home PC + fragile Cloudflare tunnel onto Railway, so the
feed has a permanent HTTPS URL and auto-redeploys when you push to GitHub — the
same as the site. Nothing about the output_feed v1 contract changes; this is
purely where the engine runs.

## How it runs on Railway (the shape)

ONE Railway service, from this GitHub repo, running BOTH jobs via the `Procfile`
(`web: python scripts/serve_all.py`):
- the **scanner** (`cli.py run`) — scans every ~5 minutes and keeps the DB fresh,
- the **feed** (`python -m output_feed`) — the web server on `0.0.0.0:$PORT`.

They share one SQLite DB on a **persistent volume** mounted at `/data`. A Railway
volume attaches to exactly one service, which is why both jobs live in this one
service (see `scripts/serve_all.py`). The volume is what makes "buy once, own
forever" real — without it the DB is wiped on every redeploy.

## One-time setup (click by click)

1. Create a Railway account at railway.app (sign in with GitHub).
2. **New Project → Deploy from GitHub repo →** pick `onus444/onus4`.
3. **Add a Volume:** service → **Settings → Volumes → New Volume**, mount path
   **`/data`**. (This is the permanent disk the database lives on.)
4. **Set Variables** (service → **Variables → New Variable**), exactly:

   | Variable | Value |
   |---|---|
   | `OUTPUT_FEED_API_KEY` | the shared secret (must equal the site's `FEED_API_KEY`) |
   | `ONUS4_MEMORY` | `/data/onus4_memory.sqlite` |
   | `ONUS4_LEDGER` | `/data/onus4_ledger.sqlite` |
   | `THE_ODDS_API_KEY` | your Odds API key (consensus + closing-line grading) |

   Optional (features degrade gracefully if absent): `ANTHROPIC_API_KEY` (AI
   audit), `DISCORD_WEBHOOK_MLB` (notifications). Do **not** set `LIVE_TRADING` —
   the engine stays in safe paper/angle mode by default.

5. Railway auto-detects Python (from `requirements.txt`), installs, and starts
   the `Procfile` command. It injects `$PORT`; the feed binds it automatically.
6. **Get the URL:** service → **Settings → Networking → Generate Domain**. That
   `https://…up.railway.app` is the permanent base URL — the site's
   `FEED_BASE_URL`.
7. (Optional) **Settings → Health Check Path → `/health`** so Railway restarts
   the container if the feed ever stops responding.

## Verify (paste the results back to the site side)

- `GET <url>/health` → `{"ok": true, ... "n_games": N}` with N > 0 once a scan has
  run (first scan lands within ~5 min of boot).
- `GET <url>/feed` **with** header `X-API-Key: <secret>` → `200`.
- `GET <url>/feed` **without** the header → `401` (proves the paywall gate works).
- Redeploy once and confirm `/health` still shows the same/growing history — that
  proves the volume persisted the DB.

## Process supervision & restarts (why a redeploy isn't a "crash")

`serve_all.py` supervises the two jobs so Railway's routine lifecycle looks
normal, not alarming:
- **Routine stop (SIGTERM on redeploy):** forwarded to both children; they're
  reaped and the supervisor **exits 0** — a clean stop, so Railway does not
  report a crash or email you.
- **A single child hiccup:** if the scanner or feed exits unexpectedly while
  running, the supervisor **restarts just that child** and stays up — one job
  dying no longer tears down the whole service.
- **A genuine crash-loop:** only if a child dies repeatedly (more than 5 times
  in 60s) does the supervisor exit non-zero, handing off to **Railway's restart
  policy** to recycle the container. That policy (confirmed: the service came
  back Online on its own) is the outer safety net.
- **The `/data` volume is untouched by any restart** — the supervisor only
  signals/reaps processes, never the disk. The SQLite DBs at `ONUS4_MEMORY` /
  `ONUS4_LEDGER` persist across every restart and redeploy, which is what keeps
  the accumulated angle/receipt history ("buy once, own forever") intact.

## Cost & upkeep

Smallest instance is fine (the scan + SQLite are light). Expect roughly **$5/month**
on Railway's Hobby plan (usage-based; a small always-on service). Upkeep is just
pushing to GitHub — Railway redeploys automatically, and the `/data` volume keeps
the accumulated history across every redeploy.
