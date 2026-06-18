"""The Prediction object — the unit of record for the whole system.

Every prediction carries full provenance: which features fed the quant model,
what the quant model said, what (if anything) the AI orchestrator did to it,
and why. The ledger stores all of it so calibration can later answer, per
component, "is this part of the system actually adding edge?"
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field, asdict
from typing import Optional


@dataclass
class AIAdjustment:
    """Record of one AI orchestrator intervention on a quant prediction.

    ``requested_prob`` is what the model asked for; ``applied_prob`` is what
    the bounds allowed. Keeping both lets calibration measure whether the
    *unclamped* AI signal would have helped — useful when deciding whether to
    widen or shrink its authority.
    """

    requested_prob: Optional[float]
    applied_prob: float
    vetoed: bool
    rationale: str
    confidence: float = 0.5
    data_requests_made: int = 0
    model: str = ""
    clamped: bool = False
    error: str = ""     # non-empty if the AI call failed and was skipped
    # Names of registered data sources the AI actually queried this run.
    sources_queried: tuple = ()
    # The AI found a data-source improvement that needs a human (API signup,
    # registration, key acquisition). Routed to the SYSTEM Discord channel.
    human_action_required: bool = False
    human_action_description: str = ""

    # --- Sprint 4: the "make the thinking visible" fields. Surfaced to the
    # prediction embed so a human can see WHAT the AI considered and WHY. ---
    # 2-4 sentences of plain-English reasoning for the embed. Legacy/optional now
    # that the AI emits the structured summary + key_points below.
    reasoning_human: str = ""
    # One-line takeaway + the reasoning rendered as bullets (replaces the prose
    # paragraph in the dashboard). ``quant_flags`` are the specific problems the
    # AI detected with the quant baseline, surfaced as their own group.
    summary: str = ""
    key_points: tuple = ()
    quant_flags: tuple = ()
    # Data sources / facts that influenced the call (for the Evidence row).
    evidence_used: tuple = ()
    # Data the AI wishes it had. Each item:
    #   {"what","why","estimated_value","how_to_get"}
    data_wishlist: tuple = ()


@dataclass
class Prediction:
    niche: str
    market_id: str
    venue: str
    quant_prob: float                   # the spine: backtestable model output
    model_name: str
    prediction_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    final_prob: float = 0.0             # after (bounded) AI adjustment
    confidence: float = 0.5             # quant model's own confidence in [0,1]
    features: dict = field(default_factory=dict)
    rationale: str = ""                 # quant model's human-readable reasoning
    # Sprint 7: the objective, named breakdown behind ``confidence`` — produced
    # by engine.confidence.compute_confidence. Empty for legacy models that
    # haven't migrated to the QuantModel ABC. Shape: the ConfidenceComponents
    # dict (feature_completeness, calibration, sample_size_factor, overall,
    # notes). ``confidence`` mirrors ``overall`` when this is set.
    confidence_components: dict = field(default_factory=dict)
    ai_adjustment: Optional[AIAdjustment] = None
    # Sprint 9 (S4): a model can decline to differentiate a market it has no
    # signal for (e.g. CS2 map-level markets with only a match-level Elo model).
    # ``decline_reason`` is a short machine code (e.g. "map_market_no_model");
    # the edge engine refuses these without the misleading "no_quotes" reason.
    # ``ai_should_skip`` tells the AI orchestrator to pass the prediction
    # through unchanged so no LLM budget is burned on an unpriceable market.
    decline_reason: str = ""
    ai_should_skip: bool = False
    # Sprint 15: provenance of the data-normalization layer. Each entry is a
    # ``CanonicalMeta.as_dict()`` for a normalizer the quant model consulted
    # (source + is_empty + empty_reason + ...). Lets the decision layer persist,
    # and the auditor quantify, which sources had data vs. were empty/down.
    data_sources_consulted: list = field(default_factory=list)
    data_as_of: float = field(default_factory=time.time)  # freshest input timestamp
    created_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        if not (0.0 < self.quant_prob < 1.0):
            # Clamp instead of raising: a model emitting an exact 0/1 is a
            # model bug, but it should degrade (and get logged) rather than
            # kill a scan loop.
            self.quant_prob = min(max(self.quant_prob, 1e-4), 1 - 1e-4)
        if self.final_prob == 0.0:
            self.final_prob = self.quant_prob

    def to_dict(self) -> dict:
        return asdict(self)
