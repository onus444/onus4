"""Entry point: ``python -m dashboard``.

Single-binary feel — one command, localhost-only by default, Central-time logs
matching the rest of onus4. Host/port are env-overridable
(``ONUS4_DASHBOARD_HOST`` / ``_PORT``); the databases default to the same files
the bot uses (``ONUS4_MEMORY`` / ``ONUS4_LEDGER``).
"""

from __future__ import annotations

import logging
import os

from dashboard.config import DashboardConfig


class _CentralFormatter(logging.Formatter):
    """Central-time stamps for stdout, matching cli.py. Storage stays UTC."""

    def formatTime(self, record, datefmt=None):
        from core.timefmt import from_epoch, to_central
        local = to_central(from_epoch(record.created))
        return local.strftime(datefmt or "%Y-%m-%d %I:%M:%S %p %Z")


def _setup_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(_CentralFormatter(
        "%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())
    root.handlers = [handler]


def main() -> int:
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except Exception:  # noqa: BLE001 — .env is optional
        pass
    _setup_logging()
    log = logging.getLogger("dashboard")

    cfg = DashboardConfig.from_env()
    log.info("dashboard: starting at http://%s:%d", cfg.host, cfg.port)
    log.info("dashboard: reading memory=%s ledger=%s",
             cfg.memory_path, cfg.ledger_path)

    import uvicorn
    from dashboard.app import create_app

    uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port,
                log_config=None, access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
