"""Data source plugins.

A registry maps source names to instances so the AI orchestrator can invoke
sources dynamically by name (see engine/ai_orchestrator.py) and niches can
declare subscriptions as plain strings in config.
"""

from data_sources.base import DataSource

_REGISTRY: dict[str, DataSource] = {}


def register_source(source: DataSource) -> DataSource:
    _REGISTRY[source.name] = source
    return source


def get_source(name: str) -> DataSource | None:
    return _REGISTRY.get(name)


def all_sources() -> dict[str, DataSource]:
    return dict(_REGISTRY)
