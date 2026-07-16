"""Model epoch — the version stamp that keeps the learning honest, forever.

Single responsibility: name the CURRENT basketball modeling epoch. Every thesis
row records the epoch that produced it, and every learning loop (calibration
shifts, market-shrink trust weights, bet-priority tilts) trains ONLY on
current-epoch rows — so when the model changes materially, it never learns
corrections from a predecessor's mistakes and never carries a predecessor's
corrections into a world where they no longer apply.

The maintenance rule (this is the whole self-improvement contract):

    BUMP ``MODEL_EPOCH`` BY 1 whenever a change alters what the model's
    probabilities MEAN — a new factor wired into the mean, a fixed pricing
    bug, a distribution change. Do NOT bump for refactors, new surfaces, or
    data sources that only fill previously-neutral factors.

Nothing is deleted on a bump: prior epochs stay in the ledger for history and
the site's all-time record; they simply stop steering the current engine.

Epoch history:
    1 — launch model (points-based env for every stat; median lines until the
        consensus wiring fix; no game script). Implicit: rows with NULL epoch.
    2 — per-stat opponent environments, per-stat usage + returning-player
        deflation, game-script minutes, rest/venue factors, steam gate,
        sided calibration (this change set).
"""

from __future__ import annotations

MODEL_EPOCH = 2
