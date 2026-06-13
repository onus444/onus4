"""onus4 local dashboard — a separate read-mostly process over the live SQLite
databases the orchestrator writes.

It reuses nothing of the orchestrator's in-memory state. It opens the memory and
ledger databases read-only (WAL makes concurrent reads safe), renders the bot's
state, and writes to exactly one table — ``dashboard_commands`` — which the
orchestrator polls and applies on its own schedule. The package depends only on
``store/`` and ``core.timefmt``; it imports nothing from ``engine/``,
``discovery/``, or ``niches/`` (see the SRP audit in the README)."""
