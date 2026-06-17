"""Shared Anthropic client wrapper — the one place that talks to the model API.

Single responsibility: own HOW we call Anthropic efficiently, so the call sites
own only WHAT they ask. It centralizes three concerns that were previously
duplicated across the orchestrator, auditor, matcher, and web-search:

  * Model selection by logical role (delegated to ``config.model_policy``), so
    no caller hardcodes a slug.
  * Prompt caching: the static prefix (system prompt + tool definitions) is
    tagged with ``cache_control: ephemeral`` so repeated calls within a tool
    loop and across a niche's markets bill cached input at a fraction of base.
  * Lazy client construction, so the whole system still imports and runs without
    the ``anthropic`` package or an API key (callers degrade gracefully).

It deliberately does NOT own budget accounting — each subsystem keeps its own
``LLMBudget`` instance (the budget-isolation invariant). ``create`` returns the
resolved model so callers can record a tier-appropriate cost estimate.
"""

from __future__ import annotations

import copy
from typing import Any, Optional

from config.model_policy import cost_for, model_for


def _cacheable_system(system: Any) -> Any:
    """Wrap a system prompt so its (large, static) text is cached. Accepts a
    plain string or an already-structured content-block list."""
    if isinstance(system, str):
        return [{"type": "text", "text": system,
                 "cache_control": {"type": "ephemeral"}}]
    if isinstance(system, list) and system:
        blocks = copy.deepcopy(system)
        last = blocks[-1]
        if isinstance(last, dict):
            last["cache_control"] = {"type": "ephemeral"}
        return blocks
    return system


def _cacheable_tools(tools: Any) -> Any:
    """Mark the end of the tool-definitions block as a cache breakpoint. Only
    plain custom-tool dicts get the marker; server tool specs are left intact."""
    if not isinstance(tools, list) or not tools:
        return tools
    out = copy.deepcopy(tools)
    last = out[-1]
    if isinstance(last, dict):
        last["cache_control"] = {"type": "ephemeral"}
    return out


class LLMClient:
    """Thin, cache-aware wrapper over ``anthropic.Anthropic``.

    Construct once and inject into every AI subsystem. ``client`` may be passed
    in for tests (a fake exposing ``messages.create``); otherwise it is built
    lazily on first use."""

    def __init__(self, config, client=None) -> None:
        self.config = config
        self._client = client

    def _get_client(self):
        if self._client is None:
            import anthropic
            self._client = anthropic.Anthropic()
        return self._client

    def model_for(self, role: str) -> str:
        return model_for(self.config, role)

    def cost_for(self, role: str) -> float:
        return cost_for(self.config, role)

    def create(self, role: str, *, messages: list, max_tokens: int,
               system: Optional[Any] = None, tools: Optional[list] = None,
               tool_choice: Optional[dict] = None, cache: bool = True):
        """Make one Anthropic call for ``role``. Returns ``(response, model)``.

        ``cache`` (default True) tags the system prompt and tool definitions as
        ephemeral cache breakpoints. Pass ``cache=False`` for tiny one-off calls
        (e.g. the credit probe) where caching buys nothing."""
        client = self._get_client()
        model = model_for(self.config, role)
        kwargs: dict = {"model": model, "max_tokens": max_tokens,
                        "messages": messages}
        if system is not None:
            kwargs["system"] = _cacheable_system(system) if cache else system
        if tools:
            kwargs["tools"] = _cacheable_tools(tools) if cache else tools
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice
        response = client.messages.create(**kwargs)
        return response, model
