"""Basketball angles from a game's substrate — the thesis builder.

Single responsibility: for one game, walk both rosters, project every rotation
player's five stats (points / rebounds / assists / threes / PRA), price each
against the player's OWN line — the market's when quoted, their season median
otherwise — and frame the strong leans as typed angle objects the shared
pipeline (staking → shrink → grades → feed) consumes exactly like MLB's.

Selection mirrors MLB's ``_select_leans``: every covered player's strongest
lean survives (the card covers the cast), plus any extra lean that clears the
conviction bar. A player ruled OUT gets no angle, ever.

Owns no pricing math (models.py), no data fetching (the ctx carries what the
niche already assembled), no staging (staging.py) and no publishing.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from engine.confidence import compute_confidence
from niches.basketball import models
from niches.basketball.game_script import (blowout_minutes_factor,
                                           expected_margin, match_game,
                                           total_pace_factor)
from niches.basketball.labels import STATS, BasketballLabels
from niches.basketball.minutes import (per_minute_rate, project_minutes,
                                       stat_stddev)
from niches.basketball.schedule_context import rest_context, rest_factor
from niches.basketball.splits import home_away_factor
from niches.basketball.data_ledger import layers_present as data_layers
from niches.basketball.stat_env import norm_team, stat_opponent_factor
from niches.basketball.usage_shift import (absorption_weight, is_returning,
                                           returning_factor, scaled_shift,
                                           usage_factor, vacated_stat_pg)
from props_core.attribution import apply_dampeners
from props_core.hit_rate import hit_rate_display, hit_rate_vs_line
from props_core.lines import prop_line_label
from props_core.verdicts import market_verdict, recommendation_tier

log = logging.getLogger(__name__)

# A rotation player worth an angle projects at least this many minutes.
_MIN_PROJ_MINUTES = 12.0
# |model - 0.5| that makes a lean 'convincing' on a market-median line.
_MIN_EDGE = 0.06
# The PUBLISH floor: a player's single best lean only publishes if the model
# actually has this much of an edge on it (|model_prob - 0.5|). Below it the
# model has no real read on that player, so it's filler — not published. This
# is the quality-control lever: it stops one lean per warm body and shrinks a
# 40+-angle game to the ones the model can stand behind. Tunable per sport.
_PUBLISH_MIN_EDGE = 0.035
# A soft ceiling on published angles per game (the top by conviction) — a safety
# bound so a huge slate can't flood the board; None disables it.
_MAX_PER_GAME = 30
# Season-median fallback lines snap to the half-point below the average
# (an 16.9 ppg player's fallback line is 16.5 — the book convention).
_PRA_STATS = ("points", "rebounds", "assists")


@dataclass
class BasketballAngle:
    """One data-backed lean, shaped for the shared props pipeline (staking
    reads the attributes; ``to_dict`` emits the feed card)."""
    game_pk: int | None
    player: str
    player_id: int | None
    player_team: str | None
    market_type: str
    line: float
    threshold_mode: str
    side: str                    # YES (over) / NO (under)
    headline: str
    model_prob: float            # P(over) — the EVENT probability
    baseline: float
    conviction: float
    confidence: float
    convincing: bool = False
    availability: str = "active"   # 'active' | 'questionable'
    reasons: list = field(default_factory=list)
    evidence: dict = field(default_factory=dict)
    features: dict = field(default_factory=dict)

    def to_dict(self, labels: BasketballLabels) -> dict:
        d = {
            "game_pk": self.game_pk,
            "player": self.player,
            "player_id": self.player_id,
            "player_team": self.player_team,
            "market_type": self.market_type,
            "line": self.line,
            "threshold_mode": self.threshold_mode,
            "side": self.side,
            "headline": self.headline,
            "model_prob": self.model_prob,
            "baseline": self.baseline,
            "conviction": self.conviction,
            "confidence": self.confidence,
            "confidence_pct": round(self.confidence * 100),
            "availability": self.availability,
            "reasons": list(self.reasons),
            "evidence": dict(self.evidence),
            "features": dict(self.features),
            "label": labels.bet_type_label(self.market_type),
            "line_label": prop_line_label(self.line, self.threshold_mode,
                                          labels.stat_noun(self.market_type)),
        }
        ev = self.evidence or {}
        value = ev.get(f"expected_{labels.stat_of(self.market_type)}")
        stat = labels.stat_noun(self.market_type)
        d["expected_value"] = value
        d["expected_stat"] = stat
        d["expected_display"] = (f"{value:.1f} {stat}"
                                 if value is not None else None)
        d["strength"] = recommendation_tier(self.convincing, ev)
        d["recent_hit_rate"] = hit_rate_display(ev.get("recent_line_rate"),
                                                self.side)
        d["market_verdict"] = market_verdict(ev)
        for key in ("market_prob", "edge_vs_market", "ev_pct",
                    "kelly_fraction", "stake_units", "bet_recommended",
                    "market_line", "calibrated_prob", "shrink_weight",
                    "offered_dec", "ev_pct_offered"):
            d[key] = ev.get(key)
        return d


def build_game_angles(game: dict, ctx: dict) -> list[BasketballAngle]:
    """Every selected lean for one slate game. ``ctx`` is the per-scan bundle
    the niche assembled: ``data`` (BasketballData), ``labels``, ``env`` (team
    env dict), ``{sport}_prop_consensus`` (a ``for_player(name, market_type)``
    lookup or None — the SAME key ``attach_staking`` and MLB read, so the market
    line reaches both the thesis and the calibrator), ``injuries_by_team``
    ({team_id: [records]}), and optional ``prob_adjust_fn(market_type, p)`` (the
    learned calibration shift). Best-effort per player — one broken log never
    drops the game."""
    data, labels = ctx.get("data"), ctx.get("labels")
    if data is None or labels is None:
        return []
    game_pk = _int(game.get("game_id") or game.get("game_pk"))
    # Game script from the featured odds board (already fetched, zero credits):
    # the expected margin (blowout minutes risk) and tonight's total (a
    # matchup-specific pace nudge). Absent board → both neutral.
    board = ctx.get("odds_board_games")
    rec = match_game(board, game.get("home_team"), game.get("away_team"))
    script = {
        "margin": expected_margin((rec or {}).get("prob_home")),
        "pace_f": total_pace_factor((rec or {}).get("total_point"),
                                    ctx.get("league_avg_total")),
    }
    candidates: list[BasketballAngle] = []
    for team_id, team_name, opp_name, is_home in (
            (game.get("home_team_id"), game.get("home_team"),
             game.get("away_team"), True),
            (game.get("away_team_id"), game.get("away_team"),
             game.get("home_team"), False)):
        try:
            candidates.extend(_team_angles(
                data, labels, ctx, game_pk, team_id, team_name, opp_name,
                is_home, script))
        except Exception:  # noqa: BLE001 — one side ≠ lose the game
            log.exception("basketball: angles failed for team %s", team_id)
    return _select_leans(
        candidates,
        min_edge=float(ctx.get("publish_min_edge", _PUBLISH_MIN_EDGE)),
        max_per_game=ctx.get("max_angles_per_game", _MAX_PER_GAME))


# ------------------------------------------------------------------ internals
# thesis stat vocabulary → game-log box key / team-base key.
_BOX_KEY = {"points": "pts", "rebounds": "reb", "assists": "ast",
            "threes": "tpm"}
_BASE_KEY = {"pts": "pts", "reb": "reb", "ast": "ast", "tpm": "fg3m"}


def _team_angles(data, labels: BasketballLabels, ctx, game_pk, team_id,
                 team_name, opp_name, is_home: bool, script: dict) -> list:
    out_names, questionable = _availability(ctx, team_id)
    roster = data.roster(team_id)
    logs = {p.get("player_id"): data.gamelog_rows(p.get("player_id"))
            for p in roster if p.get("player_id")}
    # The usage shift: what the ruled-out players' production vacates — and the
    # mirror read the v1 floor punted on: a player RETURNING (active today,
    # absent from the team's recent games) reclaims their share from the
    # rotation that absorbed it.
    out_logs = [logs.get(p.get("player_id")) for p in roster
                if _name_key(p.get("player")) in out_names
                and p.get("player_id")]
    team_recent = (ctx.get("recent_games_by_team")
                   or {}).get(norm_team(team_name)) or []
    returning_logs = []
    returning_names: set = set()
    for p in roster:
        nk = _name_key(p.get("player"))
        if not nk or nk in out_names or nk in questionable:
            continue
        rows = logs.get(p.get("player_id"))
        if rows and is_returning(rows, team_recent):
            returning_logs.append(rows)
            returning_names.add(nk)
    env = ctx.get("env") or {}
    usage_by_name = ctx.get("player_usage") or {}
    active_usgs = [usage_by_name.get(_name_key(p.get("player")))
                   for p in roster
                   if _name_key(p.get("player")) not in out_names]
    active_usgs = [u for u in active_usgs if u]
    bundle = {
        "out_logs": out_logs,
        "returning_logs": returning_logs,
        "returning_names": returning_names,
        "team_pts_pg": (env.get(_int(team_id)) or {}).get("pts_for_pg"),
        "team_base": (ctx.get("team_base") or {}).get(norm_team(team_name))
        or {},
        "usage_by_name": usage_by_name,
        "avg_usg": (sum(active_usgs) / len(active_usgs)
                    if active_usgs else None),
        "opp_name": opp_name,
        "tonight_home": is_home,
        "margin": script.get("margin"),
        "pace_f": float(script.get("pace_f") or 1.0),
        "rest_f": rest_factor(rest_context(
            ctx.get("schedule_book") or {}, team_name,
            str(ctx.get("today_iso") or ""), today_home=is_home)),
    }
    angles: list = []
    for p in roster:
        name = p.get("player")
        if not name or _name_key(name) in out_names:
            continue        # an OUT player never gets an angle
        rows = logs.get(p.get("player_id")) or []
        minutes, n_games = project_minutes(rows)
        if minutes is None or minutes < _MIN_PROJ_MINUTES:
            continue
        avail = ("questionable" if _name_key(name) in questionable
                 else "active")
        for stat in STATS:
            a = _stat_angle(labels, ctx, game_pk, p, team_name, stat, rows,
                            minutes, n_games, avail, bundle)
            if a is not None:
                angles.append(a)
    return angles


def _team_pg(bundle: dict, box_keys: tuple) -> float | None:
    """The team's per-game total for the given box keys — the usage-share
    denominator: the official team-base table when the stats API is warm,
    else the score-derived points fallback (points only, exactly the v1
    denominator). None → usage stays neutral (honest degrade)."""
    base = bundle.get("team_base") or {}
    vals = [base.get(_BASE_KEY[k]) for k in box_keys]
    if all(v is not None for v in vals) and vals:
        return float(sum(vals))
    if box_keys == ("pts",):
        return bundle.get("team_pts_pg")
    return None


def _stat_angle(labels: BasketballLabels, ctx, game_pk, player: dict,
                team_name, stat: str, rows, minutes, n_games, avail,
                b: dict):
    market_type = labels.league.market_type(stat)
    rate = _stat_rate(rows, stat)
    if rate is None:
        return None
    box_keys = (("pts", "reb", "ast") if stat == "pra"
                else (_BOX_KEY[stat],))
    team_pg = _team_pg(b, box_keys)
    # Usage, PER STAT: the vacated/reclaimed production of THIS stat (a scorer
    # sitting doesn't hand teammates rebounds), weighted by the player's own
    # usage rate when the official numbers are warm.
    vac = sum(vacated_stat_pg(b["out_logs"], k) for k in box_keys) \
        if b["out_logs"] else 0.0
    back = sum(vacated_stat_pg(b["returning_logs"], k) for k in box_keys) \
        if b["returning_logs"] else 0.0
    weight = absorption_weight(
        b["usage_by_name"].get(_name_key(player.get("player"))),
        b.get("avg_usg"))
    usage = scaled_shift(usage_factor(vac, team_pg), weight) \
        if vac > 0 else 1.0
    ret = scaled_shift(returning_factor(back, team_pg), weight) \
        if back > 0 else 1.0
    # The opponent read, PER STAT (rebounds off rebounds allowed, threes off
    # threes allowed, ...), refined by position when the DvP table is warm.
    env_f = stat_opponent_factor(ctx.get("stat_env"), b["opp_name"], stat,
                                 position=player.get("position"))
    # Game script: blowout risk trims the MINUTES (starters hardest), the
    # total nudges pace, the schedule nudges tired/rested, the venue nudges
    # a real home/away split. Each bounded; any missing read is 1.0. The
    # learned minutes correction (settled projected-vs-actual bias, clamped)
    # lands first — the accountability loop feeding back upstream.
    corr = float(ctx.get("minutes_correction") or 0.0)
    base_minutes = round(max(6.0, minutes + corr), 2)
    blow = (blowout_minutes_factor(b["margin"], base_minutes)
            if b.get("margin") is not None else 1.0)
    venue = home_away_factor(rows, b.get("tonight_home"),
                             _BOX_KEY.get(stat, "pts"))
    # The attribution feedback dial (config-gated; ctx carries dampeners only
    # when the sport's flag is ON): a factor whose settled record proved it
    # over-promises claims LESS before any math uses it — and the dampened
    # value is what the evidence/chips show, so the trim is never invisible.
    f = apply_dampeners(
        {"opponent_factor": env_f, "usage_factor": usage,
         "returning_factor": ret, "blowout_minutes_factor": blow,
         "pace_factor": b["pace_f"], "rest_factor": b["rest_f"],
         "venue_factor": venue}, ctx.get("attribution_dampeners"))
    env_f, usage, ret = (f["opponent_factor"], f["usage_factor"],
                         f["returning_factor"])
    blow, venue = f["blowout_minutes_factor"], f["venue_factor"]
    pace_f, rest_f = f["pace_factor"], f["rest_factor"]
    minutes_adj = round(base_minutes * blow, 2)
    situational = round(pace_f * rest_f * venue, 4)
    mean = models.expected_value(rate, minutes_adj, env_f, usage)
    if mean is not None:
        mean = mean * ret * situational
    line, line_source, market_rec = _resolve_line(
        _consensus(ctx), player.get("player"), market_type, rows, stat,
        mean)
    if line is None or mean is None:
        return None
    sd = _stat_sd(rows, stat)
    p_over = models.prob_over(stat, mean, line, sd=sd)
    if p_over is None:
        return None
    adjust = ctx.get("prob_adjust_fn")
    if adjust is not None:
        try:
            p_over = float(adjust(market_type, p_over))
        except Exception:  # noqa: BLE001 — the shift is best-effort
            pass
    side = "YES" if p_over >= 0.5 else "NO"
    edge = abs(p_over - 0.5)
    confidence = _confidence(ctx, market_type, n_games, market_rec,
                             env_f, usage, sd)
    layers = data_layers(ctx, b, n_games, line_source)
    # The data-confidence dial (config-gated; ctx carries the audit's layer
    # verdicts only when the sport's flag is ON): pricing WITHOUT a proven
    # load-bearing layer costs bounded confidence — evidence-sized, capped,
    # never zeroing a call.
    if ctx.get("data_audit_layers"):
        from props_core.data_audit import confidence_penalty
        pen = confidence_penalty(layers, ctx["data_audit_layers"])
        if pen:
            confidence = max(0.05, round(confidence - pen, 3))
    noun = labels.stat_noun(market_type)
    call = ("over" if side == "YES" else "under")
    line_rate = hit_rate_vs_line(_recent_values(rows, stat), line)
    evidence = {
        f"expected_{stat}": round(mean, 3),
        "recent_line_rate": list(line_rate) if line_rate else None,
        "per_minute_rate": round(rate, 4),
        "projected_minutes": minutes_adj,
        "base_minutes": minutes,
        "minutes_correction": corr,
        "gamelog_games": n_games,
        "opponent_factor": env_f,
        "usage_factor": usage,
        "returning_factor": ret,
        "blowout_minutes_factor": blow,
        "expected_margin": b.get("margin"),
        "pace_factor": pace_f,
        "rest_factor": rest_f,
        "venue_factor": venue,
        "stat_sd": sd,
        "line_source": line_source,
        # The data ledger: which layers were actually WARM at build time (a
        # neutral 1.0 factor can't tell present from missing — this can).
        "layers_present": layers,
        "prop_target": (f"{noun} O/U {line} (YES = over); model expects "
                        f"{mean:.1f}"),
    }
    reasons = [f"projects {mean:.1f} {noun} ({rate:.2f}/min × "
               f"{minutes_adj:.0f} projected minutes)"]
    if env_f != 1.0 and b.get("opp_name"):
        reasons.append(f"opponent ({b['opp_name']}) {noun} environment "
                       f"×{env_f:.2f}")
    if usage > 1.0:
        reasons.append(f"teammates ruled out lift {noun} usage ×{usage:.2f}")
    if ret < 1.0:
        reasons.append(f"a returning teammate reclaims usage ×{ret:.2f}")
    if blow < 1.0:
        reasons.append(f"blowout risk trims minutes ×{blow:.2f} "
                       f"(expected margin {abs(b['margin']):.0f})")
    if rest_f != 1.0:
        reasons.append(f"schedule spot ×{rest_f:.2f}")
    if avail == "questionable":
        reasons.append("listed questionable — confirm before tip")
    return BasketballAngle(
        game_pk=game_pk, player=player.get("player"),
        player_id=player.get("player_id"), player_team=team_name,
        market_type=market_type, line=float(line), threshold_mode="over",
        side=side,
        headline=f"{player.get('player')} {call} {line:g} {noun}",
        model_prob=round(p_over, 4), baseline=0.5,
        conviction=round(edge * confidence, 4), confidence=confidence,
        convincing=bool(edge >= _MIN_EDGE), availability=avail,
        reasons=reasons, evidence=evidence,
        features={"market_type": market_type, **evidence})


def _stat_rate(rows, stat: str):
    if stat == "pra":
        parts = [per_minute_rate(rows, k) for k in ("pts", "reb", "ast")]
        if any(p is None for p in parts):
            return None
        return sum(parts)
    key = {"points": "pts", "rebounds": "reb", "assists": "ast",
           "threes": "tpm"}[stat]
    return per_minute_rate(rows, key)


def _stat_sd(rows, stat: str):
    if stat == "pra":
        # The combo's own distribution (components correlate — measuring the
        # sum directly sidesteps the covariance).
        vals = []
        for r in rows or []:
            parts = [r.get(k) for k in ("pts", "reb", "ast")]
            if r.get("min") and all(p is not None for p in parts):
                vals.append({"min": r["min"], "x": sum(map(float, parts))})
        return stat_stddev([{"min": v["min"], "pts": v["x"]} for v in vals],
                           "pts")
    key = {"points": "pts", "rebounds": "reb", "assists": "ast",
           "threes": "tpm"}[stat]
    return stat_stddev(rows, key)


def _resolve_line(consensus, player_name, market_type, rows, stat, mean):
    """The player's OWN line: the market's quote when a book carries it (the
    honest reference), else the season-median fallback snapped to the half-
    point below their per-game average. ``(line, source, market_record)``."""
    if consensus is not None and hasattr(consensus, "for_player"):
        try:
            rec = consensus.for_player(player_name, market_type)
        except Exception:  # noqa: BLE001 — a lookup failure ≠ no angle
            rec = None
        if rec and rec.get("point") is not None:
            return float(rec["point"]), "market", rec
    pg = _per_game(rows, stat)
    if pg is None:
        return None, None, None
    import math
    return max(0.5, math.floor(pg) + 0.5), "season_median", None


def _recent_values(rows, stat: str) -> list:
    """The player's recent values for one stat (newest first, played games
    only) — what the hit-rate trust stat counts against the line."""
    out = []
    for r in rows or []:
        if not r.get("min") or float(r["min"]) <= 0:
            continue
        if stat == "pra":
            parts = [r.get(k) for k in ("pts", "reb", "ast")]
            out.append(sum(map(float, parts))
                       if all(p is not None for p in parts) else None)
        else:
            key = {"points": "pts", "rebounds": "reb", "assists": "ast",
                   "threes": "tpm"}[stat]
            out.append(r.get(key))
    return out


def _per_game(rows, stat: str):
    key = {"points": "pts", "rebounds": "reb", "assists": "ast",
           "threes": "tpm"}.get(stat)
    vals: list[float] = []
    for r in rows or []:
        if not r.get("min") or float(r["min"]) <= 0:
            continue
        if stat == "pra":
            parts = [r.get(k) for k in ("pts", "reb", "ast")]
            if any(p is None for p in parts):
                continue
            vals.append(sum(map(float, parts)))
        elif r.get(key) is not None:
            vals.append(float(r[key]))
    if len(vals) < 3:
        return None
    return sum(vals) / len(vals)


def _confidence(ctx, market_type, n_games, market_rec, opp, usage, sd) -> float:
    memory = ctx.get("memory")
    brier, n = (memory.get_model_calibration(
        ctx.get("sport", "wnba"), "basketball_props_v1", market_type)
        if memory and hasattr(memory, "get_model_calibration") else (None, 0))
    comps = compute_confidence(
        required_features_present={"gamelog_rate": True,
                                   "projected_minutes": True,
                                   "line": True},
        optional_features_present={
            "market_line": market_rec is not None,
            "sample_depth": n_games >= 8,
            "opponent_env": opp != 1.0,
            "usage_read": usage != 1.0,
            "own_variance": sd is not None,
        },
        historical_brier=brier, settled_sample_size=n)
    return comps.overall


def _edge(a) -> float:
    """A lean's model edge — how far its probability sits from a coin flip."""
    return abs(float(a.model_prob) - 0.5)


def _select_leans(candidates: list, *, min_edge: float = _PUBLISH_MIN_EDGE,
                  max_per_game: int | None = _MAX_PER_GAME) -> list:
    """The published leans for a game. A player's strongest lean survives ONLY
    when the model clears the publish edge floor on it (below that the model has
    no real read — filler, not a pick); a convincing extra lean (edge >=
    _MIN_EDGE) always survives. The result is capped to the top ``max_per_game``
    by conviction so a big slate can't flood the board. Trimming filler at the
    source is the quality-control lever — the whole-cast rule, now gated."""
    best: dict = {}
    for a in candidates:
        key = (a.player_id, _name_key(a.player))
        cur = best.get(key)
        if cur is None or a.conviction > cur.conviction:
            best[key] = a
    out = []
    for a in candidates:
        key = (a.player_id, _name_key(a.player))
        if (a is best[key] and _edge(a) >= min_edge) or a.convincing:
            out.append(a)
    out.sort(key=lambda a: a.conviction, reverse=True)
    if max_per_game:
        out = out[:int(max_per_game)]
    return out


def _availability(ctx, team_id) -> tuple[set, set]:
    """(ruled-OUT name keys, questionable name keys) from the team's injury
    records. Anything clearly out (out / injured reserve / suspended) blocks
    an angle; day-to-day/questionable rides as a caveat."""
    out_keys: set = set()
    q_keys: set = set()
    for rec in (ctx.get("injuries_by_team") or {}).get(_int(team_id)) or []:
        status = str(rec.get("status") or "").lower()
        name = _name_key(rec.get("player"))
        if not name:
            continue
        if any(w in status for w in ("out", "injured reserve", "suspend")):
            out_keys.add(name)
        elif any(w in status for w in ("day-to-day", "questionable",
                                       "doubtful", "probable")):
            q_keys.add(name)
    return out_keys, q_keys


def _consensus(ctx):
    """The prop consensus the niche published, read by the SAME
    ``{sport}_prop_consensus`` convention MLB and ``attach_staking`` use — so
    the market line reaches the thesis (which prices the model's line against it)
    and the calibrator alike. None when odds aren't wired (season-median
    fallback). Previously the thesis read a bare ``ctx['consensus']`` the niche
    never set, so the market line silently never reached it."""
    return ctx.get(f"{ctx.get('sport', '')}_prop_consensus")


def _name_key(name) -> str:
    return " ".join(str(name or "").lower().split())


def _int(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None
