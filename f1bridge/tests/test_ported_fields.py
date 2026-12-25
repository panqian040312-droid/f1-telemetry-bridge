# -*- coding: utf-8 -*-
"""对照 TAsteroid/F1-25-telemetry-record 补进来的字段回归测试（2026-12-26）。

没装 pytest，直接跑，退出码表达结果：

    cd f1bridge
    python tests\\test_ported_fields.py

覆盖：
  p01  Session：formula、天气预报的温度变化方向/sessionType（ttc/atc 原本解了但扔了）
  p02  Participants：aiControlled / networkId / myTeam，teamId=255 -> "无"
  p03  CarDamage：drsFault / ersFault / engineBlown / engineSeized 改成 bool 且键显式
  p04  CarSetups：22×50 字节之后的 nextFrontWingValue（float32）
  p05  gridLap：每台车多给 resultStatus（他们用它筛有效车）
"""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import packets as pk            # noqa: E402

OK, BAD = "✓", "✗"
_stat = {"ok": 0, "bad": 0}


def check(name, cond, detail=""):
    if cond:
        _stat["ok"] += 1
        print("  %s %s" % (OK, name))
    else:
        _stat["bad"] += 1
        print("  %s %s  %s" % (BAD, name, detail))
    return bool(cond)


def _buf(pid, player=0):
    size = pk.KNOWN_SIZES[pid]
    b = bytearray(size)
    b[0:pk.HEADER.size] = pk.HEADER.pack(2025, 25, 1, 26, 1, pid, 777, 100.0,
                                         0, 0, player, 255)
    return b


def p01_session():
    b = _buf(1)
    base = pk.HEADER.size
    b[base + 6] = 15                 # session type 正赛
    b[base + 7] = 31                 # Las Vegas
    b[base + 8] = 1                  # formula
    f = pk.FORECAST_OFFSET
    b[f:f + 8] = pk.FORECAST_SAMPLE.pack(15, 0, 3, 30, 1, 24, 0, 60)
    b[f + 8:f + 16] = pk.FORECAST_SAMPLE.pack(15, 5, 4, 27, 1, 22, 1, 90)
    b[pk.SESSION_TAIL_OFFSET - 14] = 1     # forecastAccuracy = 近似
    b[pk.SESSION_TAIL_OFFSET - 13] = 85    # aiDifficulty
    s = pk.parse_session(bytes(b))
    check("Session.formula 透出", s.get("formula") == 1, s.get("formula"))
    fc = s.get("weatherForecast") or []
    check("天气预报解出 2 条（第 3 槽空即停）", len(fc) == 2, len(fc))
    if len(fc) == 2:
        check("预报[0] 赛道温降 / 气温升",
              fc[0]["trackTempChange"] == "降" and fc[0]["trackTempChangeId"] == 1
              and fc[0]["airTempChange"] == "升" and fc[0]["airTempChangeId"] == 0,
              fc[0])
        check("预报[0] sessionType = 正赛、雨量 60",
              fc[0]["sessionType"] == "正赛" and fc[0]["sessionTypeId"] == 15
              and fc[0]["rainPercent"] == 60, fc[0])
        check("预报[1] 气温降", fc[1]["airTempChange"] == "降"
              and fc[1]["airTempChangeId"] == 1, fc[1])
    check("forecastAccuracy / aiDifficulty 照常",
          s.get("forecastAccuracy") == "近似" and s.get("aiDifficulty") == 85,
          (s.get("forecastAccuracy"), s.get("aiDifficulty")))
    check("sessionTailOk 仍为 True", s.get("sessionTailOk") is True)


def p02_participants():
    b = _buf(4)
    b[pk.HEADER.size] = 22
    base = pk.HEADER.size + 1
    o = base                            # car 0
    b[o + 0] = 1                        # aiControlled
    b[o + 1] = 5                        # driverId
    b[o + 2] = 77                       # networkId
    b[o + 3] = 8                        # teamId McLaren
    b[o + 4] = 1                        # myTeam
    b[o + 5] = 4                        # raceNumber
    b[o + 6] = 12                       # nationality
    b[o + 7:o + 12] = b"Lando"
    o1 = base + 57                      # car 1: teamId=255 (无车队)
    b[o1 + 3] = 255
    p = pk.parse_participants(bytes(b))
    d0 = p["drivers"][0]
    check("Participants.aiControlled = True（旧键 ai 保留）",
          d0.get("aiControlled") is True and d0.get("ai") is True, d0.get("aiControlled"))
    check("Participants.networkId = 77", d0.get("networkId") == 77, d0.get("networkId"))
    check("Participants.myTeam = True", d0.get("myTeam") is True, d0.get("myTeam"))
    check("Participants 原有字段不变",
          d0.get("teamId") == 8 and d0.get("team") == "迈凯伦"
          and d0.get("raceNumber") == 4 and d0.get("name") == "Lando", d0)
    d1 = p["drivers"][1]
    check("teamId=255 显示为 无（不再 车队255）", d1.get("team") == "无", d1.get("team"))


def p03_car_damage():
    b = _buf(10, player=2)
    o = pk.HEADER.size + 2 * 46
    b[o + 34] = 1                       # drsFault
    b[o + 35] = 0                       # ersFault
    b[o + 44] = 1                       # engineBlown
    b[o + 45] = 0                       # engineSeized
    b[o + 28] = 17                      # frontLeftWingDamage
    d = pk.parse_car_damage(bytes(b), 2)
    check("drsFault is True", d.get("drsFault") is True, d.get("drsFault"))
    check("ersFault is False", d.get("ersFault") is False, d.get("ersFault"))
    check("engineBlown is True", d.get("engineBlown") is True, d.get("engineBlown"))
    check("engineSeized is False", d.get("engineSeized") is False, d.get("engineSeized"))
    check("空力面字段没串位（frontLeftWingDamage=17）",
          d.get("frontLeftWingDamage") == 17, d.get("frontLeftWingDamage"))
    for k in ("drsFault", "ersFault", "engineBlown", "engineSeized"):
        check("%s 类型是 bool" % k, isinstance(d.get(k), bool), type(d.get(k)).__name__)


def p04_car_setups():
    b = _buf(5)
    o = pk.HEADER.size
    for i in range(22):
        p = o + i * 50
        struct.pack_into("<4B", b, p, 20, 30, 50, 50)   # 翼角 + 差速
        b[p + 26] = 100                                 # brakePressure
        b[p + 27] = 56                                  # brakeBias
        for k in range(4):                              # tyrePressurePsi
            struct.pack_into("<f", b, p + 29 + 4 * k, 22.0)
        struct.pack_into("<f", b, p + 46, 30.0)         # fuelLoadKg
    end = o + 22 * 50
    struct.pack_into("<f", b, end, 17.5)                # nextFrontWingValue
    cs = pk.parse_car_setups(bytes(b))
    check("按标准偏移 29 解出", cs.get("offsetGuessed") == 0, cs.get("offsetGuessed"))
    check("nextFrontWingValue = 17.5", cs.get("nextFrontWingValue") == 17.5,
          cs.get("nextFrontWingValue"))
    check("22 台车照旧", len(cs.get("cars") or []) == 22, len(cs.get("cars") or []))


def p05_grid_lap_result_status():
    b = _buf(2)
    o = pk.HEADER.size                    # car 0
    b[o + 45] = 3                         # resultStatus = 完赛
    g = pk.parse_grid_lap(bytes(b))
    check("gridLap[0].resultStatus = 3", g and g[0].get("resultStatus") == 3,
          g and g[0].get("resultStatus"))
    check("gridLap 原有字段不受影响（carIdx/position）",
          g[0].get("carIdx") == 0 and "position" in g[0], g[0])


CASES = [p01_session, p02_participants, p03_car_damage,
         p04_car_setups, p05_grid_lap_result_status]


def main():
    for fn in CASES:
        print("\n[%s]" % fn.__name__)
        fn()
    print("\n结果：%d 通过，%d 失败" % (_stat["ok"], _stat["bad"]))
    return 0 if _stat["bad"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
