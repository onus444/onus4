"""Pure Discord embed builders — no I/O, no routing.

Each function returns a dict suitable for ``{"embeds": [embed]}``. The reporter
owns transport; this package owns phone-friendly layout.
"""

from reporting.embeds.prediction import prediction_card
from reporting.embeds.pulse import pulse_card
from reporting.embeds.settlement import settlement_card
from reporting.embeds.style import BAD, EDGE, GOOD, INFO, WARN, make_embed

__all__ = [
    "prediction_card", "settlement_card", "pulse_card", "make_embed",
    "GOOD", "WARN", "BAD", "INFO", "EDGE",
]
