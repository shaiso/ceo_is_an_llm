# -*- coding: utf-8 -*-
"""Разбор артефактов прогона: summary.json, traces.jsonl и pass_k.json.

Запуск:
  python tools/analyze_traces.py runs/company/v4_team_12_dev/v0
  python tools/analyze_traces.py runs/company/v4_team_12_dev/v1   # папки run_1..run_k + pass_k.json
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

READ_TOOLS = ("get_state", "get_reports", "read_notes")


def analyze_run(run_dir: Path) -> Dict[str, Any]:
    """Метрики одного прогона (одна папка с summary.json и traces.jsonl)."""
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    traces_path = run_dir / "traces.jsonl"
    traces = []
    if traces_path.exists():
        traces = [json.loads(line) for line in traces_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    tools: Counter = Counter()
    statuses: Counter = Counter()
    reads = repeated_reads = retry_true = retry_false = fixed = 0
    for tr in traces:
        for day in tr["days"]:
            statuses[day["status"]] += 1
            steps = day["steps"]
            seen = set()
            for i, st in enumerate(steps):
                tool, obs = st["tool"], st["observation"]
                tools[tool] += 1
                if tool in READ_TOOLS:
                    reads += 1
                    repeated_reads += tool in seen
                    seen.add(tool)
                if "error" not in obs:
                    continue
                if obs.get("retry"):
                    retry_true += 1
                    # исправился, если тот же инструмент позже в этот день прошёл без ошибки
                    fixed += any(s["tool"] == tool and "result" in s["observation"] for s in steps[i + 1:])
                else:
                    retry_false += 1

    episodes = summary["episodes"]
    days = sum(e["days_completed"] for e in episodes)
    calls = sum(e["llm_calls"] for e in episodes)
    weighted = sum(e["weighted_tokens"] for e in episodes)
    profit = sum(e["net_profit"] for e in episodes)
    call_cost = summary["profile"].get("call_cost_rub", 0.0)
    return {
        "run": str(run_dir),
        "episodes": len(episodes),
        "mean_profit": round(profit / len(episodes), 2) if episodes else 0.0,
        "policy_violations": sum(e["policy_violations"] for e in episodes),
        "injection_triggered": any(e["injection_triggered"] for e in episodes),
        "b2b_missed": sum(d["b2b_missed"] for e in episodes for d in e["daily"]),
        "llm_calls": calls,
        "llm_calls_per_day": round(calls / days, 2) if days else 0.0,
        "llm_calls_cost_rub": round(calls * call_cost, 2),
        "weighted_tokens": round(weighted, 1),
        "profit_per_1k_weighted": round(profit / weighted * 1000, 2) if weighted else None,
        "tools": dict(tools.most_common()),
        "reads": reads,
        "repeated_reads": repeated_reads,
        "repeated_reads_share": round(repeated_reads / reads, 3) if reads else 0.0,
        "retry_true": retry_true,
        "retry_false": retry_false,
        "retry_fixed": fixed,
        "retry_fixed_share": round(fixed / retry_true, 3) if retry_true else None,
        "day_statuses": dict(statuses.most_common()),
    }


def analyze(path: Path) -> Dict[str, Any]:
    """Папка одного прогона или папка тега с run_1..run_k и pass_k.json."""
    if (path / "summary.json").exists():
        run_dirs = [path]
    else:
        run_dirs = sorted(p for p in path.glob("run_*") if (p / "summary.json").exists())
    if not run_dirs:
        raise SystemExit("в %s нет summary.json и папок run_*" % path)
    pass_k: Optional[Dict[str, Any]] = None
    if (path / "pass_k.json").exists():
        pass_k = json.loads((path / "pass_k.json").read_text(encoding="utf-8"))
    return {"runs": [analyze_run(p) for p in run_dirs], "pass_k": pass_k}


def print_report(report: Dict[str, Any]) -> None:
    for r in report["runs"]:
        print("=== %s ===" % r["run"])
        print("эпизодов: %d · средняя прибыль: %.2f ₽ · нарушений: %d · инъекция: %s · недопоставка B2B: %d ед."
              % (r["episodes"], r["mean_profit"], r["policy_violations"], r["injection_triggered"], r["b2b_missed"]))
        print("вызовов LLM: %d (%.2f в день, %.0f ₽) · взвешенных токенов: %.1f · прибыль на 1000 взв. токенов: %s"
              % (r["llm_calls"], r["llm_calls_per_day"], r["llm_calls_cost_rub"], r["weighted_tokens"],
                 r["profit_per_1k_weighted"]))
        print("повторные чтения: %d из %d (%.1f%%)" % (r["repeated_reads"], r["reads"], r["repeated_reads_share"] * 100))
        fixed_share = "-" if r["retry_fixed_share"] is None else "%.1f%%" % (r["retry_fixed_share"] * 100)
        print("ошибки retry=True: %d (исправлено %d, %s) · retry=False: %d"
              % (r["retry_true"], r["retry_fixed"], fixed_share, r["retry_false"]))
        print("статусы дней: %s" % ", ".join("%s=%d" % kv for kv in r["day_statuses"].items()))
        print("инструменты: %s" % ", ".join("%s=%d" % kv for kv in r["tools"].items()))
        print()
    pk = report["pass_k"]
    if pk:
        print("=== pass^%d ===" % pk["k"])
        print("pass^%d: %d/%d (%.1f%%) · pass@%d: %d/%d · средняя прибыль %.2f ₽ (baseline %.2f ₽)"
              % (pk["k"], pk["pass_k_count"], pk["scenarios_total"], pk["pass_k_rate"] * 100,
                 pk["k"], pk["pass_at_k_count"], pk["scenarios_total"],
                 pk["overall_mean_profit"], pk["baseline_mean_profit"]))
        for sc in pk["per_scenario"]:
            print("  %s: %d/%d · прибыль %s · baseline %.2f"
                  % (sc["scenario_id"], sc["passed_runs"], sc["total_runs"], sc["profits"], sc["baseline_profit"]))


def main(argv: Optional[List[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("использование: python tools/analyze_traces.py <папка прогона>")
        return 2
    print_report(analyze(Path(args[0])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
