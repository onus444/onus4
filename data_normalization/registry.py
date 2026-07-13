"""Normalizer registry builder.

A single factory that wires every per-source normalizer to its source instance.
The orchestrator calls ``build_normalizers()`` once (after the data sources are
registered) and injects the result into every niche, so niches reach a
normalizer only by name via ``context["normalizers"][source_name]`` — never by
importing a concrete normalizer class.

A source that isn't registered (disabled / library absent) resolves to ``None``;
its normalizer then reports ``meta.empty_reason='disabled'`` on every call, which
is exactly the degrade-cleanly behavior the rest of the system already expects.
"""

from __future__ import annotations

from typing import Callable, Optional

from data_sources import get_source
from data_normalization.normalizers.chesscom import ChessCOMNormalizer
from data_normalization.normalizers.espn_api import ESPNAPINormalizer
from data_normalization.normalizers.kalshi_odds import KalshiOddsNormalizer
from data_normalization.normalizers.lichess import LichessNormalizer
from data_normalization.normalizers.mlb_stats_api import MLBStatsAPINormalizer
from data_normalization.normalizers.open_meteo import OpenMeteoNormalizer
from data_normalization.normalizers.pandascore import PandaScoreNormalizer
from data_normalization.normalizers.polymarket_odds import \
    PolymarketOddsNormalizer
from data_normalization.normalizers.pybaseball import PyBaseballNormalizer
from data_normalization.normalizers.sportsdataio import SportsDataIONormalizer
from data_normalization.normalizers.the_odds_api import TheOddsAPINormalizer

# source name -> normalizer class. Keyed by the SAME name the source registers
# under and the niche context looks it up by, so wiring is name-symmetric.
_NORMALIZER_CLASSES = {
    "mlb_stats_api": MLBStatsAPINormalizer,
    "chesscom": ChessCOMNormalizer,
    "lichess": LichessNormalizer,
    "open_meteo": OpenMeteoNormalizer,
    "espn_api": ESPNAPINormalizer,
    "pybaseball_source": PyBaseballNormalizer,
    "pandascore": PandaScoreNormalizer,
    "kalshi_odds": KalshiOddsNormalizer,
    "polymarket_odds": PolymarketOddsNormalizer,
    "the_odds_api": TheOddsAPINormalizer,
    # The basketball (WNBA) instance of the same source class — the normalizer
    # is sport-agnostic (it de-vigs whatever two-way prices the source returns),
    # so both instances share one normalizer class under their own names.
    "the_odds_api_wnba": TheOddsAPINormalizer,
    "sportsdataio": SportsDataIONormalizer,
}


def build_normalizers(source_getter: Optional[Callable[[str], object]] = None
                      ) -> dict:
    """``{source_name: <normalizer instance>}`` for every known source.

    ``source_getter`` defaults to the global ``data_sources.get_source`` and is
    injectable for tests (hand it a stub that returns fake sources)."""
    getter = source_getter or get_source
    return {name: cls(getter(name))
            for name, cls in _NORMALIZER_CLASSES.items()}
