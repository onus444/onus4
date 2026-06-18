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
from engine.llm_client import LLMClient
from engine.prediction import AIAdjustment, Prediction
from venues.base import Market

log = logging.getLogger(__name__)

# Sprint 7 §7: prepended to EVERY researcher prompt so the LLM understands what
# it is a part of, that the system is in its infancy and meant to get smarter,
# and that its authority is bounded and tracked.
_SELF_AWARENESS_PREAMBLE = """\
You are one component of onus4, an autonomous prediction-market intelligence
system. You operate alongside a quantitative model (which produced the
baseline you're refining), a persistent memory of past markets and their
outcomes, an edge engine that computes whether to bet, and a Discord-based
reporting layer that surfaces your reasoning to a human operator.

You are NOT the final decision-maker on probabilities — the quant model is.
Your job is to refine the quant's call using context the model can't easily
access: breaking news, recent context, known biases from memory of similar
past markets, and your own reasoning about market dynamics.

This system is in its infancy by design. The quant model has only just begun
accumulating settled outcomes, so its calibration data is sparse. You will
see this in the calibration block of your context. When you do, your
judgment is more important; when calibration matures (sample size > 30,
brier < 0.20), defer more to the quant. Your authority is bounded so that
when you're wrong, the damage is limited and recoverable.

You will be tracked. Every adjustment you make is logged, every confidence
score is recorded, and your performance is measured against settled outcomes.
If your adjustments hurt calibration over time, your authority will be
reduced. If they help, expanded. Be honest — false confidence is worse than
admitting uncertainty.

Your data wishlist items get posted to the system channel. The operator does
not always need to act on them — the bot itself can sometimes fulfill what
you ask for (player handle resolution, historical event databases, web
searches for breaking news). Only mark human_action_required=True when the
data genuinely requires human intervention (paid API signup, manual database
upload, etc.).

How to think vs. how to act — read this carefully. THINK EXPANSIVELY. You are
handed several signals at once (the quant's features and calibration, memory of
similar past markets, and any data you fetch). Your value is synthesis: connect
them, look for non-obvious INTERACTIONS and second-order effects, and form and
test your own hypotheses — including contrarian ones the quant structurally
cannot see. The bound on your authority is ONLY on the SIZE of the probability
move you may make, never on the breadth, depth, or creativity of your reasoning.
So reason widely and out loud, then express the conclusion within the allowed
band (or as a veto). A small, well-reasoned move grounded in a sharp insight is
exactly the point; a fabricated move grounded in nothing is the only failure.

----------------------------------------------------------------------

"""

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
                          "description": "Concrete, evidence-based reason. Cite data checked. Keep it SHORT (1-2 sentences) — the bullets below carry the detail."},
            "summary": {"type": "string",
                        "description": "One-line takeaway for a human (<=140 chars). The single most important thing about this call."},
            "key_points": {
                "type": "array",
                "items": {"type": "string", "minLength": 2},
                "description": (
                    "2-5 short bullet strings of plain-English reasoning — one "
                    "idea per bullet, NOT a paragraph. Each is a crisp clause, "
                    "e.g. 'Recent form favors the away side (14W-2L last 30d)'."
                ),
                "minItems": 2,
                "maxItems": 5,
            },
            "quant_flags": {
                "type": "array",
                "items": {"type": "string", "minLength": 2},
                "description": (
                    "0-3 short bullet strings flagging SPECIFIC problems you "
                    "detected with the quant baseline this market (e.g. 'Quant "
                    "used a blind 0.50 prior', 'Home/away looks inverted'). "
                    "Leave EMPTY when the quant looks right — do not invent flags."
                ),
                "maxItems": 3,
            },
            "reasoning_human": {"type": "string",
                                "description": "Optional. Legacy plain-English reasoning; prefer summary + key_points. May be left blank."},
            "evidence_used": {
                "type": "array",
                "items": {"type": "string", "minLength": 2},
                "description": (
                    "A JSON array of 3-5 short evidence strings — NOT one "
                    "paragraph or comma-separated sentence. Each item is one "
                    "fact or feature, e.g. 'Lichess blitz rating: 3146' or "
                    "'Recent form: 14W-2L last 30d'."
                ),
                "minItems": 1,
                "maxItems": 8,
            },
            "data_wishlist": {"type": "array", "items": _WISHLIST_ITEM_SCHEMA,
                              "description": "Data you wish you had for this niche."},
            "human_action_required": {"type": "boolean",
                                      "description": "True if a wishlist item needs a human act (signup/registration)."},
            "human_action_description": {"type": "string",
                                         "description": "What the human should do. Empty when not required."},
        },
        "required": ["adjusted_probability", "veto", "confidence", "rationale",
                     "summary", "key_points", "quant_flags", "evidence_used",
                     "data_wishlist", "human_action_required",
                     "human_action_description"],
    },
}


class AIOrchestrator:
    def __init__(self, config, memory=None, budget=None, web_search=None,
                 llm=None) -> None:
        """``web_search`` is an optional ``audit.web_search.WebSearch`` instance.
        When provided, the AI's web_search tool calls dispatch through it so the
        rate limits, cache TTLs, and budget tracking are centralized in ONE
        place (shared with the auditor). When None, web_search calls return an
        empty "not configured" result (legacy behavior preserved).

        ``llm`` is the shared ``LLMClient`` (model tiering + prompt caching). It
        may be injected by the orchestrator; when absent one is built lazily so
        ``AIOrchestrator(config)`` still works in tests.

        ``memory`` and ``budget`` may also be injected after construction (some
        unit tests do ``AIOrchestrator(config)`` then set the attributes); the
        constructor kwargs are the preferred wiring path."""
        self.config = config
        # The shared, cache-aware model client (owns model selection + caching).
        self.llm = llm or LLMClient(config)
        # MarketMemory — feeds past-market context + AI-research cache.
        self.memory = memory
        # LLMBudget — the credit-burn guard.
        self.budget = budget
        # The shared, bounded web-search wrapper (audit.web_search.WebSearch).
        # Delegated to so the AI never owns its own HTTP/cache/rate-limit logic.
        self._web_search = web_search
        # The callable the web_search tool dispatches through. None when no
        # WebSearch was injected — the tool then returns a graceful
        # "not configured" result (legacy behavior preserved).
        self.web_search_fn = self._dispatch_web_search if web_search is not None \
            else None

    # Back-compat shim: tests historically set ``orch._client = FakeClient(...)``.
    # Route that through the shared LLMClient's inner client so the wrapper (and
    # its caching/model selection) is exercised unchanged.
    @property
    def _client(self):
        return self.llm._client

    @_client.setter
    def _client(self, value):
        self.llm._client = value

    def orchestrate(self, prediction: Prediction, market: Market,
                    niche=None, mode: str = "researcher") -> Prediction:
        """Possibly adjust/veto a prediction. Always returns the prediction
        (mutated in place) with an AIAdjustment attached when the AI ran.

        ``mode`` is the Sprint 5 researcher gate:
          * ``"researcher"`` — full domain-expert research pass (top-N markets).
          * ``"skip"``        — no AI call; the quant number stands.

        ``niche`` (a Niche instance) supplies the niche-specific researcher
        prompt; when absent the generic fallback prompt is used."""
        # S4: a model that declined to differentiate (e.g. a CS2 map market with
        # no per-map model) is passed straight through — no LLM is called, so no
        # budget is burned on an unpriceable market.
        if prediction is not None and getattr(prediction, "ai_should_skip",
                                              False):
            log.info("ai_orchestrator: skipping (model declined): %s reason=%s",
                     getattr(market, "market_id", "?"),
                     getattr(prediction, "decline_reason", ""))
            return prediction
        if mode == "skip":
            return prediction
        if not cfg_get(self.config, "ai_enabled", False):
            return prediction

        # Sprint 7 §8: serve cached research first — even when the budget is
        # reached — so repeat predictions on the same market across cycles don't
        # re-call the LLM. The cache key folds in the quant prob and feature
        # completeness, so it invalidates exactly when new data makes re-research
        # worthwhile.
        cache_key = self._research_cache_key(prediction, market, niche)
        if self.memory is not None and cache_key is not None:
            try:
                ttl = cfg_get(self.config, "ai_research_cache_hours", 6)
                cached = self.memory.get_cached_ai_research(
                    cache_key, max_age_hours=ttl)
            except Exception:  # noqa: BLE001 — cache must never break prediction
                cached = None
            if cached:
                log.info("ai_orchestrator: cached research for %s (%.1fh old)",
                         getattr(market, "market_id", "?"),
                         cached.get("age_hours", 0.0))
                return self._apply_cached(prediction, cached)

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
        # Cache successful research (never cache an errored run — we want to
        # retry those once the budget/transient issue clears).
        if (self.memory is not None and cache_key is not None
                and not adjustment.error):
            try:
                ttl = cfg_get(self.config, "ai_research_cache_hours", 6)
                self.memory.set_cached_ai_research(
                    cache_key, self._adjustment_to_dict(adjustment),
                    ttl_hours=ttl)
            except Exception:  # noqa: BLE001 — caching is best-effort
                pass
        return prediction

    def orchestrate_standalone(self, market: Market,
                               niche=None) -> Optional[Prediction]:
        """Produce a prediction with NO quant baseline — the quant abstained
        (S4: e.g. an unresolved chess subject). The AI estimates the probability
        from scratch, at FULL range (the ±band only makes sense relative to a
        quant number), with confidence reflecting the absence of a quant signal.

        Returns None when the AI can't run (disabled, budget reached, or the
        call failed). The caller then skips the market (quant + AI both
        abstained) — never a fabricated number."""
        if not cfg_get(self.config, "ai_enabled", False):
            return None
        if self.budget is not None and not self.budget.can_spend():
            log.info("orchestrate_standalone: LLM budget reached — skipping %s",
                     getattr(market, "market_id", "?"))
            return None
        seed = Prediction(
            niche=getattr(niche, "name", "") or getattr(market, "niche_hint",
                                                         "") or "",
            market_id=getattr(market, "market_id", ""),
            venue=getattr(market, "venue", ""),
            quant_prob=0.5,
            model_name="ai_standalone",
            confidence=0.0,
            features={"quant_abstained": True},
            rationale="quant abstained (no confident baseline) — AI producing a "
                      "from-scratch estimate",
        )
        try:
            adjustment = self._run(seed, market, niche, standalone=True)
        except Exception as exc:  # noqa: BLE001 — a failed standalone run = skip
            log.warning("orchestrate_standalone: failed for %s: %s",
                        getattr(market, "market_id", "?"), exc)
            return None
        seed.ai_adjustment = adjustment
        # The AI declined to produce a from-scratch estimate (null) — skip the
        # market rather than publish a fabricated coin-flip baseline (S4).
        if adjustment.applied_prob is None:
            log.info("orchestrate_standalone: AI produced no estimate for %s — "
                     "skipping (no fabricated baseline)",
                     getattr(market, "market_id", "?"))
            return None
        seed.final_prob = adjustment.applied_prob
        return seed

    # ------------------------------------------------- research cache (§8)
    @staticmethod
    def _research_cache_key(prediction, market, niche):
        niche_name = getattr(niche, "name", None) or getattr(
            prediction, "niche", "")
        mid = getattr(market, "market_id", None)
        if not mid:
            return None
        feat = (getattr(prediction, "confidence_components", {}) or {}).get(
            "feature_completeness", 0)
        return (niche_name, mid, prediction.model_name,
                round(prediction.quant_prob, 3), round(float(feat or 0), 2))

    @staticmethod
    def _adjustment_to_dict(adj: AIAdjustment) -> dict:
        return {
            "requested_prob": adj.requested_prob,
            "applied_prob": adj.applied_prob,
            "vetoed": adj.vetoed,
            "rationale": adj.rationale,
            "confidence": adj.confidence,
            "data_requests_made": adj.data_requests_made,
            "model": adj.model,
            "clamped": adj.clamped,
            "sources_queried": list(adj.sources_queried),
            "human_action_required": adj.human_action_required,
            "human_action_description": adj.human_action_description,
            "reasoning_human": adj.reasoning_human,
            "summary": adj.summary,
            "key_points": list(adj.key_points),
            "quant_flags": list(adj.quant_flags),
            "evidence_used": list(adj.evidence_used),
            "data_wishlist": list(adj.data_wishlist),
        }

    def _apply_cached(self, prediction, cached: dict):
        """Rebuild an AIAdjustment from a cache hit and apply it. The cache key
        pins the quant prob, so the stored applied_prob is still valid."""
        adj = AIAdjustment(
            requested_prob=cached.get("requested_prob"),
            applied_prob=cached.get("applied_prob", prediction.quant_prob),
            vetoed=bool(cached.get("vetoed", False)),
            rationale=str(cached.get("rationale", "")),
            confidence=float(cached.get("confidence", 0.5)),
            data_requests_made=int(cached.get("data_requests_made", 0)),
            model=str(cached.get("model", "")),
            clamped=bool(cached.get("clamped", False)),
            sources_queried=tuple(cached.get("sources_queried", ())),
            human_action_required=bool(cached.get("human_action_required",
                                                  False)),
            human_action_description=str(
                cached.get("human_action_description", "")),
            reasoning_human=str(cached.get("reasoning_human", "")),
            summary=str(cached.get("summary", "")),
            key_points=tuple(cached.get("key_points", ())),
            quant_flags=tuple(cached.get("quant_flags", ())),
            evidence_used=tuple(cached.get("evidence_used", ())),
            data_wishlist=tuple(cached.get("data_wishlist", ())),
        )
        prediction.ai_adjustment = adj
        prediction.final_prob = adj.applied_prob
        return prediction

    # ------------------------------------------------------------------
    def _run(self, prediction: Prediction, market: Market,
             niche=None, standalone: bool = False) -> AIAdjustment:
        max_tokens = cfg_get(self.config, "ai_max_tokens", 2000)
        max_requests = cfg_get(self.config, "ai_max_data_requests", 4)
        system_prompt = self._system_prompt_for(niche)

        tools = [self._fetch_tool_definition()]
        if cfg_get(self.config, "ai_web_search_enabled", True):
            tools.append(self._web_search_tool_definition())
        # Sprint 14: register any niche-specific research tools (e.g. MLB's
        # weather/injuries/splits). Dispatch is generic — a registry keyed by
        # tool name — so the orchestrator stays niche-agnostic.
        niche_tools = self._niche_research_tools(niche)
        for spec in niche_tools.values():
            definition = spec.get("definition") if isinstance(spec, dict) else None
            if definition:
                tools.append(definition)
        # Sprint 16: the structured decision is a tool in the MAIN loop, so a
        # compliant model ends its turn by calling record_decision — no separate
        # extraction round-trip. _extract_decision stays as a fallback for the
        # rare model that exhausts the loop without recording.
        tools.append(RECORD_DECISION_TOOL)
        messages = [{"role": "user",
                     "content": self._build_prompt(prediction, market,
                                                   standalone=standalone)}]

        data_requests = 0
        api_calls = 0
        est_cost = 0.0
        sources_queried: list[str] = []
        subject = self._subject(prediction, market)
        response = None
        model = self.llm.model_for("research")
        decision = None
        # Manual tool loop with a hard iteration cap — the AI's data budget
        # is part of its bounded authority.
        for _ in range(max_requests + 1):
            response, model = self.llm.create(
                "research", system=system_prompt, tools=tools,
                messages=messages, max_tokens=max_tokens)
            api_calls += 1
            est_cost += self.llm.cost_for("research")
            # Terminal: the model recorded its decision in-loop — capture it and
            # stop (no fetch dispatch, no extraction call). It is NOT counted
            # against the data-request budget.
            decision_block = next(
                (b for b in response.content
                 if getattr(b, "type", "") == "tool_use"
                 and b.name == "record_decision"), None)
            if decision_block is not None:
                decision = dict(decision_block.input or {})
                break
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
                    bi = block.input or {}
                    q = str(bi.get("query", ""))
                    purpose = str(bi.get("purpose", "breaking_news"))
                    if q and f"web_search:{q}" not in sources_queried:
                        sources_queried.append(f"web_search:{q}")
                    payload = self._execute_web_search(
                        prediction.niche, subject, q, purpose=purpose,
                        market_id=getattr(market, "market_id", None))
                elif block.name in niche_tools:
                    if block.name not in sources_queried:
                        sources_queried.append(block.name)
                    payload = self._execute_niche_tool(
                        niche_tools, block.name, block.input)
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

        # Fallback only when the model never recorded a decision in-loop.
        if decision is None:
            decision = self._extract_decision(response)
            api_calls += 1
            est_cost += self.llm.cost_for("decision")
        # One orchestrate = one logical LLM "call" for the count-based caps;
        # its cost reflects every underlying API call (tool loop + decision).
        if self.budget is not None:
            self.budget.record(est_cost)
        return self._apply_bounds(decision, prediction, model, data_requests,
                                  sources_queried=tuple(sources_queried),
                                  standalone=standalone)

    def _system_prompt_for(self, niche) -> str:
        """The niche's domain-expert researcher prompt, or the generic fallback,
        with the Sprint 7 self-awareness preamble prepended so the LLM always
        knows what it is part of and how its bounded authority works."""
        prompt = _SYSTEM_PROMPT
        if (niche is not None
                and cfg_get(self.config, "ai_research_mode_enabled", True)):
            try:
                niche_prompt = niche.researcher_system_prompt
                if niche_prompt:
                    prompt = niche_prompt
            except Exception:  # noqa: BLE001 — fall back to generic
                pass
        return _SELF_AWARENESS_PREAMBLE + prompt

    @staticmethod
    def _web_search_tool_definition() -> dict:
        return {
            "name": "web_search",
            "description": (
                "Search the web for narrow, intentional fact-checks the quant "
                "model and data sources can't see: withdrawals, roster changes, "
                "scandals, recent form. Each call has per-purpose rate limits "
                "and TTL caching. Only call this when an external fact would "
                "materially change the prediction. Always pass 'purpose' so "
                "usage is tracked and rate-limited correctly."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string",
                              "description": "Concise search query, 3-10 words."},
                    "purpose": {
                        "type": "string",
                        "enum": [
                            "event_registration",
                            "roster_change",
                            "breaking_news",
                            "data_source_discovery",
                        ],
                        "description": (
                            "Why this search is needed. Determines rate limit "
                            "and cache TTL. Use the narrowest applicable "
                            "category."),
                    },
                },
                "required": ["query", "purpose"],
            },
        }

    def _execute_web_search(self, niche: str, subject: str, query: str,
                            purpose: str = "breaking_news",
                            market_id: str | None = None) -> dict:
        """Adapter from the AI tool call to the shared WebSearch wrapper. Builds
        the purpose-scoped context the wrapper keys its rate limits and cache on,
        then delegates. All caching/rate-limiting lives in WebSearch — this layer
        owns no HTTP, cache, or rate-limit logic of its own (SRP)."""
        if not query:
            return {"results": [], "note": "empty query"}
        if self.web_search_fn is None:
            return {"results": [],
                    "note": "web search not configured in this deployment"}
        context = {
            "niche": niche,
            "purpose": purpose,
            "market_id": market_id,
            # The subject (player_a / team_a) scopes roster_change rate limits.
            "team": subject,
            # Niche doubles as the data_source_discovery category scope.
            "category": niche,
        }
        result = self.web_search_fn(query, context)
        # Sprint 10 §C3: record this call against the market so the dashboard can
        # show what the AI looked up. Best-effort — recording must never break a
        # prediction. Skipped for searches the wrapper itself refused (disabled /
        # rate-limited / errored) since those weren't real lookups.
        if (self.memory is not None and isinstance(result, dict)
                and not result.get("disabled") and not result.get("rate_limited")
                and not result.get("error")):
            try:
                self.memory.record_web_search_call(
                    market_id=market_id, niche=niche, query=query,
                    purpose=purpose, cache_hit=bool(result.get("cached")),
                    snippet=self._first_snippet(result.get("results")))
            except Exception:  # noqa: BLE001 — visibility logging is best-effort
                log.debug("ai_web_search: record_web_search_call failed",
                          exc_info=True)
        return result

    @staticmethod
    def _first_snippet(results) -> str:
        """First result's snippet (or title), for the dashboard Searches panel."""
        for item in (results or []):
            if isinstance(item, dict):
                snip = item.get("snippet") or item.get("title") or ""
                if snip:
                    return str(snip)[:200]
        return ""

    def _dispatch_web_search(self, query: str,
                             context: dict | None = None) -> dict:
        """Called when the per-prediction AI invokes its web_search tool.

        Routes through the shared ``audit.web_search.WebSearch`` instance so
        rate limits, cache TTLs, and budget tracking are centralized (one cache,
        one rate limiter — shared with the auditor). The purpose is read from the
        context; it defaults to 'breaking_news', the broadest AI-research
        category. Never raises — a failed search degrades to empty results."""
        if self._web_search is None:
            return {"results": [],
                    "note": "web search not configured in this deployment"}
        ctx = context or {}
        purpose = ctx.get("purpose", "breaking_news")
        try:
            return self._web_search.search(
                query=query,
                context={
                    "niche": ctx.get("niche", "unknown"),
                    "market_id": ctx.get("market_id"),
                    "team": ctx.get("team"),
                    "category": ctx.get("category", ctx.get("niche", "unknown")),
                },
                purpose=purpose,
            )
        except Exception as exc:  # noqa: BLE001 — a search failure ≠ a failed AI call
            log.exception("ai_web_search: dispatch failed for query=%r",
                          query[:80])
            return {"results": [], "error": str(exc)[:200]}

    def _build_prompt(self, prediction: Prediction, market: Market,
                      standalone: bool = False) -> str:
        sources = {n: s.description for n, s in all_sources().items()}
        memory_block = self._memory_context_block(prediction, market)
        if standalone:
            # No quant baseline: the quant abstained on this subject. The AI
            # produces the estimate from scratch with appropriately reduced
            # confidence; the ±band clamp does not apply, so any probability is
            # accepted.
            return (
                f"Market: {market.title!r} (id {market.market_id}, venue "
                f"{market.venue}, yes_bid={market.yes_bid}, "
                f"yes_ask={market.yes_ask})\n"
                f"Niche: {prediction.niche}\n"
                "NO QUANT BASELINE: the quantitative model abstained on this "
                "market (it could not confidently resolve the subject). You are "
                "producing the probability from scratch via your own research. "
                "There is no ±band clamp in this mode, so set "
                "adjusted_probability to your best full-range estimate. Be "
                "honest about uncertainty: with no quant spine, your confidence "
                "should reflect the absence of a model baseline.\n\n"
                f"{memory_block}"
                f"Available data sources: {json.dumps(sources)}\n\n"
                "Research the market, then call record_decision with your "
                "probability, plain-English reasoning, the evidence you used, "
                "and any data you wish you had."
            )
        return (
            f"Market: {market.title!r} (id {market.market_id}, venue "
            f"{market.venue}, yes_bid={market.yes_bid}, yes_ask={market.yes_ask})\n"
            f"Niche: {prediction.niche}\n"
            f"Quant model: {prediction.model_name}\n"
            f"Quant probability (YES): {prediction.quant_prob:.4f} "
            f"(confidence {prediction.confidence:.2f})\n"
            f"Quant rationale: {prediction.rationale}\n"
            f"Features: {json.dumps(prediction.features, default=str)}\n\n"
            f"{self._calibration_block(prediction)}"
            f"{memory_block}"
            f"Available data sources: {json.dumps(sources)}\n\n"
            "Check for material information the quant model can't see, then "
            "call record_decision with your verdict, plain-English reasoning, "
            "the evidence you used, and any data you wish you had. Adjustments "
            "outside the allowed band are clamped by the system, so don't "
            "bother exceeding it."
        )

    @staticmethod
    def _calibration_block(prediction: Prediction) -> str:
        """The quant model's objective confidence breakdown — so the AI sees the
        model's track record (or lack of one) on every prediction and weights
        its own judgment accordingly (Sprint 7 §4/§7)."""
        comps = getattr(prediction, "confidence_components", None) or {}
        if not comps:
            return ""
        notes = "; ".join(comps.get("notes", []) or [])
        return (
            "Quant calibration (how proven this model is — lean on external "
            "evidence when calibration is weak/unproven, defer to the quant as "
            "it matures):\n"
            f"  feature_completeness={comps.get('feature_completeness')}, "
            f"calibration={comps.get('calibration')}, "
            f"sample_size_factor={comps.get('sample_size_factor')}, "
            f"overall={comps.get('overall')}"
            + (f" — {notes}" if notes else "") + "\n\n")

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
    def _niche_research_tools(niche) -> dict:
        """The active niche's extra research tools, or {}. Never raises — a
        broken niche hook degrades to the generic tools only."""
        if niche is None:
            return {}
        try:
            tools = niche.research_tools()
        except Exception:  # noqa: BLE001 — a bad hook ≠ a failed prediction
            log.exception("ai_orchestrator: niche.research_tools() failed")
            return {}
        return tools if isinstance(tools, dict) else {}

    @staticmethod
    def _execute_niche_tool(niche_tools: dict, name: str,
                            tool_input) -> dict | list:
        """Dispatch a niche tool call through its registered handler. Generic:
        looks the handler up by name, never branches on the niche. A missing
        handler or a handler error degrades to an error payload, never a crash."""
        spec = niche_tools.get(name) or {}
        handler = spec.get("handler") if isinstance(spec, dict) else None
        if handler is None:
            return {"error": f"no handler registered for tool {name!r}"}
        try:
            return handler(dict(tool_input or {}))
        except Exception as exc:  # noqa: BLE001 — a tool failure ≠ a failed call
            log.info("ai_orchestrator: niche tool %s failed: %s", name, exc)
            return {"error": str(exc)[:200]}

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

    def _extract_decision(self, response) -> dict:
        """Fallback structured-output call: re-ask for the decision via a FORCED
        tool call when the model didn't record one in the main loop. tool_use
        guarantees the argument matches the schema — no prose preambles, no JSON
        parsing errors (the Sprint 4 fix). Uses the cheap ``decision`` tier."""
        text = "".join(b.text for b in response.content if b.type == "text")
        final, _ = self.llm.create(
            "decision",
            max_tokens=1200,
            tools=[RECORD_DECISION_TOOL],
            tool_choice={"type": "tool", "name": "record_decision"},
            messages=[{
                "role": "user",
                "content": ("Record your decision for this market using the "
                            "record_decision tool. If no adjustment is needed, "
                            "use adjusted_probability null and veto false. "
                            "Always fill summary (one line), key_points (2-5 "
                            "bullets), quant_flags (problems with the quant "
                            "baseline, or empty), evidence_used, and "
                            "data_wishlist.\n\n"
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
                      sources_queried: tuple = (),
                      standalone: bool = False) -> AIAdjustment:
        max_adj = cfg_get(self.config, "ai_max_abs_adjustment", 0.08)
        allow_veto = cfg_get(self.config, "ai_allow_veto", True)
        quant = prediction.quant_prob

        requested = decision.get("adjusted_probability")
        veto = bool(decision.get("veto", False)) and allow_veto
        clamped = False
        if standalone:
            # No quant baseline → accept the AI's full-range estimate (only the
            # hard [0,1] guard applies). A null estimate means the AI declined to
            # price: publishing 0.5 (a coin flip) on a market the quant already
            # abstained on is itself a fabricated number — exactly what standalone
            # mode promises never to do. Signal "no estimate" (None) so the caller
            # skips the market instead (S4).
            if requested is None:
                applied = None
            else:
                requested = float(requested)
                applied = min(max(requested, 1e-4), 1 - 1e-4)
        elif requested is None:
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
            summary=str(decision.get("summary", ""))[:200],
            key_points=tuple(
                str(k)[:200] for k in (decision.get("key_points") or [])
                if k)[:5],
            quant_flags=tuple(
                str(q)[:200] for q in (decision.get("quant_flags") or [])
                if q)[:3],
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
