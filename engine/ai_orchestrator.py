"""AI orchestrator: bounded research-and-adjust layer over quant predictions.

Design truth 3a, enforced in code:

  * The LLM is NOT a probability oracle. The quant model's number is the
    spine; the AI may move it by at most ``ai_max_abs_adjustment`` (clamped
    HERE, in code, regardless of what the model returns) or veto the bet
    entirely (if ``ai_allow_veto``).
  * Its real job is information the quant model can't see: withdrawals,
    roster changes, illness, format quirks. It can pull fresh data through
    the data-source registry (a bounded number of calls) before deciding.
  * Every intervention is recorded as an AIAdjustment with both the requested
    and applied probabilities, so calibration can measure whether the AI's
    overrides help or hurt — and its authority can be dialed down in config
    if they hurt.

Failure posture: any API/parse error degrades to "no adjustment", logged.
The system must keep trading on quant alone when the AI layer is down.
"""

from __future__ import annotations

import json
import logging
from typing import Optional

from config import cfg_get
from data_sources import all_sources, get_source
from engine.prediction import AIAdjustment, Prediction
from venues.base import Market

log = logging.getLogger(__name__)

_SYSTEM_PROMPT = """\
You are the research orchestrator for a prediction-market system. A
quantitative model has produced a calibrated probability for a market. Your
job is NOT to re-estimate the probability from scratch — language models are
not calibrated probability estimators. Your job is to look for material
information the quant model cannot see (withdrawals, roster changes, injuries,
schedule changes, format quirks, stale inputs) using the data tools available,
and then either:
  - leave the probability unchanged (the default; most of the time nothing is wrong),
  - nudge it within the allowed bounds with a concrete, evidence-based reason, or
  - veto the bet entirely if the market is unpriceable (event postponed,
    participant withdrew, the market resolves on something other than what the
    model predicts).
Never adjust on vibes, general reasoning about who "should" win, or to round
numbers. The quant model already priced the matchup.

Separately: if during research you identify that a BETTER data source exists
but using it requires a human act (API registration, account signup, key
acquisition, paid subscription), report it via human_action_required /
human_action_description. This never affects the current prediction — it is
routed to the operators as a suggestion."""

_DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "adjusted_probability": {
            "type": ["number", "null"],
            "description": "Your adjusted probability for YES, or null to keep the quant probability unchanged.",
        },
        "veto": {
            "type": "boolean",
            "description": "True to block any bet on this market.",
        },
        "confidence": {
            "type": "number",
            "description": "Confidence in this decision, 0 to 1.",
        },
        "rationale": {
            "type": "string",
            "description": "Concrete, evidence-based reason for the decision. Cite which data you checked.",
        },
        "human_action_required": {
            "type": "boolean",
            "description": "True if you identified a data-source improvement that needs a human act (API registration, signup, key acquisition).",
        },
        "human_action_description": {
            "type": "string",
            "description": "What the human should do and why it would improve predictions. Empty when human_action_required is false.",
        },
    },
    "required": ["adjusted_probability", "veto", "confidence", "rationale",
                 "human_action_required", "human_action_description"],
    "additionalProperties": False,
}


class AIOrchestrator:
    def __init__(self, config) -> None:
        self.config = config
        self._client = None

    # Lazy import/init so the whole system runs without the anthropic package
    # or an API key when ai_enabled is false.
    def _get_client(self):
        if self._client is None:
            import anthropic
            self._client = anthropic.Anthropic()
        return self._client

    def orchestrate(self, prediction: Prediction, market: Market) -> Prediction:
        """Possibly adjust/veto a prediction. Always returns the prediction
        (mutated in place) with an AIAdjustment attached when the AI ran."""
        if not cfg_get(self.config, "ai_enabled", False):
            return prediction
        try:
            adjustment = self._run(prediction, market)
        except Exception as exc:  # noqa: BLE001 — degrade to quant-only
            log.warning("ai_orchestrator: failed for %s, using quant prob: %s",
                        getattr(market, "market_id", "?"), exc)
            adjustment = AIAdjustment(
                requested_prob=None,
                applied_prob=prediction.quant_prob,
                vetoed=False,
                rationale="",
                error=str(exc),
            )
        prediction.ai_adjustment = adjustment
        prediction.final_prob = adjustment.applied_prob
        return prediction

    # ------------------------------------------------------------------
    def _run(self, prediction: Prediction, market: Market) -> AIAdjustment:
        client = self._get_client()
        model = cfg_get(self.config, "ai_model", "claude-opus-4-8")
        max_tokens = cfg_get(self.config, "ai_max_tokens", 2000)
        max_requests = cfg_get(self.config, "ai_max_data_requests", 4)

        tools = [self._fetch_tool_definition()]
        messages = [{"role": "user", "content": self._build_prompt(prediction, market)}]

        data_requests = 0
        sources_queried: list[str] = []
        response = None
        # Manual tool loop with a hard iteration cap — the AI's data budget
        # is part of its bounded authority.
        for _ in range(max_requests + 1):
            response = client.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=_SYSTEM_PROMPT,
                tools=tools,
                messages=messages,
            )
            if response.stop_reason != "tool_use":
                break
            messages.append({"role": "assistant", "content": response.content})
            results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue
                data_requests += 1
                src = str((block.input or {}).get("source", ""))
                if src and src not in sources_queried:
                    sources_queried.append(src)
                if data_requests > max_requests:
                    payload = {"error": "data request budget exhausted"}
                else:
                    payload = self._execute_fetch(block.input)
                results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": json.dumps(payload, default=str)[:8000],
                })
            messages.append({"role": "user", "content": results})

        decision = self._extract_decision(response, client, model)
        return self._apply_bounds(decision, prediction, model, data_requests,
                                  sources_queried=tuple(sources_queried))

    def _build_prompt(self, prediction: Prediction, market: Market) -> str:
        sources = {n: s.description for n, s in all_sources().items()}
        return (
            f"Market: {market.title!r} (id {market.market_id}, venue "
            f"{market.venue}, yes_bid={market.yes_bid}, yes_ask={market.yes_ask})\n"
            f"Niche: {prediction.niche}\n"
            f"Quant model: {prediction.model_name}\n"
            f"Quant probability (YES): {prediction.quant_prob:.4f} "
            f"(confidence {prediction.confidence:.2f})\n"
            f"Quant rationale: {prediction.rationale}\n"
            f"Features: {json.dumps(prediction.features, default=str)}\n\n"
            f"Available data sources: {json.dumps(sources)}\n\n"
            "Check for material information the quant model can't see, then "
            "give your decision as JSON matching the required schema. "
            "Adjustments outside the allowed band will be clamped by the "
            "system, so don't bother exceeding it."
        )

    @staticmethod
    def _fetch_tool_definition() -> dict:
        return {
            "name": "fetch_data",
            "description": (
                "Fetch records from one of the registered data sources. Use "
                "this to verify the quant model's inputs are current or to "
                "look for breaking information (withdrawals, roster changes)."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "source": {"type": "string",
                               "description": "Registered source name."},
                    "query": {"type": "object",
                              "description": "Source-specific query dict; see the source description."},
                },
                "required": ["source", "query"],
            },
        }

    @staticmethod
    def _execute_fetch(tool_input: dict) -> dict | list:
        source = get_source(str(tool_input.get("source", "")))
        if source is None:
            return {"error": f"unknown source {tool_input.get('source')!r}",
                    "available": sorted(all_sources())}
        try:
            records = source.get(dict(tool_input.get("query") or {}))
            return records[:50]
        except Exception as exc:  # noqa: BLE001
            return {"error": str(exc)}

    def _extract_decision(self, response, client, model) -> dict:
        """Final structured-output call: re-ask for the decision as strict
        JSON. One extra cheap round trip buys schema-guaranteed parsing."""
        text = "".join(b.text for b in response.content if b.type == "text")
        final = client.messages.create(
            model=model,
            max_tokens=500,
            output_config={"format": {"type": "json_schema",
                                      "schema": _DECISION_SCHEMA}},
            messages=[{
                "role": "user",
                "content": ("Convert this analysis into the decision JSON. "
                            "If it states no adjustment is needed, use "
                            "adjusted_probability null and veto false.\n\n"
                            + (text or "(no analysis text — keep quant probability)")),
            }],
        )
        decision_text = next(b.text for b in final.content if b.type == "text")
        return json.loads(decision_text)

    def _apply_bounds(self, decision: dict, prediction: Prediction,
                      model: str, data_requests: int,
                      sources_queried: tuple = ()) -> AIAdjustment:
        max_adj = cfg_get(self.config, "ai_max_abs_adjustment", 0.08)
        allow_veto = cfg_get(self.config, "ai_allow_veto", True)
        quant = prediction.quant_prob

        requested = decision.get("adjusted_probability")
        veto = bool(decision.get("veto", False)) and allow_veto
        clamped = False
        if requested is None:
            applied = quant
        else:
            requested = float(requested)
            lo, hi = quant - max_adj, quant + max_adj
            applied = min(max(requested, lo), hi)
            applied = min(max(applied, 1e-4), 1 - 1e-4)
            clamped = abs(applied - requested) > 1e-9

        return AIAdjustment(
            requested_prob=requested,
            applied_prob=applied,
            vetoed=veto,
            rationale=str(decision.get("rationale", ""))[:2000],
            confidence=float(decision.get("confidence", 0.5)),
            data_requests_made=data_requests,
            model=model,
            clamped=clamped,
            sources_queried=sources_queried,
            human_action_required=bool(decision.get("human_action_required", False)),
            human_action_description=str(
                decision.get("human_action_description", ""))[:2000],
        )
