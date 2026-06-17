"""Generic data-normalization layer (Sprint 15).

This package sits BETWEEN the raw data sources (``data_sources/``) and the
niche models that consume them. Its single responsibility is converting one
source's native return shape into a canonical, cross-niche shape that always
carries explicit provenance and an empty/error reason.

The contract: a niche model never receives a ``None`` or a bare empty dict from
a normalizer. It receives a canonical shape whose ``meta.is_empty`` /
``meta.empty_reason`` document exactly what happened. The model checks
``meta.is_empty`` (or a convenience like ``TeamStats.has_runs_data()``) and reads
fields — it never has to know a source's raw key names or guess why data is
missing.

Layering rules (enforced by SRP):
- ``canonical_shapes`` imports nothing from ``data_sources`` or ``niches``.
- A normalizer imports ONLY ``canonical_shapes`` and wraps exactly ONE source.
- No normalizer imports another normalizer.
- A niche reaches a normalizer only via ``context["normalizers"][source_name]``
  — never by importing a concrete normalizer class.
"""

from __future__ import annotations
