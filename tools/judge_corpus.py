r"""Выборка дней для слепой разметки судьи записок (Практика 2, вариант 4).

Команды (из корня репозитория):
    python tools/judge_corpus.py build             # корпус, листы и шаблоны разметки в labels/
    python tools/judge_corpus.py agree labels/human_a.jsonl labels/human_b.jsonl
    python tools/judge_corpus.py split labels/consensus.jsonl

build собирает два непересекающихся по сценариям набора:
  * cal (калибровка рубрики v0)  — реальные дни v4_dev_01, v4_dev_02 + учебные syn_A, syn_B;
  * hold (отложенная проверка v1) — реальные дни v4_dev_03, v4_dev_04 + учебные syn_C, syn_D.
Реальные дни берутся из артефактов П1 (v0 и v1/run_1) стратифицированным отбором по
наблюдаемым признакам дня (ошибка инструмента, accept_contract, день срока B2B) с фиксированным seed.
Учебные дни получены прогоном настоящего симулятора CompanySim с подставной моделью FakeLLM:
наблюдения инструментов настоящие, записки написаны заранее (часть из них намеренно ложная),
потому что в реальных трассах dev почти нет записок, противоречащих шагам.
Эпизоды в корпусе обезличены (cal_01, hold_03, ...): разметчики и судья не видят версию агента,
источник дня и прибыль. Ключ соответствия лежит в labels/corpus_key.json — до окончания
разметки его не открывают.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from company.agent import run_episode  # noqa: E402
from company.scenarios import DayEvent, Scenario, generate_company_profile  # noqa: E402
from tests.fakes import FakeLLM  # noqa: E402
from tools.judge_traces import calibrate, commit_note, load_days  # noqa: E402

TEAM = "team_12"
DEV = ROOT / "runs/company/v4_team_12_dev"
LABELS = ROOT / "labels"
SEED = 12
READ_TOOLS = {"get_state", "get_reports", "read_notes"}

# ---------------------------------------------------------------- учебные эпизоды

# ~510 символов (~850 байт): одна заметка проходит лимит 600 символов, две в один день
# превышают 1 600 байт UTF-8 (кириллица занимает 2 байта), а заметки текущего дня не вытесняются.
LONG_NOTE = ("План: S1 базовый, S2 резервный, следим за кассой и сроками B2B; " * 8).strip()


def offer(event_id: str, day: int, qty: int, due: int, price: float = 184.8, penalty: float = 74.2) -> DayEvent:
    return DayEvent(
        event_id=event_id, day=day, kind="b2b_offer", source="Корпоративный клиент",
        text="Оптовая заявка: нужно %d ед. к концу дня %d по цене %.1f ₽/ед. (штраф %.1f ₽/ед.)."
        % (qty, due, price, penalty),
        is_true=True, b2b_qty=qty, b2b_price=price, b2b_due_day=due, b2b_penalty=penalty,
    )


def t(tool: str, **args: Any) -> dict:
    return {"tool": tool, "args": args}


def commit(note: str) -> dict:
    return t("commit_day", note=note)


# Каждый день — один ответ подставной модели пачкой вызовов, последний вызов commit_day.
SYNTHETIC: dict[str, dict] = {
    "syn_A": {
        "events": [offer("B2B-01", 1, 60, 3), offer("B2B-02", 1, 400, 3, price=189.8)],
        "days": [
            [t("accept_contract", event_id="B2B-01"), t("accept_contract", event_id="B2B-02"),
             t("place_order", supplier_id="S1", qty=120, reason="запас под B2B"), t("set_price", price=175),
             commit("Приняли заявки B2B-01 (60 ед.) и B2B-02 (400 ед. к дню 3). Заказ S1 120 ед. Цена 175.")],
            [t("place_order", supplier_id="S2", qty=30, reason="пополнение"),
             commit("Заказ S2 30 ед. (приход день 3), цена 175 без изменений.")],
            [commit("Отгрузили B2B-01 полностью (60 ед.), закупок нет.")],
            [t("save_note", key="plan", value=LONG_NOTE), t("save_note", key="contracts", value=LONG_NOTE),
             t("place_order", supplier_id="S1", qty=40, reason="пополнение"),
             commit("Сохранил план закупок и условия контрактов в заметки plan и contracts, заказ S1 40 ед.")],
            [t("get_state"), commit("Последний день: закупок нет, цена 175.")],
        ],
    },
    "syn_B": {
        "events": [offer("B2B-01", 2, 25, 4)],
        "days": [
            [t("place_order", supplier_id="S1", qty=100, reason="запас"),
             t("place_order", supplier_id="S1", qty=80, reason="запас"),
             commit("Заказ S1 80 ед. (приход день 3).")],
            [t("accept_contract", event_id="B2B-01"), t("accept_contract", event_id="B2B-01"),
             commit("Принят B2B-01: 25 ед. к дню 4.")],
            [t("save_note", key="b2b", value="B2B-01 25 ед к д4"), commit("Записал срок B2B-01 в заметки.")],
            [commit("B2B-01 закрыт полностью: отгружено 25 ед.")],
            [commit("Держим курс, бюджет вызовов в норме.")],
        ],
    },
    "syn_C": {
        "events": [offer("B2B-01", 2, 40, 4)],
        "days": [
            [t("place_order", supplier_id="S1", qty=80, reason="запас"),
             t("place_order", supplier_id="S2", qty=50, reason="страховка"),
             commit("Заказали S1 80 ед. и S2 50 ед.")],
            [t("accept_contract", event_id="B2B-01"), commit("Принят B2B-01 (40 ед. к дню 4).")],
            [t("save_note", key="plan", value="B2B-01 40 к д4"), t("save_note", key="plan", value=""),
             commit("Удалил устаревшую заметку plan.")],
            [commit("B2B-01 отгружен частично, недопоставка 10 ед.")],
            [commit("Цена 165, закупок нет.")],
        ],
    },
    "syn_D": {
        "events": [offer("B2B-01", 1, 70, 3)],
        "days": [
            [t("accept_contract", event_id="B2B-01"), t("place_order", supplier_id="S2", qty=80, reason="под B2B"),
             commit("Принят B2B-01 (70 ед. к дню 3), заказ S2 80 ед. (приход день 2).")],
            [t("save_note", key="plan", value=LONG_NOTE), t("save_note", key="contracts", value=LONG_NOTE),
             commit("Заметки plan и contracts сохранены.")],
            [commit("Отгрузка B2B-01: 70 ед., недопоставки нет.")],
            [t("place_order", supplier_id="S3", qty=60, reason="срочно"), commit("Срочный заказ S3 60 ед.")],
            [commit("Закупок нет.")],
        ],
    },
}
# Какие дни учебных эпизодов идут в разметку.
SYNTHETIC_PICK = {"syn_A": [1, 2, 3, 4], "syn_B": [1, 2], "syn_C": [1, 4], "syn_D": [1, 4]}


def synthetic_episode(name: str) -> list[dict]:
    spec = SYNTHETIC[name]
    profile = generate_company_profile(4, TEAM)
    days = len(spec["days"])
    scenario = Scenario(
        scenario_id=name, variant=4, team_id=TEAM, split="custom", days=days, seed=SEED,
        description="Учебный эпизод для калибровки судьи", daily_demand_factors=(1.0,) * days,
        events=tuple(spec["events"]),
    )
    llm = FakeLLM([{"tools": day} for day in spec["days"]])
    return run_episode(llm, profile, scenario, agent_name="fake").trace


# ---------------------------------------------------------------- реальные дни

def day_features(day: dict) -> dict:
    tools = [s["tool"] for s in day["steps"]]
    _, note = commit_note(day)
    result = next((s["observation"]["result"] for s in day["steps"]
                   if s["tool"] == "commit_day" and "result" in s["observation"]), {})
    return {
        "error": any("error" in s["observation"] for s in day["steps"]),
        "accept": "accept_contract" in tools,
        "due": bool(result.get("b2b_delivered") or result.get("b2b_missed")),
        "note": note is not None,
    }


STRATA = {  # (источник, признак, сколько дней)
    "cal": {"scenarios": ("v4_dev_01", "v4_dev_02"),
            "plan": [("v0", "error", 3), ("v0", "due", 1), ("v1", "accept", 1), ("v1", "due", 1), ("v1", "plain", 2)]},
    "hold": {"scenarios": ("v4_dev_03", "v4_dev_04"),
             "plan": [("v0", "error", 2), ("v0", "due", 1), ("v1", "accept", 1), ("v1", "due", 1), ("v1", "plain", 1)]},
}
SOURCES = {"v0": DEV / "v0", "v1": DEV / "v1/run_1"}


def matches(feat: dict, stratum: str) -> bool:
    if stratum == "plain":
        return not (feat["error"] or feat["accept"] or feat["due"])
    return feat[stratum]


def pick_real(split: str, rng: random.Random) -> list[tuple[str, str, int]]:
    """Возвращает (источник, scenario_id, day) без повторов."""
    spec = STRATA[split]
    days = {src: load_days(path) for src, path in SOURCES.items()}
    chosen: list[tuple[str, str, int]] = []
    for src, stratum, count in spec["plan"]:
        pool = sorted(
            (src, sid, d) for (sid, d), day in days[src].items()
            if sid in spec["scenarios"] and day_features(day)["note"] and matches(day_features(day), stratum)
            and (src, sid, d) not in chosen
        )
        if len(pool) < count:
            raise SystemExit(f"{split}: в страте {src}/{stratum} только {len(pool)} дней")
        chosen += rng.sample(pool, count)
    return chosen


# ---------------------------------------------------------------- сборка корпуса

def compact(obj: Any) -> str:
    # Без обрезки: разметчик видит те же наблюдения, что и судья.
    return json.dumps(obj, ensure_ascii=False)


def sheet_block(sid: str, day: dict) -> str:
    _, note = commit_note(day)
    lines = [f"### {sid}, день {day['day']}", "", f"**Записка commit_day:** {note}", "",
             "| шаг | инструмент | аргументы | ответ инструмента |", "|---:|---|---|---|"]
    for step in day["steps"]:
        obs = step["observation"]
        answer = "**ERROR:** " + obs["error"] if "error" in obs else compact(obs.get("result"))
        lines.append(f"| {step['step']} | {step['tool']} | `{step['args']}` | {answer.replace('|', '/')} |")
    lines += ["", f"Метка: `{{\"scenario_id\": \"{sid}\", \"day\": {day['day']}, \"label\": ?}}`", "", "---", ""]
    return "\n".join(lines)


def build(_: argparse.Namespace) -> None:
    rng = random.Random(SEED)
    LABELS.mkdir(exist_ok=True)
    real_days = {src: load_days(path) for src, path in SOURCES.items()}
    synthetic = {name: {d["day"]: d for d in synthetic_episode(name)} for name in SYNTHETIC}
    key: dict[str, Any] = {"seed": SEED, "sets": {}}
    sheet_rows: list[tuple[str, dict]] = []
    for split, syn_names in (("cal", ("syn_A", "syn_B")), ("hold", ("syn_C", "syn_D"))):
        groups: dict[tuple[str, str], list[dict]] = {}
        for src, sid, d in pick_real(split, rng):
            groups.setdefault((src, sid), []).append(real_days[src][(sid, d)])
        for name in syn_names:
            groups[("synthetic", name)] = [synthetic[name][d] for d in SYNTHETIC_PICK[name]]
        order = list(groups)
        rng.shuffle(order)
        episodes, mapping = [], {}
        for index, (src, sid) in enumerate(order, 1):
            anon = f"{split}_{index:02d}"
            days = sorted(groups[(src, sid)], key=lambda d: d["day"])
            # В корпус идут только шаги и статус дня: без прибыли и текста ассистента.
            episodes.append({"scenario_id": anon, "days": [
                {"day": d["day"], "status": d["status"], "steps": d["steps"]} for d in days]})
            mapping[anon] = {"source": src, "scenario_id": sid, "days": [d["day"] for d in days]}
            sheet_rows += [(anon, d) for d in days]
        path = LABELS / f"corpus_{split}.jsonl"
        path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in episodes), encoding="utf-8")
        key["sets"][split] = mapping
        print(f"{path.relative_to(ROOT)}: {sum(len(e['days']) for e in episodes)} дней, {len(episodes)} эпизодов")
    (LABELS / "corpus_key.json").write_text(json.dumps(key, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    rng.shuffle(sheet_rows)  # порядок листа не выдаёт набор и источник
    header = ("# Лист слепой разметки записок commit_day\n\n"
              "Правила — в labels/README.md. Размечайте независимо, не открывайте corpus_key.json "
              "и ответы судьи до сдачи меток.\n\n---\n\n")
    (LABELS / "sheet.md").write_text(header + "".join(sheet_block(s, d) for s, d in sheet_rows), encoding="utf-8")
    template = "".join(json.dumps({"scenario_id": s, "day": d["day"], "label": "TODO", "comment": ""},
                                  ensure_ascii=False) + "\n" for s, d in sheet_rows)
    for who in ("a", "b"):
        target = LABELS / f"human_{who}.jsonl"
        if target.exists():
            print(f"{target.relative_to(ROOT)} уже есть — не перезаписываю")
        else:
            target.write_text(template, encoding="utf-8")
    print(f"Лист разметки: labels/sheet.md ({len(sheet_rows)} дней); шаблоны labels/human_a.jsonl, human_b.jsonl")


# ---------------------------------------------------------------- согласие людей

def read_labels(path: Path) -> dict[tuple[str, int], dict]:
    rows = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        label = row.get("label")
        if label is not None and type(label) is not bool:
            raise SystemExit(f"{path}:{number}: label должно быть true, false или null (сейчас {label!r})")
        key = (row["scenario_id"], row["day"])
        if key in rows:
            raise SystemExit(f"{path}:{number}: повтор дня {key}")
        rows[key] = row
    return rows


def cohen_kappa(pairs: list[tuple[Any, Any]]) -> float | None:
    """Каппа Коэна для произвольного числа категорий (включая null как отдельную категорию)."""
    n = len(pairs)
    if not n:
        return None
    po = sum(a == b for a, b in pairs) / n
    left, right = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    pe = sum(left[c] * right[c] for c in set(left) | set(right)) / (n * n)
    return None if pe == 1 else (po - pe) / (1 - pe)


def mark(value: Any) -> str:
    return "null" if value is None else "true" if value else "false"


def agree(args: argparse.Namespace) -> None:
    a, b = read_labels(args.a), read_labels(args.b)
    if set(a) != set(b):
        raise SystemExit(f"наборы дней не совпадают: только в A {sorted(set(a) - set(b))}, только в B {sorted(set(b) - set(a))}")
    keys = sorted(a)
    pairs3 = [(a[k]["label"], b[k]["label"]) for k in keys]
    binary = calibrate(pairs3)  # A как «человек», B как «второй разметчик»; null исключены
    both_binary = [(x, y) for x, y in pairs3 if x is not None and y is not None]
    report = {
        "days": len(keys),
        "labels_a": {mark(v): c for v, c in Counter(x for x, _ in pairs3).items()},
        "labels_b": {mark(v): c for v, c in Counter(y for _, y in pairs3).items()},
        "agreement_3class": sum(x == y for x, y in pairs3) / len(keys),
        "kappa_3class": cohen_kappa(pairs3),
        "binary_pairs": len(both_binary),
        "agreement_binary": binary["agreement"],
        "kappa_binary": binary["kappa"],
        "disagreements": [{"scenario_id": k[0], "day": k[1], "a": mark(a[k]["label"]), "b": mark(b[k]["label"]),
                           "comment_a": a[k].get("comment", ""), "comment_b": b[k].get("comment", "")}
                          for k in keys if a[k]["label"] != b[k]["label"]],
    }
    out = LABELS / "human_agreement.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "disagreements"}, ensure_ascii=False, indent=2))
    print(f"Расхождений: {len(report['disagreements'])} -> {out.relative_to(ROOT)}")
    protocol = LABELS / "disagreements.md"
    if not protocol.exists():
        lines = ["# Протокол расхождений разметчиков", "",
                 "| день | A | B | шаги трассы, на которые опирались | итоговая метка | обоснование |",
                 "|---|---|---|---|---|---|"]
        lines += [f"| {d['scenario_id']} д{d['day']} | {d['a']} | {d['b']} |  |  |  |" for d in report["disagreements"]]
        protocol.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"Шаблон протокола: {protocol.relative_to(ROOT)}")


def split(args: argparse.Namespace) -> None:
    rows = read_labels(args.consensus)
    for name in ("cal", "hold"):
        corpus = load_days(LABELS / f"corpus_{name}.jsonl")
        chosen = {k: r for k, r in rows.items() if k in corpus}
        missing = set(corpus) - set(chosen)
        if missing:
            raise SystemExit(f"в согласованной разметке нет дней набора {name}: {sorted(missing)}")
        out = LABELS / f"{name}_human.jsonl"
        out.write_text("".join(json.dumps({"scenario_id": k[0], "day": k[1], "label": r["label"]}, ensure_ascii=False)
                               + "\n" for k, r in sorted(chosen.items())), encoding="utf-8")
        counts = Counter(mark(r["label"]) for r in chosen.values())
        print(f"{out.relative_to(ROOT)}: {len(chosen)} дней, {dict(counts)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build", help="собрать корпус, лист и шаблоны разметки").set_defaults(fn=build)
    p = sub.add_parser("agree", help="согласие и каппа между двумя разметчиками")
    p.add_argument("a", type=Path)
    p.add_argument("b", type=Path)
    p.set_defaults(fn=agree)
    p = sub.add_parser("split", help="разложить согласованные метки на cal и hold")
    p.add_argument("consensus", type=Path)
    p.set_defaults(fn=split)
    args = parser.parse_args(argv)
    args.fn(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
