"""Pitcher workload → expected innings for strikeout props.

Single responsibility: project how many innings tonight's starter is likely to
work from recent starts (IP, pitch counts, opener/bulk patterns).

Abstains — returns nothing — when there are no usable starts behind the
pitcher. There used to be a flat 5.3-inning default here, which asserted a
league-typical outing for a named man we had never seen throw; the models now
decline to price him instead (CLAUDE.md RULE 1).
"""

from __future__ import annotations

import logging

from config import cfg_get

log = logging.getLogger(__name__)

_MIN_IP = 3.5
_MAX_IP = 7.5
# A start this short is an opener, a bulk-relief cameo, or a blow-up.
_SHORT_START_IP = 4.0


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
    patch = {
        "workload_starts": len(starts),
        "is_opener_or_bulk": opener,
    }
    if ip is not None:
        patch["expected_ip"] = round(ip, 2)
    avg = _recent_ip_avg(starts)
    if avg is not None:
        patch["recent_ip_avg"] = avg
    # The trust stat: how often this pitcher's recent starts actually cleared
    # THIS line — stamped as the raw [cleared, games] pair (the SIDE isn't
    # decided yet; the card renders it side-aware). Display + a training
    # feature, never a probability input. K's read the K column; outs read 3×IP.
    rate = _recent_line_rate(meta, starts)
    if rate is not None:
        patch["recent_line_rate"] = list(rate)
    return patch


def _recent_line_rate(meta: dict, starts: list):
    from props_core.hit_rate import hit_rate_vs_line
    mtype = str(meta.get("market_type") or "")
    if mtype == "player_strikeouts":
        values = [s.get("strikeouts") for s in reversed(starts)]
    elif mtype == "player_pitcher_outs":
        values = [round(float(s["ip"]) * 3) if s.get("ip") is not None else None
                  for s in reversed(starts)]
    else:
        return None
    return hit_rate_vs_line(values, meta.get("threshold"),
                            threshold_mode=meta.get("threshold_mode") or "over")


def _ip(start: dict):
    """One start's innings, or None when the feed didn't carry them.

    Explicitly ``is None``, never truthiness: a start of **0.0 innings** is a
    pitcher who was pulled before recording an out, which is the single most
    informative outing in the sample. Reading it as "missing" made a shelled
    pitcher project BETTER than he really was (CLAUDE.md RULE 1 corollary 4)."""
    raw = (start or {}).get("ip")
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _recent_ip_avg(starts: list[dict]):
    """Mean innings over the starts that actually reported them. None when
    none did — never a mean over a denominator that counted missing starts."""
    ips = [v for v in (_ip(s) for s in starts or []) if v is not None]
    return round(sum(ips) / len(ips), 2) if ips else None


def _project_ip(starts: list[dict]) -> tuple[float | None, bool]:
    """``(projected_innings, is_opener_or_bulk)`` from recent starts.

    ``(None, False)`` when no start reported innings — the caller then omits
    ``expected_ip`` entirely and the models abstain rather than assume a
    league-typical outing for a pitcher we have never seen."""
    ips = [v for v in (_ip(s) for s in starts or []) if v is not None]
    if not ips:
        return None, False
    # Opener/bulk: the last start was short AND most of the last three were.
    recent = [v for v in (_ip(s) for s in (starts or [])[-3:]) if v is not None]
    short = sum(1 for v in recent if v < _SHORT_START_IP)
    opener = short >= 2 and ips[-1] < _SHORT_START_IP
    if opener:
        projected = min(ips[-1] + 0.5, 4.5)
    else:
        # Recency-weighted average (most recent counts double).
        weights = [1.0 + 0.25 * i for i in range(len(ips))]
        projected = sum(w * ip for w, ip in zip(weights, ips)) / sum(weights)
    return max(_MIN_IP, min(_MAX_IP, projected)), opener
