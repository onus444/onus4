"""RotoWire WNBA opponent averages — defense-vs-position, scraped politely.

Single responsibility: fetch rotowire.com's public WNBA opponent-averages page
(what each team ALLOWS per game, split by the position of the player facing
them) and flatten it into rows the positional-matchup factor can read. This is
the classic props input the environment model can't derive from scores alone:
"Team X concedes the most points to guards".

No key, no login — one public page, cached 6 hours (it updates once a day).
The page is parsed defensively two ways (RotoWire ships its tables both as
inline JSON for its JS grid and as plain HTML): a layout change degrades to no
records, never a crash, and the consuming factor stays neutral (1.0).
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

from config import cfg_get
from data_sources.base import DataSource, SourceHealth

log = logging.getLogger(__name__)

_URL = "https://www.rotowire.com/wnba/opp-avg.php"

# The stat columns we care about, by the header aliases RotoWire uses.
_STAT_ALIASES = {
    "pts": ("pts", "points"),
    "reb": ("reb", "rebounds", "trb"),
    "ast": ("ast", "assists"),
    "fg3m": ("3pm", "fg3m", "threes", "3ptm"),
}
_POS_KEYS = ("G", "F", "C")


class RotoWireWNBASource(DataSource):
    name = "rotowire_wnba"
    description = (
        "RotoWire WNBA opponent averages (public page, no key): what each team "
        "allows per game by opposing position (G/F/C). Rows: {team, position, "
        "pts, reb, ast, fg3m}. Cached 6h; [] on any layout change."
    )
    min_request_interval = 5.0
    cache_ttl = 21600.0                       # 6 h

    def __init__(self, config=None) -> None:
        super().__init__()
        self.config = config
        self._timeout = float(cfg_get(config, "rotowire_timeout_seconds", 10.0))

    def fetch(self, query: dict) -> Any:
        try:
            # A full browser UA — the site 403s bot-ish agents.
            resp = self._session.get(
                _URL, timeout=self._timeout,
                headers={"User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 "
                    "Safari/537.36"),
                    "Accept": ("text/html,application/xhtml+xml,"
                               "application/xml;q=0.9,*/*;q=0.8"),
                    "Accept-Language": "en-US,en;q=0.9"})
            resp.raise_for_status()
            return {"html": resp.text, "status": resp.status_code}
        except Exception as exc:  # noqa: BLE001 — a dead page ≠ a crash
            log.info("rotowire_wnba: fetch failed: %s", str(exc)[:120])
            return {"html": "", "status": None}

    def normalize(self, raw: Any) -> list[dict]:
        html = (raw or {}).get("html") or ""
        if not html:
            return []
        try:
            rows = _parse_inline_json(html) or _parse_html_table(html)
        except Exception as exc:  # noqa: BLE001 — layout drift → no records
            log.info("rotowire_wnba: parse failed: %s", exc)
            return []
        now = time.time()
        for r in rows:
            r["source"] = self.name
            r["record_type"] = "dvp"
            r["fetched_at"] = now
        return rows

    def health_check(self) -> SourceHealth:
        start = time.time()
        try:
            rows = self.get({})
            ms = (time.time() - start) * 1000
            if rows:
                return SourceHealth(self.name, True, ms,
                                    detail=f"{len(rows)} dvp rows",
                                    last_success_at=time.time())
            return SourceHealth(self.name, False, ms,
                                detail="page parsed to 0 rows (layout change?)"
                                       " — positional factor stays neutral")
        except Exception as exc:  # noqa: BLE001
            return SourceHealth(self.name, False,
                                (time.time() - start) * 1000,
                                detail=str(exc)[:200])

    def health_query(self) -> dict:
        return {}


# ------------------------------------------------------------------- parsers
def _parse_inline_json(html: str) -> list[dict]:
    """RotoWire grids embed their data as an inline JSON array (``data: [...]``
    / ``var data = [...]``). Find any array whose objects carry a team and a
    position, and lift the stat columns."""
    out: list[dict] = []
    for m in re.finditer(r"(?:data\s*[:=]\s*)(\[\s*\{.*?\}\s*\])", html,
                         re.DOTALL):
        try:
            arr = json.loads(m.group(1))
        except (ValueError, TypeError):
            continue
        for obj in arr if isinstance(arr, list) else []:
            if not isinstance(obj, dict):
                continue
            row = _row_from_mapping({str(k).lower(): v for k, v in obj.items()})
            if row:
                out.append(row)
        if out:
            break
    return out


def _parse_html_table(html: str) -> list[dict]:
    """Plain-HTML fallback: read every <tr>, using the header row to place the
    team/position/stat columns."""
    rows_html = re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.DOTALL)
    if not rows_html:
        return []
    header: list[str] = []
    out: list[dict] = []
    for tr in rows_html:
        cells = [re.sub(r"<[^>]+>", "", c).strip()
                 for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr,
                                     re.DOTALL)]
        if not cells:
            continue
        lowered = [c.lower() for c in cells]
        if not header and ("team" in lowered
                           or any("pos" in c for c in lowered)):
            header = lowered
            continue
        if header and len(cells) >= len(header) - 1:
            row = _row_from_mapping(dict(zip(header, cells)))
            if row:
                out.append(row)
    return out


def _row_from_mapping(m: dict) -> dict | None:
    """One dvp record from a header→value mapping, or None when it doesn't
    carry a recognizable team + position + at least one stat."""
    team = str(m.get("team") or m.get("team_name") or m.get("opponent")
               or "").strip()
    pos = str(m.get("pos") or m.get("position") or "").strip().upper()[:1]
    if not team or pos not in _POS_KEYS:
        return None
    row: dict = {"team": team, "position": pos}
    got_stat = False
    for stat, aliases in _STAT_ALIASES.items():
        for a in aliases:
            if a in m and str(m[a]).strip() != "":
                try:
                    row[stat] = float(m[a])
                    got_stat = True
                except (TypeError, ValueError):
                    pass
                break
    return row if got_stat else None
