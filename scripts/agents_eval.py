"""Run the agents eval (A-AG-12) and write the report.

    uv run python -m scripts.agents_eval                  # the configured model router (live)
    uv run python -m scripts.agents_eval --scripted       # offline smoke with the scripted model
    uv run python -m scripts.agents_eval --out docs/agents-eval.md

The live run needs a provider (OPENAI_API_BASE/KEY or the Cloudflare gateway settings); models per
agent come from AGENTS_MODEL_STRONG / AGENTS_MODEL_FAST / AGENTS_MODELS. No database is used.
"""

import argparse
import asyncio
import sys
from pathlib import Path

from app.core.config import get_settings
from app.modules.agents.application.budget import parse_prices
from app.modules.agents.graph.runtime import LangGraphRuntime
from app.modules.agents.infrastructure.llm import GatewayModelRouter
from app.modules.agents.testing.eval import EvalReport, run_eval
from app.modules.agents.testing.fake_llm import ScriptedRouter

DEFAULT_OUT = Path(__file__).resolve().parents[2] / "docs" / "agents-eval.md"


async def _evaluate(*, scripted: bool) -> EvalReport | None:
    settings = get_settings()
    if scripted:
        runtime = LangGraphRuntime(ScriptedRouter())
    else:
        router = GatewayModelRouter(settings)
        if not router.configured:
            return None
        runtime = LangGraphRuntime(
            router,
            token_budget=settings.agents_run_token_budget,
            prices=parse_prices(settings.agents_model_prices),
            max_tool_steps=settings.agents_max_tool_steps,
        )
    return await run_eval(runtime)


def main(*, scripted: bool, out: Path) -> int:
    report = asyncio.run(_evaluate(scripted=scripted))
    if report is None:
        print("No model provider configured (see --help); use --scripted for an offline run.")
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report.markdown(), encoding="utf-8")
    print(report.markdown())
    print(f"Wrote {out}")
    return 0 if report.valid_proposal_rate >= 0.7 else 1  # noqa: PLR2004 - the A-AG-06 gate


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scripted", action="store_true", help="use the scripted model (no provider)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    sys.exit(main(scripted=args.scripted, out=args.out))
