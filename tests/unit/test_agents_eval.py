"""The eval harness itself runs (scripted model) and the scripted agents meet the gates."""

import pytest

from app.modules.agents.graph.runtime import LangGraphRuntime
from app.modules.agents.mock.runtime import MockRuntime
from app.modules.agents.testing.eval import CASES, run_eval
from app.modules.agents.testing.fake_llm import ScriptedRouter


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "runtime", [MockRuntime(), LangGraphRuntime(ScriptedRouter())], ids=["mock", "langgraph"]
)
async def test_eval_cases_pass(runtime: object) -> None:
    report = await run_eval(runtime)  # type: ignore[arg-type]
    failed = [(item.case.name, item.problems, item.error) for item in report.results if not item.passed]
    assert failed == []
    assert report.valid_proposal_rate >= 0.7
    assert len(report.results) == len(CASES) == 10
    markdown = report.markdown()
    assert "Valid-proposal rate" in markdown and "| classify |" in markdown
