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

def _scoreboard(date: str | None):
    params = {"dates": date} if date else None
    sb, _ = _get(f"{_ESPN}/scoreboard", params)
    return sb.get("events") or []


def _find_played_date(start: str | None) -> tuple[str | None, list]:
    """The most recent PLAYED match, for the box-shape check. ESPN accepts a
    DATE RANGE (``dates=YYYYMMDD-YYYYMMDD``), so one call covers a whole
    window — necessary because the summer gap between seasons is ~10 weeks,
    far past any day-by-day walk-back."""
    import datetime as _dt
    end = (_dt.datetime.strptime(start, "%Y%m%d").date() if start
           else _dt.date.today())
    # Widen in steps: this season → last season's run-in (EPL ends in May).
    for back in (45, 120, 300):
        span = f"{(end - _dt.timedelta(days=back)):%Y%m%d}-{end:%Y%m%d}"
        try:
            evs = _scoreboard(span)
        except Exception:  # noqa: BLE001
            continue
        played = [e for e in evs
                  if ((e.get("status") or {}).get("type") or {}).get(
                      "completed")]
        if played:
            played.sort(key=lambda e: str(e.get("date") or ""))
            last = played[-1]
            return str(last.get("date") or "")[:10], [last]
    return None, []


def probe_espn(date: str | None) -> str | None:
    """Scoreboard (+ one box + one roster). Returns an event id for reuse."""
    print("== ESPN soccer/eng.1 ==")
    try:
        events = _scoreboard(date)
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
            print("  (no events on this date — preseason or an off day)")
        # The box shape must be checked on a PLAYED match; out of season, walk
        # back to the last one (last season's data is still served).
        played = [e for e in events
                  if ((e.get("status") or {}).get("type") or {}).get(
                      "completed")]
        if not played:
            stamp, played = _find_played_date(date)
            if not played:
                print("  no played match found in the last ~6 weeks — box "
                      "shape UNVERIFIED")
                return None
            print(f"  → walking back for a PLAYED match: {stamp} "
                  f"({len(played)} final)")
        events = played
        eid = events[0].get("id")

        # The box: does ESPN carry the stats our props settle on, and under
        # exactly which keys? (This mapping IS the settlement contract.)
        box, _ = _get(f"{_ESPN}/summary", {"event": eid})
        print(f"\nsummary for {eid}: top-level keys = {sorted(box.keys())}")
        # SOCCER shape: ESPN serves per-player stats under `rosters` (a list of
        # {name, abbreviation, displayValue} dicts), NOT the parallel
        # labels/stats arrays basketball and baseball use under `boxscore`.
        rosters = box.get("rosters") or []
        if rosters:
            print(f"  rosters: {len(rosters)} team block(s) "
                  "← the soccer per-player shape")
            for block in rosters[:1]:
                entries = block.get("roster") or []
                print(f"   team {(block.get('team') or {}).get('id')}: "
                      f"{len(entries)} player entries")
                for ent in entries[:2]:
                    who = ent.get("athlete") or {}
                    stats = ent.get("stats") or []
                    named = {(s.get("abbreviation") or s.get("name")):
                             s.get("displayValue")
                             for s in stats if isinstance(s, dict)}
                    print(f"    · {who.get('displayName')} "
                          f"(id={who.get('id')}, starter={ent.get('starter')}"
                          f", subbedOut={ent.get('subbedOutFor') is not None})"
                          f"\n      stats({len(stats)}): {named}")
            _probe_shot_coverage(rosters)
        players = (box.get("boxscore") or {}).get("players") or []
        print(f"  boxscore.players: {len(players)} team block(s)")
        sample_printed = False
        seen: set = set()
        for team_block in players:
            for group in team_block.get("statistics") or []:
                keys = list(group.get("keys") or [])
                labels = list(group.get("labels") or [])
                names = keys or labels
                seen.update(names)
                athletes = group.get("athletes") or []
                if names and athletes and not sample_printed:
                    print(f"  stat vector ({len(names)} fields): {names}")
                    for ath in athletes[:2]:
                        who = (ath.get("athlete") or {})
                        stats = ath.get("stats") or []
                        pairs = dict(zip(names, stats))
                        print(f"   · {who.get('displayName')} "
                              f"(id={who.get('id')}, "
                              f"pos={((who.get('position') or {}).get('abbreviation'))}"
                              f", starter={ath.get('starter')}): {pairs}")
                    sample_printed = True
        for block in rosters:
            for ent in block.get("roster") or []:
                for s in ent.get("stats") or []:
                    if isinstance(s, dict):
                        seen.update(x for x in (s.get("name"),
                                                s.get("abbreviation"),
                                                s.get("displayName")) if x)
        wanted = ("shot", "save", "goal", "assist", "minute", "appear",
                  "pass", "tackle")
        hits = sorted(k for k in seen
                      if any(w in str(k).lower() for w in wanted))
        print(f"  fields matching our props: {hits or 'NONE'}")
        if not seen:
            print("  ⚠ no per-player statistics in this summary — settlement "
                  "would need the FPL fallback (E1 already carries it)")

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


def _probe_shot_coverage(rosters: list) -> None:
    """THE GATE FOR M4b: does ESPN actually populate per-player shot counts?

    The first probe run printed a keeper and a centre-back — both legitimately
    0 shots — which tells us nothing, and it showed SV=3 next to SHF=0, which
    is a contradiction and hints some of these fields are stubbed. So look at
    the WHOLE match: a real Premier League match has roughly 20-30 total shots
    between the two sides. If the sum is 0, the field exists but carries no
    data, and the per-player shot history M4b depends on cannot be built from
    ESPN at all."""
    print("\n  -- per-player shot coverage (the M4b gate) --")
    rows: list[tuple] = []
    for block in rosters or []:
        for ent in block.get("roster") or []:
            who = ent.get("athlete") or {}
            vals = {}
            for s in ent.get("stats") or []:
                if not isinstance(s, dict):
                    continue
                for spelling in (s.get("abbreviation"), s.get("name")):
                    if spelling:
                        vals[str(spelling)] = s.get("displayValue")
            rows.append((who.get("displayName"), vals))
    if not rows:
        print("    no roster entries — cannot judge")
        return

    def _n(v):
        try:
            return float(str(v).strip())
        except (TypeError, ValueError):
            return None

    shots = [(_n(v.get("SHOT") or v.get("totalShots")), name)
             for name, v in rows]
    sog = [_n(v.get("SOG") or v.get("shotsOnTarget")) for _, v in rows]
    present = [s for s, _ in shots if s is not None]
    nonzero = [(s, n) for s, n in shots if s]
    total = sum(present)
    print(f"    players: {len(rows)} · SHOT field present on "
          f"{len(present)} · non-zero on {len(nonzero)}")
    print(f"    match total: {total:.0f} shots · "
          f"{sum(s for s in sog if s):.0f} on target")
    for s, name in sorted(nonzero, reverse=True)[:5]:
        print(f"      {name}: {s:.0f} shots")
    if total <= 0:
        print("    ⚠ VERDICT: ESPN carries the shot COLUMNS but no shot DATA "
              "for this match. M4b cannot be built on this source — the "
              "per-player shot history needs another provider.")
    elif total < 12:
        print("    ⚠ VERDICT: suspiciously low for a real match — check a "
              "second fixture before trusting it.")
    else:
        print("    ✓ VERDICT: real per-player shot data. M4b is buildable.")

    # The keeper contradiction: saves without shots-faced means SHF is stubbed.
    for name, v in rows:
        sv, shf = _n(v.get("SV")), _n(v.get("SHF"))
        if sv and not shf:
            print(f"    note: {name} has SV={sv:.0f} but SHF={shf} — "
                  "shotsFaced is unreliable, do not model off it")
            break


# ---------------------------------------------------------------------- FPL

def probe_fpl() -> None:
    print("\n== Fantasy Premier League official API (free, keyless) ==")
    try:
        boot, _ = _get(f"{_FPL}/bootstrap-static/")
        els = boot.get("elements") or []
        teams = boot.get("teams") or []
        events = boot.get("events") or []
        positions = {t.get("id"): t.get("singular_name_short")
                     for t in boot.get("element_types") or []}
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
            _probe_v2_fields(els, positions)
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
            _probe_season_depth(summ, star.get("web_name"))
        fixtures, _ = _get(f"{_FPL}/fixtures/")
        print(f"  fixtures: {len(fixtures)} rows; first kickoff "
              f"{(fixtures[0] or {}).get('kickoff_time') if fixtures else '?'}")
    except Exception as exc:  # noqa: BLE001
        print(f"  FPL probe FAILED: {exc}")


def _probe_season_depth(summary: dict, who) -> None:
    """HOW FAR BACK the history actually goes, and which stats each season
    carries. The multi-season priors weight older seasons down rather than
    discarding them, but a season can only contribute a stat it actually
    published — FPL added expected goals partway through its history, and a
    missing xG must never be read as 'he generated no chances'."""
    past = summary.get("history_past") or []
    if not past:
        print("    season history: NONE (a first-season player, or the "
              "endpoint changed)")
        return
    print(f"    season history for {who}: {len(past)} completed season(s) — "
          f"{past[0].get('season_name')} … {past[-1].get('season_name')}")
    for row in past:
        mins = row.get("minutes") or 0
        xg, goals = row.get("expected_goals"), row.get("goals_scored") or 0
        try:
            has_xg = xg is not None and not (float(xg) == 0.0 and goals > 0)
        except (TypeError, ValueError):
            has_xg = False
        print(f"      {row.get('season_name'):>8}  {mins:>5} min · "
              f"{goals:>2}G {row.get('assists') or 0:>2}A · "
              f"xG {'PUBLISHED' if has_xg else 'not published (goals used)'}")
    """The model-v2 inputs: the published set-piece orders (M3) and the
    keeper's save-rate denominator (M2). Both are plain bootstrap fields — if
    FPL ever drops them the modules degrade to 'no role known' / the
    league-typical rate, so this line is how we find out."""
    roles = ("penalties_order", "direct_freekicks_order",
             "corners_and_indirect_freekicks_order")
    absent = [f for f in roles if f not in (els[0] or {})]
    takers = [e for e in els if e.get("penalties_order") == 1]
    print(f"  set-piece order fields (M3): "
          f"{'ALL PRESENT' if not absent else 'MISSING ' + str(absent)} · "
          f"{len(takers)} first-choice penalty takers named")
    if takers:
        names = ", ".join(str(t.get("web_name")) for t in takers[:5])
        print(f"    e.g. {names}")
    # ONLY goalkeepers. FPL awards goals_conceded to defenders and midfielders
    # too, so filtering on the stat alone counts most of the league as keepers
    # (the first run of this probe reported "296 keepers" for that reason).
    pos = positions or {}
    keepers = [e for e in els
               if str(pos.get(e.get("element_type")) or "") == "GKP"
               and e.get("saves") is not None
               and e.get("goals_conceded") is not None
               and (e.get("saves") or 0) + (e.get("goals_conceded") or 0) >= 10]
    print(f"  keeper save-rate inputs (M2): saves+goals_conceded "
          f"{'PRESENT' if 'goals_conceded' in (els[0] or {}) else 'MISSING'} · "
          f"{len(keepers)} GOALKEEPERS past the 10-shot floor")
    if keepers:
        best = max(keepers, key=lambda e: (e.get("saves") or 0)
                   / max(1, (e.get("saves") or 0) + (e.get("goals_conceded") or 0)))
        faced = (best.get("saves") or 0) + (best.get("goals_conceded") or 0)
        print(f"    best stopped share: {best.get('web_name')} "
              f"{(best.get('saves') or 0)}/{faced} = "
              f"{(best.get('saves') or 0) / faced:.3f}")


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
