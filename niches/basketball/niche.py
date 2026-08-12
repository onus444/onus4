"""The basketball niche — WNBA first, thesis-only from day one.

Single responsibility: orchestrate one basketball league's scan cycle over the
pieces the package already owns. Per scan (``due_notifications``): slate →
per-game angles (thesis.py) → staking against the league's own odds instance →
the shared grade/odds/pick'em stamps → durable publish (preliminary early,
final near tip) → board + feed snapshot under the ``{key}_*`` state keys →
marketing specs. Per settlement pass (``settle_due_theses``): final box scores
→ graded ledger → receipts → once-daily CLV.

No Kalshi pipeline at all (``match_market`` is always False; the prediction
ledger is never written) — like MLB's thesis-only mode, the product is the
published angle, judged by its own settled record.
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from config import cfg_get
from data_sources import get_source
from niches.base import Niche
from niches.basketball.espn_data import BasketballData
from niches.basketball.labels import BasketballLabels
from niches.basketball.league import WNBA, LeagueSpec
from niches.basketball.priors import structural_profiles
from niches.basketball.researcher_prompt import \
    BASKETBALL_RESEARCHER_SYSTEM_PROMPT
from niches.basketball.staging import stage_cards
from niches.basketball.thesis import build_game_angles

log = logging.getLogger(__name__)

# ESPN status names that mean the game hasn't started / is live / is done.
_FINAL_STATUSES = ("STATUS_FINAL", "STATUS_FULL_TIME")
# Statuses that mean the game is NOT happening as scheduled — the schedule feed
# (which we already fetch) is the authoritative signal, no news scraping needed.
# A game in one of these is never actionable: no angles are built, and any
# already-published angle is invalidated (buyer protection) so nothing sells a
# game that won't be played.
_POSTPONED_STATUSES = ("STATUS_POSTPONED", "STATUS_CANCELED",
                       "STATUS_CANCELLED", "STATUS_SUSPENDED")
_POSTPONED_REASON = "game postponed / not played as scheduled"


class BasketballNiche(Niche):
    """One basketball league's niche. ``WNBANiche`` pins the league; an
    ``NBANiche`` later is the same class with a different spec + config key."""

    name = "basketball"
    data_source_names = ["espn_api"]

    def __init__(self, config, league: LeagueSpec = WNBA) -> None:
        super().__init__(config)
        self.league = league
        self.name = league.key
        self.labels = BasketballLabels(league)
        self._env_cache: tuple[float, dict] | None = None

    # ------------------------------------------------- Kalshi ABC (unused)
    def match_market(self, market) -> bool:
        return False                      # thesis-only: no venue markets

    def predict(self, market):
        return None

    def should_standalone_price(self, market) -> bool:
        return False

    def backtest(self, limit: int = 200) -> dict:
        return {"model": "basketball_props_v1", "n": 0,
                "note": "thesis-only niche; judged by the settled angle ledger"}

    @property
    def predictions_live(self) -> bool:
        return False

    @property
    def researcher_system_prompt(self) -> str:
        return BASKETBALL_RESEARCHER_SYSTEM_PROMPT

    @property
    def scope_definition(self) -> str:
        return (f"IN SCOPE: single-game {self.league.display_name} player "
                "props (points, rebounds, assists, made threes, pts+reb+ast). "
                "OUT OF SCOPE: game winners, futures, other leagues.")

    # --------------------------------------------------------- scan cycle
    def due_notifications(self, now: float) -> list[dict]:
        """The league's whole scan cycle, returning any marketing specs to
        post. Cheap when the slate is empty. Never raises."""
        specs: list[dict] = []
        try:
            self._scan_cycle(now)
        except Exception:  # noqa: BLE001 — the cycle must never kill the scan
            log.exception("%s: scan cycle failed", self.name)
        try:
            from niches.mlb.marketing.pack import due_marketing
            specs.extend(due_marketing(
                self.memory, self.config, now, sport=self.league.key,
                structural=structural_profiles(self.league)))
        except Exception:  # noqa: BLE001 — marketing is best-effort
            log.exception("%s: marketing failed", self.name)
        try:
            from niches.basketball.epoch import MODEL_EPOCH
            from props_core.autopsy import due_autopsy
            specs.extend(due_autopsy(self.memory, self.config, now,
                                     sport=self.league.key,
                                     epoch=MODEL_EPOCH))
        except Exception:  # noqa: BLE001 — the self-audit is best-effort
            log.exception("%s: autopsy failed", self.name)
        # The hard firm-up cutoff (store-driven, slate-independent): void every
        # still-unfirmed early read whose game is at/after first_pitch − cutoff,
        # so nothing preliminary/unpriced survives to tip and nothing unfirmed
        # can be graded — even for a game the rebuild skipped or that tipped.
        from props_core.firm_up_sweep import run_firm_up_sweep
        run_firm_up_sweep(self.memory, self.config, now, sport=self.league.key)
        return specs

    def _scan_cycle(self, now: float) -> None:
        if self.memory is None:
            return
        data = self._data()
        if data is None:
            return
        games, slate_error = self._todays_slate(data, now)
        board_games: list[dict] = []
        ctx = self._build_ctx(data, games) if games else {}
        for game in games:
            state = self._game_state(game)
            entry = {"game_pk": _int(game.get("game_id")),
                     "home_team": game.get("home_team"),
                     "away_team": game.get("away_team"),
                     "game_datetime": game.get("game_datetime"),
                     "state": state, "intel": [],
                     "theses_status": "empty", "theses": []}
            if state == "postponed":
                # Not happening as scheduled: pull any angles we already sold
                # for it and stamp the board so the site never shows it as a
                # live slate game (state/reason/first-seen time).
                entry.update(self._mark_postponed(game, now))
            elif state == "pregame":
                try:
                    entry.update(self._publish_game(data, ctx, game, now))
                except Exception:  # noqa: BLE001 — one game ≠ lose the slate
                    log.exception("%s: publish failed for %s", self.name,
                                  game.get("game_id"))
            board_games.append(entry)
        self._publish_board(board_games, now, slate_error=slate_error)

    def _todays_slate(self, data, now: float) -> tuple[list[dict], str | None]:
        """Today's board window plus WHY it's empty when it is: TODAY's games
        fetched by the Central date (scheduled games appear in the morning, well
        before angles), unioned with any still-live game that started before
        midnight, with prior-day finals aged out — the shared ``slate_window``
        rule, so the board rolls at the day boundary instead of serving
        yesterday's slate.

        Returns ``(games, slate_error)``. ``slate_error`` is set only when
        TODAY's fetch actually FAILED — an off-day returns ``(…, None)``. The
        caller stamps it on the board so a refused feed can never be published
        as a quiet 'no games today'."""
        from core.slate_window import scoreboard_date, slate_day, window
        raw = list(data.slate(scoreboard_date(now)))          # today, explicitly
        # Today's fetch is the one that decides the board; capture its outcome
        # before the spillover call overwrites it.
        slate_error = getattr(data, "last_slate_error", None)
        raw += list(data.slate(scoreboard_date(now - 86400.0)))  # live spillover
        games = window(self._dedupe(raw), today_iso=slate_day(now),
                       state_of=self._game_state)
        return games, slate_error

    @staticmethod
    def _dedupe(games: list) -> list:
        """Games unique by id, first occurrence kept (today's fetch wins over
        the prior-day one for a game that appears in both)."""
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
        one classifier the board entry and the slate window both read. A
        postponed/canceled game is its own state (never actionable), not the
        pregame catch-all it used to fall into."""
        status = str(game.get("status") or "")
        if status in _FINAL_STATUSES:
            return "final"
        if status in _POSTPONED_STATUSES:
            return "postponed"
        if "IN_PROGRESS" in status:
            return "live"
        return "pregame"

    def _publish_game(self, data, ctx, game: dict, now: float) -> dict:
        angles = build_game_angles(game, ctx)
        if not angles:
            return {"theses_status": "empty"}
        from props_core.staking import attach_staking
        attach_staking(angles, ctx, self.config, sport=self.league.key)
        from niches.basketball.epoch import MODEL_EPOCH
        cards = [a.to_dict(self.labels) for a in angles]
        for card in cards:
            card["game_pk"] = card.get("game_pk") or _int(game.get("game_id"))
            card["model_epoch"] = MODEL_EPOCH        # stamps the feed row + ledger
        # The shared trust stack — identical order to MLB's.
        from bet_priority import score_bet_types, stamp_predictability
        from props_core.angle_grade import stamp_grades
        from props_core.odds_display import stamp_display
        from props_core.pickem_grade import stamp_pickem
        stamp_predictability(cards, ctx.get("bet_priority"))
        stamp_grades(cards, ctx.get(f"{self.league.key}_side_track"))
        stamp_display(cards, self.labels.angle_call_label)
        stamp_pickem(cards, ctx.get(f"{self.league.key}_side_track"),
                     self.labels.angle_call_label)
        # Steam gate: if the market moved AGAINST a side since our earlier
        # publish (the line_move signal, now acted on), the card loses top
        # billing — grade capped to solid, pick'em to good, reason stamped.
        from props_core.steam import apply_steam_gate
        apply_steam_gate(cards, self._prior_market_probs(game),
                         threshold=float(cfg_get(
                             self.config,
                             f"{self.league.key}_steam_threshold", 0.03)))
        # Firm-or-drop: past the deadline (injury report final, lines up), an
        # angle a market line never priced is not a real angle — withhold it
        # (invalidating any already-published early read) rather than leave a
        # "line firming up" card null-priced in front of a buyer at tip.
        from props_core.firm_deadline import firm_or_drop
        keep, drop = firm_or_drop(
            cards, deadline_passed=self._firm_deadline_passed(game, now))
        self._withhold(game, drop)
        # Record ONLY the firmed final calls to the ledger — those are the ones
        # that carry a real price and will settle/grade. An early read isn't
        # graded until a line matures it to final.
        from niches.basketball.staging import FINAL
        staged = stage_cards(keep, final=self._is_final_publish(game, now))
        final_cards = [c for c, stage, _ in staged if stage == FINAL]
        if final_cards:
            self._record_theses(final_cards)
        from output_feed.publisher import publish_game_angles
        n = publish_game_angles(
            self.memory, {"home_team": game.get("home_team"),
                          "away_team": game.get("away_team"),
                          "game_datetime": game.get("game_datetime")},
            keep, final=self._is_final_publish(game, now),
            sport=self.league.key, stage_fn=stage_cards)
        log.info("%s: published %d angle(s) for %s (%d firmed, %d withheld)",
                 self.name, n, game.get("game_id"), len(final_cards), len(drop))
        return {"theses_status": "ready", "theses": keep}

    def _prior_market_probs(self, game: dict) -> dict:
        """{(player, market_type): market event prob at the EARLIER publish}
        from this game's already-published rows — what the steam gate compares
        today's price against. Empty on a first publish (no steam to read)."""
        repo = getattr(self.memory, "output_feed", None) if self.memory else None
        if repo is None:
            return {}
        pk = _int(game.get("game_id") or game.get("game_pk"))
        try:
            return {(r.get("player"), r.get("market_type")): r.get("market_prob")
                    for r in repo.angles_for_game(pk)
                    if r.get("market_prob") is not None
                    and not r.get("invalidated")}
        except Exception:  # noqa: BLE001 — no read → no steam signal
            return {}

    def _build_ctx(self, data, games: list) -> dict:
        """The per-scan bundle every game's build shares — env, injuries,
        consensus, learned shifts, the side track. Each part best-effort."""
        key = self.league.key
        ctx: dict = {"data": data, "labels": self.labels, "memory": self.memory,
                     "sport": key,
                     # Quality-control knobs (tunable, no code change): the model
                     # edge a player's best lean must clear to publish, and a
                     # soft per-game cap — trims one-lean-per-warm-body filler.
                     "publish_min_edge": cfg_get(
                         self.config, f"{key}_publish_min_edge", 0.035),
                     "max_angles_per_game": cfg_get(
                         self.config, f"{key}_max_angles_per_game", 30)}
        dated = self._recent_slates(data)
        finals = [g for _, gs in dated for g in gs
                  if str(g.get("status") or "") in _FINAL_STATUSES]
        try:
            from niches.basketball.pace_defense import team_env
            ctx["env"] = team_env(finals)
        except Exception:  # noqa: BLE001
            log.exception("%s: env build failed", self.name)
            ctx["env"] = {}
        # The per-stat opponent environment (official opponent tables → ESPN
        # box-total fallback → DvP refinement) plus the team/player reads the
        # usage shift consumes. Each degrades to empty → neutral factors.
        try:
            from niches.basketball.league_stats import LeagueStats
            stats = LeagueStats(self.league, self.memory)
            ctx["stat_env"] = stats.stat_env(data, finals)
            ctx["team_base"] = stats.team_base()
            ctx["player_usage"] = stats.player_usage()
        except Exception:  # noqa: BLE001
            log.exception("%s: stat env build failed", self.name)
            ctx["stat_env"], ctx["team_base"], ctx["player_usage"] = {}, {}, {}
        # Schedule context (rest/B2B/road) + each team's recent game ids (the
        # returning-player detector) — both straight from the slates above.
        try:
            from core.slate_window import slate_day
            from niches.basketball.schedule_context import team_schedule
            ctx["schedule_book"] = team_schedule(dated)
            ctx["today_iso"] = slate_day(time.time())
            ctx["recent_games_by_team"] = _recent_games_by_team(finals)
        except Exception:  # noqa: BLE001
            log.exception("%s: schedule context failed", self.name)
            ctx["schedule_book"], ctx["recent_games_by_team"] = {}, {}
        # The learned minutes correction (bounded, sample-gated): the settled
        # projected-vs-actual record feeding back into the next projection.
        try:
            from niches.basketball.minutes_accountability import (
                TRACK_KEY, minutes_report)
            track = self.memory.system.get_system_state(
                TRACK_KEY.format(sport=key)) if self.memory else None
            ctx["minutes_correction"] = minutes_report(track)["correction"]
        except Exception:  # noqa: BLE001
            ctx["minutes_correction"] = 0.0
        # The featured odds board (already fetched/cached by the source) — the
        # game-script read: expected margin + tonight's total.
        try:
            norm = (self.normalizers or {}).get(self.league.odds_source)
            board = norm.get_consensus_board() if norm else None
            board_games = list(getattr(board, "games", []) or [])
            from niches.basketball.game_script import league_average_total
            ctx["odds_board_games"] = board_games
            ctx["league_avg_total"] = league_average_total(board_games)
        except Exception:  # noqa: BLE001
            log.exception("%s: odds board read failed", self.name)
            ctx["odds_board_games"], ctx["league_avg_total"] = [], None
        try:
            inj: dict = {}
            team_ids = {t for g in games
                        for t in (_int(g.get("home_team_id")),
                                  _int(g.get("away_team_id"))) if t}
            for tid in team_ids:
                inj[tid] = data.team_injuries(tid)
            ctx["injuries_by_team"] = inj
        except Exception:  # noqa: BLE001
            ctx["injuries_by_team"] = {}
        ctx[f"{key}_prop_consensus"] = self._prop_consensus()
        # Every learning read below is scoped to the CURRENT model epoch: the
        # engine only ever corrects itself against outcomes IT produced, never
        # a predecessor's (see niches/basketball/epoch.py for the bump rule).
        from niches.basketball.epoch import MODEL_EPOCH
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
        # The attribution feedback dial: when the sport's flag is ON, the
        # nightly report's dampeners ride into the build so proven-unreliable
        # factors claim less. Default OFF — the report earns trust first.
        try:
            if bool(cfg_get(self.config,
                            f"{key}_attribution_feedback_enabled", False)):
                rep = self.memory.system.get_system_state(
                    f"{key}_attribution") or {}
                ctx["attribution_dampeners"] = dict(
                    rep.get("dampeners") or {})
        except Exception:  # noqa: BLE001
            log.exception("%s: attribution dampener read failed", self.name)
        # The data-confidence dial: when ON, the nightly data audit's layer
        # verdicts ride into the build so pricing WITHOUT a proven
        # load-bearing layer costs bounded confidence. Default OFF.
        try:
            if bool(cfg_get(self.config,
                            f"{key}_data_confidence_enabled", False)):
                rep = self.memory.system.get_system_state(
                    f"{key}_data_audit") or {}
                ctx["data_audit_layers"] = list(rep.get("layers") or [])
        except Exception:  # noqa: BLE001
            log.exception("%s: data audit read failed", self.name)
        try:
            from bet_priority import score_bet_types
            ctx["bet_priority"] = score_bet_types(
                roi_rows=repo.type_roi(epoch=MODEL_EPOCH) if repo else None,
                calibration_rows=repo.type_calibration(epoch=MODEL_EPOCH)
                if repo else None,
                structural=structural_profiles(self.league))
        except Exception:  # noqa: BLE001
            ctx["bet_priority"] = {}
        return ctx

    def _recent_slates(self, data) -> list[tuple[str, list]]:
        """The last two weeks of slates as ``(date_iso, games)`` pairs, newest
        first, cached for the env TTL — the one sweep the scoring env, the
        per-stat env fallback, the schedule book, and the returning-player
        detector all read (the scoreboard fetches are source-cached under it)."""
        ttl = float(cfg_get(self.config, f"{self.league.key}_env_cache_seconds",
                            1800.0))
        now = time.time()
        if self._env_cache and now - self._env_cache[0] < ttl:
            return self._env_cache[1]
        import datetime
        dated: list[tuple[str, list]] = []
        for back in range(1, 15):
            day = datetime.date.today() - datetime.timedelta(days=back)
            games = data.slate(day.strftime("%Y%m%d"))
            dated.append((day.isoformat(), list(games or [])))
        self._env_cache = (now, dated)
        return dated

    def _prop_consensus(self):
        """The league's player-prop consensus over its OWN odds instance, or
        None when the odds source isn't wired (angles stay directional leans,
        exactly like MLB without a key)."""
        if not cfg_get(self.config, "the_odds_api_event_odds_enabled", False):
            return None
        norm = (self.normalizers or {}).get(self.league.odds_source)
        if norm is None:
            return None
        from niches.mlb.prop_consensus import MLBPropConsensus
        keys = self.labels.odds_api_keys()
        return MLBPropConsensus(
            norm,
            max_games=int(cfg_get(self.config,
                                  f"{self.league.key}_odds_max_games", 20)),
            markets=sorted(set(keys.values())),
            window_hours=cfg_get(self.config,
                                 f"{self.league.key}_odds_window_hours", 12.0),
            market_keys=keys)

    def _is_final_publish(self, game: dict, now: float) -> bool:
        """Final (availability-confirmed) once tip is inside the lead window;
        preliminary before that. An unparseable tip time publishes final —
        never hold an angle hostage to a bad timestamp."""
        lead_min = float(cfg_get(self.config,
                                 f"{self.league.key}_final_lead_minutes", 75))
        tip = _epoch(game.get("game_datetime"))
        return tip is None or (tip - now) <= lead_min * 60.0

    def _firm_deadline_passed(self, game: dict, now: float) -> bool:
        """Whether the firm-up cutoff has passed for this game — the set window
        before tip (injury report final, book's lines up) after which an angle
        no market line ever priced is withheld. The SAME cutoff the store-driven
        sweep enforces, so the publish path and the sweep never disagree. An
        unparseable tip never forces a drop (fail open on a bad timestamp)."""
        from props_core.firm_up import FIRM_CUTOFF_MINUTES, cutoff_passed
        mins = float(cfg_get(self.config,
                             f"{self.league.key}_firm_cutoff_minutes",
                             FIRM_CUTOFF_MINUTES))
        return cutoff_passed(_epoch(game.get("game_datetime")), now, mins)

    def _withhold(self, game: dict, drop_cards: list) -> None:
        """Pull the dropped early reads: invalidate any already-published,
        not-yet-final row for a card the deadline withheld, so a buyer who saw
        the early read is told honestly instead of left holding a null-priced
        'line firming up' call at tip. Best-effort; a never-published drop simply
        isn't published (it's absent from ``keep``)."""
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
        except Exception:  # noqa: BLE001 — withholding is best-effort
            log.exception("%s: withhold failed for %s", self.name, pk)

    def _invalidate_game(self, game: dict, reason: str) -> int:
        """Invalidate EVERY still-live published angle for a game (a
        postponement / cancellation) — a whole-game version of ``_withhold``,
        so a buyer who unlocked any of them is told honestly and the site stops
        selling a game that won't be played. Best-effort; returns rows flipped."""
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
        except Exception:  # noqa: BLE001 — invalidation is best-effort
            log.exception("%s: postponed invalidation failed for %s",
                          self.name, pk)
            return 0

    def _mark_postponed(self, game: dict, now: float) -> dict:
        """Board entry for a game that isn't happening as scheduled: pull any
        angles already sold for it, then stamp the entry with a human reason
        (from ESPN's status detail, when it's more than the bare status word)
        and a *stable* first-seen timestamp — so the site can show "postponed
        at 7:14 PM" without the time jittering every scan. Metadata lives here,
        beside the state decision; the invalidation reason is unchanged."""
        self._invalidate_game(game, _POSTPONED_REASON)
        return {"theses_status": "postponed",
                "postponed_reason": self._postponed_reason(game),
                "postponed_at": self._postponed_at(game, now)}

    @staticmethod
    def _postponed_reason(game: dict) -> str | None:
        """A short human phrase from ESPN's status detail, or None when all it
        carries is the bare state word (``postponed`` / ``canceled`` / …) — the
        site falls back to its own copy in that case rather than echoing a word
        it already knows from ``state``."""
        detail = str(game.get("status_detail") or "").strip()
        if not detail:
            return None
        bare = {"postponed", "canceled", "cancelled", "suspended", "ppd"}
        return None if detail.lower() in bare else detail

    def _postponed_at(self, game: dict, now: float) -> str | None:
        """First moment we saw this game as not-as-scheduled, ISO-8601 UTC, held
        stable across scans in ``{key}_postponed_seen`` (a ``{game_pk: iso}``
        map) so the displayed time doesn't move every cycle."""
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
        except Exception:  # noqa: BLE001 — timestamp is decoration
            log.exception("%s: postponed_at stamp failed for %s", self.name, pk)
            return None

    def _record_theses(self, cards: list[dict]) -> None:
        repo = getattr(self.memory, f"{self.league.key}_thesis", None)
        if repo is None:
            return
        from core.timefmt import now_utc, to_central
        from niches.basketball.epoch import MODEL_EPOCH
        date_ct = to_central(now_utc()).date().isoformat()
        for card in cards:
            try:
                repo.record({**card, "date_ct": date_ct,
                             "model_epoch": MODEL_EPOCH})
            except Exception:  # noqa: BLE001 — one row ≠ lose the batch
                log.exception("%s: thesis record failed", self.name)

    def _publish_board(self, board_games: list, now: float,
                       slate_error: str | None = None) -> None:
        key = self.league.key
        # ``slate_status`` separates "we looked and there are no games" from
        # "we could not look" — the site must never render a source failure as
        # a calm empty slate.
        board = {"as_of": now, "games": board_games,
                 "slate_status": "source_error" if slate_error else "ok",
                 "slate_error": slate_error}
        try:
            from niches.basketball.epoch import MODEL_EPOCH
            self.memory.system.set_system_state(f"{key}_live_board", board)
            self.memory.system.set_system_state(f"{key}_angle_metrics", {
                "as_of": now, "scanned_games": len(board_games)})
            # The sport's current model epoch — the sport-agnostic reader reads
            # this to scope the track record + label the feed (None for MLB).
            self.memory.system.set_system_state(f"{key}_model_epoch",
                                                MODEL_EPOCH)
        except Exception:  # noqa: BLE001
            log.exception("%s: board publish failed", self.name)
        try:
            from output_feed.publisher import publish_feed_snapshot
            publish_feed_snapshot(
                self.memory, board=board,
                scan_interval_seconds=cfg_get(self.config,
                                              "scan_interval_seconds", None),
                sport=key)
        except Exception:  # noqa: BLE001
            log.exception("%s: feed snapshot failed", self.name)

    # --------------------------------------------------------- settlement
    def settle_due_theses(self, now: float) -> int:
        """Settle pending angles for FINAL games from the box score, publish
        their receipts, and (once daily) grade yesterday vs the close."""
        repo = getattr(self.memory, f"{self.league.key}_thesis", None) \
            if self.memory else None
        data = self._data()
        if repo is None or data is None:
            return 0
        settled = 0
        try:
            for pk in repo.pending_game_pks()[:25]:
                settled += self._settle_game(repo, data, pk)
        except Exception:  # noqa: BLE001 — settlement is best-effort
            log.exception("%s: settlement failed", self.name)
        self._publish_receipts()
        self._grade_clv_once_daily()
        self._run_attribution_once_daily()
        if settled:
            log.info("%s: settled %d angle(s)", self.name, settled)
        return settled

    def _run_attribution_once_daily(self) -> None:
        """Once a day: grade every evidence factor on the sport's settled
        record (the attribution loop) — report + dampeners into
        ``{key}_attribution`` for the feed and the feedback dial — and every
        DATA LAYER on its measured contribution (the data audit) into
        ``{key}_data_audit`` for the autopsy, probe, and data dial."""
        from niches.basketball.epoch import MODEL_EPOCH
        from props_core.attribution_cycle import run_attribution_cycle
        from props_core.data_audit_cycle import run_data_audit_cycle
        run_attribution_cycle(self.memory, sport=self.league.key,
                              epoch=MODEL_EPOCH)
        run_data_audit_cycle(self.memory, sport=self.league.key,
                             epoch=MODEL_EPOCH)

    def _settle_game(self, repo, data, game_pk) -> int:
        if str(data.game_status(game_pk)) not in _FINAL_STATUSES:
            return 0
        lines = data.box_player_lines(game_pk)
        by_id = {ln["player_id"]: ln for ln in lines if ln.get("player_id")}
        by_name = {_name_key(ln.get("player")): ln for ln in lines}
        from props_core.outcomes import thesis_won
        n = 0
        minute_pairs: list[tuple] = []
        for row in repo.pending_for_game(game_pk):
            line = by_id.get(row.get("player_id")) \
                or by_name.get(_name_key(row.get("player")))
            if line is None:
                continue                    # not in the box yet — stay pending
            actual = self.labels.actual_value(row.get("market_type"), line)
            won = thesis_won(row.get("side"), row.get("line"),
                             row.get("threshold_mode"), actual)
            if won is None:
                continue
            try:
                repo.settle(row["id"], won, actual)
                n += 1
            except Exception:  # noqa: BLE001
                log.exception("%s: settle persist failed id=%s", self.name,
                              row.get("id"))
            pair = _minutes_pair(row, line)
            if pair is not None:
                minute_pairs.append(pair)
        self._track_minutes(minute_pairs)
        return n

    def _track_minutes(self, pairs: list) -> None:
        """Persist settled (projected, actual) minutes pairs and the rolling
        accuracy report — the upstream driver, now graded like the stats it
        drives. The next scan's projections apply the learned correction."""
        if not pairs or self.memory is None:
            return
        from niches.basketball.minutes_accountability import (TRACK_KEY,
                                                              minutes_report,
                                                              record_pair)
        key = TRACK_KEY.format(sport=self.league.key)
        try:
            track = self.memory.system.get_system_state(key) or []
            for projected, actual in pairs:
                track = record_pair(track, projected, actual)
            self.memory.system.set_system_state(key, track)
            self.memory.system.set_system_state(
                f"{self.league.key}_minutes_accuracy", minutes_report(track))
        except Exception:  # noqa: BLE001 — accountability is best-effort
            log.exception("%s: minutes track failed", self.name)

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
                n = publish_results(self.memory, receipts,
                                    sport=self.league.key)
                log.info("%s: published %d receipt(s)", self.name, n)
        except Exception:  # noqa: BLE001 — receipts are best-effort
            log.exception("%s: publish receipts failed", self.name)

    def _grade_clv_once_daily(self) -> None:
        key = self.league.key
        norm = (self.normalizers or {}).get(self.league.odds_source)
        if norm is None or self.memory is None:
            return
        try:
            from core.timefmt import now_utc, to_central
            import datetime
            yesterday = (to_central(now_utc()).date()
                         - datetime.timedelta(days=1)).isoformat()
            state_key = f"{key}_clv_graded_date"
            if self.memory.system.get_system_state(state_key) == yesterday:
                return
            from niches.mlb.clv import grade_closing_lines
            grade_closing_lines(
                self.memory, norm, yesterday, sport=key,
                market_keys=self.labels.odds_api_keys(),
                daily_credit_cap=int(cfg_get(
                    self.config, f"{key}_clv_daily_credit_cap", 250)))
            self.memory.system.set_system_state(state_key, yesterday)
        except Exception:  # noqa: BLE001 — CLV is decoration on the ledger
            log.exception("%s: clv grading failed", self.name)

    # ------------------------------------------------------------ helpers
    def _data(self) -> Optional[BasketballData]:
        src = get_source("espn_api")
        if src is None:
            return None
        return BasketballData(src, self.league)

    def data_freshness(self) -> float:
        return time.time()


class WNBANiche(BasketballNiche):
    """The WNBA — the registry entry (league pinned)."""

    def __init__(self, config) -> None:
        super().__init__(config, league=WNBA)


def _epoch(value):
    if not value:
        return None
    import datetime
    try:
        return datetime.datetime.fromisoformat(
            str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def _minutes_pair(row: dict, box_line: dict) -> tuple | None:
    """The (projected, actual) minutes pair one settled angle yields — the
    projection read off the row's recorded evidence, the actual off the box.
    None when either side is absent (a DNP grades the angle, not the model)."""
    import json
    try:
        ev = json.loads(row.get("evidence_json") or "{}")
    except (TypeError, ValueError):
        return None
    # Grade the minutes the model ACTUALLY USED (post-correction, post-blowout)
    # so the learned correction converges instead of freezing at the raw bias.
    projected = ev.get("projected_minutes") or ev.get("base_minutes")
    actual = box_line.get("min")
    if projected is None or actual is None:
        return None
    try:
        if float(actual) <= 0.0:
            return None
    except (TypeError, ValueError):
        return None
    return (projected, actual)


def _recent_games_by_team(finals: list) -> dict:
    """{normalized team name: [game_ids, newest first]} over recent finals —
    what the returning-player detector compares a player's log against."""
    from niches.basketball.stat_env import norm_team
    dated: list[tuple[str, str, str]] = []
    for g in finals or []:
        gid = g.get("game_id")
        if not gid:
            continue
        when = str(g.get("game_datetime") or "")
        for side in ("home_team", "away_team"):
            name = norm_team(g.get(side))
            if name:
                dated.append((name, when, str(gid)))
    dated.sort(key=lambda t: t[1], reverse=True)
    out: dict = {}
    for name, _, gid in dated:
        out.setdefault(name, []).append(gid)
    return out


def _name_key(name) -> str:
    return " ".join(str(name or "").lower().split())


def _int(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None
