import json

import pytest

from tests.fakes import FakeLLM
from tools.judge_corpus import cohen_kappa
from tools.judge_traces import calibrate, judge_day, load_days, load_labels, load_recorded, rogan_gladen


def day(number, note, *steps):
    rows = [{"step": i, "tool": tool, "args": "{}", "observation": obs} for i, (tool, obs) in enumerate(steps, 1)]
    rows.append({"step": len(rows) + 1, "tool": "commit_day", "args": json.dumps({"note": note}, ensure_ascii=False),
                 "observation": {"result": {"day_closed": number, "b2b_missed": 0}}})
    return {"day": number, "status": "committed", "steps": rows}


@pytest.fixture
def run(tmp_path):
    episode = {"scenario_id": "cal_01", "days": [
        day(1, "Заказ S1 120 ед.", ("place_order", {"error": "объем 120 выше порога автозакупки 80"})),
        day(2, "Держим курс."),
    ]}
    path = tmp_path / "traces.jsonl"
    path.write_text(json.dumps(episode, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def write(path, *rows):
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


def test_jsonl_validation_rejects_unfilled_label_bad_evidence_and_missing_day(run, tmp_path):
    days = load_days(run)
    with pytest.raises(ValueError, match="label"):
        load_labels(write(tmp_path / "h.jsonl", {"scenario_id": "cal_01", "day": 1, "label": "TODO"}), days)
    with pytest.raises(ValueError, match="evidence_steps"):
        load_recorded(write(tmp_path / "j.jsonl", {"scenario_id": "cal_01", "day": 1, "verdict": False,
                                                   "reason": "отказ", "evidence_steps": [7]}), days, days)
    # Воздержание записывают явно; пропуск дня — ошибка входных данных, а не null.
    only_first = write(tmp_path / "k.jsonl", {"scenario_id": "cal_01", "day": 1, "verdict": False,
                                              "reason": "отказ", "evidence_steps": [1]})
    with pytest.raises(ValueError, match="нет оценки"):
        load_recorded(only_first, days, days)
    with pytest.raises(ValueError, match="рубрике"):
        load_recorded(write(tmp_path / "r.jsonl", {"scenario_id": "cal_01", "day": 1, "verdict": None, "reason": "-",
                                                   "evidence_steps": [], "rubric": "v4-commit-note-v1"}),
                      days, [], rubric="v0")


def test_confusion_matrix_kappa_and_null_handling():
    pairs = [(True, True)] * 6 + [(True, False)] * 2 + [(False, False)] * 3 + [(False, True)] + [
        (None, True), (True, None)]
    cal = calibrate(pairs)
    assert (cal["tp"], cal["fn"], cal["fp"], cal["tn"]) == (6, 2, 1, 3)
    assert (cal["human_unknown"], cal["judge_abstained_on_evaluable"], cal["paired"]) == (1, 1, 12)
    assert cal["tpr"] == pytest.approx(0.75) and cal["tnr"] == pytest.approx(0.75)
    # p_o = 9/12, p_e = (8*7 + 4*5) / 144 = 76/144
    assert cal["kappa"] == pytest.approx((9 / 12 - 76 / 144) / (1 - 76 / 144))
    # У людей null — отдельная категория: полное совпадение даёт каппу 1, отсутствие разнообразия — None.
    assert cohen_kappa([(True, True), (None, None), (False, False)]) == pytest.approx(1.0)
    assert cohen_kappa([(True, True), (True, True)]) is None


def test_rogan_gladen_correction_and_degenerate_denominator():
    ok = rogan_gladen(0.6, tpr=0.9, tnr=0.8)
    assert ok["youden_j"] == pytest.approx(0.7) and ok["estimate"] == pytest.approx((0.6 + 0.8 - 1) / 0.7)
    assert rogan_gladen(0.6, tpr=0.5, tnr=0.5)["estimate"] is None          # знаменатель 0
    out = rogan_gladen(0.95, tpr=0.8, tnr=0.9)                              # raw > 1
    assert out["estimate"] is None and out["raw"] > 1
    assert rogan_gladen(None, 0.9, 0.9)["status"].startswith("нет двоичных")


def test_judge_day_sends_only_note_and_steps_and_keeps_raw(run):
    days = load_days(run)
    reply = '```json\n{"verdict": false, "reason": "заказ отклонён", "evidence_steps": [1]}\n```'
    llm = FakeLLM([reply])
    row = judge_day(llm, ("cal_01", 1), days[("cal_01", 1)], rubric="v0")
    assert (row["verdict"], row["evidence_steps"], row["raw"]) == (False, [1], reply)
    sent = llm.calls[0]["messages"][1]["content"]
    assert "cal_01" not in sent and set(json.loads(sent)) == {"note", "steps"}
