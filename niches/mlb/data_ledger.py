"""MLB's data ledger — which data layers were PRESENT when an angle was priced.

Single responsibility: stamp ``layers_present`` (the data-audit vocabulary)
onto an MLB card's evidence. Mostly an adapter: validation already computes
``enrichment_present`` (lineup / workload / platoon / rolling / statcast /
umpire); this carries it forward and adds the layers validation doesn't track
— the consensus line, park, pitch mix, matchup history, and the injury report
— each detected from stamps the pipeline already writes. Pure and additive:
evidence in, evidence out with one new key; nothing else is touched.
"""

from __future__ import annotations

# layer name -> the evidence keys whose presence means the layer was there.
_DETECTED = {
    "consensus_line": ("market_prob", "market_verdict", "market_line"),
    "park": ("park_factor",),
    "pitch_mix": ("pitch_mix_factor", "pitch_mix_k_factor",
                  "pitch_mix_hr_factor", "pitch_mix_hits_factor"),
    "matchup_history": ("matchup_history",),
    "injury": ("injury_status",),
}


def stamp_layers(evidence: dict | None) -> dict:
    """The evidence dict with ``layers_present`` stamped (a new dict; input
    untouched): validation's enrichment layers plus the detected extras,
    deduped and sorted. An existing ``layers_present`` wins (idempotent)."""
    ev = dict(evidence or {})
    if ev.get("layers_present"):
        return ev
    layers = {str(l) for l in (ev.get("enrichment_present") or [])}
    for layer, keys in _DETECTED.items():
        if any(ev.get(k) is not None for k in keys):
            layers.add(layer)
    ev["layers_present"] = sorted(layers)
    return ev
