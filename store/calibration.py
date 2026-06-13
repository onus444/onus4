"""Calibration tracking: the system's truth-teller.

Computes rolling Brier score, log loss, calibration buckets, ROI, and
predicted-vs-realized edge — per niche, and separately for the quant
probability vs the AI-adjusted final probability so the AI orchestrator's
net contribution is measurable. If `ai_brier > quant_brier` over a meaningful
sample, the AI is hurting: dial `ai_max_abs_adjustment` down (or off).
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

from store.ledger import Ledger

EPS = 1e-9


@dataclass
class CalibrationReport:
    niche: str
    n: int
    quant_brier: float | None = None
    quant_log_loss: float | None = None
    final_brier: float | None = None
    final_log_loss: float | None = None
    ai_adjusted_count: int = 0
    ai_helped_count: int = 0        # final closer to outcome than quant
    ai_hurt_count: int = 0
    buckets: list[dict] = field(default_factory=list)
    realized_pnl: float = 0.0
    avg_predicted_edge: float | None = None

    def summary_lines(self) -> list[str]:
        if self.n == 0:
            return [f"[{self.niche}] no settled predictions yet"]
        lines = [
            f"[{self.niche}] n={self.n}",
            f"  quant: brier={self.quant_brier:.4f} log_loss={self.quant_log_loss:.4f}",
            f"  final: brier={self.final_brier:.4f} log_loss={self.final_log_loss:.4f}",
        ]
        if self.ai_adjusted_count:
            lines.append(
                f"  AI: adjusted {self.ai_adjusted_count} "
                f"(helped {self.ai_helped_count}, hurt {self.ai_hurt_count}) — "
                + ("NET POSITIVE" if self.final_brier <= self.quant_brier
                   else "NET NEGATIVE: consider reducing ai_max_abs_adjustment")
            )
        lines.append(f"  realized P&L: ${self.realized_pnl:+.2f}")
        if self.avg_predicted_edge is not None:
            lines.append(f"  avg predicted edge at bet time: {self.avg_predicted_edge:+.4f}")
        for b in self.buckets:
            lines.append(
                f"  p∈[{b['lo']:.1f},{b['hi']:.1f}): predicted {b['mean_pred']:.3f} "
                f"realized {b['realized']:.3f} (n={b['n']})"
            )
        return lines


def brier(pairs: list[tuple[float, int]]) -> float | None:
    if not pairs:
        return None
    return sum((p - y) ** 2 for p, y in pairs) / len(pairs)


def log_loss(pairs: list[tuple[float, int]]) -> float | None:
    if not pairs:
        return None
    return sum(
        -(y * math.log(p + EPS) + (1 - y) * math.log(1 - p + EPS))
        for p, y in pairs
    ) / len(pairs)


def calibration_buckets(pairs: list[tuple[float, int]], n_buckets: int = 5) -> list[dict]:
    out = []
    for i in range(n_buckets):
        lo, hi = i / n_buckets, (i + 1) / n_buckets
        members = [(p, y) for p, y in pairs if lo <= p < hi or (hi == 1.0 and p == 1.0)]
        if not members:
            continue
        out.append({
            "lo": lo, "hi": hi, "n": len(members),
            "mean_pred": sum(p for p, _ in members) / len(members),
            "realized": sum(y for _, y in members) / len(members),
        })
    return out


def build_report(ledger: Ledger, niche: str | None = None,
                 since: float = 0.0) -> CalibrationReport:
    rows = ledger.settled_predictions(niche=niche, since=since)
    label = niche or "all"
    quant_pairs = [(r["quant_prob"], r["outcome_yes"]) for r in rows]
    final_pairs = [(r["final_prob"], r["outcome_yes"]) for r in rows]

    adjusted = [r for r in rows
                if r.get("ai_applied_prob") is not None
                and abs(r["final_prob"] - r["quant_prob"]) > 1e-9]
    helped = sum(
        1 for r in adjusted
        if abs(r["final_prob"] - r["outcome_yes"]) < abs(r["quant_prob"] - r["outcome_yes"])
    )

    # Avg predicted edge over approved intents in the window (what the edge
    # engine thought it was buying — compare against realized P&L over time).
    intent_rows = ledger._query(
        "SELECT expected_edge FROM bet_intents WHERE guardian_approved = 1 "
        "AND created_at >= ?" + (" AND niche = ?" if niche else ""),
        (since, niche) if niche else (since,),
    )
    edges = [r["expected_edge"] for r in intent_rows if r["expected_edge"] is not None]

    return CalibrationReport(
        niche=label,
        n=len(rows),
        quant_brier=brier(quant_pairs),
        quant_log_loss=log_loss(quant_pairs),
        final_brier=brier(final_pairs),
        final_log_loss=log_loss(final_pairs),
        ai_adjusted_count=len(adjusted),
        ai_helped_count=helped,
        ai_hurt_count=len(adjusted) - helped,
        buckets=calibration_buckets(final_pairs),
        realized_pnl=ledger.realized_pnl(since=since, niche=niche),
        avg_predicted_edge=(sum(edges) / len(edges)) if edges else None,
    )


def full_report(ledger: Ledger, niches: list[str],
                window_days: float = 90.0) -> str:
    since = time.time() - window_days * 86400
    lines = [f"onus4 calibration report (last {window_days:.0f} days)", "=" * 50]
    for n in [None, *niches]:
        lines.extend(build_report(ledger, niche=n, since=since).summary_lines())
        lines.append("")
    return "\n".join(lines)
