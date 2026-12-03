"""The 10 challenge scenarios, run against the real agent, API and database with
a scripted LLM (so they run in CI without keys). `python -m simulator --live`
runs the same scenarios and checks with the real Groq models."""

import pytest

from simulator.harness import run_scenario
from simulator.scenarios import SCENARIOS


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: f"{s.id:02d}-{s.key}")
async def test_scenario(scenario):
    result = await run_scenario(scenario, "scripted")
    failed = [f"{c.name}: {c.detail}" for c in result.checks if not c.passed]
    assert result.error is None, result.error
    assert not failed, failed
    assert not result.env.false_confirmation()
    assert not result.env.ungrounded_numbers(), result.env.ungrounded_numbers()
