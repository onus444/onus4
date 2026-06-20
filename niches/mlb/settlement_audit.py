"""Post-settlement integrity feedback loop.

Single responsibility: after a prop settles, check that what the system PRICED
actually matches reality — was the named player in the box score of the game we
associated the prop with? A prop that settled while its subject never appeared in
the matched game's box score (wrong game, wrong player, traded-away roster) is a
mis-association the model can't see at predict time but the auditor must.

Findings accumulate in a bounded ``system_state`` list; ``audit_checks`` reads
that state and raises a Suggestion when mis-associations pile up — so the audit
package never touches a box score or this module. Pure evaluation over fetched
dicts + best-effort persistence; never raises.
"""

from __future__ import annotations

import logging
import time

from niches.mlb.labels import PITCHER_PROP_TYPES, PLAYER_PROP_TYPES

log = logging.getLogger(__name__)

STATE_KEY = "mlb_settlement_audit"
_MAX_FINDINGS = 50


def evaluate_settlement(features: dict, lineup: dict | None) -> dict | None:
    """A mis-association finding for a settled prop, or None when it checks out.

    ``lineup`` is the matched game's box score (from
    ``mlb_stats_api.get_game_lineup``); None means we couldn't verify (no finding
    — absence of proof isn't a mis-association)."""
    if not isinstance(features, dict):
        return None
    market_type = features.get("market_type")
    if market_type not in PLAYER_PROP_TYPES:
        return None
    pk = features.get("matched_game_pk")
    pid = features.get("subject_player_id")
    if not pk:
        return _finding("settled_without_matched_game", features)
    if not pid:
        return _finding("settled_without_player_id", features)
    if not lineup:
        return None  # unverifiable — never a false positive
    if not _player_in_boxscore(lineup, int(pid), market_type):
        return _finding("subject_not_in_box_score", features)
    return None


def run_settlement_audit(market_id: str, outcome_yes: bool, features: dict,
                         memory, api) -> dict | None:
    """Evaluate a settled prop and persist any finding. Returns the finding (or
    None). Best-effort — settlement must never break on an audit failure."""
    lineup = None
    pk = (features or {}).get("matched_game_pk")
    if api is not None and pk and hasattr(api, "get_game_lineup"):
        try:
            lineup = api.get_game_lineup(int(pk))
        except Exception as exc:  # noqa: BLE001
            log.info("mlb settlement_audit: lineup fetch failed pk=%s: %s",
                     pk, exc)
            lineup = None
    finding = evaluate_settlement(features or {}, lineup)
    _persist(memory, market_id, finding)
    if finding:
        log.info("mlb settlement_audit: %s flagged on %s (%s)",
                 finding["issue"], market_id, features.get("subject_player"))
    return finding


def _player_in_boxscore(lineup: dict, pid: int, market_type: str) -> bool:
    """Whether the subject id appears in the matched game's box score — as a
    pitcher for a strikeout prop, else anywhere in either batting order."""
    sides = [lineup.get("home") or {}, lineup.get("away") or {}]
    if market_type in PITCHER_PROP_TYPES:
        for side in sides:
            if side.get("pitcher_id") and int(side["pitcher_id"]) == pid:
                return True
        # Some box scores only expose the starter id; fall through to the order
        # check below so a relief-or-listed appearance still counts.
    for side in sides:
        for entry in side.get("batting_order") or []:
            if entry.get("player_id") and int(entry["player_id"]) == pid:
                return True
        if side.get("pitcher_id") and int(side["pitcher_id"]) == pid:
            return True
    return False


def _finding(issue: str, features: dict) -> dict:
    return {
        "issue": issue,
        "market_type": features.get("market_type"),
        "subject_player": features.get("subject_player")
        or features.get("subject_player_name"),
        "subject_player_id": features.get("subject_player_id"),
        "matched_game_pk": features.get("matched_game_pk"),
        "at": time.time(),
    }


def _persist(memory, market_id: str, finding: dict | None) -> None:
    """Append to the bounded settlement-audit log in system_state. Always records
    a checked-count; findings carry the market id."""
    if memory is None:
        return
    try:
        raw = memory.system.get_system_state(STATE_KEY)
        state = dict(raw) if isinstance(raw, dict) else {}
        state["n_checked"] = int(state.get("n_checked", 0)) + 1
        findings = list(state.get("findings") or [])
        if finding:
            findings.append({**finding, "market_id": market_id})
            findings = findings[-_MAX_FINDINGS:]
        state["findings"] = findings
        memory.system.set_system_state(STATE_KEY, state)
    except Exception:  # noqa: BLE001 — persistence is best-effort
        log.exception("mlb settlement_audit: persist failed")
