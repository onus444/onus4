"""Build one match's soccer angles — the assembly point.

Single responsibility: for every player in a match, assemble the model inputs
(rates, expected minutes, opponent environment, game script, roles), price
every prop the registry declares eligible for him, and return the leans worth
publishing. The per-prop math lives in ``prop_specs`` + ``models``; the
timing/staging/persistence live in the niche. This file only assembles and
selects.

Selection mirrors the other sports: each player contributes his single best
lean plus any additional CONVINCING one, then a publish floor drops filler and
a per-game cap bounds the board. A soccer-specific gate comes first — a player
not expected on the pitch has no prop at all, which is the sport's dominant
source of dead angles.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from niches.soccer import models
from niches.soccer.data_ledger import layers_present as data_layers
from niches.soccer.game_script import (attack_factor, implied_probs,
                                       saves_factor)
from niches.soccer.labels import SoccerLabels
from niches.soccer.minutes import expected_minutes, minutes_share
from niches.soccer.prop_specs import SPECS, PropInputs
from niches.soccer.team_env import allowed_factor, generated_per_match
from props_core.hit_rate import hit_rate_vs_line
from props_core.lines import prop_line_label

log = logging.getLogger(__name__)

# A player projected under this many minutes has no honest prop.
_MIN_PROJ_MINUTES = 25.0
# |model - 0.5| that makes a lean 'convincing'.
_MIN_EDGE = 0.06
# The PUBLISH floor — stricter than basketball's 0.035 on purpose: soccer's
# counting stats are low-λ and noisy, so a thin read is not a pick.
_PUBLISH_MIN_EDGE = 0.04
# A soft ceiling on published angles per match (top by conviction).
_MAX_PER_GAME = 20
# Fallback lines when no market line exists yet (the early-read window):
# the half-point below the projection, book convention.
_MIN_LINE, _MAX_LINE = 0.5, 6.5


@dataclass
class SoccerAngle:
    """One data-backed lean, shaped for the shared props pipeline."""
    game_pk: int | None
    player: str
    player_id: int | None
    player_team: str | None
    market_type: str
    line: float
    threshold_mode: str
    side: str                      # YES (over/scores) / NO (under)
    headline: str
    model_prob: float              # P(the EVENT) — over / at-least-one
    baseline: float
    conviction: float
    confidence: float
    convincing: bool = False
    availability: str = "active"
    reasons: list = field(default_factory=list)
    evidence: dict = field(default_factory=dict)
    features: dict = field(default_factory=dict)

    def to_dict(self, labels: SoccerLabels) -> dict:
        stat = labels.stat_of(self.market_type)
        noun = labels.stat_noun(self.market_type)
        ev = dict(self.evidence)
        value = ev.get(f"expected_{stat}")
        return {
            "game_pk": self.game_pk, "player": self.player,
            "player_id": self.player_id, "player_team": self.player_team,
            "market_type": self.market_type, "line": self.line,
            "threshold_mode": self.threshold_mode, "side": self.side,
            "headline": self.headline, "model_prob": self.model_prob,
            "baseline": self.baseline, "conviction": self.conviction,
            "confidence": self.confidence,
            "confidence_pct": round(self.confidence * 100),
            "availability": self.availability,
            "reasons": list(self.reasons), "evidence": ev,
            "features": dict(self.features),
            "label": labels.bet_type_label(self.market_type),
            "line_label": prop_line_label(self.line, self.threshold_mode,
                                          noun),
            "expected_value": value, "expected_stat": noun,
            "expected_display": (f"{value:.1f} {noun}"
                                 if value is not None else None),
        }


def build_game_angles(game: dict, ctx: dict) -> list:
    """Every publishable lean for one match. Empty when the match can't be
    priced honestly (no squad data, no board) — never a fabricated board."""
    labels: SoccerLabels = ctx.get("labels")
    players = ctx.get("players_by_game", {}).get(
        str(game.get("game_id"))) or []
    if labels is None or not players:
        return []
    board = _match_board(game, ctx)
    cands: list = []
    for p in players:
        try:
            cands.extend(_player_angles(labels, ctx, game, p, board))
        except Exception:  # noqa: BLE001 — one player ≠ lose the match
            log.exception("epl: angle build failed for %s", p.get("player"))
    return _select_leans(cands,
                         min_edge=float(ctx.get("publish_min_edge",
                                                _PUBLISH_MIN_EDGE)),
                         max_per_game=ctx.get("max_angles_per_game",
                                              _MAX_PER_GAME))


def _match_board(game: dict, ctx: dict) -> dict:
    """The match's market context: the vig-free 1X2 probabilities and the
    total. Empty when the board is cold — every factor then reads neutral."""
    entry = (ctx.get("odds_board_by_game") or {}).get(
        str(game.get("game_id"))) or {}
    probs = implied_probs(entry.get("home_dec"), entry.get("draw_dec"),
                          entry.get("away_dec"))
    return {"probs": probs, "total_point": entry.get("total_point"),
            "matched": bool(probs)}


def _player_angles(labels, ctx, game, p, board) -> list:
    """Every eligible prop for one player, priced."""
    position = p.get("position")
    is_home = bool(p.get("is_home"))
    availability = str(p.get("availability") or "active")

    minutes = expected_minutes(
        availability=availability, chance_next=p.get("chance_next"),
        avg_minutes=p.get("avg_minutes"), start_rate=p.get("start_rate"),
        congested=bool(p.get("congested")))
    if minutes < _MIN_PROJ_MINUTES:
        return []                      # not expected on the pitch → no prop
    share = minutes_share(minutes)

    attack = attack_factor(board.get("probs"), is_home,
                           board.get("total_point"))
    saves = saves_factor(board.get("probs"), is_home,
                         board.get("total_point"))
    opp_env = ctx.get("opponent_env") or {}
    consensus = ctx.get("consensus") or {}

    out = []
    for spec in SPECS:
        if not spec.eligible(position):
            continue
        inp = PropInputs(
            position=position, minutes_share=share,
            current_totals=p.get("current_totals") or {},
            current_minutes=p.get("current_minutes"),
            prior_totals=p.get("prior_totals") or {},
            prior_minutes=p.get("prior_minutes"),
            prior_minutes_by_stat=p.get("prior_minutes_by_stat") or {},
            env_factor=(saves if spec.env == "saves" else attack),
            opponent_factor=_opp_factor(opp_env, p.get("opponent"),
                                        spec.stat) *
            (spec.set_piece_boost if p.get("is_set_piece_taker") else 1.0),
            is_penalty_taker=bool(p.get("is_penalty_taker")),
            is_set_piece_taker=bool(p.get("is_set_piece_taker")),
            opp_sot_per90=_keeper_workload(p, opp_env),
            save_rate=p.get("save_rate"),
            team_defensive_env=p.get("team_defensive_env"),
            team_context=p.get("team_context") or {})
        angle = _price(labels, ctx, game, p, spec, inp, board,
                       minutes, availability, consensus)
        if angle is not None:
            out.append(angle)
    return out


def _price(labels, ctx, game, p, spec, inp, board, minutes, availability,
           consensus):
    """One prop, from λ to a published lean (or None to abstain)."""
    market_type = labels.league.market_type(spec.stat)
    lam = spec.lam_fn(inp)
    if lam is None:
        return None
    mode = labels.threshold_mode(market_type)

    line, line_source = _resolve_line(consensus, p.get("player"),
                                      market_type, lam, mode)
    if line is None:
        return None

    if spec.stat == "goal":
        p_event = models.prob_anytime_goal(lam)
    else:
        p_event = models.prob_over(lam, line, mode)
    if p_event is None:
        return None

    adjust = ctx.get("prob_adjust_fn")
    if adjust is not None:
        try:
            p_event = float(adjust(market_type, p_event))
        except Exception:  # noqa: BLE001 — calibration is best-effort
            pass

    side = "YES" if p_event >= 0.5 else "NO"
    edge = abs(p_event - 0.5)
    confidence = _confidence(ctx, p, spec, board, minutes)
    noun = labels.stat_noun(market_type)
    call = "over" if side == "YES" else "under"
    rate = hit_rate_vs_line(p.get("recent_values", {}).get(spec.stat),
                            line, threshold_mode=mode)

    evidence = {
        f"expected_{spec.stat}": round(lam, 3),
        "per90_rate": inp.rate(spec.stat) if spec.stat != "saves" else None,
        "projected_minutes": minutes,
        "recent_line_rate": list(rate) if rate else None,
        "opponent_factor": round(inp.opponent_factor, 4),
        "game_script_factor": round(inp.env_factor, 4),
        "penalty_taker": bool(inp.is_penalty_taker),
        "set_piece_taker": bool(inp.is_set_piece_taker),
        "appearances": p.get("appearances"),
        "line_source": line_source,
        "layers_present": data_layers(ctx, {
            "fpl_record": p.get("fpl_record"),
            "prior_season": p.get("prior_totals"),
            "prior_seasons": p.get("prior_seasons"),
            "shot_history": bool(p.get("current_totals")),
            "box_sample": p.get("recent_values"),
            "board_matched": board.get("matched"),
            "has_roles": p.get("has_role_data"),
            # A confirmed ESPN athlete id means this row was tied to a real,
            # specific person rather than name-matched hopefully.
            "identity_confirmed": p.get("espn_player_id") is not None,
            "xi_confirmed": p.get("xi_confirmed")},
            p.get("appearances"), line_source),
        "prop_target": (f"{noun} {'1+' if mode == 'at_least' else f'O/U {line}'}"
                        f"; model expects {lam:.2f}"),
    }
    reasons = _reasons(p, spec, lam, noun, minutes, inp, board)

    headline = (f"{p.get('player')} to score" if spec.stat == "goal"
                else f"{p.get('player')} {call} {line:g} {noun}")
    return SoccerAngle(
        game_pk=_int(game.get("game_id")), player=p.get("player"),
        player_id=p.get("player_id"), player_team=p.get("team"),
        market_type=market_type, line=float(line), threshold_mode=mode,
        side=side, headline=headline, model_prob=round(p_event, 4),
        baseline=0.5, conviction=round(edge * confidence, 4),
        confidence=confidence, convincing=bool(edge >= _MIN_EDGE),
        availability=availability, reasons=reasons, evidence=evidence,
        features={"market_type": market_type, **evidence})


def _resolve_line(consensus: dict, player, market_type, lam, mode):
    """The line to price against: the market's when it exists (the firm
    path), else a model fallback (the honest early read)."""
    rec = (consensus or {}).get((player, market_type))
    if isinstance(rec, dict) and rec.get("point") is not None:
        return float(rec["point"]), "consensus"
    if mode == "at_least":
        return 1.0, "model"            # anytime-goalscorer is always 1+
    # The half-point below the projection, bounded — book convention.
    line = max(_MIN_LINE, min(_MAX_LINE, round(float(lam) - 0.5) + 0.5))
    return line, "model"


def _opp_factor(opp_env: dict, opponent, stat: str) -> float:
    """The per-stat opponent environment an ATTACKER reads: what the side he
    faces ALLOWS of this stat. 1.0 when the table is cold — the lookup and the
    clamping both belong to ``team_env``, so there is one definition."""
    return allowed_factor(opp_env, opponent, stat)


def _keeper_workload(p: dict, opp_env: dict) -> float | None:
    """The shots on target a keeper is expected to face: what the OPPONENT
    GENERATES per match. Before the table existed every keeper was handed the
    same flat league number; now a side that puts 8 on target and one that
    manages 2 produce different props. An explicitly supplied value (a future
    source, or a test) still wins.

    None while the table is cold, which abstains the saves prop rather than
    inventing a workload — see ``prop_specs._saves``."""
    if p.get("position") != "GKP":
        return p.get("opp_sot_per90")
    supplied = p.get("opp_sot_per90")
    if supplied is not None:
        return supplied
    return generated_per_match(opp_env, p.get("opponent"), "sot")


def _confidence(ctx, p, spec, board, minutes) -> float:
    """How much we trust THIS read: a real appearance sample, a matched
    market board, and secure minutes each add; a doubtful player subtracts."""
    conf = 0.42
    apps = p.get("appearances") or 0
    conf += min(0.14, 0.02 * float(apps))
    if board.get("matched"):
        conf += 0.06
    if minutes >= 80:
        conf += 0.06
    elif minutes < 45:
        conf -= 0.06
    if str(p.get("availability") or "active") == "questionable":
        conf -= 0.08
    if spec.stat == "saves" and p.get("save_rate") is None:
        conf -= 0.04                   # league-typical stopped share assumed
    # The data-confidence dial (config-gated; present only when ON).
    if ctx.get("data_audit_layers"):
        from props_core.data_audit import confidence_penalty
        conf -= confidence_penalty(
            data_layers(ctx, {"fpl_record": p.get("fpl_record"),
                              "board_matched": board.get("matched")},
                        apps, "consensus"),
            ctx["data_audit_layers"])
    return round(max(0.05, min(0.85, conf)), 3)


def _reasons(p, spec, lam, noun, minutes, inp, board) -> list:
    reasons = [f"projects {lam:.2f} {noun} in ~{minutes:.0f} minutes"]
    if inp.opponent_factor != 1.0 and p.get("opponent"):
        reasons.append(f"opponent ({p['opponent']}) {noun} environment "
                       f"×{inp.opponent_factor:.2f}")
    if inp.env_factor != 1.0:
        which = "keeper workload" if spec.env == "saves" else "game script"
        reasons.append(f"{which} ×{inp.env_factor:.2f}")
    if inp.is_penalty_taker and spec.stat == "goal":
        reasons.append("takes his side's penalties")
    if inp.is_set_piece_taker and spec.set_piece_boost != 1.0:
        reasons.append("on set-piece duty")
    if p.get("congested"):
        reasons.append("midweek fixture nearby — rotation risk")
    if str(p.get("availability") or "") == "questionable":
        reasons.append("carrying a doubt — confirm in the XI before kickoff")
    return reasons


def _select_leans(candidates: list, *, min_edge: float = _PUBLISH_MIN_EDGE,
                  max_per_game=_MAX_PER_GAME) -> list:
    """Each player's best lean (plus any additional CONVINCING one) that
    clears the publish floor, capped per match by conviction."""
    by_player: dict = {}
    for a in candidates or []:
        by_player.setdefault(a.player_id or a.player, []).append(a)
    kept: list = []
    for leans in by_player.values():
        leans.sort(key=lambda a: -a.conviction)
        best = leans[0]
        if _edge(best) >= min_edge:
            kept.append(best)
        for extra in leans[1:]:
            if extra.convincing and _edge(extra) >= min_edge:
                kept.append(extra)
    kept.sort(key=lambda a: -a.conviction)
    if max_per_game:
        kept = kept[:int(max_per_game)]
    return kept


def _edge(a) -> float:
    return abs(float(a.model_prob) - 0.5)


def _int(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None
