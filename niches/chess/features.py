"""Chess feature engineering: turn raw source records into model inputs."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from config import cfg_get


@dataclass
class PlayerFeatures:
    username: str
    rating: float
    rd: float                   # rating deviation (uncertainty)
    recent_score: float = 0.5   # mean result over recent games
    recent_games: int = 0
    provisional: bool = False


@dataclass
class MatchupFeatures:
    player_a: PlayerFeatures
    player_b: PlayerFeatures
    time_control: str
    data_as_of: float

    def to_dict(self) -> dict:
        return {
            "player_a": self.player_a.username,
            "rating_a": self.player_a.rating,
            "rd_a": self.player_a.rd,
            "form_a": self.player_a.recent_score,
            "player_b": self.player_b.username,
            "rating_b": self.player_b.rating,
            "rd_b": self.player_b.rd,
            "form_b": self.player_b.recent_score,
            "time_control": self.time_control,
        }


# "Carlsen vs. Nakamura", "Magnus Carlsen to beat Hikaru Nakamura?", etc.
_VS_RE = re.compile(r"(.+?)\s+(?:vs\.?|versus|to beat|defeats?)\s+(.+?)(?:\?|$|\sin\s)",
                    re.IGNORECASE)


def parse_matchup(title: str, chess_cfg) -> Optional[tuple[str, str]]:
    """Extract (username_a, username_b) from a market title using the roster.
    Returns None if we can't confidently identify BOTH players — pricing a
    market we can't parse is how you donate money to sharper traders."""
    roster: dict = cfg_get(chess_cfg, "player_roster", {})
    m = _VS_RE.search(title)
    if not m:
        return None
    a = _lookup(m.group(1), roster)
    b = _lookup(m.group(2), roster)
    if a and b and a != b:
        return a, b
    return None


def _lookup(fragment: str, roster: dict) -> Optional[str]:
    frag = fragment.strip().lower()
    for key, username in roster.items():
        if key in frag:
            return username
    return None


def extract_matchup_fragments(title: str) -> Optional[tuple[str, str]]:
    """Lenient extraction: the raw display-name fragments either side of the
    vs-pattern, with NO roster verification. Used by the niche to attempt a
    live username lookup for players not in the roster; failures there fall
    back to the market-implied prior, so junk fragments are safe."""
    m = _VS_RE.search(title)
    if not m:
        return None
    a, b = m.group(1).strip(), m.group(2).strip()
    if a and b and a.lower() != b.lower():
        return a, b
    return None


_USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")

# Market-title filler that is never part of a player's name.
_NAME_STOPWORDS = {"chess", "match", "game", "blitz", "rapid", "bullet",
                   "classical", "to", "win", "wins", "the", "a", "round"}


def candidate_usernames(fragment: str) -> list[str]:
    """Plausible site usernames for a display-name fragment: the fragment
    itself if it's already username-shaped, else the last name and the
    collapsed full name ('Magnus Carlsen' → ['Carlsen', 'MagnusCarlsen'])."""
    words = [w for w in fragment.strip().split()
             if w.lower() not in _NAME_STOPWORDS]
    if not words:
        return []
    candidates = [words[0]] if len(words) == 1 else [words[-1], "".join(words)]
    out = []
    for c in candidates:
        if _USERNAME_RE.match(c) and c.lower() not in [o.lower() for o in out]:
            out.append(c)
    return out


def infer_time_control(title: str, chess_cfg) -> str:
    t = title.lower()
    for tc in ("bullet", "blitz", "rapid", "classical"):
        if tc in t:
            return tc
    if "speed chess" in t or "titled tuesday" in t:
        return "blitz"
    return cfg_get(chess_cfg, "default_time_control", "blitz")


def build_player_features(username: str, time_control: str,
                          rating_records: list[dict],
                          game_records: list[dict],
                          min_games: int = 0) -> Optional[PlayerFeatures]:
    rating_rec = next(
        (r for r in rating_records
         if r.get("player") == username.lower()
         and r.get("time_control") == time_control
         and r.get("rating") is not None),
        None,
    )
    if rating_rec is None:
        return None
    games = [g for g in game_records
             if g.get("player") == username.lower()
             and g.get("time_control") == time_control]
    games.sort(key=lambda g: g.get("played_at", 0), reverse=True)
    recent = games[:20]
    score = (sum(g.get("result", 0.5) for g in recent) / len(recent)) if recent else 0.5
    return PlayerFeatures(
        username=username,
        rating=float(rating_rec["rating"]),
        rd=float(rating_rec.get("rd") or 60.0),
        recent_score=score,
        recent_games=len(recent),
        # Below the configured game count a rating is treated as provisional
        # even if the site doesn't flag it — confidence shrinks accordingly.
        provisional=bool(rating_rec.get("prov", False))
                    or int(rating_rec.get("games", 0) or 0) < min_games,
    )
