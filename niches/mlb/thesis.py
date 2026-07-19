"""Venue-agnostic prop theses from a game's resolved substrate.

Single responsibility: given a GameBook (the game's resolved cast + season form),
drive the EXISTING prop models over a small set of standard prop lines for every
key player, and frame each strong lean as a data-backed, typed ``Thesis`` —
independent of whether any sportsbook lists that exact prop. The thesis is the
product: a plain case for how a player's prop is likely to land, with the numbers
behind it, usable on any book.

It owns no prop math (the models own that, and the generator reuses them with
zero duplication) and no Kalshi/market concepts (the market matcher attaches a
venue as a bonus). It only enumerates candidates from the substrate, drives the
models, measures each result against the typical line for that prop type, and
selects the leans to deliver: every player's strongest lean (so the card covers
the whole cast — a prop idea for each player), plus any additional lean that
clears its type's edge bar (the standout multi-angle players).

The per-type ``baseline`` (the typical YES/over probability for a standard prop)
and ``min_edge`` bar are deliberate v1 references; the ``min_edge`` no longer
suppresses a player (their best lean is always delivered), it only flags which
leans are high-conviction. The thesis-type outcome ledger calibrates which thesis
types actually win over time, so imperfect baselines self-correct rather than
mislead.
"""

from __future__ import annotations

import logging
import types
from dataclasses import asdict, dataclass, field, replace

from niches.mlb.angle_features import build_training_features
from niches.mlb.game_book import GameBook
from niches.mlb.known_teams import SHORT_BY_ID
from niches.mlb.labels import prop_line_label
from niches.mlb.player_names import normalize_player_name
from props_core.verdicts import (market_verdict,  # noqa: F401
                                 recommendation_tier)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ThesisSpec:
    market_type: str
    threshold: float
    threshold_mode: str       # "over" or "at_least"
    baseline: float           # typical YES/over prob — the edge reference
    min_edge: float           # |model - baseline| below this isn't a thesis
    subject: str              # "pitcher" or "batter"
    more_label: str           # framing when the player does MORE than typical
    less_label: str           # framing when LESS


# The standard prop lines a thesis is framed around. Lines mirror common prop
# markets; baselines are league-ish references for "the typical line".
DEFAULT_SPECS: tuple[ThesisSpec, ...] = (
    ThesisSpec("player_strikeouts", 5.5, "over", 0.45, 0.13, "pitcher",
               "racks up strikeouts (over 5.5)", "gets few strikeouts (under 5.5)"),
    # Outs recorded = 3 x IP; 16.5 outs is "goes past 5.5 innings". League
    # starters average ~5.2 IP, so the typical over lands below even — baseline
    # ~0.42. Priced by a hook-aware tail (pitcher_outs model), not a Poisson.
    ThesisSpec("player_pitcher_outs", 16.5, "over", 0.42, 0.10, "pitcher",
               "works deep into the game (over 16.5 outs)",
               "is pulled early (under 16.5 outs)"),
    ThesisSpec("player_home_run", 1, "at_least", 0.11, 0.05, "batter",
               "is a real threat to homer", "is very unlikely to homer"),
    ThesisSpec("player_hits", 0.5, "over", 0.65, 0.10, "batter",
               "should record a hit", "is in danger of going hitless"),
    ThesisSpec("player_total_bases", 1.5, "at_least", 0.40, 0.10, "batter",
               "should pile up total bases (2+)", "is capped at a single base"),
    ThesisSpec("player_stolen_bases", 0.5, "over", 0.15, 0.08, "batter",
               "is a threat to swipe a bag", "is unlikely to steal"),
    # League ~8.2% BB/PA over ~4.2 PA → P(1+ walk) ≈ 0.30 for a typical batter.
    ThesisSpec("player_walks", 0.5, "over", 0.30, 0.10, "batter",
               "should draw a walk", "is unlikely to walk"),
)


@dataclass
class Thesis:
    """One data-backed, venue-agnostic lean on a standard prop."""
    game_pk: int | None
    player: str
    player_id: int | None
    market_type: str
    line: float
    threshold_mode: str
    side: str                 # "YES" (lean MORE) or "NO" (lean LESS)
    headline: str
    model_prob: float
    baseline: float
    edge: float               # signed: model_prob - baseline
    conviction: float         # |edge| * confidence — the ranking key
    confidence: float
    opposing_pitcher: str | None
    # The player's team as a short code (TOR/HOU) — shown on the card so, an hour
    # out, you can tell which side a prop is on (books that need cross-team props
    # care). None when the team can't be resolved.
    player_team: str | None = None
    # Batting-order slot (1–9) from the posted lineup, or None when not posted yet
    # — surfaced on the card so you can favor top-of-order total-base/hit bets.
    batting_order_slot: int | None = None
    # True when |edge| clears the type's min_edge bar — a high-conviction angle.
    # A player's strongest lean is always delivered (so every player gets a prop
    # idea); ``convincing`` distinguishes the standout angles from the modest
    # "best available" lean a quiet player still gets.
    convincing: bool = False
    reasons: list[str] = field(default_factory=list)
    # The data inputs that produced this lean (the model's own feature stamp:
    # the player's rate, expected value, matchup factors, park, confidence
    # components). Persisted with the thesis so every settled row is a complete,
    # auditable story — inputs → lean → edge → outcome — not just a verdict.
    evidence: dict = field(default_factory=dict)
    # The COMPLETE training-feature vector (every raw signal from every source the
    # angle used) — persisted alongside the settled outcome for eventual
    # retraining. evidence is the story; features is the full input record.
    features: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = asdict(self)
        # The model's factor stamps under their PUBLIC names too (additive
        # aliases) — what plugs MLB into the shared evidence contract: the
        # site's 'why' chips and the attribution loop that grades each factor
        # on its settled record.
        from niches.mlb.data_ledger import stamp_layers
        from niches.mlb.public_factors import stamp_public_factors
        d["evidence"] = stamp_layers(stamp_public_factors(d.get("evidence")))
        # Flat, presentation-ready fields the card + dashboard read directly, so
        # the operator sees the "expected metric" (the heart of how a line is
        # chosen), the confidence, and whether the angle is a strong call or just
        # the best-available lean — without digging into the evidence blob.
        value, stat = expected_metric(self.market_type, self.evidence)
        d["expected_value"] = value
        d["expected_stat"] = stat
        d["expected_display"] = (f"{value:.1f} {stat}"
                                 if value is not None and stat else None)
        # The line exactly as it should be read — '2+ total bases', 'over 5.5 K' —
        # from the one canonical formatter, so what the operator sees is always the
        # line the model actually evaluated.
        d["line_label"] = prop_line_label(self.line, self.threshold_mode, stat)
        # Market-aware strength: a model-convincing lean is only featured as
        # "strong" when the market either isn't priced or AGREES it's +EV. A
        # model-strong but market-negative lean (the player_hits/YES ROI leak) is
        # demoted to "lean" — never presented as a strong play the market fades.
        d["strength"] = recommendation_tier(self.convincing, self.evidence)
        d["market_verdict"] = market_verdict(self.evidence)
        d["confidence_pct"] = round(self.confidence * 100)
        # 'bats 3rd' when the lineup's posted — only meaningful for batter props.
        d["batting_order_display"] = _batting_slot_label(self.batting_order_slot)
        # The enrichment layers that were ABSENT when this angle was priced — the
        # data that, if present, would sharpen it (surfaced as a wishlist).
        d["missing_layers"] = missing_layers(self.evidence)
        # The xStats regression value signal, flattened for the card + watch list.
        ev = self.evidence or {}
        d["regression_note"] = ev.get("regression_note")
        d["regression_due"] = ev.get("regression_due")
        d["regression_delta"] = ev.get("regression_delta")
        d["regression_strength"] = ev.get("regression_strength")
        d["injury_note"] = ev.get("injury_note")        # day-to-day warning
        # 'cleared in 7 of last 10' vs THIS line, side-aware — trust display
        # from the raw pair the enrichment stamped (never a prob input).
        from props_core.hit_rate import hit_rate_display
        d["recent_hit_rate"] = hit_rate_display(ev.get("recent_line_rate"),
                                                self.side)
        # The staking assessment (present only when an angle was priced against a
        # market line): the edge, EV, Kelly stake, and the +EV bet flag.
        for _s in ("market_prob", "edge_vs_market", "ev_pct", "kelly_fraction",
                   "stake_units", "bet_recommended", "market_line"):
            d[_s] = ev.get(_s)
        return d

    def summary_line(self) -> str:
        value, stat = expected_metric(self.market_type, self.evidence)
        exp = f"expects {value:.1f} {stat} · " if value is not None and stat \
            else ""
        return (f"{self.headline} — {exp}model {self.model_prob:.0%} vs typical "
                f"{self.baseline:.0%} (conf {self.confidence:.0%})")


# market_type -> (evidence key holding the model's expected count, stat label).
# The models already compute and stamp these; this is the single place that
# names the "expected" surface so the card and dashboard agree.
_EXPECTED_METRIC: dict[str, tuple[str, str]] = {
    "player_strikeouts": ("expected_strikeouts", "K"),
    "player_pitcher_outs": ("expected_outs", "outs"),
    "player_hits": ("expected_hits", "hits"),
    "player_home_run": ("expected_hr", "HR"),
    "player_total_bases": ("expected_total_bases", "total bases"),
    "player_stolen_bases": ("expected_stolen_bases", "SB"),
    "player_hits_runs_rbis": ("expected_hrr", "H+R+RBI"),
    "player_walks": ("expected_walks", "BB"),
}


# recommendation_tier / market_verdict moved to props_core.verdicts (pure
# evidence readers every props sport shares); re-imported for all callers.


def _batting_slot_label(slot) -> str | None:
    """A batting-order slot as 'bats 3rd' / 'bats 1st', or None when not posted."""
    try:
        n = int(slot)
    except (TypeError, ValueError):
        return None
    if not 1 <= n <= 9:
        return None
    suffix = "th" if 11 <= n <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10,
                                                                        "th")
    return f"bats {n}{suffix}"


def missing_layers(evidence: dict) -> list[str]:
    """The enrichment layers that were absent when an angle was priced, read from
    its ``thin_enrichment:a,b`` validation flag — the data that, if added, would
    most sharpen the angle. Empty when the angle was fully enriched."""
    for flag in (evidence or {}).get("validation_flags") or []:
        if str(flag).startswith("thin_enrichment:"):
            return [x for x in str(flag).split(":", 1)[1].split(",") if x]
    return []


def expected_metric(market_type: str, evidence: dict) -> tuple[float | None,
                                                               str | None]:
    """The model's expected value + stat label for a prop type, from its evidence
    stamp (e.g. ``(5.2, "hits")``), or ``(None, None)`` when absent. This is the
    number an operator reads to pick a safe line under the system's call."""
    key, stat = _EXPECTED_METRIC.get(market_type, (None, None))
    if not key:
        return None, None
    v = (evidence or {}).get(key)
    try:
        return (float(v), stat) if v is not None else (None, None)
    except (TypeError, ValueError):
        return None, None


# Shrinkage for the learned reliability tilt: with K=10, a thesis type needs ~10
# settled games before its win-rate meaningfully moves conviction (mirrors the
# matchup-history philosophy — never overreact to a tiny sample).
_RELIABILITY_K = 10.0


# ---------------------------------------------------------------------- public
def generate_theses(game_book: GameBook, models: dict, context: dict,
                    specs: tuple[ThesisSpec, ...] = DEFAULT_SPECS,
                    reliability_fn=None, enrich_fn=None,
                    prob_adjust_fn=None, baselines=None) -> list[Thesis]:
    """Ranked theses (strongest conviction first) for one game. ``models`` maps
    market_type -> model instance (the niche's ``self.models``).

    Every projected starter gets a prop idea: each player's single strongest
    lean is always returned (even a modest one), plus any *additional* leans that
    clear their type's edge bar — so the card covers the whole cast without
    flooding it with marginal secondary angles.

    ``reliability_fn(market_type, side) -> {bets, roi}`` is optional: when given,
    each thesis's conviction is tilted toward the proven ROI of its type (shrunk by
    sample size), so types that actually MAKE MONEY rank higher and types that lose
    fade — measured by EV, not raw win rate, so a +EV longshot isn't suppressed.

    ``enrich_fn(meta) -> meta | None`` is optional: the niche injects the full
    game-time enrichment stack (lineup PA, platoon, rolling form, Statcast, pitch
    mix, umpire, validation stamps) so every angle is priced on the same rich data
    the prediction path uses — not season rate alone. Returning None signals the
    player is scratched / not in the confirmed lineup, so no angle is made for
    them. Best-effort: a model that abstains or raises yields no thesis for that
    line.

    ``baselines`` is optional ``{market_type: baseline}`` learned from settled
    outcomes (thesis_baselines): when given, a type's edge reference becomes the
    rate the event actually happens at instead of the v1 guess — so the back/fade
    split reflects reality and isn't biased by a mis-set baseline. Applied once
    here as a spec transformation; everything downstream reads ``spec.baseline``
    unchanged."""
    if baselines:
        specs = tuple(replace(s, baseline=baselines.get(s.market_type,
                                                         s.baseline))
                      for s in specs)
    candidates: list[Thesis] = []
    for spec in specs:
        model = models.get(spec.market_type)
        if model is None:
            continue
        if spec.subject == "pitcher":
            candidates.extend(
                _pitcher_theses(spec, model, game_book, context, enrich_fn,
                                prob_adjust_fn))
        else:
            candidates.extend(
                _batter_theses(spec, model, game_book, context, enrich_fn,
                               prob_adjust_fn))
    out = _select_leans(candidates)
    if reliability_fn is not None:
        for t in out:
            t.conviction = round(t.conviction
                                 * _reliability_mult(reliability_fn, t), 4)
    out.sort(key=lambda t: t.conviction, reverse=True)
    return out


def _select_leans(candidates: list[Thesis]) -> list[Thesis]:
    """Keep every player's strongest lean (always), plus any additional lean that
    cleared its type's edge bar. The strongest-per-player guarantee is what makes
    the card cover the whole cast; the ``convincing`` extras are the standout
    multi-angle players (a slugger who's also a total-bases lean)."""
    best_by_player: dict[tuple, Thesis] = {}
    for t in candidates:
        key = (t.player_id, normalize_player_name(t.player))
        cur = best_by_player.get(key)
        if cur is None or t.conviction > cur.conviction:
            best_by_player[key] = t
    out: list[Thesis] = []
    for t in candidates:
        key = (t.player_id, normalize_player_name(t.player))
        if t is best_by_player[key] or t.convincing:
            out.append(t)
    return out


def _reliability_mult(reliability_fn, thesis: Thesis) -> float:
    """A conviction multiplier in [0.5, 1.5] from a thesis type's realized ROI,
    shrunk toward 1.0 (neutral) until the priced sample is meaningful. A bucket
    that MAKES money lifts conviction, one that LOSES money fades it, and an
    unproven (or un-priced) bucket is unchanged — so a low-win-rate longshot that
    is nonetheless +EV is rewarded, not suppressed."""
    try:
        rel = reliability_fn(thesis.market_type, thesis.side) or {}
    except Exception:  # noqa: BLE001 — learning tilt is best-effort
        return 1.0
    bets = rel.get("bets") or 0
    roi = rel.get("roi")
    if not bets or roi is None:
        return 1.0
    weight = bets / (bets + _RELIABILITY_K)
    # ROI is centered on 0 (break-even); clamp the per-bucket pull so one wild
    # longshot bucket can't dominate the ranking.
    return max(0.5, min(1.5, 1.0 + weight * max(-0.5, min(0.5, float(roi)))))


# ------------------------------------------------------------------ pitchers
def _pitcher_theses(spec, model, gb: GameBook, context,
                    enrich_fn=None, prob_adjust_fn=None) -> list[Thesis]:
    out: list[Thesis] = []
    # away starter faces the home lineup; home starter faces the away lineup.
    for starter, team_id, opp_k_pct, opp_team_id, opp_name in (
            (gb.away_starter, gb.away_id, gb.home_team_k_pct, gb.home_id,
             gb.home_team),
            (gb.home_starter, gb.home_id, gb.away_team_k_pct, gb.away_id,
             gb.away_team)):
        if not starter.name:
            continue
        meta = {
            "market_type": spec.market_type,
            "subject_player_name": starter.name,
            "subject_player_id": starter.player_id,
            "subject_player_team_id": team_id,
            "threshold": spec.threshold, "threshold_mode": spec.threshold_mode,
            "opp_team_k_pct": opp_k_pct, "opponent_team_id": opp_team_id,
            "opponent_team_name": opp_name,
            "expected_ip": starter.ip_per_start,
            "matched_game_pk": gb.game_pk,
        }
        extra = []
        if opp_k_pct is not None and opp_name:
            extra.append(f"opposing lineup ({opp_name}) strikes out in "
                         f"{opp_k_pct:.0%} of plate appearances")
        t = _build(spec, model, gb, starter.name, starter.player_id, meta,
                   context, extra, opposing_pitcher=None, enrich_fn=enrich_fn,
                   prob_adjust_fn=prob_adjust_fn)
        if t:
            out.append(t)
    return out


# ------------------------------------------------------------------- batters
def _batter_theses(spec, model, gb: GameBook, context,
                   enrich_fn=None, prob_adjust_fn=None) -> list[Thesis]:
    out: list[Thesis] = []
    for is_home, batters in ((False, gb.away_batters), (True, gb.home_batters)):
        opp = gb.opposing_starter(batter_is_home=is_home)
        team_id = gb.home_id if is_home else gb.away_id
        for b in batters:
            if not b.name:
                continue
            meta = {
                "market_type": spec.market_type,
                "subject_player_name": b.name,
                "subject_player_id": b.player_id,
                "subject_player_team_id": team_id,
                "threshold": spec.threshold, "threshold_mode": spec.threshold_mode,
                "opp_pitcher_hr9": opp.hr9, "opp_pitcher_k9": opp.k9,
                "opposing_pitcher_name": opp.name,
                "probable_pitcher_opponent": opp.name,
                "probable_pitcher_opponent_id": opp.player_id,
                "park_factor": gb.park_factor,
                "weather_hr_factor": gb.weather_hr_factor,
                # The batting-order slot from the posted lineup (None until it's
                # posted) — more PA up top means more total-base/hit chances, so
                # it's shown on the card and drives expected PA.
                "batting_order_slot": b.order,
                "matched_game_pk": gb.game_pk,
            }
            extra = _batter_matchup_reasons(spec, opp, gb)
            t = _build(spec, model, gb, b.name, b.player_id, meta, context,
                       extra, opposing_pitcher=opp.name, enrich_fn=enrich_fn,
                       prob_adjust_fn=prob_adjust_fn)
            if t:
                out.append(t)
    return out


def _batter_matchup_reasons(spec, opp, gb: GameBook) -> list[str]:
    reasons: list[str] = []
    if opp.name and opp.hr9 is not None and spec.market_type == "player_home_run":
        reasons.append(f"faces {opp.name}, who allows {opp.hr9} HR/9")
    if gb.park_factor is not None and gb.park_factor != 1.0:
        tilt = "hitter-friendly" if gb.park_factor > 1.0 else "pitcher-friendly"
        reasons.append(f"{tilt} park (factor {gb.park_factor:.2f})")
    return reasons


# -------------------------------------------------------------------- shared
def _build(spec, model, gb, player, player_id, meta, context, extra_reasons,
           opposing_pitcher, enrich_fn=None, prob_adjust_fn=None) -> Thesis | None:
    """Drive the model over the standard line, frame the thesis. ``enrich_fn``,
    when given, folds the full game-time enrichment into ``meta`` before pricing
    (and returns None to skip a scratched player), so an angle is as data-backed
    as the prediction path."""
    if enrich_fn is not None:
        try:
            enriched = enrich_fn(meta)
        except Exception as exc:  # noqa: BLE001 — enrichment is best-effort
            log.info("mlb thesis: enrich failed on %s: %s", player, exc)
            enriched = meta
        if enriched is None:                  # scratched / not in lineup → no angle
            return None
        meta = enriched
    market = types.SimpleNamespace(
        market_id=f"THESIS-{gb.game_pk}-{spec.market_type}-"
                  f"{normalize_player_name(player).replace(' ', '_')}",
        venue="thesis", metadata=meta)
    try:
        pred = model.predict(market, meta, context)
    except Exception as exc:  # noqa: BLE001 — one model failure ≠ no theses
        log.info("mlb thesis: model %s failed on %s: %s",
                 spec.market_type, player, exc)
        return None
    if pred is None or pred.quant_prob is None:
        return None

    prob = float(pred.quant_prob)
    # Fold in the learned per-type calibration (a bounded, holdout-proven nudge
    # toward how often the event actually happens) BEFORE edge/side, so the angle
    # reflects what settled outcomes have taught the system.
    if prob_adjust_fn is not None:
        try:
            prob = float(prob_adjust_fn(spec.market_type, prob))
        except Exception:  # noqa: BLE001 — calibration is best-effort
            pass
    edge = prob - spec.baseline
    # No edge gate here: every player gets their best lean (selection happens in
    # _select_leans). ``convincing`` records whether this one cleared the bar.
    convincing = abs(edge) >= spec.min_edge
    side = "YES" if edge > 0 else "NO"
    confidence = float(pred.confidence if pred.confidence is not None else 0.5)
    label = spec.more_label if side == "YES" else spec.less_label
    verb = "BACK" if side == "YES" else "FADE"
    reasons = [r for r in [pred.rationale, *extra_reasons] if r]
    # The model's feature stamp IS the soul of the lean — the rates, expected
    # value, and matchup factors it priced from. Carry it verbatim (already
    # curated + JSON-safe) so the ledger row records WHY, not just the verdict.
    evidence = dict(pred.features or {})
    # Also carry the data-completeness stamp from enrichment so a settled row
    # records how data-backed the angle was — the auditor reads this to judge
    # angle quality and the dashboard surfaces missing layers as a wishlist.
    for _k in ("subject_player_id", "enrichment_present", "validation_flags",
               "lineup_confirmed", "regression_delta", "regression_strength",
               "regression_due", "regression_note", "injury_status",
               "injury_note"):
        if meta.get(_k) is not None:
            evidence.setdefault(_k, meta.get(_k))
    # The xStats regression story is the value signal — surface it as a reason,
    # and tilt conviction up when it AGREES with the lean (the underlying supports
    # the call) or gently down when it fights it.
    conviction = abs(edge) * confidence
    if meta.get("regression_note"):
        reasons.append(meta["regression_note"])
        conviction *= _regression_mult(meta.get("regression_due"),
                                       meta.get("regression_strength"), side)
    # The data-confidence dial (config-gated; ctx carries the audit's layer
    # verdicts only when the flag is ON): pricing WITHOUT a proven
    # load-bearing layer costs bounded confidence.
    if context.get("data_audit_layers"):
        from niches.mlb.data_ledger import stamp_layers
        from props_core.data_audit import confidence_penalty
        pen = confidence_penalty(
            stamp_layers(evidence).get("layers_present"),
            context["data_audit_layers"])
        if pen:
            confidence = max(0.05, round(confidence - pen, 3))
    return Thesis(
        game_pk=gb.game_pk, player=player, player_id=player_id,
        market_type=spec.market_type, line=spec.threshold,
        threshold_mode=spec.threshold_mode, side=side,
        headline=f"{verb} — {player} {label}",
        model_prob=round(prob, 4), baseline=spec.baseline,
        edge=round(edge, 4), conviction=round(conviction, 4),
        confidence=round(confidence, 3), opposing_pitcher=opposing_pitcher,
        player_team=SHORT_BY_ID.get(meta.get("subject_player_team_id")),
        batting_order_slot=meta.get("batting_order_slot"),
        convincing=convincing, reasons=reasons, evidence=evidence,
        # The complete input vector (every enrichment signal) for retraining.
        features=build_training_features(meta, pred))


def _regression_mult(due: str | None, strength: str | None, side: str) -> float:
    """A small conviction multiplier from the regression signal: a strong agreeing
    signal lifts most, a disagreeing one dampens, no signal is neutral."""
    from niches.mlb.regression import agrees_with_side
    agrees = agrees_with_side(due, side)
    if agrees is None:
        return 1.0
    step = 0.12 if strength == "strong" else 0.06
    return 1.0 + step if agrees else 1.0 - step
