"""MLB player knowledge — the niche's read-through cache over the persistent
``mlb_players`` store and the live MLB Stats API.

Single responsibility: answer "what is this starter's FIP/ERA, and what is their
MLB player id?" using durable knowledge FIRST, the network only when needed, and
writing back whatever it learns so the next call is instant. This is what makes
the system *accumulate* player knowledge instead of re-resolving (and frequently
missing) every starter from scratch each cycle.

Resolution order for a starter:
  1. Identity: a stamped ``mlb_id`` wins; else the store's cached id for the
     normalized name; else ``MLBStatsAPISource.get_player_id(name)`` (persisted).
  2. Stats: the store's cached FIP/ERA when still fresh; else the official,
     id-keyed component-FIP from the Stats API (persisted).

Holds no prediction math and no other niche's concepts — it speaks player names,
ids, and FIP/ERA only.
"""

from __future__ import annotations

import logging
import time

from niches.mlb.player_names import normalize_player_name

log = logging.getLogger(__name__)

# How long a cached FIP/ERA read stays fresh. Pitcher season lines move slowly
# within a season; a day keeps us off the network without going stale.
DEFAULT_STATS_TTL_SECONDS = 86400.0


class MLBPlayerKnowledge:
    def __init__(self, repo, mlb_api, stats_ttl_seconds: float =
                 DEFAULT_STATS_TTL_SECONDS) -> None:
        self._repo = repo
        self._api = mlb_api
        self._ttl = stats_ttl_seconds

    # ------------------------------------------------------------------
    def resolve_id(self, name: str, mlb_id=None, team_id=None, position="P"):
        """The player's MLB id: the stamped id if given, else the store's cached
        id for the name, else a live ``get_player_id`` lookup (persisted). None
        when unresolvable. Always records the identity it learns so the crosswalk
        sharpens over time. ``position`` defaults to 'P' for the pitcher path;
        the batter path passes None so a hitter isn't mislabeled a pitcher."""
        name_key = normalize_player_name(name)
        if mlb_id:
            if name_key:
                self._repo.upsert_identity(name_key, display_name=name,
                                           mlb_id=int(mlb_id), team_id=team_id,
                                           position=position)
            return int(mlb_id)
        if not name_key:
            return None
        stored = self._repo.get_by_name(name_key)
        if stored and stored.get("mlb_id"):
            return int(stored["mlb_id"])
        looked_up = None
        if self._api is not None and hasattr(self._api, "get_player_id"):
            try:
                looked_up = self._api.get_player_id(name)
            except Exception as exc:  # noqa: BLE001 — a lookup miss is not fatal
                log.info("mlb_player_knowledge: get_player_id(%r) failed: %s",
                         name, exc)
                looked_up = None
        if looked_up:
            self._repo.upsert_identity(name_key, display_name=name,
                                       mlb_id=int(looked_up), team_id=team_id,
                                       position=position)
            return int(looked_up)
        # Remember the name even without an id, so the team/identity accrues.
        self._repo.upsert_identity(name_key, display_name=name, team_id=team_id,
                                   position=position)
        return None

    def pitcher_fip_era(self, name, mlb_id=None, team_id=None, season=None):
        """``(fip, era, resolved_id)`` for a starter. Reads cached stats first
        (when fresh), then the official id-keyed component-FIP, persisting any
        fresh read. ``(None, None, resolved_id)`` when no stats resolve — the
        caller then falls back to its other sources (FanGraphs by name)."""
        resolved_id = self.resolve_id(name, mlb_id, team_id)
        name_key = normalize_player_name(name)

        cached = self._repo.get_by_name(name_key) if name_key else None
        if cached and self._fresh(cached.get("stats_updated_at")) and (
                cached.get("fip") is not None or cached.get("era") is not None):
            return cached.get("fip"), cached.get("era"), resolved_id

        if resolved_id is None or self._api is None:
            return None, None, resolved_id
        try:
            raw = self._api.get_pitcher_season_stats(resolved_id, season)
        except Exception as exc:  # noqa: BLE001 — degrade to no cached stats
            log.info("mlb_player_knowledge: pitcher stats for id=%s failed: %s",
                     resolved_id, exc)
            raw = None
        if not isinstance(raw, dict) or not raw:
            return None, None, resolved_id
        fip = raw.get("FIP")
        era = raw.get("ERA")
        if name_key and (fip is not None or era is not None):
            self._repo.upsert_stats(name_key, fip, era,
                                    raw.get("season") or season,
                                    mlb_id=resolved_id)
        return fip, era, resolved_id

    def pitcher_strikeout_profile(self, name, mlb_id=None, team_id=None,
                                  season=None):
        """``(k_per_9, ip_per_start, resolved_id)`` for a starter — the inputs the
        strikeout prop model turns into an expected-K Poisson mean. K/9 is the
        rate; ip_per_start (season IP / games started, when available) is the
        workload. ``(None, None, resolved_id)`` when the line can't be resolved,
        so the model abstains rather than guess. Reads the live id-keyed season
        stats (source-cached ~1h); no new persistence — these derive from the
        same pitcher line ``pitcher_fip_era`` already reads."""
        resolved_id = self.resolve_id(name, mlb_id, team_id)
        if resolved_id is None or self._api is None:
            return None, None, resolved_id
        try:
            raw = self._api.get_pitcher_season_stats(resolved_id, season)
        except Exception as exc:  # noqa: BLE001 — degrade to no profile
            log.info("mlb_player_knowledge: pitcher K profile id=%s failed: %s",
                     resolved_id, exc)
            raw = None
        if not isinstance(raw, dict) or not raw:
            return None, None, resolved_id
        k9 = raw.get("K9")
        ip = raw.get("IP")
        gs = raw.get("games_started")
        ip_per_start = None
        try:
            if ip is not None and gs:
                ip_per_start = float(ip) / float(gs)
                # A mixed relief/start season contaminates IP÷GS: the numerator
                # holds ALL innings (relief included) while the denominator only
                # counts starts — a reliever-turned-starter reads as a 7+ IP
                # workhorse. Trust the quotient only when starting is clearly
                # the pitcher's role; otherwise report no workload and let the
                # model use its honest league default.
                games = raw.get("games_pitched")
                if games and float(gs) < 0.8 * float(games):
                    ip_per_start = None
        except (TypeError, ValueError, ZeroDivisionError):
            ip_per_start = None
        return k9, ip_per_start, resolved_id

    def pitcher_form(self, name, mlb_id=None, team_id=None, season=None) -> dict:
        """A starter's full season form in ONE id-keyed fetch:
        ``{player_id, k9, hr9, ip_per_start, fip, era}`` (any value None when the
        line doesn't carry it). This is the per-game substrate the game_book and
        thesis generator consume — resolving every starter once, up front, rather
        than each prop re-fetching the same line. Degrades to all-None (with the
        resolved id when known) rather than raising."""
        resolved_id = self.resolve_id(name, mlb_id, team_id)
        form = {"player_id": resolved_id, "k9": None, "hr9": None,
                "ip_per_start": None, "fip": None, "era": None}
        if resolved_id is None or self._api is None:
            return form
        try:
            raw = self._api.get_pitcher_season_stats(resolved_id, season)
        except Exception as exc:  # noqa: BLE001 — degrade to no form
            log.info("mlb_player_knowledge: pitcher form id=%s failed: %s",
                     resolved_id, exc)
            return form
        if not isinstance(raw, dict) or not raw:
            return form
        ip, gs = raw.get("IP"), raw.get("games_started")
        try:
            if ip is not None and gs:
                form["ip_per_start"] = float(ip) / float(gs)
        except (TypeError, ValueError, ZeroDivisionError):
            pass
        form.update(k9=raw.get("K9"), hr9=raw.get("HR9"),
                    fip=raw.get("FIP"), era=raw.get("ERA"))
        return form

    def batter_rates(self, name, mlb_id=None, team_id=None, season=None):
        """``(hr_rate, hit_rate, resolved_id)`` for a hitter, where the rates are
        per plate appearance (HR/PA and H/PA). Reads the cached batting line
        first (when fresh), then the official id-keyed season stats, persisting
        any fresh read. ``(None, None, resolved_id)`` when no usable line
        resolves — the prop model then abstains. Mirrors ``pitcher_fip_era``."""
        resolved_id = self.resolve_id(name, mlb_id, team_id, position=None)
        name_key = normalize_player_name(name)

        cached = self._repo.get_by_name(name_key) if name_key else None
        if cached and self._fresh(cached.get("bat_stats_updated_at")) \
                and cached.get("bat_pa"):
            return (_rate(cached.get("bat_hr"), cached.get("bat_pa")),
                    _rate(cached.get("bat_h"), cached.get("bat_pa")),
                    resolved_id)

        if resolved_id is None or self._api is None or not hasattr(
                self._api, "get_batter_season_stats"):
            return None, None, resolved_id
        try:
            raw = self._api.get_batter_season_stats(resolved_id, season)
        except Exception as exc:  # noqa: BLE001 — degrade to no cached stats
            log.info("mlb_player_knowledge: batter stats for id=%s failed: %s",
                     resolved_id, exc)
            raw = None
        if not isinstance(raw, dict) or not raw or not raw.get("PA"):
            return None, None, resolved_id
        if name_key:
            self._repo.upsert_batting(
                name_key, raw.get("HR"), raw.get("H"), raw.get("AB"),
                raw.get("PA"), raw.get("season") or season, mlb_id=resolved_id,
                display_name=name)
        return (_rate(raw.get("HR"), raw.get("PA")),
                _rate(raw.get("H"), raw.get("PA")), resolved_id)

    def batter_counting_profile(self, name, mlb_id=None, team_id=None,
                                season=None):
        """``(tb_per_pa, hrr_per_pa, pa, resolved_id)`` for a hitter — the
        per-plate-appearance rates the total-bases (TB) and hits+runs+RBIs
        (H+R+RBI) prop models turn into an expected count. Reads the live
        id-keyed season line (source-cached ~1h); no new persistence, mirroring
        ``pitcher_strikeout_profile`` (these derive from the same batting line
        ``batter_rates`` already reads). ``None`` rates when the line can't be
        resolved, so the model abstains rather than guess."""
        resolved_id = self.resolve_id(name, mlb_id, team_id, position=None)
        if resolved_id is None or self._api is None or not hasattr(
                self._api, "get_batter_season_stats"):
            return None, None, None, resolved_id
        try:
            raw = self._api.get_batter_season_stats(resolved_id, season)
        except Exception as exc:  # noqa: BLE001 — degrade to no profile
            log.info("mlb_player_knowledge: batter counting id=%s failed: %s",
                     resolved_id, exc)
            raw = None
        if not isinstance(raw, dict) or not raw or not raw.get("PA"):
            return None, None, None, resolved_id
        pa = raw.get("PA")
        tb_per_pa = _rate(raw.get("TB"), pa)
        h, r, rbi = raw.get("H"), raw.get("R"), raw.get("RBI")
        hrr = None
        if any(v is not None for v in (h, r, rbi)):
            hrr = (h or 0) + (r or 0) + (rbi or 0)
        hrr_per_pa = _rate(hrr, pa) if hrr is not None else None
        return tb_per_pa, hrr_per_pa, pa, resolved_id

    # ------------------------------------------------------------------
    def _fresh(self, updated_at_iso) -> bool:
        if not updated_at_iso:
            return False
        try:
            ts = time.mktime(time.strptime(str(updated_at_iso),
                                           "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
        except (ValueError, TypeError):
            return False
        return (time.time() - ts) < self._ttl


def _rate(numerator, denominator):
    """A per-PA rate, or None when either side is missing/zero — the prop models
    treat None as 'no usable batting line' and abstain."""
    try:
        num = float(numerator)
        den = float(denominator)
    except (TypeError, ValueError):
        return None
    if den <= 0:
        return None
    return num / den
