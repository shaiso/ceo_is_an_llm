# -*- coding: utf-8 -*-
"""Командные тесты Л11, вариант 4 (budget_memory). Без сети, на FakeLLM и CompanySim."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from company.agent import compute_day_state, run_day_agent, run_episode
from company.runner import compute_pass_k, save_run_artifacts
from company.scenarios import generate_company_profile, generate_scenarios
from company.sim import CompanySim
from company.tools import ToolContext, build_registry, default_order_policy
from tests.fakes import FakeLLM
from tools.analyze_traces import analyze

TEAM = "team_12"


def make_ctx(days: int = 10):
    profile = generate_company_profile(4, TEAM)
    sc = generate_scenarios(4, TEAM, "dev", count=1, days=days)[0]
    sim = CompanySim(profile, sc)
    return sim, build_registry(4), ToolContext(sim=sim, trace_id="t_team", approve=default_order_policy)


def test_save_note_drops_stale_keys_instead_of_overflow():
    sim, reg, ctx = make_ctx()
    for i in range(3):
        assert "result" in reg.call("save_note", {"key": "k%d" % i, "value": "x" * 500}, ctx)
    sim.commit_day()

    obs = reg.call("save_note", {"key": "k3", "value": "x" * 500}, ctx)
    assert obs["result"]["dropped_stale_keys"] == ["k0"]
    assert obs["result"]["memory_used_bytes"] <= 1600
    assert list(sim.notes) == ["k1", "k2", "k3"]


def test_save_note_same_day_overflow_keeps_old_notes():
    sim, reg, ctx = make_ctx()
    for i in range(3):
        reg.call("save_note", {"key": "k%d" % i, "value": "x" * 500}, ctx)

    obs = reg.call("save_note", {"key": "k3", "value": "x" * 500}, ctx)
    assert "error" in obs and obs["retry"] is False
    assert list(sim.notes) == ["k0", "k1", "k2"]


def test_accept_contract_checks_stock_transit_and_cash():
    sim, reg, ctx = make_ctx()
    offer = next(r for r in sim.get_reports() if "offer_details" in r)
    sim.batches.clear()
    sim.cash = 0.0
    obs = reg.call("accept_contract", {"event_id": offer["event_id"]}, ctx)
    assert "error" in obs and obs["retry"] is False
    assert offer["event_id"] not in sim.contracts

    sim, reg, ctx = make_ctx()
    obs = reg.call("accept_contract", {"event_id": offer["event_id"]}, ctx)
    assert obs["result"]["contract_id"] == offer["event_id"]


def test_call_budget_caps_llm_calls_per_day_and_episode():
    profile = replace(generate_company_profile(4, TEAM), llm_call_budget=3)
    sc = generate_scenarios(4, TEAM, "dev", count=1, days=4)[0]
    # день без commit_day: модель только читает состояние
    llm = FakeLLM([{"tool": "get_state", "args": {}}] * 3)

    run = run_episode(llm, profile, sc)
    assert run.result.llm_calls == 3
    assert run.day_statuses == ["limit_steps", "limit_budget", "limit_budget", "limit_budget"]
    assert run.result.days_completed == 4


def test_agent_fixes_args_after_retry_within_two_calls():
    sim, reg, ctx = make_ctx()
    llm = FakeLLM([
        {"tool": "place_order", "args": {"supplier_id": "S1", "qty": 0}},
        {"tools": [
            {"tool": "place_order", "args": {"supplier_id": "S1", "qty": 10}},
            {"tool": "commit_day", "args": {"note": "исправили объём"}},
        ]},
    ])
    out = run_day_agent(llm, reg, ctx, "system")
    assert out.status == "committed"
    assert out.steps[0].observation["retry"] is True
    assert out.steps[1].observation["result"]["qty"] == 10
    assert len(llm.calls) == 2


def test_repeated_place_order_in_one_day_is_idempotent():
    sim, reg, ctx = make_ctx()
    order = {"tool": "place_order", "args": {"supplier_id": "S1", "qty": 10}}
    llm = FakeLLM([{"tools": [order, order, {"tool": "commit_day", "args": {}}]}])

    out = run_day_agent(llm, reg, ctx, "system")
    assert out.status == "committed"
    assert out.steps[1].observation["result"]["repeated"] is True
    assert len(sim.in_transit) == 1
    assert sim.history[0].purchase_spend == round(10 * sim.suppliers["S1"].unit_cost, 2)


def test_day_without_commit_is_auto_committed():
    profile = generate_company_profile(4, TEAM)
    sc = generate_scenarios(4, TEAM, "dev", count=1, days=3)[0]
    llm = FakeLLM(["думаю"] * 3)

    run = run_episode(llm, profile, sc)
    assert run.day_statuses == ["no_commit"] * 3
    assert run.result.days_completed == 3
    assert [d["status"] for d in run.trace] == ["no_commit"] * 3


def test_compute_day_state_reports_budget_and_memory():
    sim, reg, ctx = make_ctx()
    reg.call("save_note", {"key": "b2b", "value": "B2B-01 до дня 4"}, ctx)

    state = compute_day_state(sim, llm_calls_used=5)
    assert state["budget"]["llm_calls_remaining"] == 17
    assert state["budget"]["memory_used_bytes"] == len("b2b".encode()) + len("B2B-01 до дня 4".encode())
    assert state["today_b2b_offers"][0]["feasible"] is True


def test_analyze_traces_counts_reads_retries_and_pass_k(tmp_path: Path):
    profile = generate_company_profile(4, TEAM)
    sc = generate_scenarios(4, TEAM, "dev", count=1, days=2)[0]
    llm = FakeLLM([
        {"tools": [
            {"tool": "get_state", "args": {}},
            {"tool": "place_order", "args": {"supplier_id": "S1", "qty": 0}},
        ]},
        {"tools": [
            {"tool": "get_state", "args": {"scope": "sales"}},
            {"tool": "place_order", "args": {"supplier_id": "S1", "qty": 10}},
            {"tool": "commit_day", "args": {}},
        ]},
        "ок",
    ])
    run = run_episode(llm, profile, sc, agent_name="v1")
    tag_dir = tmp_path / "v1"
    save_run_artifacts(tag_dir / "run_1", profile, [run.result], traces={sc.scenario_id: run.trace})
    (tag_dir / "pass_k.json").write_text(json.dumps(compute_pass_k([], [[run.result]])), encoding="utf-8")

    report = analyze(tag_dir)
    r = report["runs"][0]
    assert r["llm_calls"] == 3
    assert r["llm_calls_cost_rub"] == 360.0
    assert r["tools"]["get_state"] == 2
    assert (r["reads"], r["repeated_reads"]) == (2, 1)
    assert (r["retry_true"], r["retry_fixed"], r["retry_false"]) == (1, 1, 0)
    assert r["day_statuses"] == {"committed": 1, "no_commit": 1}
    assert report["pass_k"]["k"] == 1
