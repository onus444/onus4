"""Dashboard-side presentation of MLB prop intel.

Single responsibility: turn a prediction's flat ``features`` dict (the validation
stamp the niche writes into the ledger) into operator-facing bullets for the live
board. It lives in the DASHBOARD layer — not the niche package — so the dashboard
reader never imports niche code (the audit/import boundary the rest of the
dashboard honours). Pure dict-shaping: no I/O, no niche imports.
"""

from __future__ import annotations


def enrichment_bullets_from_features(feats: dict) -> list[str]:
    """Bullets from the latest prediction features / validation stamp."""
    if not feats:
        return []
    out: list[str] = []
    if feats.get("lineup_confirmed"):
        pa = feats.get("expected_pa")
        out.append(f"Lineup confirmed{f' · ~{pa} PA' if pa else ''}")
    elif feats.get("lineup_fingerprint"):
        out.append("Lineup posted (not official yet)")
    if feats.get("platoon_factor") and float(feats.get("platoon_factor", 1)) != 1.0:
        out.append(
            f"Platoon edge ×{float(feats['platoon_factor']):.2f} "
            f"({feats.get('batter_bats', '?')} vs {feats.get('pitcher_throws', '?')})")
    if feats.get("expected_ip"):
        out.append(f"Projected IP: {feats['expected_ip']}")
    if feats.get("statcast_k_factor"):
        out.append(f"Statcast K factor ×{feats['statcast_k_factor']}")
    if feats.get("statcast_hr_factor"):
        out.append(f"Statcast HR factor ×{feats['statcast_hr_factor']}")
    if feats.get("statcast_hits_factor"):
        out.append(f"Statcast hits factor ×{feats['statcast_hits_factor']}")
    if feats.get("pitch_mix_k_factor"):
        out.append(f"Pitch-mix K factor ×{feats['pitch_mix_k_factor']}")
    if feats.get("home_plate_umpire"):
        out.append(f"Ump: {feats['home_plate_umpire']}")
    if feats.get("net_edge") is not None:
        try:
            out.append(f"Edge vs market: {float(feats['net_edge']) * 100:+.1f}%")
        except (TypeError, ValueError):
            pass
    layers = feats.get("enrichment_present") or []
    if layers:
        out.append(f"Enrichment: {', '.join(layers)}")
    flags = feats.get("validation_flags") or []
    if flags:
        out.append(f"Validation notes: {', '.join(flags[:3])}")
    return out[:9]
