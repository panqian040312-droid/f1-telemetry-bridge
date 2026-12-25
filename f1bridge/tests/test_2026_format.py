# -*- coding: utf-8 -*-
"""2026 Season Pack（m_packetFormat=2026、24 车）解析回归测试（2026-12-26）。

背景：此前 packets.py 只按 2025 布局解析，收到 2026 包直接拒收（formatOk=False）。
现在按 TAsteroid 的 v2026.rs 与 rdgonzaga/f1-game-telemetry 的 udp-spec 补上 2026
分支：24 车、各包不同的单车步长/偏移。**尚无 2026 真 raw**，本文件用合成包
按字段偏移逐项验证，真实包回放要等用户游戏里 UDP Format 选 2026 录一段。

    cd f1bridge
    python tests/test_2026_format.py
"""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import packets as pk           # noqa: E402

_stat = {"ok": 0, "bad": 0}


def check(name, cond, detail=""):
    if cond:
        _stat["ok"] += 1
        print("  ✓ %s" % name)
    else:
        _stat["bad"] += 1
        print("  ✗ %s  %s" % (name, detail))
    return bool(cond)


def hdr(fmt, pid, player=4, uid=123, st=100.0):
    return pk.HEADER.pack(fmt, 25, 1, 26, 1, pid, uid, st, 1, 1, player, 255)


def build(fmt, pid, size, player=4):
    b = bytearray(size)
    b[0:pk.HEADER.size] = hdr(fmt, pid, player)
    return b


def t01_constants():
    sizes = pk.KNOWN_SIZES_2026
    check("2026 有 17 种包（含 16 CarTelemetry2）", len(sizes) == 17, len(sizes))
    check("2026 包长与 udp-spec 一致",
          sizes[0] == 1325 and sizes[1] == 926 and sizes[2] == 1399
          and sizes[4] == 1470 and sizes[5] == 1233 and sizes[6] == 1448
          and sizes[7] == 1445 and sizes[10] == 1133 and sizes[15] == 1231,
          sizes)
    check("SUPPORTED_FORMATS = (2025, 2026)", pk.SUPPORTED_FORMATS == (2025, 2026))
    check("24 车（2026）", pk.grid_count(2026) == 24 and pk.grid_count(2025) == 22)
    check("2026 各包步长/结构体长度对",
          pk.MOTION_2026.size == 54 and pk.CAR_TELEM_2026.size == 59
          and pk.CAR_STATUS_2026.size == 59 and pk.PARTICIPANT_2026.size == 60)


def t02_session():
    b = build(2026, 1, 926)
    base = pk.HEADER.size
    b[base] = 1                 # weatherId
    b[base + 1] = 31            # trackTemperatureC
    b[base + 2] = 24            # airTemperatureC
    b[base + 3] = 30            # totalLaps
    struct.pack_into("<H", b, base + 4, 5412)   # trackLengthM
    b[base + 6] = 15            # sessionType (Race)
    b[base + 7] = 5             # trackId
    b[base + 8] = 13            # formula = F1 26（2026 新增）
    b[base + 14] = 0            # gamePaused
    b[base + 15] = 0            # isSpectating
    b[base + 124] = 1           # safetyCarStatusId
    b[base + 126] = 1           # numWeatherForecastSamples
    # 第一条预报（8B @+127）
    struct.pack_into("<BBBbbbbB", b, base + 127, 15, 10, 1, 30, 0, 25, 2, 40)
    pid, out = pk.parse_packet(bytes(b))
    check("Session 2026：formatOk/sizeOk 均 True",
          pid == 1 and out.get("formatOk") and out.get("sizeOk"), (out or {}).get("formatOk"))
    check("Session 2026：基础字段回到 2026 偏移",
          out.get("weatherId") == 1 and out.get("trackTemperatureC") == 31
          and out.get("airTemperatureC") == 24 and out.get("totalLaps") == 30
          and out.get("trackLengthM") == 5412 and out.get("sessionTypeId") == 15
          and out.get("trackId") == 5 and out.get("formula") == 13,
          {k: out.get(k) for k in ("weatherId", "trackLengthM", "formula", "trackId")})
    fc = out.get("weatherForecast") or []
    check("Session 2026：预报 1 条且字段对",
          len(fc) == 1 and fc[0].get("inMin") == 10 and fc[0].get("rainPercent") == 40
          and fc[0].get("trackTempChange") == "升" and fc[0].get("airTempChange") == "不变",
          fc[:1])
    check("Session 2026：安全车状态读到", out.get("safetyCarStatusId") == 1)


def t03_lap_data():
    b = build(2026, 2, 1399, player=23)
    vals = [0] * 33
    vals[13] = 7      # position
    vals[14] = 12     # currentLapNum
    vals[15] = 0      # pitStatus
    vals[26] = 3      # resultStatus = 完赛
    vals[10] = 1500.0  # lapDistanceM
    base = pk.HEADER.size + 23 * pk.LAP_DATA.size
    b[base:base + pk.LAP_DATA.size] = pk.LAP_DATA.pack(*vals)
    pid, out = pk.parse_packet(bytes(b))
    ld = out.get("lapData") or {}
    check("LapData 2026：playerCarIndex=23 可解析",
          out.get("formatOk") and out.get("sizeOk") and ld.get("position") == 7
          and ld.get("currentLapNum") == 12 and ld.get("lapDistanceM") == 1500.0,
          ld)
    check("LapData 2026：resultStatus 在 +26 位置（完赛=3）",
          ld.get("resultStatus") == "完赛", ld.get("resultStatus"))
    grid = out.get("gridLap") or []
    check("LapData 2026：全场 24 台 + gridExpected=24",
          len(grid) == 24 and out.get("gridCount") == 24 and out.get("gridExpected") == 24,
          (len(grid), out.get("gridExpected")))


def t04_participants():
    b = build(2026, 4, 1470)
    b[pk.HEADER.size] = 24      # numActiveCars
    base = pk.HEADER.size + 1
    slot = pk.PARTICIPANT_2026.pack(0, 100, 7, 65535, 1, 44, 1,
                                    b"TEST DRIVER".ljust(32, b"\0"), b"\0" * 18)
    b[base + 23 * 60: base + 24 * 60] = slot
    pid, out = pk.parse_packet(bytes(b))
    ps = out.get("participants") or {}
    ds = ps.get("drivers") or []
    d = ds[23] if len(ds) > 23 else {}
    check("Participants 2026：formatOk/sizeOk + 24 人", out.get("formatOk")
          and out.get("sizeOk") and len(ds) == 24 and ps.get("numActive") == 24,
          (len(ds), ps.get("numActive")))
    check("Participants 2026：60B 槽位偏移对（u16 车队/名字在 +10）",
          d.get("name") == "TEST DRIVER" and d.get("driverId") == 100
          and d.get("networkId") == 7 and d.get("teamId") == 65535
          and d.get("myTeam") is True and d.get("raceNumber") == 44
          and d.get("team") == "无", d)


def t05_telemetry():
    b = build(2026, 6, 1448, player=23)
    vals = [0] * 31
    vals[0] = 320            # speedKph
    vals[1] = 1.0            # throttle
    vals[3] = 0.0            # brake
    vals[5] = 7              # gear
    vals[22] = 105           # engineTempC（2026 u8 @+38）
    vals[23] = 22.5          # tyresPressurePsi[0]（2026 @+39）
    vals[24] = 22.4
    vals[25] = 22.6
    vals[26] = 22.3
    base = pk.HEADER.size + 23 * 59
    b[base:base + 59] = pk.CAR_TELEM_2026.pack(*vals)
    check("构造：2026 发动机温在槽内 +38（u8）",
          b[base + 38] == 105 and struct.unpack_from("<f", b, base + 39)[0] == 22.5)
    pid, out = pk.parse_packet(bytes(b))
    t = out.get("carTelemetry") or {}
    check("CarTelemetry 2026：59B 步长 + 发动机温/胎压偏移对",
          out.get("formatOk") and out.get("sizeOk") and t.get("speedKph") == 320
          and t.get("gear") == 7 and t.get("engineTempC") == 105
          and t.get("tyresPressurePsi", [None])[0] == 22.5, t)
    gt = out.get("gridTelemetry") or []
    check("CarTelemetry 2026：全场 24 台", len(gt) == 24, len(gt))


def t06_status():
    b = build(2026, 7, 1445, player=23)
    vals = [0] * 26
    vals[2] = 2              # fuelMix
    vals[5] = 38.5           # fuelInTankKg
    vals[7] = 12.3           # fuelRemainingLaps
    vals[13] = 18            # actual = C3
    vals[14] = 17            # visual = 中
    vals[15] = 5             # tyresAgeLaps
    vals[16] = 0             # fiaFlags
    vals[17] = 600000.0      # ICE power
    vals[18] = 100000.0      # MGU-K power
    vals[19] = 2000000.0     # ersStoreJ (50%)
    vals[20] = 3             # mode id 3 → 2026 = Boost
    vals[21] = 100000.0      # harv mguk
    vals[22] = 50000.0       # harv mguh
    vals[23] = 2500000.0     # ersHarvestLimitPerLap (@+50)
    vals[24] = 1200000.0     # ersDeployedThisLap (@+54)
    base = pk.HEADER.size + 23 * 59
    b[base:base + 59] = pk.CAR_STATUS_2026.pack(*vals)
    check("构造：2026 ersHarvestLimitPerLap @+50、deployed @+54",
          struct.unpack_from("<f", b, base + 50)[0] == 2500000.0
          and struct.unpack_from("<f", b, base + 54)[0] == 1200000.0)
    pid, out = pk.parse_packet(bytes(b))
    s = out.get("carStatus") or {}
    check("CarStatus 2026：59B 步长 + 新字段/偏移对",
          out.get("formatOk") and out.get("sizeOk")
          and s.get("fuelInTankKg") == 38.5 and s.get("actualTyreCompoundId") == 18
          and s.get("tyresAgeLaps") == 5 and s.get("ersStorePercent") == 50.0
          and s.get("ersHarvestLimitPerLapJ") == 2500000.0
          and s.get("ersDeployedThisLapJ") == 1200000.0, s)
    check("CarStatus 2026：ERS 模式 3 叫 Boost", s.get("ersDeployMode") == "Boost",
          s.get("ersDeployMode"))
    gs = out.get("gridStatus") or []
    check("CarStatus 2026：全场 24 台", len(gs) == 24, len(gs))


def t07_motion():
    b = build(2026, 0, 1325, player=23)
    base = pk.HEADER.size + 23 * 54
    struct.pack_into("<3f", b, base, 100.0, 2.5, 200.0)      # world pos
    struct.pack_into("<hhh", b, base + 36, -1500, 2000, 350)  # G int16 ÷1000
    struct.pack_into("<3f", b, base + 42, 0.1, 0.02, -0.01)   # yaw/pitch/roll
    pid, out = pk.parse_packet(bytes(b))
    m = out.get("motion") or {}
    check("Motion 2026：54B 步长 + G 值 int16/1000",
          out.get("formatOk") and out.get("sizeOk")
          and m.get("gLateral") == -1.5 and m.get("gLongitudinal") == 2.0
          and m.get("gVertical") == 0.35, m)
    check("Motion 2026：世界坐标与姿态偏移对",
          m.get("worldX") == 100.0 and m.get("worldZ") == 200.0
          and m.get("yaw") == 0.1 and m.get("pitch") == 0.02 and m.get("roll") == -0.01, m)
    gm = out.get("gridMotion") or []
    check("Motion 2026：全场 24 台坐标", len(gm) == 24 and gm[23].get("x") == 100.0,
          (len(gm), gm[23] if gm else None))


def t08_damage():
    b = build(2026, 10, 1133, player=23)
    vals = [0] * 34
    vals[0] = 12.0
    vals[1] = 13.0
    vals[2] = 11.0
    vals[3] = 10.0
    vals[16] = 3        # frontLeftWingDamage
    vals[22] = 1        # drsFault（bool）
    base = pk.HEADER.size + 23 * 46
    b[base:base + 46] = pk.CAR_DAMAGE.pack(*vals)
    pid, out = pk.parse_packet(bytes(b))
    d = out.get("carDamage") or {}
    check("CarDamage 2026：46B 步长 + 24 车 + 故障标志",
          out.get("formatOk") and out.get("sizeOk")
          and d.get("tyresWearPercent") == [12.0, 13.0, 11.0, 10.0]
          and d.get("frontLeftWingDamage") == 3 and d.get("drsFault") is True,
          (d.get("tyresWearPercent"), d.get("drsFault")))
    gd = out.get("gridDamage") or []
    check("CarDamage 2026：全场 24 台", len(gd) == 24 and gd[23].get("wearMax") == 13.0,
          (len(gd), gd[23] if gd else None))


def t09_setups():
    b = build(2026, 5, 1233)
    vals = [20, 15, 50, 50, -2.5, -2.0, 0.1, 0.2, 30, 60, 10, 15,
            20, 70, 80, 56, 60, 22.0, 22.0, 22.0, 22.0, 0, 30.0]
    pack = pk.CAR_SETUP.pack(*vals)
    base = pk.HEADER.size
    for i in range(24):
        b[base + i * 50: base + (i + 1) * 50] = pack
    struct.pack_into("<f", b, pk.HEADER.size + 24 * 50, 11.5)
    pid, out = pk.parse_packet(bytes(b))
    cs = out.get("carSetups") or {}
    check("CarSetups 2026：24×50 + nextFrontWingValue @+1229",
          out.get("formatOk") and out.get("sizeOk")
          and cs.get("offsetGuessed") == 0 and len(cs.get("cars") or []) == 24
          and cs.get("nextFrontWingValue") == 11.5
          and (cs.get("cars") or [{}])[23].get("brakeBias") == 56,
          {k: cs.get(k) for k in ("offsetGuessed", "nextFrontWingValue")})


def t10_final_and_misc():
    b = build(2026, 8, 1134)
    b[pk.HEADER.size] = 24
    vals = [0] * 36
    vals[0] = 1
    vals[1] = 30
    vals[2] = 1
    vals[3] = 25
    vals[4] = 1
    vals[5] = 3
    vals[7] = 83000
    vals[8] = 2400.5
    vals[11] = 2
    vals[12] = 18
    vals[13] = 18
    vals[20] = 15
    vals[21] = 30
    pack = pk.FINAL_CLASS.pack(*vals)
    base = pk.HEADER.size + 1 + 23 * 46
    b[base:base + 46] = pack
    pid, out = pk.parse_packet(bytes(b))
    fc = out.get("finalClassification") or {}
    cars = fc.get("cars") or []
    c23 = [c for c in cars if c.get("carIdx") == 23]
    check("FinalClassification 2026：24 车步长 46 + 第 24 台可读",
          out.get("formatOk") and out.get("sizeOk") and fc.get("numCars") == 24
          and len(c23) == 1 and c23[0].get("points") == 25 and c23[0].get("bestLapMs") == 83000,
          (fc.get("numCars"), len(cars), c23[:1]))

    # LapPositions：24 宽一行（29+2+50×24 = 1231）
    b = build(2026, 15, 1231)
    b[pk.HEADER.size] = 2          # numLaps
    b[pk.HEADER.size + 1] = 0      # lapStart
    row0 = pk.HEADER.size + 2
    b[row0 + 23] = 1               # carIdx 23 第一
    b[row0 + 0] = 2                # carIdx 0 第二
    b[row0 + 24 + 1] = 1           # 第二行 carIdx 1 第一
    pid, out = pk.parse_packet(bytes(b))
    lp = out.get("lapPositions") or {}
    laps = lp.get("laps") or []
    check("LapPositions 2026：24 宽步长、carIdx 23 可读",
          out.get("formatOk") and out.get("sizeOk") and len(laps) == 2
          and laps[0]["byCar"][23] == 1 and laps[0]["byCar"][0] == 2
          and laps[0]["order"][:2] == [23, 0] and laps[1]["byCar"][1] == 1,
          laps[:1])

    # TyreSets carIdx 23、SessionHistory carIdx 23：同长度包也要能读
    b = build(2026, 12, 231)
    b[pk.HEADER.size] = 23
    _, out = pk.parse_packet(bytes(b))
    ts = out.get("tyreSets") or {}
    check("TyreSets 2026：carIdx=23 可读", out.get("formatOk") and ts.get("carIdx") == 23
          and len(ts.get("sets") or []) == 20, ts.get("carIdx"))

    b = build(2026, 11, 1460)
    b[pk.HEADER.size] = 23
    _, out = pk.parse_packet(bytes(b))
    sh = out.get("sessionHistory") or {}
    check("SessionHistory 2026：carIdx=23 可读", out.get("formatOk") and sh.get("carIdx") == 23,
          sh.get("carIdx"))

    # 未知格式（哪怕长度与 2026 相同）仍须被拒
    b = build(2027, 7, 1445)
    _, out = pk.parse_packet(bytes(b))
    check("未知格式 2027（同长度）→ formatOk=False 且不解析包体",
          out.get("formatOk") is False and "carStatus" not in out, out.get("formatOk"))


CASES = [t01_constants, t02_session, t03_lap_data, t04_participants, t05_telemetry,
         t06_status, t07_motion, t08_damage, t09_setups, t10_final_and_misc]


def main():
    for fn in CASES:
        print("\n[%s]" % fn.__name__)
        fn()
    print("\n结果：%d 通过，%d 失败" % (_stat["ok"], _stat["bad"]))
    return 0 if _stat["bad"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
