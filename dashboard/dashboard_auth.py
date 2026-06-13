"""Auth hook — localhost-only today, deployment-ready tomorrow.

The initial release binds to 127.0.0.1 and trusts the loopback: ``current_user``
returns a stub. The seam is here so a future hosted deployment is a ~10-line
change, not a refactor — set ``ONUS4_DASHBOARD_REQUIRE_AUTH=true`` and
``DASHBOARD_TOKEN``, implement the marked check, and bind to 0.0.0.0.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class User:
    name: str = "local"
    is_authenticated: bool = True


def current_user(request) -> User:
    """FastAPI dependency. Today: a trusted local stub. When auth is wanted,
    read ``request.app.state.cfg.require_auth`` and validate a token/Basic header
    against ``cfg.token`` here, raising ``HTTPException(401)`` on failure. Left
    intentionally unimplemented so the localhost default stays zero-friction."""
    cfg = getattr(request.app.state, "cfg", None)
    if cfg is not None and getattr(cfg, "require_auth", False):
        # FUTURE: enforce a token here, e.g.
        #   from fastapi import HTTPException
        #   token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        #   if token != cfg.token: raise HTTPException(401, "invalid token")
        # Deliberately a no-op for now (documented in the README).
        return User(name="local", is_authenticated=True)
    return User(name="local", is_authenticated=True)
