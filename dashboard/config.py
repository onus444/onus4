"""Dashboard-local configuration.

Deliberately independent of ``config.global_config.GlobalConfig`` — the
dashboard is its own process and must not depend on orchestrator config objects.
It needs only: where the two SQLite files live, what host/port to bind, and the
(future) auth toggle. Everything is env-overridable, with the same defaults the
rest of onus4 uses for the database paths so a clone "just works".
"""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class DashboardConfig:
    host: str = "127.0.0.1"
    port: int = 8080
    memory_path: str = "onus4_memory.sqlite"
    ledger_path: str = "onus4_ledger.sqlite"
    # Future-ready auth hooks (see dashboard/dashboard_auth.py). The check itself
    # is intentionally not implemented yet — flipping these on is a small,
    # localized change when a hosted deployment is wanted.
    require_auth: bool = False
    token: str = ""
    # Paper starting balance, used only to anchor bankroll display if the
    # orchestrator snapshot isn't available yet.
    paper_starting_balance: float = 1000.0

    @classmethod
    def from_env(cls) -> "DashboardConfig":
        return cls(
            host=os.environ.get("ONUS4_DASHBOARD_HOST", "127.0.0.1"),
            port=int(os.environ.get("ONUS4_DASHBOARD_PORT", "8080")),
            memory_path=os.environ.get("ONUS4_MEMORY", "onus4_memory.sqlite"),
            ledger_path=os.environ.get("ONUS4_LEDGER", "onus4_ledger.sqlite"),
            require_auth=_env_bool("ONUS4_DASHBOARD_REQUIRE_AUTH", False),
            token=os.environ.get("DASHBOARD_TOKEN", ""),
        )
