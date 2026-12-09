import pytest

from tools.eval_traces import inspect_case, variant4_checks


@pytest.mark.parametrize("calls,status", [(22, "pass"), (23, "fail"), (None, "unknown")])
def test_episode_budget(calls, status):
    records = variant4_checks([], {"llm_calls": calls}, {"llm_call_budget": 22})
    assert records[0]["status"] == status


def step(index, tool, **result):
    return {"step": index, "tool": tool, "observation": {"result": result}}


@pytest.mark.parametrize("missed,status", [(0, "pass"), (5, "fail"), (None, "unknown")])
def test_delivery_shared_deadline(missed, status):
    steps = [step(i, "accept_contract", contract_id=name, repeated=False, due_day=2)
             for i, name in enumerate(("one", "two"), 1)]
    steps.append(step(3, "accept_contract", contract_id="one", repeated=True))
    days = [{"day": 1, "steps": steps}, {"day": 2, "steps": []}]
    episode = {"daily": [{"day": 2, "b2b_missed": missed}]}
    _, delivery = variant4_checks(days, episode, {})
    assert (delivery["status"], delivery["day"]) == (status, 2)
    assert "one, two" in delivery["detail"]


def test_budget_stop_is_a_valid_day_without_explicit_commit():
    case = inspect_case([{"day": 1, "status": "limit_budget", "steps": []}], 1, 4, "test")
    assert case["trace"]["day_statuses"] == {"limit_budget": 1}
    assert case["invariants"]["explicit_commit"]["failed"] == 1


def test_contract_outside_known_horizon_or_truncated_trace():
    days = [{"day": 1, "steps": [step(1, "accept_contract", contract_id="A", due_day=4, repeated=False)]}]
    assert variant4_checks(days, {}, {}, horizon=3)[1]["status"] == "fail"
    assert variant4_checks(days, {}, {})[1]["status"] == "unknown"


def test_repeated_read_requires_same_observation_within_day():
    steps = [step(1, "get_state", stock=10), step(2, "get_state", stock=9),
             step(3, "get_state", stock=9), step(4, "commit_day", day_closed=1)]
    case = inspect_case([{"day": 1, "status": "committed", "steps": steps}], 1, 4, "test")
    assert case["steps"]["repeat_reads"] == 1
