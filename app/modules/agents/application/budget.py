"""Token budget and model-call accounting of one run (A-AG-01).

Every model call is recorded (agent, node, model, tokens, latency, cost). Once the run has used its
budget, ``exhausted`` turns true and the runtime finishes with the deterministic skills instead of
calling the model again: a run over budget still answers, it just stops thinking aloud.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.modules.agents.ports.outbound import JsonDict

ERROR_BUDGET = "OCTO_AGENT_429_BUDGET"


@dataclass(slots=True)
class RunMeter:
    budget: int
    #: model → (micros per 1k input tokens, micros per 1k output tokens)
    prices: dict[str, tuple[int, int]] = field(default_factory=dict)
    input_tokens: int = 0
    output_tokens: int = 0
    cost_micros: int = 0
    calls: list[JsonDict] = field(default_factory=list)

    @property
    def used(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def exhausted(self) -> bool:
        return self.budget > 0 and self.used >= self.budget

    @property
    def remaining(self) -> int:
        return max(0, self.budget - self.used) if self.budget > 0 else 1 << 30

    def record(
        self,
        *,
        agent: str,
        node: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        latency_ms: int,
    ) -> JsonDict:
        price_in, price_out = self.prices.get(model, (0, 0))
        cost = (input_tokens * price_in + output_tokens * price_out) // 1000
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cost_micros += cost
        call = {
            "agent": agent,
            "node": node,
            "model": model,
            "inputTokens": input_tokens,
            "outputTokens": output_tokens,
            "latencyMs": latency_ms,
            "costMicros": cost,
        }
        self.calls.append(call)
        return call


def parse_prices(raw: dict[str, list[int]]) -> dict[str, tuple[int, int]]:
    return {model: (int(pair[0]), int(pair[1])) for model, pair in raw.items() if len(pair) == 2}  # noqa: PLR2004


__all__ = ["ERROR_BUDGET", "RunMeter", "parse_prices"]
