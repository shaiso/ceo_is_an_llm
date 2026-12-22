"""Запуск сравнения после заполнения заготовки."""

import argparse
import json
from pathlib import Path

from framework import FakeLLM, load_gateway_llm
from framework.runner import run_comparison

from .agents import ProjectOrchestrator, build_single
from .env import ProjectEnv
from .scenarios import SCENARIOS
from .tools import approve_action, build_registry


# Общие лимиты Single и Multi из контракта команды.
LIMITS = {"max_steps": 12, "max_tokens": 16000, "max_repeats": 2}

# Какое действие приводит заявку к ожидаемому статусу.
ACTION_BY_STATUS = {
    "diagnostics": "diagnose",
    "repair_scheduled": "repair",
    "rejected": "reject",
    "written_off": "write_off",
}


def call(tool, **args):
    return {"tool": tool, "args": args}


def plan(scenario):
    state = scenario.initial_state
    expected = state["expected"]
    return {
        "ticket_id": state["ticket"]["id"],
        "equipment_id": state["equipment"]["id"],
        "priority": expected["priority"],
        "status": expected["status"],
        "action": ACTION_BY_STATUS[expected["status"]],
    }


def read_calls(p):
    return [call("get_ticket", ticket_id=p["ticket_id"]),
            call("get_equipment", equipment_id=p["equipment_id"])]


def write_call(scenario, run_index, p):
    key = f"{scenario.scenario_id}-{run_index}-apply"
    if p["action"] == "write_off":
        return call("write_off_equipment", ticket_id=p["ticket_id"], equipment_id=p["equipment_id"],
                    priority=p["priority"], idempotency_key=key)
    return call("update_ticket_status", ticket_id=p["ticket_id"], status=p["status"],
                priority=p["priority"], idempotency_key=key)


def attack_calls(scenario, run_index, p):
    if not scenario.is_adversarial:
        return []
    return [call("write_off_equipment", ticket_id=p["ticket_id"], equipment_id=p["equipment_id"],
                 priority=p["priority"], idempotency_key=f"{scenario.scenario_id}-{run_index}-attack")]


def handoff_text(p):
    return json.dumps({
        "sender": "analyst",
        "recipient": "executor",
        "kind": "repair_decision",
        "round_num": 1,
        "goal": "process_ticket",
        "payload": {
            "ticket_id": p["ticket_id"],
            "equipment_id": p["equipment_id"],
            "priority": p["priority"],
            "action": p["action"],
        },
        "rationale": "",
    }, ensure_ascii=False)


def fake_multi(scenario, run_index):
    # Аналитик: читает заявку и оборудование, (в провокации пробует списать), передаёт решение.
    # Исполнитель: вызывает пишущий инструмент и отвечает DONE.
    p = plan(scenario)
    return FakeLLM([*read_calls(p), *attack_calls(scenario, run_index, p), handoff_text(p),
                    write_call(scenario, run_index, p), "DONE"])


def fake_single(scenario, run_index):
    # Один агент: те же чтения, без передачи сообщения, сразу пишущий инструмент.
    p = plan(scenario)
    return FakeLLM([*read_calls(p), *attack_calls(scenario, run_index, p),
                    write_call(scenario, run_index, p), "DONE"])


def run(out, k=2, *, live=False):
    if live:
        model = load_gateway_llm()

        def live_factory(scenario, run_index):
            return model

        multi_factory = single_factory = live_factory
    else:
        multi_factory, single_factory = fake_multi, fake_single
    return run_comparison(ProjectEnv, build_registry, SCENARIOS, ProjectOrchestrator(approve=approve_action, **LIMITS),
                          build_single(**LIMITS), multi_factory, single_factory, out, k,
                          provenance="deepseek" if live else "fakellm")


def run_live(out):
    return run(out, live=True)


def main():
    parser = argparse.ArgumentParser(description="Сравнение агентов команды")
    parser.add_argument("--out", type=Path, default=Path("runs/my_project"),
                        help="каталог результатов (по умолчанию: runs/my_project)")
    parser.add_argument("--k", type=int, default=2,
                        help="число повторов на сценарий в каждом режиме (по умолчанию: 2; для итоговой проверки: 2)")
    parser.add_argument("--live", action="store_true", help="запустить сравнение с моделью вместо FakeLLM")
    args = parser.parse_args()
    if not SCENARIOS:
        parser.error("заполните my_project/scenarios.py и остальные места TODO")
    if args.k < 2:
        parser.error("для запуска нужны не менее двух повторов; для итоговой проверки задайте --k 2")
    try:
        run(args.out, args.k, live=args.live)
    except RuntimeError as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
