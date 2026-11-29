"""Adaption Responses API provider (https://docs.adaptionlabs.ai/inference-stacks/quickstart/).

Uses documented features only: client.responses.create(model, instructions, input, tools),
flat function tools, `function_call` output items and `function_call_output` input items.
The API key is read by the SDK from ADAPTION_API_KEY; it is never logged.
"""
from __future__ import annotations

import os
import time

from frostpilot.llm.base import LLMProvider, LLMResponse, ToolCall, ToolOutput

# credits per 1M tokens for glm-5.3-flash (docs models page, 2026-11-28); used only if the API omits cost
PRICES = {"glm-5.3-flash": (0.15, 0.50)}


class AdaptionProvider(LLMProvider):
    name = "adaption"

    def __init__(self, model: str, timeout_s: float = 45.0):
        if not os.getenv("ADAPTION_API_KEY"):
            raise RuntimeError("ADAPTION_API_KEY is not set; use --policy deterministic for keyless runs")
        from adaption import Adaption
        self.client = Adaption(timeout=timeout_s, max_retries=1)
        self.model = model
        self.history: list = []
        self.instructions = ""
        self.tools: list[dict] = []

    def start(self, instructions: str, user_message: str, tools: list[dict]) -> None:
        self.instructions, self.tools = instructions, tools
        self.history = [{"role": "user", "content": user_message}]

    def step(self, tool_outputs: list[ToolOutput], notice: str | None = None) -> LLMResponse:
        inp = list(self.history)  # history is only committed after a successful call (safe to retry)
        for o in tool_outputs:
            inp.append({"type": "function_call_output", "call_id": o.call_id, "output": o.output})
        if notice:
            inp.append({"role": "user", "content": f"[runtime notice] {notice}"})
        t0 = time.perf_counter()
        resp = self.client.responses.create(model=self.model, instructions=self.instructions, input=inp,
                                            tools=self.tools, temperature=0.2)
        latency = (time.perf_counter() - t0) * 1000
        if getattr(resp, "status", "completed") not in ("completed", None):
            raise RuntimeError(f"response status {resp.status}: {getattr(resp, 'error', None)}")
        self.history = inp + list(resp.output)
        calls = [ToolCall(call_id=i.call_id, name=i.name, arguments_json=i.arguments or "{}")
                 for i in resp.output if getattr(i, "type", None) == "function_call"]
        u = getattr(resp, "usage", None)
        tin = getattr(u, "input_tokens", None) if u else None
        tout = getattr(u, "output_tokens", None) if u else None
        cost = getattr(u, "cost", None) if u else None
        if cost is None and tin is not None and self.model in PRICES:
            pi, po = PRICES[self.model]
            cost = (tin * pi + (tout or 0) * po) / 1e6
        return LLMResponse(text=resp.output_text or "", calls=calls, tokens_in=tin, tokens_out=tout,
                           cost_credits=float(cost) if cost is not None else None, latency_ms=latency)
