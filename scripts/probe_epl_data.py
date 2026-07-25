"""Probe the EPL data substrate and report what the parsers would see.

Run from a box with open egress (Railway shell):

    python scripts/probe_epl_data.py                 # ESPN + FPL (free, no key)
    python scripts/probe_epl_data.py --odds          # + The Odds API soccer_epl
                                                     #   (~3 credits, needs
                                                     #   THE_ODDS_API_KEY)
    python scripts/probe_epl_data.py --date 20260815 # a specific fixture date

The E0 gate for the EPL build (docs/epl_plan.md): verify, with real payloads,
(1) ESPN's eng.1 scoreboard/boxscore/roster shapes — statuses, and whether the
box carries per-player shots / shots on target / goals / assists / saves;
(2) the official FPL API — players with minutes, xG/xA/xGI, availability
status+news, per-gameweek history, fixtures; (3) The Odds API's soccer_epl
coverage — the 3-WAY h2h, totals/spreads, and WHICH player-prop market keys
actually return odds on US books (the launch menu freezes to these).

Read-only; no engine state is touched. Prints coverage notes, not raw dumps.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1"
_FPL = "https://fantasy.premierleague.com/api"
_ODDS = "https://api.the-odds-api.com/v4"
# The candidate player-prop market keys (docs/epl_plan.md menu) — the probe
# reports which of these The Odds API actually serves for an EPL event.
_PROP_KEYS = ("player_goal_scorer_anytime", "player_shots_on_target",
              "player_shots", "player_assists", "player_to_receive_card")
_UA = {"User-Agent": "Mozilla/5.0 (onus4 data probe)"}


def _get(url: str, params: dict | None = None):
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers=_UA)
    with urllib.request.urlopen(req, timeout=20) as resp:
        headers = dict(resp.headers)
        return json.loads(resp.read().decode("utf-8")), headers


# ------------------------------------------------------------------ ESPN eng.1

def probe_espn(date: str | None) -> str | None:
    """Scoreboard (+ one box + one roster). Returns an event id for reuse."""
    print("== ESPN soccer/eng.1 ==")
    try:
        params = {"dates": date} if date else None
        sb, _ = _get(f"{_ESPN}/scoreboard", params)
        events = sb.get("events") or []
        print(f"scoreboard{' ' + date if date else ''}: {len(events)} event(s)")
        for ev in events[:6]:
            st = ((ev.get("status") or {}).get("type") or {})
            comp = (ev.get("competitions") or [{}])[0]
            names = " vs ".join(
                (c.get("team") or {}).get("displayName", "?")
                for c in comp.get("competitors") or [])
            print(f"  {ev.get('id')}  {ev.get('date')}  "
                  f"{st.get('name')}  {names}")
        if not events:
            print("  (no events on this date — pass --date inside the season, "
                  "e.g. an opening-weekend Saturday)")
            return None
        eid = events[0].get("id")

        # The box: does ESPN carry the stats our props settle on?
        box, _ = _get(f"{_ESPN}/summary", {"event": eid})
        players = (box.get("boxscore") or {}).get("players") or []
        print(f"\nbox for {eid}: {len(players)} team block(s)")
        wanted = {"shotsTotal", "shotsOnTarget", "totalShots", "goals",
                  "goalAssists", "assists", "saves", "minutes",
                  "appearances", "foulsCommitted", "totalPasses",
                  "totalTackles"}
        seen: set = set()
        for team_block in players:
            for group in team_block.get("statistics") or []:
                for k in group.get("keys") or []:
                    seen.add(k)
                for lab in group.get("labels") or []:
                    seen.add(lab)
        hits = sorted(k for k in seen
                      if k in wanted or "shot" in str(k).lower()
                      or "save" in str(k).lower()
                      or "goal" in str(k).lower())
        print(f"  stat keys/labels matching our props: {hits or 'NONE'}")
        print(f"  (all keys seen: {len(seen)}; settlement needs shots/SOT/"
              "goals/assists/saves per player)")

        # A roster (player ids + positions — the identity spine).
        comp = (events[0].get("competitions") or [{}])[0]
        tid = ((comp.get("competitors") or [{}])[0].get("team") or {}).get("id")
        roster, _ = _get(f"{_ESPN}/teams/{tid}/roster")
        athletes = roster.get("athletes") or []
        print(f"\nroster team {tid}: {len(athletes)} entries")
        for a in athletes[:3]:
            items = a.get("items") or [a]
            for it in items[:2]:
                print("  ", it.get("id"), it.get("displayName"),
                      (it.get("position") or {}).get("abbreviation"))
        return eid
    except Exception as exc:  # noqa: BLE001 — a probe reports, never crashes
        print(f"  ESPN probe FAILED: {exc}")
        return None


# ---------------------------------------------------------------------- FPL

def probe_fpl() -> None:
    print("\n== Fantasy Premier League official API (free, keyless) ==")
    try:
        boot, _ = _get(f"{_FPL}/bootstrap-static/")
        els = boot.get("elements") or []
        teams = boot.get("teams") or []
        events = boot.get("events") or []
        print(f"players: {len(els)} · teams: {len(teams)} · "
              f"gameweeks: {len(events)}")
        if events:
            gw1 = events[0]
            print(f"  GW1: {gw1.get('name')} · deadline "
                  f"{gw1.get('deadline_time')}")
        need = ("minutes", "goals_scored", "assists", "expected_goals",
                "expected_assists", "expected_goal_involvements", "status",
                "news", "chance_of_playing_next_round", "element_type",
                "team", "web_name", "now_cost")
        if els:
            missing = [f for f in need if f not in els[0]]
            print(f"  element fields required by the model: "
                  f"{'ALL PRESENT' if not missing else 'MISSING ' + str(missing)}")
            star = max(els, key=lambda e: float(e.get("expected_goal_involvements")
                                                or 0))
            print(f"  top xGI last season: {star.get('web_name')} "
                  f"xG={star.get('expected_goals')} "
                  f"xA={star.get('expected_assists')} "
                  f"mins={star.get('minutes')} status={star.get('status')!r}")
            # Per-gameweek history for one player (the settlement/priors feed).
            summ, _ = _get(f"{_FPL}/element-summary/{star.get('id')}/")
            hist = summ.get("history") or summ.get("history_past") or []
            print(f"  element-summary rows for {star.get('web_name')}: "
                  f"{len(hist)} (per-GW history"
                  f"{' — EMPTY until GW1 plays; history_past carries seasons' if not summ.get('history') else ''})")
        fixtures, _ = _get(f"{_FPL}/fixtures/")
        print(f"  fixtures: {len(fixtures)} rows; first kickoff "
              f"{(fixtures[0] or {}).get('kickoff_time') if fixtures else '?'}")
    except Exception as exc:  # noqa: BLE001
        print(f"  FPL probe FAILED: {exc}")


# ----------------------------------------------------------- The Odds API

def probe_odds() -> None:
    print("\n== The Odds API soccer_epl (uses credits: ~3 requests) ==")
    key = os.environ.get("THE_ODDS_API_KEY", "")
    if not key:
        try:
            from config.global_config import GlobalConfig
            key = getattr(GlobalConfig(), "the_odds_api_key", "") or ""
        except Exception:  # noqa: BLE001
            key = ""
    if not key:
        print("  no THE_ODDS_API_KEY — skipping (run on Railway, or export "
              "the key)")
        return
    try:
        # 1 credit: the featured board — is h2h really 3-WAY here?
        board, h = _get(f"{_ODDS}/sports/soccer_epl/odds",
                        {"regions": "us", "markets": "h2h,totals,spreads",
                         "oddsFormat": "decimal", "apiKey": key})
        print(f"featured board: {len(board)} event(s) · credits used="
              f"{h.get('x-requests-used')} remaining="
              f"{h.get('x-requests-remaining')}")
        if not board:
            print("  (no events yet — preseason; re-run closer to kickoff)")
            return
        ev = board[0]
        print(f"  {ev.get('away_team')} @ {ev.get('home_team')} "
              f"{ev.get('commence_time')}")
        for bk in (ev.get("bookmakers") or [])[:1]:
            for mkt in bk.get("markets") or []:
                outs = [(o.get("name"), o.get("price"), o.get("point"))
                        for o in mkt.get("outcomes") or []]
                print(f"    {bk.get('key')} {mkt.get('key')}: {outs}")
        h2h = next((m for b in ev.get("bookmakers") or []
                    for m in b.get("markets") or [] if m.get("key") == "h2h"),
                   None)
        n_out = len((h2h or {}).get("outcomes") or [])
        print(f"  h2h outcomes: {n_out} "
              f"({'3-WAY confirmed (win/draw/win)' if n_out == 3 else 'NOT 3-way — investigate'})")

        # 1 credit: which player-prop market keys actually return?
        eid = ev.get("id")
        props, h = _get(f"{_ODDS}/sports/soccer_epl/events/{eid}/odds",
                        {"regions": "us", "markets": ",".join(_PROP_KEYS),
                         "oddsFormat": "decimal", "apiKey": key})
        served: dict = {}
        for bk in props.get("bookmakers") or []:
            for mkt in bk.get("markets") or []:
                served.setdefault(mkt.get("key"), set()).add(bk.get("key"))
        print("\nplayer-prop coverage for this event (the launch-menu freeze):")
        for k in _PROP_KEYS:
            books = sorted(served.get(k, ()))
            print(f"  {k:28} {'✔ ' + ', '.join(books) if books else '✘ not offered'}")
        extra = sorted(set(served) - set(_PROP_KEYS))
        if extra:
            print(f"  also returned: {extra}")
        print(f"  credits remaining: {h.get('x-requests-remaining')}")
        if not served:
            print("  (props post closer to kickoff — re-run on a match week; "
                  "an empty preseason read is NOT proof of no coverage)")
    except Exception as exc:  # noqa: BLE001
        print(f"  Odds API probe FAILED: {exc}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None,
                    help="ESPN scoreboard date, YYYYMMDD (e.g. 20260815)")
    ap.add_argument("--odds", action="store_true",
                    help="also probe The Odds API soccer_epl (~3 credits)")
    args = ap.parse_args()
    probe_espn(args.date)
    probe_fpl()
    if args.odds:
        probe_odds()
    else:
        print("\n(skipped The Odds API — pass --odds to spend ~3 credits and "
              "freeze the prop menu)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
