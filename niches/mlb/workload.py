"""Pitcher workload → expected innings for strikeout props.

Single responsibility: project how many innings tonight's starter is likely to
work from recent starts (IP, pitch counts, opener/bulk patterns). Replaces the
flat 5.3-IP default when game logs are available.
"""

from __future__ import annotations

import logging

from config import cfg_get

log = logging.getLogger(__name__)

_DEFAULT_IP = 5.3
_MIN_IP = 3.5
_MAX_IP = 7.5


def workload_patch(meta: dict, context: dict) -> dict:
    """``{expected_ip, workload_starts, is_opener_or_bulk}`` when computable."""
    player_id = meta.get("subject_player_id")
    if not player_id:
        return {}
    api = context.get("mlb_stats_api")
    if api is None or not hasattr(api, "get_pitcher_recent_starts"):
        return {}
    n = cfg_get(context.get("config"), "mlb_pitcher_rolling_starts", 5)
    try:
        starts = api.get_pitcher_recent_starts(int(player_id), limit=n)
    except Exception as exc:  # noqa: BLE001
        log.info("mlb workload: recent starts failed: %s", exc)
        return {}
    if not starts:
        return {}
    ip, opener = _project_ip(starts)
    return {
        "expected_ip": round(ip, 2),
        "workload_starts": len(starts),
        "is_opener_or_bulk": opener,
        "recent_ip_avg": round(
            sum(s.get("ip") or 0 for s in starts) / len(starts), 2),
    }


def _project_ip(starts: list[dict]) -> tuple[float, bool]:
    """Weighted recent IP with opener detection (short starts + low pitch counts)."""
    ips = [float(s["ip"]) for s in starts if s.get("ip")]
    if not ips:
        return _DEFAULT_IP, False
    # Opener/bulk: last start < 3 IP AND majority of last 3 under 4 IP.
    short = sum(1 for s in starts[-3:] if (s.get("ip") or 99) < 4.0)
    opener = short >= 2 and ips[-1] < 4.0
    if opener:
        projected = min(ips[-1] + 0.5, 4.5)
    else:
        # Recency-weighted average (most recent counts double).
        weights = [1.0 + 0.25 * i for i in range(len(ips))]
        projected = sum(w * ip for w, ip in zip(weights, ips)) / sum(weights)
    return max(_MIN_IP, min(_MAX_IP, projected)), opener
