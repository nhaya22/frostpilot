"""Provider-independent LLM interface used by LLMPolicy."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class ToolCall:
    call_id: str
    name: str
    arguments_json: str


@dataclass
class LLMResponse:
    text: str
    calls: list[ToolCall]
    tokens_in: int | None = None
    tokens_out: int | None = None
    cost_credits: float | None = None
    latency_ms: float = 0.0


@dataclass
class ToolOutput:
    call_id: str
    output: str


class LLMProvider(ABC):
    """Holds its own provider-specific conversation history."""
    name: str = "abstract"
    model: str = ""

    @abstractmethod
    def start(self, instructions: str, user_message: str, tools: list[dict]) -> None: ...

    @abstractmethod
    def step(self, tool_outputs: list[ToolOutput], notice: str | None = None) -> LLMResponse: ...
