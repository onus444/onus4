"""Set-piece roles — who takes the penalties, the corners, the free kicks.

Single responsibility: turn FPL's PUBLISHED set-piece orders into the role
flags the prop specs already consume. This is a direct read, not an
inference: the official API carries ``penalties_order``,
``direct_freekicks_order`` and ``corners_and_indirect_freekicks_order`` for
every player (None when he has no duty), so the club's own designated order
is a fact we can look up rather than a pattern we have to guess at from
historical goals.

Why it matters more than its size suggests: a penalty is roughly a 76%
chance of a goal on its own. A striker who takes his side's penalties has a
materially different anytime-goalscorer probability from an identical striker
who doesn't — and until this module existed the engine's penalty λ bump was
wired but never fired, because nothing ever set the flag.

Pure: a player record in, role facts out. Degrades to "no role known" (every
flag False) when the fields are absent, which is exactly the behaviour the
model had before — never a guess.
"""

from __future__ import annotations

# Being FIRST choice is the real signal. Second and third choice earn partial
# credit: they take them when the first-choice taker is off the pitch, which
# happens often enough to matter but far less than the primary role.
_ORDER_CREDIT = {1: 1.0, 2: 0.35, 3: 0.15}

# The FPL fields, and which role each one establishes.
PENALTY_FIELD = "penalties_order"
FREEKICK_FIELD = "direct_freekicks_order"
CORNER_FIELD = "corners_and_indirect_freekicks_order"


def role_facts(player: dict | None) -> dict:
    """``{is_penalty_taker, penalty_share, is_set_piece_taker,
    set_piece_share}`` for one FPL player record.

    ``*_share`` is the fraction of the club's set pieces we credit him with
    (1.0 = first choice), so a model can scale rather than treat the role as
    binary; ``is_*`` is the boolean the current prop specs read."""
    p = player or {}
    pen = _credit(p.get(PENALTY_FIELD))
    # Set-piece duty is the BETTER of his corner and free-kick orders — either
    # one puts him over the ball in the situations that create assists.
    dead_ball = max(_credit(p.get(FREEKICK_FIELD)),
                    _credit(p.get(CORNER_FIELD)))
    return {
        "is_penalty_taker": pen >= 1.0,
        "penalty_share": round(pen, 3),
        "is_set_piece_taker": dead_ball >= 1.0,
        "set_piece_share": round(dead_ball, 3),
    }


def has_role_data(players) -> bool:
    """Whether the payload actually carries set-piece orders — the data-audit
    signal. False for a feed that dropped the fields, so the layer is honestly
    reported missing rather than silently assumed present."""
    for p in players or []:
        if any(p.get(f) is not None
               for f in (PENALTY_FIELD, FREEKICK_FIELD, CORNER_FIELD)):
            return True
    return False


def _credit(order) -> float:
    """The share of a club's set pieces an order position earns. 0.0 for no
    duty (None) or an unparseable value."""
    try:
        return _ORDER_CREDIT.get(int(order), 0.0) if order is not None else 0.0
    except (TypeError, ValueError):
        return 0.0
