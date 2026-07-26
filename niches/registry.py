"""Niche registry.

Explicit imports rather than magic auto-discovery: a niche failing to import
should be a loud, immediate error at startup, not a silently missing plugin
during a trading day.
"""

from __future__ import annotations

from niches.base import Niche


def build_niches(config) -> dict[str, Niche]:
    """Instantiate every niche enabled in config."""
    from config import cfg_get
    from niches.basketball.niche import WNBANiche
    from niches.chess.niche import ChessNiche
    from niches.cs2.niche import Cs2Niche
    from niches.mlb.niche import MLBNiche
    from niches.soccer.niche import EPLNiche

    available = {
        "chess": ChessNiche,
        "cs2": Cs2Niche,
        "mlb": MLBNiche,
        "wnba": WNBANiche,
        "epl": EPLNiche,
    }
    enabled = cfg_get(config, "enabled_niches", list(available))
    out: dict[str, Niche] = {}
    for name in enabled:
        cls = available.get(name)
        if cls is None:
            raise KeyError(
                f"niche '{name}' enabled in config but not registered; "
                f"available: {sorted(available)}"
            )
        out[name] = cls(config)
    return out


def build_discoveries(config, matcher=None, memory=None) -> dict:
    """Instantiate per-niche market discovery for every enabled niche that has
    a discovery implementation.

    Adding a niche's discovery = one entry here (mirrors ``build_niches``).
    Returns ``{niche_name: NicheDiscovery}``.
    """
    from config import cfg_get
    from niches.chess.discovery import ChessDiscovery
    from niches.cs2.discovery import Cs2Discovery
    from niches.mlb.discovery import MLBDiscovery

    available = {
        "chess": ChessDiscovery,
        "cs2": Cs2Discovery,
        "mlb": MLBDiscovery,
    }
    enabled = cfg_get(config, "enabled_niches", list(available))
    out = {}
    for name in enabled:
        cls = available.get(name)
        if cls is not None:
            out[name] = cls(matcher=matcher, memory=memory)
    return out
