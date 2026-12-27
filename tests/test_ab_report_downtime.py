import importlib.util
import json
from pathlib import Path

_spec = importlib.util.spec_from_file_location("ab_report", Path(__file__).resolve().parents[1] / "scripts" / "ab_report.py")
ab = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ab)


def test_downtime_days_are_not_scored_as_zero_days(tmp_path, monkeypatch):
    down = tmp_path / "downtime.json"
    down.write_text(json.dumps({"windows": [{"start": "2026-10-02", "end": "2026-10-03"}]}))
    monkeypatch.setattr(ab, "DOWNTIME", down)
    monkeypatch.setattr(ab, "SCORED_FROM", "2026-10-01")
    monkeypatch.setattr(ab, "score_arm", lambda name, *a: {"name": name, "pnl": 0.0, "fills": 0})
    monkeypatch.setattr(ab, "live_markouts", lambda p: None)
    monkeypatch.setattr(ab, "ladder_of", lambda n: None)
    monkeypatch.setattr(ab, "latency_curve", lambda arms: [])
    rows = [{"date": f"2026-10-0{i}", **{a: float(i) for a in ab.ARMS}} for i in range(1, 5)]
    (tmp_path / "daily.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    doc = ab.build(tmp_path, client=None, with_markouts=False, day="2026-10-05")

    assert next(a for a in doc["arms"] if a["name"] == "baseline")["units"] == 2   # 10/04 and 10/05
    assert [r["date"] for r in doc["daily"] if r.get("excluded")] == ["2026-10-02", "2026-10-03"]
    assert doc["headline"].startswith("Collecting: day 2 of")


def test_days_before_scored_from_are_excluded_not_zero(tmp_path, monkeypatch):
    down = tmp_path / "downtime.json"
    down.write_text(json.dumps({"windows": [{"start": "2026-10-02", "end": "2026-10-02"}]}))
    monkeypatch.setattr(ab, "DOWNTIME", down)
    monkeypatch.setattr(ab, "SCORED_FROM", "2026-10-04")
    monkeypatch.setattr(ab, "score_arm", lambda name, *a: {"name": name, "pnl": 0.0, "fills": 0})
    monkeypatch.setattr(ab, "live_markouts", lambda p: None)
    monkeypatch.setattr(ab, "ladder_of", lambda n: None)
    monkeypatch.setattr(ab, "latency_curve", lambda arms: [])
    rows = [{"date": f"2026-10-0{i}", **{a: float(i) for a in ab.ARMS}} for i in range(1, 5)]
    (tmp_path / "daily.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    doc = ab.build(tmp_path, client=None, with_markouts=False, day="2026-10-05")

    assert next(a for a in doc["arms"] if a["name"] == "baseline")["units"] == 2   # 10/04 and 10/05
    labels = {r["date"]: r.get("excluded") for r in doc["daily"]}
    assert labels["2026-10-01"] == labels["2026-10-03"] == "before_scoring"
    assert labels["2026-10-02"] == "downtime"
    assert labels["2026-10-04"] is None


def test_power_and_multiple_comparisons_hand_computed(tmp_path, monkeypatch):
    # diff 1,2,3,4: mean 2.5, sd sqrt(5/3)=1.2910, se 0.6455, z 3.873 -> p 0.0001;
    # mde 2.8*0.6455 = 1.807; needs (2.8*1.2910/2.5)^2 = 2.09 days, has 4 -> 0 more.
    assert ab.power([1.0, 2.0, 3.0, 4.0]) == {"p_value": 0.0001, "mde": 1.807, "sessions_to_detect": 0}
    # diff -1,1,-1,3: mean 0.5, sd sqrt(11/3)=1.9149, z 0.522 -> p 0.6015; mde 2.681;
    # needs (2.8*1.9149/0.5)^2 = 114.99 -> 115 days, 111 more.
    assert ab.power([-1.0, 1.0, -1.0, 3.0]) == {"p_value": 0.6015, "mde": 2.681, "sessions_to_detect": 111}
    assert ab.power([2.0, 2.0]) == ab.power([1.0]) == {"p_value": None, "mde": None, "sessions_to_detect": None}

    monkeypatch.setattr(ab, "DOWNTIME", tmp_path / "none.json")
    monkeypatch.setattr(ab, "SCORED_FROM", "2026-10-01")
    monkeypatch.setattr(ab, "score_arm", lambda name, *a: {"name": name, "pnl": 0.0, "fills": 0})
    monkeypatch.setattr(ab, "live_markouts", lambda p: None)
    monkeypatch.setattr(ab, "ladder_of", lambda n: None)
    monkeypatch.setattr(ab, "latency_curve", lambda arms: [])
    monkeypatch.setattr(ab, "SKEW_CONTROL", {})
    niche = [0.0, 1.0, 3.0, 6.0, 10.0]       # daily diff vs a flat baseline: 1, 2, 3, 4
    crypto = [0.0, -1.0, 0.0, -1.0, 2.0]     # -1, 1, -1, 3
    rows = [{"date": f"2026-10-0{i + 1}", **{a: 0.0 for a in ab.ARMS}, "v2_niche": niche[i], "v2_crypto": crypto[i]}
            for i in range(5)]
    (tmp_path / "daily.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows[:4]))
    monkeypatch.setattr(ab, "score_arm", lambda name, *a: {"name": name, "pnl": rows[4][name], "fills": 0})

    doc = ab.build(tmp_path, client=None, with_markouts=False, day="2026-10-05")

    assert [c["p_value"] for c in doc["comparisons"]] == [0.0001, 0.6015]
    assert doc["multiple_comparisons"] == {
        "tests": 2, "alpha": 0.05, "bonferroni_alpha": 0.025, "expected_false_positives": 0.1,
        "nominal": [], "survive_bonferroni": []}   # 4 days is under MIN_DAYS: still collecting
