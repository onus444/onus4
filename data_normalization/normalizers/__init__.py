"""Per-source normalizers.

One module per data source. Each normalizer wraps exactly ONE source instance
and maps its native return shape into the canonical shapes from
``data_normalization.canonical_shapes``. A normalizer:

- imports ONLY ``canonical_shapes`` (never another normalizer, never a niche),
- never raises (a source failure becomes ``meta.empty_reason='source_unavailable'``),
- never returns ``None`` or a bare dict (always a canonical shape),
- treats a missing/disabled source (``source is None``) as
  ``meta.empty_reason='disabled'``.
"""

from __future__ import annotations
