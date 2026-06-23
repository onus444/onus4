"""The per-game data substrate — resolved once at the delivery window.

Single responsibility: for ONE actionable game, resolve the full cast and their
season form a single time — both probable starters (id, K/9, HR/9, IP/start,
FIP, ERA) and every batter in both posted lineups (id, HR/PA, H/PA, order) plus
each team's strikeout rate and the park factor — into one structured,
JSON-serializable ``GameBook``.

Why this exists:
  * It resolves the WHOLE roster up front (every starter, every lineup batter),
    which is what fixes the cold-store / unresolved-id problem — ids were missing
    because resolution happened lazily, one Kalshi prop at a time, against a cold
    store. Resolving the cast once warms it for the whole game.
  * It is the substrate the thesis generator reasons over to find the day's
    angles across EVERY player — independent of which props Kalshi happens to
    list — so the thesis is venue-agnostic.

Holds no prop math, no Kalshi/thesis concepts, and no delivery. It only gathers
(via the existing knowledge + matchup accessors) and packages. Best-effort: any
unresolved player degrades to None rates, never a crash.
"""

from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass, field

from niches.mlb.lineup import fetch_lineup
from niches.mlb.matchup import park_factor, team_strikeout_rate
from niches.mlb.weather import weather_hr_factor
from niches.mlb.player_knowledge import MLBPlayerKnowledge
from niches.mlb.slate import game_start_epoch

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class PitcherForm:
    """One probable starter's resolved season form. Any field is None when the
    line didn't carry it (or the pitcher wasn't resolvable)."""
    name: str | None = None
    player_id: int | None = None
    k9: float | None = None
    hr9: float | None = None
    ip_per_start: float | None = None
    fip: float | None = None
    era: float | None = None

    @property
    def resolved(self) -> bool:
        return self.player_id is not None


@dataclass(frozen=True)
class BatterForm:
    """One lineup batter's resolved per-PA rates and batting-order slot."""
    name: str | None = None
    player_id: int | None = None
    order: int | None = None        # 1-9 batting-order slot, None if unposted
    hr_rate: float | None = None    # HR per plate appearance
    hit_rate: float | None = None   # H per plate appearance

    @property
    def resolved(self) -> bool:
        return self.hr_rate is not None or self.hit_rate is not None


@dataclass
class GameBook:
    """Everything the models + thesis generator need for one game, resolved once."""
    game_pk: int | None
    away_team: str | None
    home_team: str | None
    away_id: int | None
    home_id: int | None
    venue: str | None
    game_datetime: str | None
    park_factor: float | None
    away_starter: PitcherForm
    home_starter: PitcherForm
    away_team_k_pct: float | None
    home_team_k_pct: float | None
    away_batters: list[BatterForm] = field(default_factory=list)
    home_batters: list[BatterForm] = field(default_factory=list)
    lineups_confirmed: bool = False
    # Game-time weather HR multiplier (outdoor parks only; None = neutral).
    weather_hr_factor: float | None = None
    resolved_at: float = 0.0

    # ------------------------------------------------------------------
    def to_dict(self) -> dict:
        """JSON-serializable form for system_state caching / the dashboard."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "GameBook":
        d = dict(data or {})
        d["away_starter"] = PitcherForm(**(d.get("away_starter") or {}))
        d["home_starter"] = PitcherForm(**(d.get("home_starter") or {}))
        d["away_batters"] = [BatterForm(**b) for b in (d.get("away_batters") or [])]
        d["home_batters"] = [BatterForm(**b) for b in (d.get("home_batters") or [])]
        return cls(**d)

    def batters_for(self, *, is_home: bool) -> list[BatterForm]:
        return self.home_batters if is_home else self.away_batters

    def opposing_starter(self, *, batter_is_home: bool) -> PitcherForm:
        """The starter a side's batters face (the OTHER team's starter)."""
        return self.away_starter if batter_is_home else self.home_starter


# ---------------------------------------------------------------------- build
def build_game_book(game: dict, context: dict) -> GameBook:
    """Resolve ``game`` (a slate game dict) into a fully-populated GameBook.

    Best-effort throughout: a missing lineup yields empty batter lists, an
    unresolved pitcher yields an all-None PitcherForm. Never raises on a
    well-formed slate game."""
    game = game or {}
    pk = game.get("game_id") or game.get("game_pk")
    know = _knowledge(context)

    # Accept both the slate game shape (probable_pitcher_*) and the live-board
    # game shape (*_pitcher), so the book builds from whichever the caller holds.
    away_name = game.get("probable_pitcher_away") or game.get("away_pitcher")
    home_name = game.get("probable_pitcher_home") or game.get("home_pitcher")
    away_starter = _pitcher_form(know, away_name, game.get("away_id"))
    home_starter = _pitcher_form(know, home_name, game.get("home_id"))

    meta = {"venue": game.get("venue"), "home_team": game.get("home_team")}
    pf = _safe(lambda: park_factor(context, meta))
    wx = _safe(lambda: weather_hr_factor(game, context))
    away_k = _safe(lambda: team_strikeout_rate(context, game.get("away_id")))
    home_k = _safe(lambda: team_strikeout_rate(context, game.get("home_id")))

    lineup = _safe(lambda: fetch_lineup(pk, context)) or {}
    away_batters = _batters(know, lineup.get("away"), game.get("away_id"))
    home_batters = _batters(know, lineup.get("home"), game.get("home_id"))

    return GameBook(
        game_pk=int(pk) if pk is not None else None,
        away_team=game.get("away_team"), home_team=game.get("home_team"),
        away_id=game.get("away_id"), home_id=game.get("home_id"),
        venue=game.get("venue"), game_datetime=game.get("game_datetime"),
        park_factor=pf,
        away_starter=away_starter, home_starter=home_starter,
        away_team_k_pct=away_k, home_team_k_pct=home_k,
        away_batters=away_batters, home_batters=home_batters,
        lineups_confirmed=bool(lineup.get("confirmed")),
        weather_hr_factor=wx,
        resolved_at=time.time())


# ------------------------------------------------------------------ internals
def _knowledge(context) -> MLBPlayerKnowledge | None:
    memory = context.get("memory") if context else None
    repo = getattr(memory, "mlb_players", None) if memory else None
    if repo is None:
        return None
    return MLBPlayerKnowledge(repo, context.get("mlb_stats_api"))


def _pitcher_form(know, name, team_id) -> PitcherForm:
    if know is None or not name:
        return PitcherForm(name=name or None)
    form = _safe(lambda: know.pitcher_form(name, team_id=team_id)) or {}
    return PitcherForm(
        name=name, player_id=form.get("player_id"), k9=form.get("k9"),
        hr9=form.get("hr9"), ip_per_start=form.get("ip_per_start"),
        fip=form.get("fip"), era=form.get("era"))


def _batters(know, side: dict | None, team_id) -> list[BatterForm]:
    """Resolve each batter in a side's posted batting order. Empty when no
    lineup is posted yet (the thesis generator then leans on the starters)."""
    if know is None or not side:
        return []
    out: list[BatterForm] = []
    for entry in (side.get("batting_order") or []):
        name = entry.get("name")
        if not name:
            continue
        hr_rate, hit_rate, rid = (_safe(
            lambda: know.batter_rates(name, mlb_id=entry.get("player_id"),
                                      team_id=team_id)) or (None, None, None))
        out.append(BatterForm(
            name=name, player_id=rid or entry.get("player_id"),
            order=_to_int(entry.get("order")),
            hr_rate=hr_rate, hit_rate=hit_rate))
    return out


def _safe(fn):
    """Call ``fn`` and swallow any failure (degrades to None) — the substrate is
    best-effort and a single unresolved source must never crash the build."""
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001
        log.info("mlb game_book: resolution step failed: %s", exc)
        return None


def _to_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None
