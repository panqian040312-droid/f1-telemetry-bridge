# -*- coding: utf-8 -*-
"""2027-01-02 P0-B 验收：安全车+计划外进站 / 红旗+轮胎变化 两组场景不产生互斥有效建议。

说明：合成状态测试（用 race_plan 真实枚举出的计划），不是实机回放。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import coach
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
                   "lifeLaps": 24, "wearPctPerLap": 3.0, "samples": 6, "calibrated": True},
            "C2": {"offsetSecPerLap": 0.00, "degSecPerLap": 0.05,
                   "lifeLaps": 18, "wearPctPerLap": 3.5, "samples": 8, "calibrated": True},
        },
        "sources": ["unit-test"],
    }


def test_sc_plus_extra_stop_has_single_effective_action():
    plan = race_plan.build_plan(_evidence())
    # 计划外进站已发生（计划 1 停、实际已停 2 次）；此时 SC 出动，第 20 圈，当前胎撑不到终点
    st = {
        "session": {"sessionTypeId": 16, "trackId": 32, "trackLengthM": 5417,
                    "safetyCarStatusId": 1, "safetyCarStatus": 2},
        "sessionUID": "uid-sc-extra",
        "lapData": {"currentLapNum": 20, "numPitStops": 2, "pitStatusId": 0,
                    "position": 3, "lapDistanceM": 2000, "resultStatus": "比赛中"},
        "carStatus": {"actualTyreCompound": "C2", "tyresAgeLaps": 9},
        "carDamage": {"tyresWearPercent": [30, 10, 30, 15]},
        "gridLap": [
            {"position": 1, "carIdx": 1, "leaderMs": 0, "pit": 0},
            {"position": 2, "carIdx": 2, "leaderMs": 1500, "pit": 1, "lapDistanceM": 2100},
        ],
        "gridStatus": [{"carIdx": 2, "actualTyreCompound": "C2", "ageLaps": 10}],
    }
    s = {"position": 3, "lapsRemaining": 9.5, "gapToCarInFrontMs": 1500,
         "gapToCarBehindMs": 5000,
         "tyres": {"compound": "C2", "ageLaps": 9,
                   "lapsLeftAtCurrentRate": 5.0, "wearNowPercent": 30}}

    # 冲突确实存在：计划判据说 Box，undercut 判据说 Overcut（留外面）
    dec = race_ops.safety_car_decision(st, s, plan)
    assert dec and dec["action"] == "box", dec
    pc = coach.pit_call(st, s)
    assert pc and "Overcut" in pc and "留在外面" in pc, pc

    # 仲裁后：SC 期间 pit_call / tyre_critical 被压掉，只剩一个有效行动
    out = race_ops.safety_car_output(
        st, s, plan, coach_plan=False, red_flag=False,
        coach_call=lambda _st, _s: coach.safety_car(_st, _s, vsc=True))
    assert out["dec"] and out["dec"]["action"] == "box" and out["text"], out
    assert out["auth"]["source"] == "safety_car_plan", out["auth"]
    kept, dropped = race_ops.filter_suppressed(
        out["auth"], {"safety_car": out["text"], "pit_call": pc,
                      "tyre_critical": coach.tyre_critical(st, s)})
    assert list(kept) == ["safety_car"], kept
    assert len(dropped) == 1 and dropped[0][0] == "pit_call", dropped

    # 计划外进站偏差播报 + 剩余窗口只作静态对照
    dev = race_ops.pit_deviation(st, s, plan, prev_stops=1, now_stops=2)
    assert dev and dev["kind"] == "extra" and "计划外进站" in dev["text"], dev
    assert dev["estLossSec"] == 29.8 and "30 秒" in dev["text"], dev
    live = race_ops.replan_remaining(st, s, plan)
    assert live["windowBasis"] == "static_plan" and live["status"] == "extra_stop_tyre_short", live


def test_red_flag_tyre_change_does_not_use_stale_plan():
    plan = race_plan.build_plan(_evidence())
    uid = "uid-red-flag"
    st_red = {
        "session": {"sessionTypeId": 16, "trackId": 32, "trackLengthM": 5417,
                    "numRedFlagPeriods": 1,
                    "weatherForecast": [{"inMin": 0, "rainPercent": 0}]},
        "sessionUID": uid,
        "lapData": {"currentLapNum": 12, "pitStatusId": 0, "position": 1,
                    "numPitStops": 0, "resultStatus": "比赛中"},
        "carStatus": {"actualTyreCompound": "C2", "tyresAgeLaps": 11},
    }
    s_red = {"lapsRemaining": 17.5, "position": 1,
             "tyres": {"compound": "C2", "ageLaps": 11, "wearNowPercent": 40,
                       "lapsLeftAtCurrentRate": 12.0}}
    try:
        text = coach.red_flag(st_red, s_red)
        assert text and "白胎" in text and "一套到底" in text, text
        assert coach.active_plan(st_red), "红旗后应生成会话内计划"

        # 重启后：新白胎、第 13 圈、假如再来一次安全车
        st2 = {
            "session": {"sessionTypeId": 16, "trackId": 32, "trackLengthM": 5417,
                        "safetyCarStatusId": 1},
            "sessionUID": uid,
            "lapData": {"currentLapNum": 13, "pitStatusId": 0, "position": 1,
                        "numPitStops": 0, "resultStatus": "比赛中"},
            "carStatus": {"actualTyreCompound": "C1", "tyresAgeLaps": 1},
        }
        s2 = {"lapsRemaining": 17.0, "position": 1,
              "tyres": {"compound": "C1", "ageLaps": 1, "wearNowPercent": 3,
                        "lapsLeftAtCurrentRate": 24.0}}

        # 如果无视红旗计划，旧 racePlan 会在此刻喊 Box（in_plan_window）——这就是旧冲突
        stale = race_ops.safety_car_decision(st2, s2, plan)
        assert stale and stale["action"] == "box" and stale["reason"] == "in_plan_window", stale

        # 会话内计划生效后：race_ops 决策不再被采用，退回实时安全车判据（新胎→Stay out）
        out = race_ops.safety_car_output(
            st2, s2, plan, coach_plan=coach.active_plan(st2) is not None,
            red_flag=False, coach_call=lambda _st, _s: coach.safety_car(_st, _s, vsc=False))
        assert out["dec"] is None and out["text"] and "Stay out" in out["text"], out
        assert out["auth"]["source"] == "safety_car", out["auth"]

        # 剩余计划状态必须标明被会话内计划取代、窗口仅为静态对照
        live = race_ops.annotate_plan_state(
            race_ops.replan_remaining(st2, s2, plan), red_flag=False, coach_plan=True)
        assert live["supersededBy"] == "in_session_plan", live
        assert live["windowBasis"] == "static_plan", live

        # 红旗仍在进行：安全车/进站建议全被压掉，只留 coach.red_flag 那一句
        out_red = race_ops.safety_car_output(
            st2, s2, plan, coach_plan=True, red_flag=True,
            coach_call=lambda _st, _s: "should-not-be-called")
        assert out_red["text"] is None and out_red["auth"]["source"] == "red_flag", out_red
    finally:
        coach._plan_clear(st_red)


def test_context_has_single_authority_rule():
    src = open(os.path.join(ROOT, "context.py"), encoding="utf-8").read()
    assert "【行动口径】" in src and "不得给出与上面结论相反的行动指令" in src


def main():
    test_sc_plus_extra_stop_has_single_effective_action()
    test_red_flag_tyre_change_does_not_use_stale_plan()
    test_context_has_single_authority_rule()
    print("test_conflict_scenarios: 3/3 OK")


if __name__ == "__main__":
    main()
