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

# Generic fallback prompt. Sprint 5 (Addendum A) moves the real prompt into each
# niche (``niche.researcher_system_prompt``) so the LLM is addressed as a domain
# expert; this is used only when no niche prompt is available.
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

After making your adjustment, ALSO articulate, in plain human English, WHY you
decided what you did (2-4 sentences), WHAT evidence you considered, and WHAT
data you wish you had access to that would improve future predictions in this
niche. This reasoning is shown to a human operator — make it specific and
honest, citing the memory context and any data you fetched.

Separately: if a data-source improvement requires a human act (API
registration, account signup, key acquisition, paid subscription), set
human_action_required and describe it. This never affects the current
prediction — it is routed to the operators as a suggestion."""

# Sprint 4: the decision comes back via a FORCED tool call (tool_use), so the
# model cannot return a prose preamble that breaks parsing. The schema also
# carries the "make the thinking visible" fields.
_WISHLIST_ITEM_SCHEMA = {
    "type": "object",
    "properties": {
        "what": {"type": "string",
                 "description": "The data source/feed you wish you had."},
        "why": {"type": "string",
                "description": "Why it would improve predictions in this niche."},
        "estimated_value": {"type": "string",
                            "description": "Rough expected improvement."},
        "how_to_get": {"type": "string",
                       "description": "Concrete steps to obtain it."},
        "human_action_required": {
            "type": "boolean",
            "description": "True if a human must register/sign up to get this."},
    },
    "required": ["what", "why", "estimated_value", "how_to_get"],
}

RECORD_DECISION_TOOL = {
    "name": "record_decision",
    "description": ("Record your final decision on this market, your "
                    "human-readable reasoning, the evidence you used, and any "
                    "data you wish you had."),
    "input_schema": {
        "type": "object",
        "properties": {
            "adjusted_probability": {
                "type": ["number", "null"],
                "description": "Adjusted YES probability, or null to keep quant unchanged.",
            },
            "veto": {"type": "boolean",
                     "description": "True to block any bet on this market."},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1,
                           "description": "Confidence in this decision, 0 to 1."},
            "rationale": {"type": "string",
                          "description": "Concrete, evidence-based reason. Cite data checked."},
            "reasoning_human": {"type": "string",
                                "description": "2-4 sentences of plain-English reasoning for a human."},
            "evidence_used": {"type": "array", "items": {"type": "string"},
                              "description": "Data sources/facts that influenced the call."},
            "data_wishlist": {"type": "array", "items": _WISHLIST_ITEM_SCHEMA,
                              "description": "Data you wish you had for this niche."},
            "human_action_required": {"type": "boolean",
                                      "description": "True if a wishlist item needs a human act (signup/registration)."},
            "human_action_description": {"type": "string",
                                         "description": "What the human should do. Empty when not required."},
        },
        "required": ["adjusted_probability", "veto", "confidence", "rationale",
                     "reasoning_human", "evidence_used", "data_wishlist",
                     "human_action_required", "human_action_description"],
    },
}


class AIOrchestrator:
    def __init__(self, config) -> None:
        self.config = config
        self._client = None
        # Injected by the orchestrator after construction (None in unit tests).
        self.memory = None      # MarketMemory — feeds past-market context + cache
        self.budget = None      # LLMBudget — the credit-burn guard
        # Optional web-search backend: callable(query:str) -> list[dict]. None
        # by default — the tool then returns a graceful "not configured" result
        # (still cached). Injectable so tests/operators can wire a real search.
        self.web_search_fn = None

    # Lazy import/init so the whole system runs without the anthropic package
    # or an API key when ai_enabled is false.
    def _get_client(self):
        if self._client is None:
            import anthropic
            self._client = anthropic.Anthropic()
        return self._client

    def orchestrate(self, prediction: Prediction, market: Market,
                    niche=None, mode: str = "researcher") -> Prediction:
        """Possibly adjust/veto a prediction. Always returns the prediction
        (mutated in place) with an AIAdjustment attached when the AI ran.

        ``mode`` is the Sprint 5 researcher gate:
          * ``"researcher"`` — full domain-expert research pass (top-N markets).
          * ``"skip"``        — no AI call; the quant number stands.

        ``niche`` (a Niche instance) supplies the niche-specific researcher
        prompt; when absent the generic fallback prompt is used."""
        if mode == "skip":
            return prediction
        if not cfg_get(self.config, "ai_enabled", False):
            return prediction
        # Budget guard: when the daily LLM cap is hit, degrade to quant-only
        # rather than burning credits. The budget posts its own WARN once.
        if self.budget is not None and not self.budget.can_spend():
            log.info("ai_orchestrator: LLM budget reached — quant-only for %s",
                     getattr(market, "market_id", "?"))
            return prediction
        try:
            adjustment = self._run(prediction, market, niche)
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
    def _run(self, prediction: Prediction, market: Market,
             niche=None) -> AIAdjustment:
        client = self._get_client()
        model = cfg_get(self.config, "ai_model", "claude-opus-4-8")
        max_tokens = cfg_get(self.config, "ai_max_tokens", 2000)
        max_requests = cfg_get(self.config, "ai_max_data_requests", 4)
        system_prompt = self._system_prompt_for(niche)

        tools = [self._fetch_tool_definition()]
        if cfg_get(self.config, "ai_web_search_enabled", True):
            tools.append(self._web_search_tool_definition())
        messages = [{"role": "user", "content": self._build_prompt(prediction, market)}]

        data_requests = 0
        api_calls = 0
        sources_queried: list[str] = []
        subject = self._subject(prediction, market)
        response = None
        # Manual tool loop with a hard iteration cap — the AI's data budget
        # is part of its bounded authority.
        for _ in range(max_requests + 1):
            response = client.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system_prompt,
                tools=tools,
                messages=messages,
            )
            api_calls += 1
            if response.stop_reason != "tool_use":
                break
            messages.append({"role": "assistant", "content": response.content})
            results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue
                data_requests += 1
                if data_requests > max_requests:
                    payload = {"error": "data request budget exhausted"}
                elif block.name == "web_search":
                    q = str((block.input or {}).get("query", ""))
                    if q and f"web_search:{q}" not in sources_queried:
                        sources_queried.append(f"web_search:{q}")
                    payload = self._execute_web_search(
                        prediction.niche, subject, q)
                else:
                    src = str((block.input or {}).get("source", ""))
                    if src and src not in sources_queried:
                        sources_queried.append(src)
                    payload = self._execute_fetch(block.input)
                results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": json.dumps(payload, default=str)[:8000],
                })
            messages.append({"role": "user", "content": results})

        decision = self._extract_decision(response, client, model)
        api_calls += 1
        # One orchestrate = one logical LLM "call" for the count-based caps;
        # its cost reflects every underlying API call (tool loop + decision).
        if self.budget is not None:
            per = cfg_get(self.config, "llm_est_cost_per_call_usd", 0.01)
            self.budget.record(per * api_calls)
        return self._apply_bounds(decision, prediction, model, data_requests,
                                  sources_queried=tuple(sources_queried))

    def _system_prompt_for(self, niche) -> str:
        """The niche's domain-expert researcher prompt, or the generic fallback.
        Honors ``ai_research_mode_enabled`` (off → generic adjuster prompt)."""
        if (niche is not None
                and cfg_get(self.config, "ai_research_mode_enabled", True)):
            try:
                prompt = niche.researcher_system_prompt
                if prompt:
                    return prompt
            except Exception:  # noqa: BLE001 — fall back to generic
                pass
        return _SYSTEM_PROMPT

    @staticmethod
    def _web_search_tool_definition() -> dict:
        return {
            "name": "web_search",
            "description": (
                "Search the web for breaking information the quant model and "
                "data sources can't see: withdrawals, roster changes, scandals, "
                "recent form. Results are cached for 24h per (niche, subject, "
                "query)."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string",
                              "description": "The search query."},
                },
                "required": ["query"],
            },
        }

    def _execute_web_search(self, niche: str, subject: str, query: str) -> dict:
        """Run (or serve from cache) a web search. Caches results in memory
        keyed by (niche, subject, query) for ``web_search_cache_hours`` so repeat
        predictions on the same subject don't re-search."""
        if not query:
            return {"results": [], "note": "empty query"}
        ttl = cfg_get(self.config, "web_search_cache_hours", 24)
        if self.memory is not None:
            cached = self.memory.get_cached_search(niche, subject, query)
            if cached is not None:
                return {"results": cached, "cached": True}
        if self.web_search_fn is None:
            return {"results": [],
                    "note": "web search not configured in this deployment"}
        try:
            results = list(self.web_search_fn(query) or [])
        except Exception as exc:  # noqa: BLE001 — degrade gracefully
            return {"results": [], "error": str(exc)}
        if self.memory is not None:
            try:
                self.memory.cache_search(niche, subject, query, results,
                                         ttl_hours=ttl)
            except Exception:  # noqa: BLE001 — caching is best-effort
                pass
        return {"results": results, "cached": False}

    def _build_prompt(self, prediction: Prediction, market: Market) -> str:
        sources = {n: s.description for n, s in all_sources().items()}
        memory_block = self._memory_context_block(prediction, market)
        return (
            f"Market: {market.title!r} (id {market.market_id}, venue "
            f"{market.venue}, yes_bid={market.yes_bid}, yes_ask={market.yes_ask})\n"
            f"Niche: {prediction.niche}\n"
            f"Quant model: {prediction.model_name}\n"
            f"Quant probability (YES): {prediction.quant_prob:.4f} "
            f"(confidence {prediction.confidence:.2f})\n"
            f"Quant rationale: {prediction.rationale}\n"
            f"Features: {json.dumps(prediction.features, default=str)}\n\n"
            f"{memory_block}"
            f"Available data sources: {json.dumps(sources)}\n\n"
            "Check for material information the quant model can't see, then "
            "call record_decision with your verdict, plain-English reasoning, "
            "the evidence you used, and any data you wish you had. Adjustments "
            "outside the allowed band are clamped by the system, so don't "
            "bother exceeding it."
        )

    def _subject(self, prediction: Prediction, market: Market) -> str:
        """The primary participant the market is about (player_a / team_a),
        used to pull this subject's history and learnings from memory."""
        raw = getattr(market, "raw", {}) or {}
        meta = raw.get("metadata", {}) if isinstance(raw, dict) else {}
        for key in ("player_a", "team_a", "subject"):
            v = meta.get(key)
            if v:
                return str(v)
        return ""

    def _memory_context_block(self, prediction: Prediction,
                              market: Market) -> str:
        """A structured block of what memory knows — past similar markets,
        stored learnings, useful data patterns, recent calibration — so the AI
        predicts WITH memory, not blind. Empty string when no memory wired."""
        memory = self.memory
        if memory is None:
            return ""
        niche = prediction.niche
        subject = self._subject(prediction, market)
        try:
            context = {
                "subject": subject,
                "past_markets_similar":
                    memory.get_market_history_for_subject(niche, subject)[:8]
                    if subject else [],
                "learnings_for_subject":
                    memory.get_learnings(niche, subject)[:8] if subject else [],
                "useful_data_patterns":
                    memory.get_useful_data_patterns(niche)[:6],
                "recent_calibration": memory.get_recent_calibration(niche, n=20),
            }
        except Exception as exc:  # noqa: BLE001 — context is best-effort
            log.info("ai_orchestrator: memory context failed: %s", exc)
            return ""
        return ("Memory context (what this system has learned — predict WITH "
                "this, not blind):\n"
                f"{json.dumps(context, default=str)[:6000]}\n\n")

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
        """Final structured-output call: re-ask for the decision via a FORCED
        tool call. tool_use guarantees the argument matches the schema — no
        prose preambles, no JSON parsing errors (the Sprint 4 fix)."""
        text = "".join(b.text for b in response.content if b.type == "text")
        final = client.messages.create(
            model=model,
            max_tokens=1200,
            tools=[RECORD_DECISION_TOOL],
            tool_choice={"type": "tool", "name": "record_decision"},
            messages=[{
                "role": "user",
                "content": ("Record your decision for this market using the "
                            "record_decision tool. If no adjustment is needed, "
                            "use adjusted_probability null and veto false. "
                            "Always fill reasoning_human (2-4 sentences), "
                            "evidence_used, and data_wishlist.\n\n"
                            + (text or "(no analysis text — keep quant probability)")),
            }],
        )
        for block in final.content:
            if getattr(block, "type", "") == "tool_use":
                return dict(block.input or {})
        # Defensive: the model didn't call the tool (shouldn't happen with a
        # forced tool_choice). Degrade to "no change".
        log.warning("ai_orchestrator: decision tool not called — keeping quant")
        return {"adjusted_probability": None, "veto": False}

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
            reasoning_human=str(decision.get("reasoning_human", ""))[:2000],
            evidence_used=tuple(
                str(e)[:200] for e in (decision.get("evidence_used") or [])
                if e)[:12],
            data_wishlist=tuple(self._clean_wishlist(
                decision.get("data_wishlist") or [])),
        )

    @staticmethod
    def _clean_wishlist(items: list) -> list[dict]:
        """Normalize wishlist items to the documented shape, dropping junk."""
        out: list[dict] = []
        for it in items:
            if not isinstance(it, dict) or not it.get("what"):
                continue
            out.append({
                "what": str(it.get("what", ""))[:300],
                "why": str(it.get("why", ""))[:500],
                "estimated_value": str(it.get("estimated_value", ""))[:300],
                "how_to_get": str(it.get("how_to_get", ""))[:300],
                "human_action_required": bool(it.get("human_action_required",
                                                     False)),
            })
            if len(out) >= 6:
                break
        return out
