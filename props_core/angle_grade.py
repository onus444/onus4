"""Grade every angle for the shop window — prime / solid / pass.

Single responsibility: one honest, plain-vocabulary verdict per angle that every
public surface (the bakery site, marketing, Discord) can filter and sort by,
computed from the angle's own post-shrink pricing plus its (type, side)'s settled
track record. The cream-of-the-crop rule, in one place:

  * ``prime`` — a bet we stand behind with money math: priced against the
    market, still +EV AFTER the model was shrunk toward the sharp consensus, on
    a side whose own settled record isn't working against it.
  * ``solid`` — a real, data-backed lean that didn't clear the prime bar: no
    market price to verify against, a sub-bar edge, or a side still unproven.
  * ``pass`` — shown-the-door: the market prices it against us (-EV) or the
    side's own settled record is provably negative (ROI or closing-line value).
    Published for transparency, never featured, never marketed.

Pure functions over the evidence/track dicts other modules computed — no I/O,
no SQL, no pricing math of its own.
"""

from __future__ import annotations

GRADE_PRIME = "prime"
GRADE_SOLID = "solid"
GRADE_PASS = "pass"

# A side is PROVEN-NEGATIVE when its settled record is both big enough to trust
# and clearly under water — the ledger's own "stop selling this" signal.
_NEG_ROI = -0.02
_NEG_ROI_MIN_BETS = 30
_NEG_CLV = -0.005
_NEG_CLV_MIN_BETS = 20
# A side is PROVEN-POSITIVE when the money record is clearly positive at sample.
_POS_ROI = 0.03
_POS_ROI_MIN_BETS = 30


def grade_angle(evidence: dict | None, track_entry: dict | None) -> str:
    """The angle's grade from its (post-shrink) pricing stamp and its side's
    settled record. Never raises; a bare, unpriced angle grades ``solid``."""
    ev = evidence or {}
    if proven_negative(track_entry):
        return GRADE_PASS
    edge = ev.get("edge_vs_market")
    if ev.get("market_prob") is not None and edge is not None and edge < 0.0:
        return GRADE_PASS                    # the market prices it against us
    if ev.get("bet_recommended"):
        return GRADE_PRIME                   # honest +EV, side not against us
    return GRADE_SOLID


def stamp_grades(cards: list, track: dict | None) -> None:
    """Annotate angle cards in place with ``grade`` — the same in-place stamp
    pattern as ``bet_priority.stamp_predictability``. ``track`` is the per-scan
    ``{(market_type, side): record}`` table the niche already builds."""
    track = track or {}
    for card in cards or []:
        key = (card.get("market_type"), str(card.get("side") or "").upper())
        card["grade"] = grade_angle(card.get("evidence") or card,
                                    track.get(key))


def proven_negative(track_entry: dict | None) -> bool:
    """Whether a side's settled record is provably working against it — a
    money-losing ROI or negative closing-line value at real sample. The single
    'stop selling this side' rule, shared by the sportsbook grade AND the pick'em
    grade (a known-bad side is bad on any app, regardless of today's price)."""
    if not track_entry:
        return False
    roi, bets = track_entry.get("roi"), int(track_entry.get("bets") or 0)
    if roi is not None and bets >= _NEG_ROI_MIN_BETS and float(roi) <= _NEG_ROI:
        return True
    clv = track_entry.get("avg_clv")
    clv_bets = int(track_entry.get("clv_bets") or 0)
    return (clv is not None and clv_bets >= _NEG_CLV_MIN_BETS
            and float(clv) <= _NEG_CLV)


def proven_positive(track_entry: dict | None) -> bool:
    """Whether a side's settled money record clearly supports it — the extra
    conviction signal surfaces may use to rank primes among themselves."""
    if not track_entry:
        return False
    roi, bets = track_entry.get("roi"), int(track_entry.get("bets") or 0)
    return roi is not None and bets >= _POS_ROI_MIN_BETS \
        and float(roi) >= _POS_ROI
