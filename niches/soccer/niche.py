"""The soccer niche — Premier League first, thesis-only from day one.

Single responsibility: orchestrate one competition's scan cycle over the
pieces this package already owns. Per scan (``due_notifications``): slate →
squad assembly (FPL rates + availability, ESPN identity) → per-match angles
(thesis.py) → staking → the shared grade/odds/pick'em stamps → firm-or-drop →
durable publish (preliminary early, final once priced) → board + feed
snapshot under the ``{key}_*`` state keys → the firm-up cutoff sweep. Per
settlement pass: ESPN box lines (FPL fallback) → graded ledger → receipts →
once-daily CLV, attribution and data audit.

Structurally the basketball niche with soccer's parts swapped in, which is
the whole point of the LeagueSpec seam: every learning loop, the feed
contract, the firm-up guarantees and the site's counts work here unchanged.
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from config import cfg_get
from data_sources import get_source
from niches.base import Niche
from niches.soccer.espn_data import SoccerData
from niches.soccer.labels import SoccerLabels
from niches.soccer.league import EPL, LeagueSpec
from niches.soccer.priors import structural_profiles
from niches.soccer.staging import stage_cards
from niches.soccer.squad import build_squads
from niches.soccer.thesis import build_game_angles

log = logging.getLogger(__name__)

# ESPN status names, soccer edition.
_FINAL_STATUSES = ("STATUS_FULL_TIME", "STATUS_FINAL")
_POSTPONED_STATUSES = ("STATUS_POSTPONED", "STATUS_CANCELED",
                       "STATUS_CANCELLED", "STATUS_SUSPENDED",
                       "STATUS_ABANDONED")
_POSTPONED_REASON = "match postponed / not played as scheduled"


class SoccerNiche(Niche):
    """One competition's niche. ``EPLNiche`` pins the league; a La Liga later
    is the same class with a different spec + its own tables."""

    league: LeagueSpec = EPL

    def __init__(self, config=None) -> None:
        super().__init__(config)
        self.labels = SoccerLabels(self.league)
        self.memory = None
        self.normalizers: dict = {}

    # ------------------------------------------------------------- identity
    @property
    def name(self) -> str:
        return self.league.key

    def match_market(self, market) -> bool:
        """Thesis-only: this niche never trades markets, so it never claims
        one (the product is the published angle)."""
        return False

    def predict(self, market):
        return None

    def should_standalone_price(self, market) -> bool:
        return False

    def backtest(self, limit: int = 200) -> dict:
        return {"model": "soccer_props_v1", "n": 0,
                "note": "thesis-only niche; judged by the settled angle ledger"}

    @property
    def predictions_live(self) -> bool:
        return False

    @property
    def researcher_system_prompt(self) -> str:
        return (
            "You are a Premier League player-props analyst. You reason about "
            "expected minutes (rotation, congestion, availability), per-90 "
            "rates, the opponent's defensive environment for a SPECIFIC stat, "
            "and the match's likely shape from the 3-way market (a heavy "
            "favourite's attackers see more of the ball; the underdog's "
            "keeper faces more shots). You never predict match results — the "
            "product is player props.")

    @property
    def scope_definition(self) -> str:
        return self.scope_description()

    def scope_description(self) -> str:
        return (f"IN SCOPE: single-match {self.league.display_name} player "
                "props (shots, shots on target, anytime goalscorer, assists, "
                "goalkeeper saves). OUT OF SCOPE: match result / 1X2, "
                "totals, Asian handicaps, other competitions.")

    # ----------------------------------------------------------- scan cycle
    def due_notifications(self, now: float) -> list[dict]:
        """The competition's whole scan cycle. Cheap when there's no slate.
        Never raises."""
        specs: list[dict] = []
        try:
            self._scan_cycle(now)
        except Exception:  # noqa: BLE001 — the cycle must never kill the scan
            log.exception("%s: scan cycle failed", self.name)
        try:
            from niches.soccer.epoch import MODEL_EPOCH
            from props_core.autopsy import due_autopsy
            specs.extend(due_autopsy(self.memory, self.config, now,
                                     sport=self.league.key,
                                     epoch=MODEL_EPOCH))
        except Exception:  # noqa: BLE001 — the self-audit is best-effort
            log.exception("%s: autopsy failed", self.name)
        # The hard firm-up cutoff (store-driven): void every still-unfirmed
        # early read whose match is at/after kickoff − cutoff.
        from props_core.firm_up_sweep import run_firm_up_sweep
        run_firm_up_sweep(self.memory, self.config, now, sport=self.league.key)
        return specs

    def _data(self):
        src = get_source("espn_api")
        return SoccerData(src, self.league) if src is not None else None

    def _scan_cycle(self, now: float) -> None:
        if self.memory is None:
            return
        data = self._data()
        if data is None:
            return
        recent, slate_error = self._recent_games(data, now)
        # Learn from what already finished BEFORE building today's board — a
        # day with no fixtures still has yesterday's finals to record, so this
        # can't live inside the ctx build (which only runs when there's a
        # slate). Idempotent and bounded; costs nothing when nothing is new.
        self._learn_team_env(data, recent)
        matches = self._todays_slate(recent, now)
        board_games: list[dict] = []
        ctx = self._build_ctx(data, matches, now) if matches else {}
        for game in matches:
            state = self._game_state(game)
            entry = {"game_pk": _int(game.get("game_id")),
                     "home_team": game.get("home_team"),
                     "away_team": game.get("away_team"),
                     "game_datetime": game.get("game_datetime"),
                     "state": state, "intel": [],
                     "theses_status": "empty", "theses": []}
            if state == "postponed":
                entry.update(self._mark_postponed(game, now))
            elif state == "pregame":
                try:
                    entry.update(self._publish_game(ctx, game, now))
                except Exception:  # noqa: BLE001 — one match ≠ lose the slate
                    log.exception("%s: publish failed for %s", self.name,
                                  game.get("game_id"))
            board_games.append(entry)
        self._publish_board(board_games, now, slate_error=slate_error)

    def _recent_games(self, data, now: float) -> tuple[list[dict], str | None]:
        """Today's scoreboard plus the two days behind it, deduped, AND whether
        today's fetch failed. Today's rows become the board; the finished ones
        behind it are what the team-env table learns from. Three days rather
        than one so a restart or a scan gap doesn't silently lose a matchday's
        boxes.

        Returns ``(games, slate_error)``. ``slate_error`` is set only when
        TODAY's fetch actually FAILED — a real off-day returns ``(…, None)``."""
        raw: list[dict] = []
        slate_error = None
        from core.slate_window import scoreboard_date
        for days_back in (0, 1, 2):
            raw += list(data.slate(scoreboard_date(now - days_back * 86400.0)))
            if days_back == 0:
                # Today's fetch decides the board; capture its outcome before
                # the history calls overwrite it.
                slate_error = getattr(data, "last_slate_error", None)
        return self._dedupe(raw), slate_error

    def _todays_slate(self, recent: list, now: float) -> list[dict]:
        """Today's board window — the SHARED slate rule, so the board rolls at
        the Central day boundary exactly like every other sport."""
        from core.slate_window import slate_day, window
        return window(recent, today_iso=slate_day(now),
                      state_of=self._game_state)

    def _learn_team_env(self, data, recent: list) -> None:
        """Fold every newly-finished match into the learners that read boxes —
        the opponent table and the per-player shot history — in ONE fetch
        pass. Best-effort: a failure costs them warmth for one scan, never the
        slate."""
        try:
            from niches.soccer.match_harvest import harvest
            harvest(self.memory, self.league.key, data,
                    [g for g in recent if self._game_state(g) == "final"])
        except Exception:  # noqa: BLE001
            log.exception("%s: match harvest failed", self.name)

    @staticmethod
    def _dedupe(games: list) -> list:
        seen: set = set()
        out: list = []
        for g in games or []:
            gid = g.get("game_id")
            if gid in seen:
                continue
            seen.add(gid)
            out.append(g)
        return out

    @staticmethod
    def _game_state(game: dict) -> str:
        """final / live / postponed / pregame from the ESPN status name — the
        one classifier the board entry and the slate window both read."""
        status = str(game.get("status") or "")
        if status in _FINAL_STATUSES:
            return "final"
        if status in _POSTPONED_STATUSES:
            return "postponed"
        if "IN_PROGRESS" in status or "FIRST_HALF" in status \
                or "SECOND_HALF" in status or "HALFTIME" in status:
            return "live"
        return "pregame"

    # -------------------------------------------------------------- publish
    def _publish_game(self, ctx: dict, game: dict, now: float) -> dict:
        angles = build_game_angles(game, ctx)
        if not angles:
            return {"theses_status": "empty"}
        from props_core.staking import attach_staking
        attach_staking(angles, ctx, self.config, sport=self.league.key)
        from niches.soccer.epoch import MODEL_EPOCH
        cards = [a.to_dict(self.labels) for a in angles]
        for card in cards:
            card["game_pk"] = card.get("game_pk") or _int(game.get("game_id"))
            card["model_epoch"] = MODEL_EPOCH
        # The shared trust stack — identical order to the other sports'.
        from bet_priority import score_bet_types, stamp_predictability
        from props_core.angle_grade import stamp_grades
        from props_core.odds_display import stamp_display
        from props_core.pickem_grade import stamp_pickem
        stamp_predictability(cards, ctx.get("bet_priority"))
        stamp_grades(cards, ctx.get(f"{self.league.key}_side_track"))
        stamp_display(cards, self.labels.angle_call_label)
        stamp_pickem(cards, ctx.get(f"{self.league.key}_side_track"),
                     self.labels.angle_call_label)
        from props_core.steam import apply_steam_gate
        apply_steam_gate(cards, self._prior_market_probs(game),
                         threshold=float(cfg_get(
                             self.config,
                             f"{self.league.key}_steam_threshold", 0.03)))
        # Firm-or-drop at the cutoff: an angle no market line ever priced is
        # withheld rather than left null-priced in front of a buyer at kickoff.
        from props_core.firm_deadline import firm_or_drop
        keep, drop = firm_or_drop(
            cards, deadline_passed=self._firm_deadline_passed(game, now))
        self._withhold(game, drop)
        from niches.soccer.staging import FINAL
        staged = stage_cards(keep)
        final_cards = [c for c, stage, _ in staged if stage == FINAL]
        if final_cards:
            self._record_theses(final_cards)
        from output_feed.publisher import publish_game_angles
        n = publish_game_angles(
            self.memory, {"home_team": game.get("home_team"),
                          "away_team": game.get("away_team"),
                          "game_datetime": game.get("game_datetime")},
            keep, final=True, sport=self.league.key, stage_fn=stage_cards)
        log.info("%s: published %d angle(s) for %s (%d firmed, %d withheld)",
                 self.name, n, game.get("game_id"), len(final_cards),
                 len(drop))
        return {"theses_status": "ready", "theses": keep}

    def _firm_deadline_passed(self, game: dict, now: float) -> bool:
        """The firm-up cutoff — the SAME one the store-driven sweep enforces,
        so the publish path and the sweep never disagree."""
        from props_core.firm_up import FIRM_CUTOFF_MINUTES, cutoff_passed
        mins = float(cfg_get(self.config,
                             f"{self.league.key}_firm_cutoff_minutes",
                             FIRM_CUTOFF_MINUTES))
        return cutoff_passed(_epoch(game.get("game_datetime")), now, mins)

    def _prior_market_probs(self, game: dict) -> dict:
        repo = getattr(self.memory, "output_feed", None) if self.memory else None
        if repo is None:
            return {}
        pk = _int(game.get("game_id") or game.get("game_pk"))
        try:
            return {(r.get("player"), r.get("market_type")): r.get("market_prob")
                    for r in repo.angles_for_game(pk)
                    if r.get("market_prob") is not None
                    and not r.get("invalidated")}
        except Exception:  # noqa: BLE001
            return {}

    # ------------------------------------------------------------- the ctx
    def _build_ctx(self, data, matches: list, now: float) -> dict:
        """The per-scan bundle every match's build shares. Each part is
        best-effort: a cold source degrades that factor to neutral, never the
        whole scan."""
        key = self.league.key
        ctx: dict = {
            "data": data, "labels": self.labels, "memory": self.memory,
            "sport": key,
            "publish_min_edge": cfg_get(self.config,
                                        f"{key}_publish_min_edge", 0.04),
            "max_angles_per_game": cfg_get(self.config,
                                           f"{key}_max_angles_per_game", 20),
        }
        # Identity FIRST: resolve every club's squad against its ESPN roster,
        # because a player we can't tie to a real person must not be priced
        # at all (CLAUDE.md RULE 1). Squads are then built behind that gate.
        fpl_source = get_source("fpl_api")
        registry = self._identity(data, fpl_source, matches)
        ctx["identity"] = registry
        history = self._player_history(fpl_source, registry)
        # Shots and shots-on-target have no FPL source at all — this tally,
        # harvested from boxes the scan already fetched, is the only thing
        # that makes those two props publishable.
        from niches.soccer.match_harvest import load as load_harvest
        shots = load_harvest(self.memory, key, "shot_history")
        try:
            ctx.update(build_squads(fpl_source, data, matches, now,
                                    registry=registry, history=history,
                                    shots=shots))
        except Exception:  # noqa: BLE001
            log.exception("%s: squad build failed", self.name)
            ctx["players_by_game"] = {}
        self._record_rate_coverage(ctx.get("players_by_game"))
        # The per-stat opponent environment, built from the store the scan
        # already refreshed. Cold (matchday 1) → empty → every factor 1.0.
        try:
            from niches.soccer.match_harvest import load as load_harvest
            from niches.soccer.team_env import build_team_env
            ctx["opponent_env"] = build_team_env(
                load_harvest(self.memory, key, "team_env"))
        except Exception:  # noqa: BLE001
            log.exception("%s: team-env build failed", self.name)
            ctx["opponent_env"] = {}
        # The 3-way board + totals (game script) and the prop consensus.
        try:
            ctx["odds_board_by_game"] = self._odds_board(matches)
        except Exception:  # noqa: BLE001
            log.exception("%s: odds board read failed", self.name)
            ctx["odds_board_by_game"] = {}
        ctx["consensus"] = self._prop_consensus()
        # Every learning read below is scoped to the CURRENT model epoch.
        from niches.soccer.epoch import MODEL_EPOCH
        repo = getattr(self.memory, f"{key}_thesis", None)
        try:
            from props_core.calibration_shift import (apply_sided_shift,
                                                      learn_sided_shifts)
            shifts = learn_sided_shifts(
                repo.settled_sample(limit=600, epoch=MODEL_EPOCH)) \
                if repo else {}
            if shifts:
                ctx["prob_adjust_fn"] = \
                    lambda mt, p: apply_sided_shift(p, mt, shifts)
        except Exception:  # noqa: BLE001
            log.exception("%s: calibration shifts failed", self.name)
        try:
            from props_core.market_shrink import side_track
            ctx[f"{key}_side_track"] = side_track(
                repo.type_roi(epoch=MODEL_EPOCH),
                repo.side_clv(epoch=MODEL_EPOCH)) if repo else {}
        except Exception:  # noqa: BLE001
            ctx[f"{key}_side_track"] = {}
        try:
            from bet_priority import score_bet_types
            ctx["bet_priority"] = score_bet_types(
                roi_rows=repo.type_roi(epoch=MODEL_EPOCH) if repo else None,
                calibration_rows=repo.type_calibration(epoch=MODEL_EPOCH)
                if repo else None,
                structural=structural_profiles(self.league))
        except Exception:  # noqa: BLE001
            ctx["bet_priority"] = {}
        # The two learning dials — present only when their flag is ON.
        for flag, ctx_key, state_key, field in (
                (f"{key}_attribution_feedback_enabled",
                 "attribution_dampeners", f"{key}_attribution", "dampeners"),
                (f"{key}_data_confidence_enabled",
                 "data_audit_layers", f"{key}_data_audit", "layers")):
            try:
                if bool(cfg_get(self.config, flag, False)):
                    rep = self.memory.system.get_system_state(state_key) or {}
                    ctx[ctx_key] = (dict(rep.get(field) or {})
                                    if field == "dampeners"
                                    else list(rep.get(field) or []))
            except Exception:  # noqa: BLE001
                log.exception("%s: %s read failed", self.name, state_key)
        return ctx

    def _identity(self, data, fpl_source, matches: list) -> dict:
        """The scan's resolved identity registry, with its coverage and its
        ESPN→FPL map persisted. Best-effort in the sense that a failure yields
        an EMPTY registry — which gates every player out rather than letting
        unidentified ones through. Failing closed is the point."""
        from niches.soccer.identity import merge
        from niches.soccer.identity_registry import (build_slate_registry,
                                                     record_coverage,
                                                     record_map)
        try:
            rows = fpl_source.get({"kind": "bootstrap"}) or [] \
                if fpl_source is not None else []
            players = [r for r in rows if r.get("record_type") == "player"]
            teams = {r.get("team_id"): r for r in rows
                     if r.get("record_type") == "team"}
            registry = build_slate_registry(data, players, teams, matches)
        except Exception:  # noqa: BLE001
            log.exception("%s: identity resolution failed", self.name)
            return merge([])
        cov = record_coverage(self.memory, self.league.key, registry)
        record_map(self.memory, self.league.key, registry)
        if cov.get("unresolved"):
            log.info("%s: identity resolved %s/%s (%s unresolved)", self.name,
                     cov.get("resolved"), cov.get("n_fpl"),
                     cov.get("unresolved"))
        return registry

    def _player_history(self, fpl_source, registry: dict) -> dict:
        """The multi-season prior store, warmed a slice at a time.

        Spends its per-scan fetch budget only on players we could actually
        price — the identity-resolved ones — since anybody unresolved is
        already gated out of publishing."""
        from niches.soccer.player_history_store import (coverage, load,
                                                        refresh, state_key)
        key = self.league.key
        ids = list((registry or {}).get("resolved") or {})
        try:
            store = refresh(self.memory, key, fpl_source, ids)
        except Exception:  # noqa: BLE001 — a cold store ≠ a dead scan
            log.exception("%s: player-history refresh failed", self.name)
            return load(self.memory, key)
        try:
            cov = coverage(store, ids)
            self.memory.system.set_system_state(f"{state_key(key)}_coverage",
                                                cov)
        except Exception:  # noqa: BLE001
            pass
        return store

    def _record_rate_coverage(self, players_by_game) -> None:
        """Publish how much of today's board we actually have player-level
        rates for. A prop that abstains leaves no trace on the board, so
        without this a half-empty slate and a quiet matchday look identical."""
        from niches.soccer.rate_coverage import (blind_stats, coverage,
                                                 summarize)
        try:
            report = summarize([coverage(sq)
                                for sq in (players_by_game or {}).values()])
            self.memory.system.set_system_state(
                f"{self.league.key}_rate_coverage", report)
            blind = blind_stats(report)
            if blind:
                log.info("%s: no player-level rate for %s — those props "
                         "abstain rather than price a positional average",
                         self.name, ", ".join(blind))
        except Exception:  # noqa: BLE001 — reporting never breaks a scan
            log.exception("%s: rate coverage report failed", self.name)

    def _odds_board(self, matches: list) -> dict:
        """``{game_id: {home_dec, draw_dec, away_dec, total_point}}`` — the
        3-way board the game-script factor reads. Empty when the odds
        normalizer isn't wired (every factor then reads neutral)."""
        norm = (self.normalizers or {}).get(self.league.odds_source)
        if norm is None:
            return {}
        board = norm.get_consensus_board()
        out: dict = {}
        for g in getattr(board, "games", []) or []:
            gid = _match_game_id(g, matches)
            if gid is None:
                continue
            out[str(gid)] = {
                "home_dec": getattr(g, "home_dec", None),
                "draw_dec": getattr(g, "draw_dec", None),
                "away_dec": getattr(g, "away_dec", None),
                "total_point": getattr(g, "total_point", None)}
        return out

    def _prop_consensus(self) -> dict:
        """``{(player, market_type): {point, prob}}`` from the event-odds
        normalizer — empty when event odds are off or unwired."""
        norm = (self.normalizers or {}).get(self.league.odds_source)
        getter = getattr(norm, "prop_consensus", None) if norm else None
        if getter is None:
            return {}
        try:
            return getter(self.labels.odds_api_keys()) or {}
        except Exception:  # noqa: BLE001
            log.exception("%s: prop consensus read failed", self.name)
            return {}

    # ------------------------------------------------------------ lifecycle
    def _withhold(self, game: dict, drop_cards: list) -> None:
        if not drop_cards:
            return
        repo = getattr(self.memory, "output_feed", None) if self.memory else None
        if repo is None:
            return
        pk = _int(game.get("game_id") or game.get("game_pk"))
        try:
            published = {(r.get("player"), r.get("market_type")): r
                         for r in repo.angles_for_game(pk)}
            dead = [r.get("angle_id") for c in drop_cards
                    if (r := published.get((c.get("player"),
                                            c.get("market_type"))))
                    and not r.get("invalidated") and r.get("stage") != "final"]
            if dead:
                from output_feed import invalidate_game_angles
                from props_core.firm_deadline import DROP_UNFIRMED
                invalidate_game_angles(self.memory, dead, DROP_UNFIRMED)
        except Exception:  # noqa: BLE001
            log.exception("%s: withhold failed for %s", self.name, pk)

    def _invalidate_game(self, game: dict, reason: str) -> int:
        repo = getattr(self.memory, "output_feed", None) if self.memory else None
        if repo is None:
            return 0
        pk = _int(game.get("game_id") or game.get("game_pk"))
        try:
            dead = [r.get("angle_id") for r in repo.angles_for_game(pk)
                    if not r.get("invalidated")]
            if not dead:
                return 0
            from output_feed import invalidate_game_angles
            return invalidate_game_angles(self.memory, dead, reason)
        except Exception:  # noqa: BLE001
            log.exception("%s: postponed invalidation failed for %s",
                          self.name, pk)
            return 0

    def _mark_postponed(self, game: dict, now: float) -> dict:
        """A match that isn't happening as scheduled: pull every angle sold
        for it and stamp the board with a reason + a STABLE first-seen time."""
        self._invalidate_game(game, _POSTPONED_REASON)
        return {"theses_status": "postponed",
                "postponed_reason": self._postponed_reason(game),
                "postponed_at": self._postponed_at(game, now)}

    @staticmethod
    def _postponed_reason(game: dict) -> str | None:
        detail = str(game.get("status_detail") or "").strip()
        if not detail:
            return None
        bare = {"postponed", "canceled", "cancelled", "suspended",
                "abandoned", "ppd"}
        return None if detail.lower() in bare else detail

    def _postponed_at(self, game: dict, now: float) -> str | None:
        if self.memory is None:
            return None
        from core.timefmt import from_epoch
        key = f"{self.league.key}_postponed_seen"
        pk = str(_int(game.get("game_id") or game.get("game_pk")))
        try:
            seen = dict(self.memory.system.get_system_state(key) or {})
            if pk not in seen:
                seen[pk] = from_epoch(now).isoformat()
                self.memory.system.set_system_state(key, seen)
            return seen.get(pk)
        except Exception:  # noqa: BLE001
            return None

    def _record_theses(self, cards: list[dict]) -> None:
        repo = getattr(self.memory, f"{self.league.key}_thesis", None)
        if repo is None:
            return
        from core.timefmt import now_utc, to_central
        from niches.soccer.epoch import MODEL_EPOCH
        date_ct = to_central(now_utc()).date().isoformat()
        for card in cards:
            try:
                repo.record({**card, "date_ct": date_ct,
                             "model_epoch": MODEL_EPOCH})
            except Exception:  # noqa: BLE001
                log.exception("%s: thesis record failed", self.name)

    def _publish_board(self, board_games: list, now: float,
                       slate_error: str | None = None) -> None:
        from core.slate_status import stamp
        key = self.league.key
        try:
            from niches.soccer.epoch import MODEL_EPOCH
            # The shared rule owns "was this slate readable" — core.slate_status.
            self.memory.system.set_system_state(
                f"{key}_live_board",
                {"as_of": now, "games": board_games, **stamp(slate_error)})
            self.memory.system.set_system_state(f"{key}_angle_metrics", {
                "as_of": now, "scanned_games": len(board_games)})
            self.memory.system.set_system_state(f"{key}_model_epoch",
                                                MODEL_EPOCH)
        except Exception:  # noqa: BLE001
            log.exception("%s: board publish failed", self.name)
        try:
            from output_feed.publisher import publish_feed_snapshot
            publish_feed_snapshot(
                self.memory,
                board={"as_of": now, "games": board_games},
                scan_interval_seconds=cfg_get(self.config,
                                              "scan_interval_seconds", None),
                sport=key)
        except Exception:  # noqa: BLE001
            log.exception("%s: feed snapshot failed", self.name)

    # ----------------------------------------------------------- settlement
    def settle_due_theses(self) -> int:
        """Grade every pending angle whose match has finished, then publish
        receipts and run the once-daily learning passes."""
        repo = getattr(self.memory, f"{self.league.key}_thesis", None) \
            if self.memory else None
        data = self._data()
        if repo is None or data is None:
            return 0
        settled = 0
        try:
            for pk in repo.pending_game_pks()[:25]:
                settled += self._settle_game(repo, data, pk)
        except Exception:  # noqa: BLE001
            log.exception("%s: settlement failed", self.name)
        self._publish_receipts()
        self._run_learning_once_daily()
        if settled:
            log.info("%s: settled %d angle(s)", self.name, settled)
        return settled

    def _settle_game(self, repo, data, game_pk) -> int:
        if str(data.game_status(game_pk)) not in _FINAL_STATUSES:
            return 0
        lines = data.box_player_lines(game_pk)
        if not lines:
            return 0                      # box not up yet — stay pending
        # Join the box back to what we published by CONFIRMED identity: the
        # scan resolved each ESPN athlete id to an FPL player id, so map the
        # box lines through it. The old lookup compared an FPL id straight
        # against an ESPN id — two different number spaces, so it could never
        # legitimately match and, on a collision, would have graded the WRONG
        # player. Names remain a secondary path: they either find the right
        # person or nobody, which is a degrade rather than a fabrication.
        from niches.soccer.identity import canonical
        from niches.soccer.identity_registry import load_map
        id_map = load_map(self.memory, self.league.key)
        by_id = {fpl_id: ln for ln in lines
                 if (fpl_id := id_map.get(ln.get("player_id"))) is not None}
        by_name = {canonical(ln.get("player")): ln for ln in lines}
        from props_core.outcomes import thesis_won
        n = 0
        for row in repo.pending_for_game(game_pk):
            line = by_id.get(row.get("player_id")) \
                or by_name.get(canonical(row.get("player")))
            if line is None:
                continue
            if not line.get("played"):
                # An unused substitute: void rather than score a fabricated
                # zero (the honest settlement of a prop that never started).
                self._void_unplayed(row)
                continue
            actual = self.labels.actual_value(row.get("market_type"), line)
            if actual is None:
                continue
            won = thesis_won(row.get("side"), row.get("line"),
                             row.get("threshold_mode"), actual)
            if won is None:
                continue
            try:
                repo.settle(row["id"], won, actual)
                n += 1
            except Exception:  # noqa: BLE001
                log.exception("%s: settle failed for %s", self.name,
                              row.get("player"))
        return n

    def _void_unplayed(self, row: dict) -> None:
        """Invalidate the published angle for a player who never featured."""
        repo = getattr(self.memory, "output_feed", None) if self.memory else None
        if repo is None:
            return
        try:
            match = [r.get("angle_id")
                     for r in repo.angles_for_game(row.get("game_pk"))
                     if r.get("player") == row.get("player")
                     and r.get("market_type") == row.get("market_type")
                     and not r.get("invalidated")]
            if match:
                from output_feed import invalidate_game_angles
                invalidate_game_angles(
                    self.memory, match,
                    "player did not feature — voided")
        except Exception:  # noqa: BLE001
            log.exception("%s: void-unplayed failed", self.name)

    def _publish_receipts(self) -> None:
        feed = getattr(self.memory, "output_feed", None) if self.memory else None
        if feed is None:
            return
        try:
            from output_feed.publisher import publish_results
            from props_core.receipts import build_receipt
            receipts = []
            for row in feed.pending_results(limit=300, sport=self.league.key):
                rec = build_receipt(row, stat_label_fn=self.labels.stat_noun)
                if rec is None:
                    continue
                receipts.append({**rec, "angle_id": row.get("angle_id"),
                                 "thesis_ledger_id": row.get("thesis_ledger_id"),
                                 "settled_at": row.get("settled_at")})
            if receipts:
                publish_results(self.memory, receipts, sport=self.league.key)
        except Exception:  # noqa: BLE001
            log.exception("%s: publish receipts failed", self.name)

    def _run_learning_once_daily(self) -> None:
        """Once a day: grade every evidence factor (attribution) and every
        data layer (the data audit) on this sport's settled record."""
        from niches.soccer.epoch import MODEL_EPOCH
        from props_core.attribution_cycle import run_attribution_cycle
        from props_core.data_audit_cycle import run_data_audit_cycle
        run_attribution_cycle(self.memory, sport=self.league.key,
                              epoch=MODEL_EPOCH)
        run_data_audit_cycle(self.memory, sport=self.league.key,
                             epoch=MODEL_EPOCH)


class EPLNiche(SoccerNiche):
    """The Premier League."""
    league = EPL


# --------------------------------------------------------------------- utils

def _match_game_id(board_game, matches: list):
    """Map one odds-board game onto this slate's ESPN match id by team name.
    None when it doesn't correspond to a match we're pricing."""
    home = _name_key(getattr(board_game, "home_team", None))
    away = _name_key(getattr(board_game, "away_team", None))
    for m in matches or []:
        if (_name_key(m.get("home_team")) == home
                and _name_key(m.get("away_team")) == away):
            return m.get("game_id")
    return None


def _name_key(name) -> str:
    return "".join(ch for ch in str(name or "").lower() if ch.isalnum())


def _epoch(iso) -> Optional[float]:
    from core.timefmt import iso_to_epoch
    return iso_to_epoch(iso)


def _int(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None
