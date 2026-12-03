"""The 10 challenge scenarios, run against the real agent, API and database with
a scripted LLM (so they run in CI without keys). `python -m simulator --live`
runs the same scenarios and checks with the real Groq models."""

import pytest

from simulator.harness import claims_success, run_scenario
from simulator.scenarios import SCENARIOS


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: f"{s.id:02d}-{s.key}")
async def test_scenario(scenario):
    result = await run_scenario(scenario, "scripted")
    failed = [f"{c.name}: {c.detail}" for c in result.checks if not c.passed]
    assert result.error is None, result.error
    assert not failed, failed
    assert not result.env.false_confirmation()
    assert not result.env.ungrounded_numbers(), result.env.ungrounded_numbers()


@pytest.mark.parametrize("apostrophe", ["'", "\u2019"])
def test_checks_accept_curly_apostrophes(apostrophe):
    # Live models often write "couldn’t"; a negated reply must not count as a claimed booking.
    assert not claims_success(f"Sorry, I couldn{apostrophe}t get that booked right now.")
    assert claims_success("You're booked for 11 AM tomorrow.")


def test_grouped_numbers_count_as_grounded():
    from types import SimpleNamespace

    from simulator.harness import Env

    env = Env.__new__(Env)
    env.session = SimpleNamespace(current_agent=SimpleNamespace(instructions=""))
    env.events = [{"type": "user", "text": "My number is 98765 43210."},
                  {"type": "say", "text": "I'll call you back on 9876543210."}]
    assert env.ungrounded_numbers() == []
