# -*- coding: utf-8 -*-
"""2027-01-02：Q3 后赛前策略文件 + 赛中偏差/安全车/进站处理 的回归。"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import analysis
import bridge
import race_ops
import race_plan


def _evidence():
    return {
        "trackId": 32, "trackName": "Losail", "sessionTypeId": 16,
        "totalLaps": 29, "gridPosition": 1, "mandatoryStop": True,
        "pitLossSec": 29.8, "pitLossMeasured": True, "fuelPerLapKg": 1.78,
        "maxStops": 2, "minStint": 3,
        "compounds": {
            "C1": {"offsetSecPerLap": 0.20, "degSecPerLap": 0.03,
                   "lifeLaps": 24, "wearPctPerLap": 3.0,
                   "samples": 6, "calibrated": True},
            "C2": {"offsetSecPerLap": 0.00, "degSecPerLap": 0.05,
                   "lifeLaps": 18, "wearPctPerLap": 3.5,
                   "samples": 8, "calibrated": True},
        },
        "sources": ["unit-test"],
    }


def test_build_validate_save_load():
    plan = race_plan.build_plan(_evidence())
    assert plan["best"]["stints"][0]["laps"] >= 3
    assert sum(x["laps"] for x in plan["best"]["stints"]) == 29
    assert plan["best"]["stopCount"] >= 1
    assert race_plan.validate(plan) == []
    fd, path = tempfile.mkstemp(suffix=".json", dir=ROOT)
    os.close(fd)
    try:
        race_plan.save(plan, path)
        loaded, err = race_plan.load(path)
        assert err == "" and loaded["best"] == plan["best"]
        bad = dict(plan)
        bad["totalLaps"] = 50
        assert race_plan.validate(bad), "总圈数与分段之和不符应被拒"
    finally:
        os.remove(path)


def test_safety_car_uses_plan_window_and_life():
    plan = race_plan.build_plan(_evidence())
    pit_lap = plan["best"]["pitLaps"][0]
    stints = plan["best"]["stints"]
    # 在计划窗口内：box
    st = {"session": {"sessionTypeId": 16}, "lapData": {
        "currentLapNum": pit_lap, "numPitStops": 0, "pitStatusId": 0,
        "position": 1}}
    strat = {"lapsRemaining": 15.0, "position": 1,
             "tyres": {"lapsLeftAtCurrentRate": 22.0, "ageLaps": 10}}
    d = race_ops.safety_car_decision(st, strat, plan)
    assert d and d["action"] == "box" and d["reason"] == "in_plan_window", d
    # 窗口前、P1：不抢跑，保住位置
    st["lapData"]["currentLapNum"] = max(1, pit_lap - 6)
    d2 = race_ops.safety_car_decision(st, strat, plan)
    assert d2 and d2["action"] == "stay_out" and d2["reason"] == "before_plan_window", d2
    # 同样窗口前但 P6：安全车早停，只要新胎够到终点
    st["lapData"]["position"] = 6
    strat["position"] = 6
    d3 = race_ops.safety_car_decision(st, strat, plan)
    assert d3 and d3["action"] == "box" and d3["reason"] == "early_sc_free_stop", d3
    # 胎撑不到终点：必须进
    st["lapData"]["position"] = 1
    strat["position"] = 1
    strat["tyres"] = {"lapsLeftAtCurrentRate": 5.0, "ageLaps": 10}
    d4 = race_ops.safety_car_decision(st, strat, plan)
    assert d4 and d4["action"] == "box" and d4["reason"] == "tyre_cannot_finish", d4
    # 计划停站做完 + 胎够到终点：不进
    st["lapData"]["numPitStops"] = len(stints) - 1
    strat["tyres"] = {"lapsLeftAtCurrentRate": 20.0, "ageLaps": 10}
    strat["lapsRemaining"] = 12.0
    d5 = race_ops.safety_car_decision(st, strat, plan)
    assert d5 and d5["action"] == "stay_out", d5
    # 没计划 → None（bridge 退回旧规则）
    assert race_ops.safety_car_decision(st, strat, None) is None


def test_pit_deviation_on_plan_early_extra():
    plan = race_plan.build_plan(_evidence())
    pit_lap = plan["best"]["pitLaps"][0]
    strat = {"pitLoss": {"totalNetSec": 30.2}, "lapsRemaining": 15.0}
    st = {"lapData": {"currentLapNum": pit_lap, "numPitStops": 1}}
    on = race_ops.pit_deviation(st, strat, plan, 0, 1)
    assert on["kind"] == "on_plan" and on["text"] is None, on
    st["lapData"]["currentLapNum"] = pit_lap - 7
    early = race_ops.pit_deviation(st, strat, plan, 0, 1)
    assert early["kind"] == "early" and "早 7 圈" in early["text"], early
    st["lapData"]["currentLapNum"] = pit_lap + 20
    extra = race_ops.pit_deviation(st, strat, plan, 1, 2)
    assert extra["kind"] == "extra" and "计划外进站" in extra["text"] \
        and "30" in extra["text"], extra


def test_replan_remaining_statuses():
    plan = race_plan.build_plan(_evidence())
    pit_lap = plan["best"]["pitLaps"][0]
    strat = {"lapsRemaining": 20.0,
             "tyres": {"lapsLeftAtCurrentRate": 25.0, "ageLaps": 8}}
    st = {"lapData": {"currentLapNum": 5, "numPitStops": 0}}
    r = race_ops.replan_remaining(st, strat, plan)
    assert r["status"] == "on_plan" and r["nextStopLap"] == pit_lap, r
    st["lapData"]["numPitStops"] = 2
    strat["tyres"]["lapsLeftAtCurrentRate"] = 6.0
    r2 = race_ops.replan_remaining(st, strat, plan)
    assert r2["status"] == "extra_stop_tyre_short" and r2["extraStops"] == 1, r2


def test_bridge_sync_reads_matching_plan_only():
    plan = race_plan.build_plan(_evidence())
    fd, path = tempfile.mkstemp(suffix=".json", dir=ROOT)
    os.close(fd)
    race_plan.save(plan, path)
    old_path = race_plan.PLAN_PATH
    old_cache = dict(bridge._PLAN_FILE)
    old_state = {k: bridge.STATE.get(k) for k in
                 ("racePlan", "racePlanLive", "racePlanError")}
    try:
        race_plan.PLAN_PATH = path
        bridge._PLAN_FILE.update({"mtime": None, "plan": None, "error": ""})
        st_ok = {"session": {"sessionTypeId": 16, "trackId": 32, "totalLaps": 29}}
        got = bridge._sync_race_plan(st_ok)
        assert got and got["best"]["stopCount"] >= 1
        st_bad = {"session": {"sessionTypeId": 16, "trackId": 31, "totalLaps": 29}}
        assert bridge._sync_race_plan(st_bad) is None
        assert "赛道" in bridge.STATE["racePlanError"], bridge.STATE["racePlanError"]
        # 练习赛不加载
        assert bridge._sync_race_plan(
            {"session": {"sessionTypeId": 2, "trackId": 32, "totalLaps": 29}}) is None
    finally:
        race_plan.PLAN_PATH = old_path
        bridge._PLAN_FILE.clear()
        bridge._PLAN_FILE.update(old_cache)
        bridge.STATE.update(old_state)
        os.remove(path)


def test_analysis_exposes_grid_and_unserved_pens():
    L = analysis.LapLog()
    st = {
        "session": {"totalLaps": 29, "sessionTypeId": 16, "trackId": 32,
                    "trackLengthM": 5417, "weather": "晴",
                    "trackTemperatureC": 25, "airTemperatureC": 20},
        "lapData": {"currentLapNum": 5, "lapDistanceM": 1000, "position": 1,
                    "gridPosition": 3, "numPitStops": 0,
                    "numUnservedDriveThroughPens": 1,
                    "numUnservedStopGoPens": 0, "resultStatus": "比赛中"},
        "carStatus": {"fuelInTankKg": 40.0, "actualTyreCompound": "C2",
                      "tyresAgeLaps": 5},
        "carDamage": {"tyresWearPercent": [20, 8, 20, 12]},
        "carTelemetry": {}, "rivals": [],
    }
    s = L.strategy(st)
    assert s["gridPosition"] == 3
    assert s["unservedDriveThrough"] == 1
    assert s["unservedStopGo"] == 0


def main():
    test_build_validate_save_load()
    test_safety_car_uses_plan_window_and_life()
    test_pit_deviation_on_plan_early_extra()
    test_replan_remaining_statuses()
    test_bridge_sync_reads_matching_plan_only()
    test_analysis_exposes_grid_and_unserved_pens()
    print("test_race_plan_ops: 6/6 OK")


if __name__ == "__main__":
    main()
