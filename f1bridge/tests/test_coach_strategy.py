# -*- coding: utf-8 -*-
"""审查剩余项（2026-12-29 第二批）的合成状态回归。

覆盖：P1-02 出站落点语义、P1-04/P1-05 安全车判据、P1-07 undercut 收益与进站损失、
P2-01 慢圈磨损判据、P2-02 故障恢复后再报、P2-03 有进站计划时不禁追。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import coach


def _race_st(**kw):
    st = {"session": {"sessionTypeId": 16, "trackId": 32,
                      "trackLengthM": 5417},
          "sessionUID": "test-uid",
          "lapData": {"pitStatusId": 0, "currentLapNum": 10, "position": 1},
          "carStatus": {"actualTyreCompound": "C2", "tyresAgeLaps": 6},
          "carDamage": {"drsFault": 0, "ersFault": 0,
                        "engineBlown": 0, "engineSeized": 0}}
    for k, v in kw.items():
        if isinstance(v, dict) and isinstance(st.get(k), dict):
            st[k].update(v)
        else:
            st[k] = v
    return st


def test_safety_car_no_blanket_early_filter():
    # 胎撑不到终点、胎龄 6、差 14 圈：旧代码因 deficit>12 返回 None；现在应喊进
    st = _race_st()
    s = {"lapsRemaining": 24.0,
         "tyres": {"compound": "C2", "ageLaps": 6, "lapsLeftAtCurrentRate": 10.0}}
    out = coach.safety_car(st, s)
    assert out and "进" in out and "Box" in out, out
    # 胎才 3 圈且缺口大：不白烧一套
    s2 = {"lapsRemaining": 24.0,
          "tyres": {"compound": "C2", "ageLaps": 3, "lapsLeftAtCurrentRate": 8.0}}
    out2 = coach.safety_car(st, s2)
    assert out2 and "Stay out" in out2, out2


def test_safety_car_no_unconditional_old_tyre_box():
    # 胎龄 14 但够到终点、剩 15 圈：旧代码无条件 Box；现在应 Stay out
    st = _race_st()
    st["carStatus"]["tyresAgeLaps"] = 14
    s = {"lapsRemaining": 15.0,
         "tyres": {"compound": "C2", "ageLaps": 14, "lapsLeftAtCurrentRate": 20.0}}
    out = coach.safety_car(st, s)
    assert out and "Stay out" in out and "省一次停站" in out, out
    # 剩 7 圈、胎龄 14 → 短段新胎收益 > 停站，该进
    s2 = {"lapsRemaining": 7.0,
          "tyres": {"compound": "C2", "ageLaps": 14, "lapsLeftAtCurrentRate": 9.0}}
    out2 = coach.safety_car(st, s2)
    assert out2 and "Box" in out2 and "7 圈" in out2, out2


def test_lap_diag_wear_is_relative_to_expected_rate():
    tr = {"minGapToAheadS": 5.0}
    strat = {"tyres": {"degPerLapPercent": 5.2, "compound": "C3"}}
    rec = {"lapTimeMs": 90000, "tyresWearPercent": [24, 10, 24, 16]}
    # 单圈 +1.6% 是 C3 的正常磨损（稳态 5.2%），不该报磨损也不该提进站
    out = coach.lap_diag(rec, tr, _race_st(), strat, avg_ms=87000, prev_wear=22.4)
    assert "磨损" not in out and "进站" not in out, out
    # 单圈 +14% 才是异常磨损，提示收着点而不是直接叫进站
    out2 = coach.lap_diag(rec, tr, _race_st(), strat, avg_ms=87000, prev_wear=10.0)
    assert "磨损比平时快" in out2 and "进站" not in out2, out2


def test_fault_call_rearms_after_recovery():
    coach._FAULT_SEEN.pop("test-uid", None)
    st = _race_st(carDamage={"drsFault": 1})
    a = coach.fault_call(st, {})
    assert a and "DRS 故障" in a, a
    assert coach.fault_call(st, {}) is None
    # 故障恢复
    assert coach.fault_call(_race_st(carDamage={"drsFault": 0}), {}) is None
    # 同场再次故障还能再报
    b = coach.fault_call(st, {})
    assert b and "DRS 故障" in b, b


def test_chase_warning_respects_planned_stop():
    st = _race_st(sessionUID="chase-uid")
    coach._plan_clear(st)
    strat = {"gapToCarInFrontMs": 4000, "lapsRemaining": 12.0,
             "tyres": {"lapsLeftAtCurrentRate": 5.0, "ageLaps": 8}}
    a = coach.chase_warning(st, strat, 0.5)
    assert a and "Don't push" in a, a
    # 已定好停站计划 → 不该因胎撑不到终点禁止追击
    coach._plan_set(st, "黄胎", 10)
    try:
        b = coach.chase_warning(st, strat, 0.5)
        assert b and "Push" in b, b
    finally:
        coach._plan_clear(st)


def _grid(gap_b):
    return [{"position": 2, "leaderMs": 10000},
            {"position": 3, "leaderMs": 10000 + gap_b * 1000}]


def test_traffic_after_pit_semantics_boundaries():
    # 标准 22 秒损失：后车在 20.8 秒内 → 出站时只领先我 1.2 秒，算贴车
    tr = coach.traffic_after_pit({"lapData": {"position": 2},
                                  "gridLap": _grid(20.8), "rivalsEst": []}, 22.0)
    assert tr["exitGapS"] == 1.2 and tr["closelyBlocked"] is True, tr
    # 后车只落后 5 秒 → 我出站落后他 17 秒，干净空气，不算贴车
    tr2 = coach.traffic_after_pit({"lapData": {"position": 2},
                                   "gridLap": _grid(5.0), "rivalsEst": []}, 22.0)
    assert tr2["exitGapS"] == 17.0 and tr2["closelyBlocked"] is False, tr2
    # 边界：损失 2 秒时 0.5/1/2 秒后车
    st05 = {"lapData": {"position": 2}, "gridLap": _grid(0.5), "rivalsEst": []}
    r05 = coach.traffic_after_pit(st05, 2.0)
    assert r05["exitGapS"] == 1.5 and r05["closelyBlocked"] is False, r05
    st10 = {"lapData": {"position": 2}, "gridLap": _grid(1.0), "rivalsEst": []}
    r10 = coach.traffic_after_pit(st10, 2.0)
    assert r10["exitGapS"] == 1.0 and r10["closelyBlocked"] is True, r10
    # 5/10 秒后车在 2 秒损失下根本追不上我 → 不算 dropped
    for g in (5.0, 10.0):
        stx = {"lapData": {"position": 2}, "gridLap": _grid(g), "rivalsEst": []}
        rx = coach.traffic_after_pit(stx, 2.0)
        assert rx["dropped"] == 0 and rx["closelyBlocked"] is False, rx


def test_undercut_gain_and_pit_loss_sources():
    # 没有该赛道模型时（卡塔尔 32）：按实测配方差，不再 1.0 秒/圈
    s = {"tyres": {"compound": "C3"}}
    v, src = coach._fresh_gain_per_lap(_race_st(), s, {"compound": "C2", "ageLaps": 10})
    assert abs(v - 0.55) < 1e-6 and src == "实测配方差", (v, src)
    # 同配方无模型 → 保守 0.25，而不是 1.0
    s2 = {"tyres": {"compound": "C2"}}
    v2, src2 = coach._fresh_gain_per_lap(_race_st(), s2, {"compound": "C2", "ageLaps": 10})
    assert abs(v2 - coach.FRESH_GAIN_PER_LAP) < 1e-6 and v2 < 0.5, (v2, src2)
    # 进站损失优先用本场两圈实测 totalNetSec（netSec 只有进站圈，不能单独用）
    assert coach._pit_loss_s({}, {"pitLoss": {"totalNetSec": 29.8,
                                              "netSec": 7.2}}) == 29.8
    assert coach._pit_loss_s({}, {"pitLoss": {"netSec": 7.2}}) == coach.PIT_LOSS_S
    assert coach._pit_loss_s({}, {}) == coach.PIT_LOSS_S


def test_analysis_pit_loss_includes_out_lap():
    import analysis
    L = analysis.LapLog()
    for lap in (1, 2, 3, 4):
        L.laps.append({"lap": lap, "lapTimeMs": 87240, "invalid": False,
                       "pitStatus": "在赛道"})
    L.laps.append({"lap": 13, "lapTimeMs": 94430, "invalid": False,
                   "pitStatus": "进站中"})
    L.laps.append({"lap": 14, "lapTimeMs": 109850, "invalid": False,
                   "pitStatus": "在赛道"})
    p = L.pit_loss()
    assert p["netSec"] == 7.2, p
    assert p["totalNetSec"] == 29.8, p
    assert p["outLapSec"] == 109.85, p


def test_p1_missing_gap_is_not_misread():
    # P1 没有前车：gapToCarInFrontMs 为 0/None、gridLap 没有 position-1 的车
    st = _race_st()
    st["gridLap"] = [{"position": 1, "leaderMs": 0}]
    st["gridStatus"] = []
    assert coach.find_rival(st, {"position": 1}) == (None, None)
    assert coach.chase_warning(st, {"gapToCarInFrontMs": 0,
                                    "lapsRemaining": 10,
                                    "tyres": {}}, 0.5) is None


def main():
    test_safety_car_no_blanket_early_filter()
    test_safety_car_no_unconditional_old_tyre_box()
    test_lap_diag_wear_is_relative_to_expected_rate()
    test_fault_call_rearms_after_recovery()
    test_chase_warning_respects_planned_stop()
    test_traffic_after_pit_semantics_boundaries()
    test_undercut_gain_and_pit_loss_sources()
    test_analysis_pit_loss_includes_out_lap()
    test_p1_missing_gap_is_not_misread()
    print("test_coach_strategy: 9/9 OK")


if __name__ == "__main__":
    main()
