"""Read-mostly data access for the dashboard.

Thin, surgical helpers over the live SQLite files — no ORM, no model classes,
no orchestrator imports. Read modules (``memory_reader``, ``ledger_reader``,
``calibration_reader``) open connections read-only (``mode=ro`` URI); only
``commands`` opens for writing, and it touches just the ``dashboard_commands``
table. WAL mode (set by the orchestrator's migrations) makes these reads safe
while the bot writes."""
