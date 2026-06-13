"""Configuration layer.

Every config read in onus4 goes through :func:`cfg_get`, which is a thin
wrapper around ``getattr(obj, name, default)``. This is a hard rule inherited
from SOY BOYS: deprecating or commenting out a config field must NEVER be able
to crash the system with an AttributeError mid-trading-day. Direct attribute
reads of config objects are forbidden by convention and by code review.
"""

from typing import Any


def cfg_get(cfg: Any, name: str, default: Any = None) -> Any:
    """Safe config read. ALL config access must use this (or getattr with a
    default). Never read a config attribute directly."""
    return getattr(cfg, name, default)
