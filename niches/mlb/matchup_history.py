"""Player-prop matchup history — identity translation, accumulation, and the
sample-size blend that makes the niche 'smarter the more it scans'.

Single responsibility: bridge a prop prediction/settlement and the durable
``mlb_matchup`` store. It turns a prop's identity (subject player + resolved
opponent + market type) into the normalized pair keys the repo stores under,
records a settled outcome, reads back the accumulated pair record, and blends a
model's season-rate baseline toward the empirical pair hit-rate with a
shrinkage weight that grows with the sample.

It owns NO SQL (the repo's job) and NO Poisson/rate math (each model's job) —
only the identity mapping and the one shrinkage formula every prop model shares.

A note on the blend: the empirical pair rate mixes outcomes across whatever lines
each game carried (a 5.5-K night and a 6.5-K night both count), so it is a light,
shrunk prior — never a replacement for the model. The weight stays small until a
pair has been seen many times.
"""

from __future__ import annotations

import logging
from typing import Optional

from niches.mlb.labels import PITCHER_PROP_TYPES
from niches.mlb.player_names import normalize_player_name

log = logging.getLogger(__name__)

# Shrinkage constant: with k=12, one prior game weights ~0.08, twelve games ~0.5.
# Chosen so a single matchup never overrides the model but a season of them does.
DEFAULT_SHRINK_K = 12.0


def pair_keys(market_type: str, subject_name: str, info: dict):
    """``(subject_key, opponent_key, opponent_kind)`` for a prop, or None when the
    opponent can't be identified. A pitcher-strikeout prop keys against the
    opposing TEAM (``team:<id>``); a batter prop keys against the opposing
    STARTER (normalized name). ``info`` may be a model's features or the market
    metadata — both carry the opponent identity the model stamps at predict time.
    """
    subject_key = normalize_player_name(subject_name or "")
    if not subject_key:
        return None
    if market_type in PITCHER_PROP_TYPES:
        team_id = info.get("opponent_team_id") or info.get("opp_team_id")
        try:
            team_id = int(team_id) if team_id is not None else None
        except (TypeError, ValueError):
            team_id = None
        if not team_id:
            return None
        return subject_key, f"team:{team_id}", "team"
    opp_name = (info.get("opposing_pitcher_name")
                or info.get("probable_pitcher_opponent"))
    opp_key = normalize_player_name(opp_name or "")
    if not opp_key:
        return None
    return subject_key, opp_key, "pitcher"


def read_pair(memory, market_type: str, subject_name: str,
              info: dict) -> Optional[dict]:
    """The accumulated pair record for a prop, or None. Never raises."""
    repo = getattr(memory, "mlb_matchup", None) if memory else None
    if repo is None:
        return None
    keys = pair_keys(market_type, subject_name, info)
    if keys is None:
        return None
    try:
        return repo.get_pair(keys[0], keys[1], keys[2], market_type)
    except Exception as exc:  # noqa: BLE001 — history is best-effort
        log.info("mlb matchup_history: read failed for %s: %s",
                 subject_name, exc)
        return None


def record_prop_outcome(memory, market_type: str, subject_name: str, info: dict,
                        outcome_yes: bool, line: Optional[float] = None,
                        game_pk: Optional[int] = None) -> bool:
    """Append one settled prop to its pair record. Returns True when a row was
    written (i.e. the opponent resolved). Never raises — learning is best-effort.
    """
    repo = getattr(memory, "mlb_matchup", None) if memory else None
    if repo is None:
        return False
    keys = pair_keys(market_type, subject_name, info)
    if keys is None:
        return False
    try:
        repo.record_result(keys[0], keys[1], keys[2], market_type,
                           bool(outcome_yes), line=line, game_pk=game_pk)
        return True
    except Exception as exc:  # noqa: BLE001 — learning is best-effort
        log.info("mlb matchup_history: record failed for %s: %s",
                 subject_name, exc)
        return False


def blend(base_prob: float, history: Optional[dict],
          k: float = DEFAULT_SHRINK_K):
    """Shrink ``base_prob`` toward the empirical pair hit-rate. Returns
    ``(blended_prob, info)`` where info is a small dict for the model's features /
    the AI prompt (or None when there is no usable history). The weight is
    ``games / (games + k)`` so a fresh pair barely moves and a well-seen one moves
    meaningfully — the 'gets better as it scans more' behavior."""
    if not history:
        return base_prob, None
    try:
        games = int(history.get("games") or 0)
        yes = int(history.get("yes_count") or 0)
    except (TypeError, ValueError):
        return base_prob, None
    if games <= 0:
        return base_prob, None
    emp_rate = yes / games
    weight = games / (games + float(k))
    blended = (1.0 - weight) * float(base_prob) + weight * emp_rate
    blended = max(0.02, min(0.98, blended))
    return blended, {
        "games": games,
        "yes_count": yes,
        "emp_rate": round(emp_rate, 3),
        "weight": round(weight, 3),
        "base_prob": round(float(base_prob), 4),
    }
