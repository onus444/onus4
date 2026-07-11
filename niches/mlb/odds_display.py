"""Honest odds, in plain English — the display math for the shop window.

Single responsibility: turn the pricing stamps other modules computed (the
calibrated side probability, the de-vigged market probability, the offered book
price) into the exact fields a public surface shows: American odds (the familiar
``-150`` / ``+120``), and a one-line plain-language statement of the bet that a
person who has never heard the word "vig" can act on.

Everything here is presentation-pure: probability↔odds conversions and sentence
assembly. No pricing judgment (staking owns that), no grading (angle_grade owns
that), no I/O.
"""

from __future__ import annotations


def prob_to_american(prob) -> int | None:
    """Fair American odds for a probability: 60% → -150, 40% → +150. None for
    a missing/degenerate probability (0/1 have no finite price)."""
    try:
        p = float(prob)
    except (TypeError, ValueError):
        return None
    if not 0.0 < p < 1.0:
        return None
    if p >= 0.5:
        return int(round(-100.0 * p / (1.0 - p)))
    return int(round(100.0 * (1.0 - p) / p))


def dec_to_american(dec) -> int | None:
    """American odds for a decimal price: 1.67 → -149, 2.30 → +130. None for a
    missing or sub-1 price."""
    try:
        d = float(dec)
    except (TypeError, ValueError):
        return None
    if d <= 1.0:
        return None
    if d >= 2.0:
        return int(round((d - 1.0) * 100.0))
    return int(round(-100.0 / (d - 1.0)))


def american_str(odds: int | None) -> str:
    """``-150`` / ``+120`` with the sign always shown; '' for None."""
    if odds is None:
        return ""
    return f"{int(odds):+d}"


def simple_call(call_label: str, calibrated_prob, fair_american,
                book_american, grade: str | None = None) -> str | None:
    """The one-line, act-on-it statement of a priced bet, e.g.::

        Logan Webb under 5.5 strikeouts — we make it 68% (fair -213); books
        say -150 → value on our side.

    Speaks only calibrated numbers. Degrades gracefully: with no book price the
    tail is dropped; with no probability at all returns None (nothing honest to
    say)."""
    try:
        p = float(calibrated_prob)
    except (TypeError, ValueError):
        return None
    if not 0.0 < p < 1.0 or not call_label:
        return None
    fair = american_str(fair_american)
    head = f"{call_label} — we make it {p:.0%}"
    if fair:
        head += f" (fair {fair})"
    book = american_str(book_american)
    if not book:
        return head
    if grade == "pass":
        return f"{head}; books say {book} → priced against us, we pass"
    return f"{head}; books say {book} → " + (
        "value on our side" if _better_than_fair(p, book_american)
        else "about fair")


def _better_than_fair(prob: float, book_american) -> bool:
    """Whether the offered American price pays MORE than our probability says is
    fair — the plain-language 'value' test (offered decimal > fair decimal)."""
    try:
        book = int(book_american)
    except (TypeError, ValueError):
        return False
    offered_dec = (1.0 + book / 100.0) if book > 0 \
        else (1.0 + 100.0 / abs(book))
    return offered_dec * prob > 1.0


def stamp_display(cards: list) -> None:
    """Annotate priced angle cards in place with the display fields the feed
    persists: ``calibrated_prob`` (already stamped by staking — surfaced flat),
    ``fair_american``, ``book_american``, ``simple_call``. Unpriced cards are
    left untouched (the site falls back to its current rendering)."""
    from niches.mlb.labels import prop_call_label, prop_stat_noun
    for card in cards or []:
        ev = card.get("evidence") or {}
        p = ev.get("calibrated_prob")
        if p is None:
            continue
        card["calibrated_prob"] = p
        card["fair_american"] = prob_to_american(p)
        card["book_american"] = dec_to_american(ev.get("offered_dec"))
        card["ev_pct_offered"] = ev.get("ev_pct_offered")
        label = "{} {}".format(
            card.get("player") or "",
            prop_call_label(card.get("side"), card.get("line"),
                            card.get("threshold_mode"),
                            prop_stat_noun(card.get("market_type")))).strip()
        card["simple_call"] = simple_call(
            label, p, card["fair_american"], card["book_american"],
            card.get("grade"))
