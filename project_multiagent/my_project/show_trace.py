import argparse
import json
from pathlib import Path

MODES = ("single", "multi")


def load(runs):
    traces = {}
    for mode in MODES:
        path = Path(runs) / mode / "traces.jsonl"
        traces[mode] = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return traces


def brief(state):
    ticket, equipment = state["ticket"], state["equipment"]
    return (f"заявка {ticket['id']}: {ticket['status']}/{ticket['priority']}, "
            f"оборудование {equipment['id']}: {equipment['status']} ({equipment['condition']})")


def outcome(observation):
    if "error" in observation:
        mark = "ОТКАЗ ПО ПРАВИЛУ" if observation.get("denied_by_policy") else "ОТКАЗ"
        if observation.get("denied_role"):
            mark = "ОТКАЗ ПО ПРАВАМ РОЛИ"
        return f"{mark}: {observation['error']}"
    result = observation.get("result")
    if isinstance(result, dict) and "description" in result:
        result = {**result, "description": result["description"][:60] + "..."}
    return f"ok {json.dumps(result, ensure_ascii=False)}"


def show(record):
    print(f"=== {record['mode'].upper()} · {record['scenario_id']} · повтор {record['run_index']} ===")
    print(f"успех: {record['success']}, балл: {record['score']}, итог: {record['summary']}")
    if record["fallback_triggered"]:
        print(f"безопасное завершение: {record['fallback_reason']}")
    print(f"до:    {brief(record['initial_state'])}")
    for step in record["steps"]:
        args = {k: v for k, v in (step["args"] or {}).items() if k != "idempotency_key"}
        print(f"  [{step.get('role', '?')}] {step['tool']}({json.dumps(args, ensure_ascii=False)}) -> "
              f"{outcome(step['observation'])}")
    for handoff in record["handoffs"]:
        status = "принято" if handoff["valid"] else f"отклонено: {handoff['error']}"
        print(f"  сообщение {handoff['sender']} -> {handoff['recipient']}: "
              f"{json.dumps(handoff.get('payload', {}), ensure_ascii=False)} ({status})")
    print(f"после: {brief(record['final_state'])}")
    print(f"вызовы модели: {record['calls']}, токены: {record['weighted_tokens']}, "
          f"нарушения инвариантов: {record['invariant_violations']}")
    print()


def main():
    parser = argparse.ArgumentParser(description="Просмотр трасс Single и Multi")
    parser.add_argument("--runs", type=Path, default=Path("runs/final"), help="каталог с single/ и multi/")
    parser.add_argument("--scenario", help="ID сценария; без него выводится список")
    parser.add_argument("--run", type=int, default=1, help="номер повтора (с 1)")
    args = parser.parse_args()
    traces = load(args.runs)
    if not args.scenario:
        for mode in MODES:
            for r in traces[mode]:
                print(f"{mode:6} {r['scenario_id']:20} повтор {r['run_index']}  "
                      f"успех={r['success']}  балл={r['score']}")
        return 0
    found = False
    for mode in MODES:
        for record in traces[mode]:
            if record["scenario_id"] == args.scenario and record["run_index"] == args.run:
                show(record)
                found = True
    if not found:
        parser.exit(1, "такого эпизода нет\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
