# -*- coding: utf-8 -*-
"""2027-01-02 续：C-01 前 3 圈 P2 放行 + R25 evidence 自动汇总 / auto_fallback 测试。"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import bridge
import mode
import race_plan
import weekend_prep


def _lap(session, lap, time_ms, compound, age, fuel, wear_max, invalid=False, pit=False):
    return {"session": session, "sessionTypeId": 1, "lap": lap, "timeMs": time_ms,
            "invalid": invalid, "pit": pit, "compound": compound, "age": age,
            "fuel": fuel, "wear": [wear_max - 1, wear_max - 2, wear_max, wear_max - 1]}


def _two_compound_runs():
    laps = []
    for i in range(6):
        age = i
        fuel = 20.0 - 1.8 * i
        t = 86000 + 100 * i + 25 * fuel          # 0.025 s/kg * 1000 = 25 ms/kg，退化 0.1 s/圈
        laps.append(_lap("s1", i + 1, int(t), "C2", age, fuel, 5 + 3.5 * i))
    for j in range(2):
        fuel = 10.0 - 1.8 * j
        laps.append(_lap("s2", j + 1, int(85500 + 25 * fuel), "C1", j, fuel, 3 + 3.0 * j))
    return [{"path": "x.bin", "laps": laps, "sessionTypeIds": [1]}]


def test_summarize_compounds_stats():
    sm = weekend_prep.summarize(_two_compound_runs())
    c2 = sm["compounds"]["C2"]
    c1 = sm["compounds"]["C1"]
    assert c2["samples"] == 6 and c2["calibrated"] is True
    assert abs(c2["degSecPerLap"] - 0.1) <= 0.011, c2
    assert abs(c2["wearPctPerLap"] - 3.5) <= 1e-6, c2
    assert c2["lifeLaps"] == int(65 / 3.5), c2
    assert abs(c2["offsetSecPerLap"] - 0.5) <= 0.002, c2
    assert c1["samples"] == 2 and c1["calibrated"] is False, c1
    assert abs(c1["offsetSecPerLap"]) <= 1e-9, c1
    assert abs(sm["fuelPerLapKg"] - 1.8) <= 1e-6, sm["fuelPerLapKg"]
    # 进站圈/无效圈不进干净圈
    bad = _two_compound_runs()
    bad[0]["laps"][0]["invalid"] = True
    bad[0]["laps"][1]["pit"] = True
    sm2 = weekend_prep.summarize(bad)
    assert sm2["compounds"]["C2"]["samples"] == 4, sm2["compounds"]["C2"]


def test_collect_evidence_and_build_plan():
    orig_peek, orig_scan = weekend_prep._peek_session, weekend_prep.scan_file
    runs = _two_compound_runs()
    try:
        weekend_prep._peek_session = lambda p: {"trackId": 32, "sessionTypeId": 1,
                                                "trackLengthM": 5417}
        weekend_prep.scan_file = lambda p, coef=weekend_prep.FUEL_COEF_DEFAULT: runs[0]
        ev = weekend_prep.collect_evidence(paths=["a.bin"], track=32, total_laps=29,
                                           grid=1, pit_loss_sec=29.8)
    finally:
        weekend_prep._peek_session, weekend_prep.scan_file = orig_peek, orig_scan
    assert ev["trackId"] == 32 and ev["totalLaps"] == 29 and ev["pitLossSec"] == 29.8
    assert ev["pitLossMeasured"] is True and ev["compounds"]["C2"]["calibrated"] is True
    plan = race_plan.build_plan(ev, source="auto_fallback")
    assert plan["source"] == "auto_fallback"
    assert plan["best"]["startCompound"] in ("C1", "C2")
    assert race_plan.validate(plan) == []


def test_missing_pit_loss_refuses_instead_of_guessing():
    orig_peek, orig_scan = weekend_prep._peek_session, weekend_prep.scan_file
    orig_garage = weekend_prep.pit_loss_from_garage
    try:
        weekend_prep._peek_session = lambda p: {"trackId": 32, "sessionTypeId": 1,
                                                "trackLengthM": 5417}
        weekend_prep.scan_file = lambda p, coef=weekend_prep.FUEL_COEF_DEFAULT: _two_compound_runs()[0]
        weekend_prep.pit_loss_from_garage = lambda tid: None
        ev = weekend_prep.collect_evidence(paths=["a.bin"], track=32, total_laps=29)
        assert ev["pitLossSec"] is None and ev["pitLossMeasured"] is False
        try:
            race_plan.build_plan(ev)
            raise AssertionError("pitLossSec 为空时 build_plan 必须拒绝")
        except ValueError as e:
            assert "pitLoss" in str(e), e
    finally:
        weekend_prep._peek_session, weekend_prep.scan_file = orig_peek, orig_scan
        weekend_prep.pit_loss_from_garage = orig_garage


def test_auto_fallback_only_before_lights_once():
    uid = "test-auto-fb-uid"
    key = (uid, 16)
    bridge._AUTO_FB["tried"].discard(key)
    calls = []
    orig = bridge._auto_fallback_worker
    bridge._auto_fallback_worker = lambda *a: calls.append(a)
    try:
        st = {"session": {"sessionTypeId": 16, "sessionUID": uid,
                          "trackId": 32, "totalLaps": 29},
              "lapData": {"currentLapTimeMs": 0, "gridPosition": 1}}
        assert bridge._race_not_started(st["lapData"]) is True
        assert bridge._maybe_auto_fallback(st, st["lapData"]) is True
        assert bridge._maybe_auto_fallback(st, st["lapData"]) is False   # 每场只试一次
        time.sleep(0.1)
        assert len(calls) == 1 and calls[0][1:] == (32, 29, 1), calls
        # 已起跑：不触发
        st2 = {"session": {"sessionTypeId": 16, "sessionUID": uid + "-b", "trackId": 32,
                           "totalLaps": 29},
               "lapData": {"currentLapTimeMs": 5000}}
        assert bridge._race_not_started(st2["lapData"]) is False
        assert bridge._maybe_auto_fallback(st2, st2["lapData"]) is False
        # 非正赛：不触发
        st3 = {"session": {"sessionTypeId": 10, "sessionUID": uid + "-c"},
               "lapData": {"currentLapTimeMs": 0}}
        assert bridge._maybe_auto_fallback(st3, st3["lapData"]) is False
    finally:
        bridge._auto_fallback_worker = orig
        bridge._AUTO_FB["tried"].discard(key)


def test_c01_first_three_laps_emergency_allowed():
    # 用户 2027-01-02 裁决：前 3 圈 P2 紧急事态照播，其他静音
    assert mode.early_lap_muted(1, 2, 16) is False      # 安全车/红旗/雨/故障 P2 放行
    assert mode.early_lap_muted(3, 2, 16) is False
    assert mode.early_lap_muted(1, 1, 16) is True       # 进站/胎战术 P1 静音
    assert mode.early_lap_muted(1, 0, 16) is True       # 闲聊 P0 静音
    assert mode.early_lap_muted(4, 1, 16) is False      # 第 4 圈起不再静音
    assert mode.early_lap_muted(1, 2, 10) is False      # 非正赛归 threshold 管
    # 实际门禁组合：P2 在前 3 圈正赛 = 不静音（早圈规则 False 且 allows True）
    assert (not mode.early_lap_muted(1, 2, 16)) and mode.allows(2, 16)
    assert mode.early_lap_muted(1, 1, 16)               # P1 被按住
    src = open(os.path.join(ROOT, "bridge.py"), encoding="utf-8").read()
    assert "mode.early_lap_muted(" in src


def main():
    test_summarize_compounds_stats()
    test_collect_evidence_and_build_plan()
    test_missing_pit_loss_refuses_instead_of_guessing()
    test_auto_fallback_only_before_lights_once()
    test_c01_first_three_laps_emergency_allowed()
    print("test_weekend_prep: 5/5 OK")


if __name__ == "__main__":
    main()
