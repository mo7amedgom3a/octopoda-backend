"""The eval harness itself runs (scripted model) and the scripted agents meet the gates."""

import pytest

from app.modules.agents.application.skills.answers import outcome_block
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


def test_the_outcome_block_only_lists_surviving_notes() -> None:
    report = {
        "notes": ["Add `lambda writer`", "`queue`: encrypt messages"],
        "review": {"dropped": ["Add `lambda ghost` — not valid"]},
        "cost": {"currentCents": 100, "proposedCents": 150, "deltaCents": 50},
    }
    text = outcome_block("prp_1", report)
    assert "Add `lambda writer`" in text and "encrypt messages" in text
    assert "ghost" in text and "Not included" in text
    assert "Nothing changes until you accept" in text


def test_the_outcome_block_is_explicit_when_nothing_was_proposed() -> None:
    text = outcome_block(None, {"review": {"reasons": ["OCTO_WH_400: invalid"]}, "advice": []})
    assert "No proposal was prepared" in text and "OCTO_WH_400" in text
