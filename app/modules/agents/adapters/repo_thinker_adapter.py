"""A9's model access over the graph's ``Thinker`` (routing, metering, budget, repair retry)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from app.modules.agents.application.budget import RunMeter
from app.modules.agents.graph.models import ModelRouter, Thinker
from app.modules.agents.ports.outbound import JsonDict, RepoThinker

AGENT = "repo"


class _Emitter:
    """No stream target: A9 reports its steps through the sync report, not the chat WS."""

    async def node(self, name: str, *, agent: str, detail: JsonDict | None = None) -> None:
        return None

    async def token(self, text: str) -> None:
        return None


class ThinkerRepoThinker:
    def __init__(self, thinker: Thinker) -> None:
        self._thinker = thinker

    def available(self) -> bool:
        return self._thinker.available(AGENT)

    async def structured(
        self, schema: type[BaseModel], *, node: str, system: str, user: str
    ) -> BaseModel | None:
        return await self._thinker.structured(schema, agent=AGENT, node=node, system=system, user=user)


class ModelRepoThinkers:
    """``RepoThinkers`` over the configured provider; one meter per run."""

    def __init__(
        self,
        router: ModelRouter,
        *,
        prices: dict[str, tuple[int, int]] | None = None,
        emit: Any | None = None,
    ) -> None:
        self._router = router
        self._prices = prices or {}
        self._emit = emit or _Emitter()

    def for_run(self, *, budget_tokens: int) -> RepoThinker:
        meter = RunMeter(budget=budget_tokens, prices=self._prices)
        return ThinkerRepoThinker(Thinker(self._router, meter, self._emit))


__all__ = ["ModelRepoThinkers", "ThinkerRepoThinker"]
