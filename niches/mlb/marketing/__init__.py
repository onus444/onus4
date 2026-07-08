"""Parlay Bakery marketing — turn the day's best published angles into ready-to-
post X content in Discord, and their outcomes into receipts that night.

THE boundary this package respects: it is a READ-ONLY consumer of things that
already exist — the durable published angles (``output_feed_angles``), the
per-type track record (``bet_priority`` over the thesis repo), and settled
receipts (``output_feed_results``). It never touches angle generation, the
output_feed contract, or the site; if the Discord webhook is unset the whole
feature is a silent no-op.

Public entrypoint: ``due_marketing(memory, config, now)`` → Discord delivery
specs (the same ``{"embed", "priority"}`` shape the niche's other notifications
use), fired once/day for the picks pack and trickled through the evening for
receipts. All dedup/state lives in a single system_state key.
"""

from niches.mlb.marketing.pack import due_marketing, run_now

__all__ = ["due_marketing", "run_now"]
