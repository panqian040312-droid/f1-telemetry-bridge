#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
F1 25 UDP 包结构定义与解析

所有结构体来自 F1 25 官方 UDP 规格（EA 论坛发布的 "Data Output from F1 25 Game" v3），
字段顺序与类型按原文，字节数用下面的 KNOWN_SIZES 做运行时自检。

注意：所有结构都是紧密打包、小端序，Python 的 "<" 前缀就是无填充小端，正好对应。
车轮数组顺序固定为 [左后, 右后, 左前, 右前]。
"""

import struct

# ---------------------------------------------------------------- 包 ID

PACKET_NAMES = {
    0: "Motion", 1: "Session", 2: "LapData", 3: "Event", 4: "Participants",
    5: "CarSetups", 6: "CarTelemetry", 7: "CarStatus", 8: "FinalClassification",
    9: "LobbyInfo", 10: "CarDamage", 11: "SessionHistory", 12: "TyreSets",
    13: "MotionEx", 14: "TimeTrial", 15: "LapPositions", 16: "CarTelemetry2",
}

# 官方规格里每个包声明的字节数，用来校验解析前提。
#
# ⚠️ 两套口径，别混（改进表 P2-4）：
#    这张表是**官方声明值**，实测真包和它对得上（1285 / 1352 / 1133 …）。
#    而 struct 结构体加起来的长度是**另一回事**：实测差 2 / 4 / 3 字节，
#    因为包尾有规格没写、也没解析的填充字节（pid2 尾 `0000ffff`、
#    pid5 尾 `0000d041` 小端 float = 26.0、pid6 尾 20 种随帧变化）。
#    所以：**判断"这个包能不能按现在的步长解析"用这张表**（sizeOk）；
#    想知道"结构体本身多长"用结构体的 .size。两者不该互相比对。
#    规格原文里 grep 1285 / 1352 / 1133 是零命中 —— 这几个数来自实测，不是抄文档。
KNOWN_SIZES = {
    0: 1349, 1: 753, 2: 1285, 3: 45, 4: 1284, 5: 1133, 6: 1352,
    7: 1239, 8: 1042, 9: 954, 10: 1041, 11: 1460, 12: 231,
    13: 273, 14: 101, 15: 1131,
}

# 2026 Season Pack（m_packetFormat=2026，24 车）的官方包长。来源：
# rdgonzaga/f1-game-telemetry docs/udp-spec.md（MIT，其 tests/test_fixtures.py 用真录像验过）。
# 2025 有的包 2026 都有，另多一个 16 CarTelemetry2（269B，本模块只认长度、暂不解析）。
KNOWN_SIZES_2026 = {
    0: 1325, 1: 926, 2: 1399, 3: 45, 4: 1470, 5: 1233, 6: 1448, 7: 1445,
    8: 1134, 9: 1062, 10: 1133, 11: 1460, 12: 231, 13: 273, 14: 104,
    15: 1231, 16: 269,
}
KNOWN_SIZES_BY_FORMAT = {2025: KNOWN_SIZES, 2026: KNOWN_SIZES_2026}
# 2025 与 2026 都支持（按包头 m_packetFormat 偏移 0 分流）。
# 2026 的包头一样、包体按 24 车/偏移变化（见各结构体旁的注释），有 4 个包长与 2025 相同
# （Event/SessionHistory/TyreSets/MotionEx），所以不能只靠长度判断格式。
SUPPORTED_FORMATS = (2025, 2026)
GRID_BY_FORMAT = {2025: 22, 2026: 24}

# ---------------------------------------------------------------- 结构体

# 包头 29 字节，F1 23 / 24 / 25 一致
HEADER = struct.Struct("<HBBBBBQfIIBB")

# 单车 CarTelemetryData 60 字节（2025）
CAR_TELEM = struct.Struct("<HfffBbHBBH4H4B4BH4f4B")
# 2026：59 字节/车 —— m_engineTemperature 由 u16 变 u8（@+38），胎压整体前移 1 字节到 @+39
CAR_TELEM_2026 = struct.Struct("<HfffBbHBBH4H4B4BB4f4B")

# 单车 LapData 57 字节（F1 25 比早期版本多了车速陷阱两项，各 4+1 字节）
LAP_DATA = struct.Struct("<IIHBHBHBHB3f15BHHBfB")

# 单车 CarStatusData 55 字节
# 🔴 2026-12-10（ERS 交接单）：原来写成 "<5B3f2HBHB3Bb3fB3fB"，
#    m_drsAllowed 和 m_drsActivationDistance 的类型是**反的**（官方是 uint8 再 uint16）。
#    两者加起来都是 3 字节，所以总长和后面所有字段的偏移碰巧没变，ERS 三个量一直读得对；
#    但 drsAllowed 被当成 uint16 读 = drsAllowed + 高字节<<8，DRS 距离非零时它就恒为 True。
#    下面按官方规格（references/规格纯文本-可搜索.txt:1495 起）逐字段对齐。
CAR_STATUS = struct.Struct("<5B3f2HBBH3Bb3fB3fB")
# 2026：59 字节/车 —— +50 插入 m_ersHarvestLimitPerLap(f32)，m_ersDeployedThisLap 挪到 +54
CAR_STATUS_2026 = struct.Struct("<5B3f2HBBH3Bb3fB4fB")
# 轮胎三个字段在 CarStatusData 内的字节偏移（2026-12-12 按官方规格核算，
# 并用 raw 实测核对过 actual=18/visual=17 的组合）：
#   +25 m_actualTyreCompound uint8  16=C5 17=C4 18=C3 19=C2 20=C1 21=C0 22=C6 7=inter 8=wet
#   +26 m_visualTyreCompound uint8  16=soft 17=medium 18=hard 7=inter 8=wet（只管颜色）
#   +27 m_tyresAgeLaps uint8       这套胎已经跑了几圈（0 合法）
# 包内绝对偏移 = 29（包头）+ 55*carIdx + 上面那个值；三者在同一个包里、同一帧，
# 所以"配方 ↔ 颜色"天然是同一时刻的一对，不需要额外对齐。

# 单车 CarDamageData 46 字节
CAR_DAMAGE = struct.Struct("<4f4B4B4B18B")

# Session 包头部的前 16 个字段，共 19 字节（后面是 21 个赛段旗标 + 天气预报，本项目暂不解）
SESSION_HEAD = struct.Struct("<BbbBHBbBHHBBBBBB")

# Session 包尾部：跳过 MarshalZone[21]（每个 5 字节）和 WeatherForecastSample[64]（每个 8 字节）
# 之后才是规则/辅助这些设置。偏移 = 29 + 19 + 105 + 1(安全车) + 1(联机) + 1(天气预报条数) + 512 + 1 + 1 + 12
SESSION_TAIL_OFFSET = HEADER.size + SESSION_HEAD.size + 21 * 5 + 1 + 1 + 1 + 64 * 8 + 1 + 1 + 12
SESSION_TAIL = struct.Struct("<" + "B" * 14 + "I" + "B" * 17)   # 35 字节

# 天气预报：紧跟在安全车状态和联机标志之后，64 条 × 8 字节
FORECAST_OFFSET = HEADER.size + SESSION_HEAD.size + 21 * 5 + 1 + 1 + 1
FORECAST_MAX = 64
FORECAST_SAMPLE = struct.Struct("<BBBbbbbB")   # 赛段, 分钟偏移, 天气, 赛道温, 赛道温变化, 气温, 气温变化, 降雨概率%

SESSION_LENGTH = {0: "无", 2: "极短", 3: "短", 4: "中(50%)", 5: "中长", 6: "长", 7: "全程"}
RECOVERY_MODE = {0: "无", 1: "倒带", 2: "自动恢复"}
FLASHBACK_LIMIT = {0: "低", 1: "中", 2: "高", 3: "无限"}
BRAKE_ASSIST = {0: "关", 1: "低", 2: "中", 3: "高"}
GEARBOX_ASSIST = {1: "手动", 2: "手动+提示", 3: "自动"}
RACING_LINE = {0: "关", 1: "仅弯道", 2: "全开"}
CAR_DAMAGE_LEVEL = {0: "关", 1: "减弱", 2: "标准", 3: "仿真"}
# ↑ 注意：不能叫 CAR_DAMAGE，那个名字已经是车损包（包 10）的结构体了

# Session History 包
HIST_HEAD = struct.Struct("<7B")          # carIdx, numLaps, numTyreStints, 三个最佳分段所在圈 + 最佳圈所在圈
HIST_LAP = struct.Struct("<IHBHBHBB")     # 单圈记录 14 字节
HIST_STINT = struct.Struct("<3B")         # 一段轮胎 3 字节
HIST_MAX_LAPS = 100
HIST_MAX_STINTS = 8

WHEEL_ORDER = ["左后", "右后", "左前", "右前"]
WHEEL_ORDER_EN = ["RL", "RR", "FL", "FR"]

# ---------------------------------------------------------------- 枚举名

TYRE_COMPOUND = {
    16: "C5", 17: "C4", 18: "C3", 19: "C2", 20: "C1", 21: "C0", 22: "C6",
    7: "半雨胎", 8: "全雨胎", 9: "经典干胎", 10: "经典雨胎",
    11: "F2 超软", 12: "F2 软", 13: "F2 中", 14: "F2 硬", 15: "F2 雨胎",
}
SESSION_TYPE = {
    0: "未知", 1: "一练", 2: "二练", 3: "三练", 4: "短练习",
    5: "Q1", 6: "Q2", 7: "Q3", 8: "短排位", 9: "单圈排位",
    10: "冲刺排位1", 11: "冲刺排位2", 12: "冲刺排位3",
    13: "短冲刺排位", 14: "单圈冲刺排位",
    15: "正赛", 16: "正赛2", 17: "正赛3",
    18: "计时赛",
}
# 以上编号以官方规格 PDF 的 Session types 表为准（10~14 是冲刺排位系列，15 才是正赛）
WEATHER = {0: "晴", 1: "少云", 2: "阴", 3: "小雨", 4: "大雨", 5: "暴雨"}
SAFETY_CAR = {0: "无", 1: "安全车", 2: "虚拟安全车", 3: "暖胎圈"}
# 天气预报表里温度变化方向（int8：0=升、1=降、2=不变）。来自 2026-12-26 对照
# TAsteroid/F1-25-telemetry-record 的 temp_change_name()（MIT）。
TEMP_CHANGE = {0: "升", 1: "降", 2: "不变"}
PIT_STATUS = {0: "在赛道", 1: "进站中", 2: "维修区"}
TEAMS = {
    0: "梅赛德斯", 1: "法拉利", 2: "红牛", 3: "威廉姆斯", 4: "阿斯顿·马丁",
    5: "阿尔派", 6: "RB", 7: "哈斯", 8: "迈凯伦", 9: "索伯",
    41: "F1 通用", 104: "自定义车队", 129: "Konnersport",
    255: "无",          # 2025 的 teamId=255 表示没有车队
    65535: "无",        # 2026 布局的 teamId 是 u16，无车队 = 65535
}
DRIVER_STATUS = {0: "车库", 1: "飞驰圈", 2: "回场圈", 3: "出场圈", 4: "在赛道上"}
FUEL_MIX = {0: "省油", 1: "标准", 2: "浓", 3: "最浓"}
ERS_MODE = {0: "无", 1: "中等", 2: "热圈", 3: "超车"}
ERS_MODE_2026 = {0: "无", 1: "中等", 2: "热圈", 3: "Boost"}   # 2026 模式 3 改名
RESULT_STATUS = {0: "无效", 1: "未激活", 2: "比赛中", 3: "完赛",
                 4: "未完赛", 5: "取消资格", 6: "未分类", 7: "退赛"}
# 官方规格：-1 = 未知, 0 = 无, 1 = 绿, 2 = 蓝, 3 = 黄（红旗不在这个字段里，看 numRedFlagPeriods）
# 罚单类型（官方规格附录）。16 在新版里含义变了，实测发生在完赛车上，
# 不硬套旧表，留"未映射"让它显眼。
PENALTY_TYPE = {0: "通过维修区", 1: "停走罚", 2: "发车位罚退", 3: "罚单提醒",
                4: "罚时", 5: "警告", 6: "取消资格", 7: "从维修区起步",
                8: "停车超时", 9: "轮胎规则", 10: "本圈取消", 11: "本圈+下圈取消",
                12: "本圈取消(无理由)", 13: "本圈+下圈取消(无理由)",
                14: "本圈+上圈取消", 15: "本圈+上圈取消(无理由)"}

FIA_FLAG = {-1: "未知", 0: "无", 1: "绿旗", 2: "蓝旗", 3: "黄旗"}

# 赛段旗标：float zoneStart(0~1 圈内位置) + int8 flag，共 5 字节 × 21 段
MARSHAL_ZONE = struct.Struct("<fb")


def _enum(table, value):
    # 0 不是合法枚举值，而是"游戏这一帧没给"（对手车的配方最常见）。
    # 写成"未知(0)"会让下游/AI 以为那是个编号，2026-12-11 语音就念成
    # "皮亚斯特里 用 未知(0)"。统一成"未知"。
    if value is None or (value == 0 and 0 not in table):
        return "未知"
    return table.get(value, "未知(%s)" % value)


# ---------------------------------------------------------------- 工具

def ms_to_time(ms):
    """毫秒 -> 可读圈速；0 或无效返回 None"""
    if not ms or ms <= 0:
        return None
    m, r = divmod(ms, 60000)
    s, ms2 = divmod(r, 1000)
    return "%d:%02d.%03d" % (m, s, ms2)


def sector_to_ms(ms_part, minutes_part):
    if not ms_part and not minutes_part:
        return None
    return (minutes_part or 0) * 60000 + (ms_part or 0)


# ---------------------------------------------------------------- 解析

def parse_header(data):
    if len(data) < HEADER.size:
        return None
    (fmt, year, maj, mi, pver, pid, uid, stime,
     fid, ofid, player, secondary) = HEADER.unpack_from(data, 0)
    return {
        "packetFormat": fmt, "gameYear": year, "packetVersion": pver,
        "packetId": pid, "sessionUID": uid, "sessionTime": round(stime, 3),
        "frameIdentifier": fid,
        # 2026-12-16：官方定义它"doesn't go back after flashbacks" —— 回退时 fid 会
        # 回卷，它是唯一不回卷的墙钟，用来区分"真回退"与"包头重置(fid/ofid 同时归 0)"。
        # 以前解出来就丢了（返回值里没有这个键），下游只能靠 sessionTime 猜回退。
        "overallFrameIdentifier": ofid,
        "playerCarIndex": player,
    }


def _parse_forecast(data):
    """天气预报（64 条，每条给"多少分钟后的天气 + 降雨概率"）。"""
    fc = []
    for i in range(FORECAST_MAX):
        off = FORECAST_OFFSET + i * FORECAST_SAMPLE.size
        if off + FORECAST_SAMPLE.size > len(data):
            break
        st_, toff, we, tt, ttc, at, atc, rp = FORECAST_SAMPLE.unpack_from(data, off)
        if toff == 0 and we == 0 and rp == 0 and i > 0:
            break                       # 空槽
        fc.append({"inMin": toff, "weather": _enum(WEATHER, we), "weatherId": we,
                   "rainPercent": rp, "trackTempC": tt, "airTempC": at,
                   # 2026-12-26 对照 TAsteroid 补：温度升降方向（ttc/atc 原本解了但扔了）
                   "trackTempChange": _enum(TEMP_CHANGE, ttc),
                   "trackTempChangeId": ttc,
                   "airTempChange": _enum(TEMP_CHANGE, atc),
                   "airTempChangeId": atc,
                   "sessionTypeId": st_,
                   "sessionType": _enum(SESSION_TYPE, st_)})
    return fc


def parse_session(data):
    if len(data) < HEADER.size + SESSION_HEAD.size:
        return None
    (weather, track_temp, air_temp, total_laps, track_len, stype, track_id,
     formula, time_left, duration, pit_limit, paused, spectating,
     spec_idx, sli, num_zones) = SESSION_HEAD.unpack_from(data, HEADER.size)

    # 安全车状态紧跟在 MarshalZone[21] 之后，每个赛段 5 字节（float 起点 + int8 旗标）
    sc_off = HEADER.size + SESSION_HEAD.size + 21 * 5
    sc = data[sc_off] if len(data) > sc_off else 0
    # 紧跟安全车状态的是 m_networkGame（0=离线单人，1=线上）
    # 这个位很重要：单人有回退，线上没有——罚时要不要立刻报，靠它决定。
    net = data[sc_off + 1] if len(data) > sc_off + 1 else 0

    # 赛段旗标：21 个赛段，每段 5 字节（起点位置 + 旗标）。
    # 以前只用这段字节算偏移，旗标本身从来没读出来 —— 所以黄旗一次都没被看见。
    zones = []
    z_off = HEADER.size + SESSION_HEAD.size
    for i in range(21):
        off = z_off + i * 5
        if off + MARSHAL_ZONE.size > len(data):
            break
        start, flag = MARSHAL_ZONE.unpack_from(data, off)
        zones.append({"idx": i + 1, "startPct": round(start, 4), "flag": flag,
                      "flagText": FIA_FLAG.get(flag, "未知")})

    out = {
        "safetyCarStatus": _enum(SAFETY_CAR, sc),
        "safetyCarStatusId": sc,
        "networkGame": net,
        "online": bool(net),
        "weather": _enum(WEATHER, weather),
        "weatherId": weather,
        "trackTemperatureC": track_temp,
        "airTemperatureC": air_temp,
        "totalLaps": total_laps,
        "trackLengthM": track_len,
        "sessionType": _enum(SESSION_TYPE, stype),
        "sessionTypeId": stype,
        "trackId": track_id,
        # 2026-12-26 对照 TAsteroid 补：m_formula 一直解出来了却没往外给
        "formula": formula,
        "sessionTimeLeftSec": time_left,
        "sessionDurationSec": duration,
        "pitSpeedLimitKph": pit_limit,
        "gamePaused": bool(paused),
        # 观战/回放标记。回放播放时游戏会把玩家放到 spectator 视角，这一位就是 1。
        # 以前解出来了但没往上传，导致没法区分"我在开车"和"我在看回放"。
        "isSpectating": bool(spectating),
        "spectatorCarIndex": spec_idx,
        "numMarshalZones": num_zones,
        "marshalZones": zones,
        "yellowZones": [z["idx"] for z in zones if z["flag"] == 3],
    }

    # 天气预报（64 条）
    if len(data) >= FORECAST_OFFSET + FORECAST_SAMPLE.size:
        out["weatherForecast"] = _parse_forecast(data)
    # 尾部的规则/辅助设置（进站窗口、比赛长度、倒带限制、车损等级…）
    # 天气预报之后、三个 link id 之前：m_forecastAccuracy + m_aiDifficulty
    if len(data) > SESSION_TAIL_OFFSET - 12:
        out["forecastAccuracy"] = _enum({0: "完美", 1: "近似"},
                                        data[SESSION_TAIL_OFFSET - 14])
        out["aiDifficulty"] = data[SESSION_TAIL_OFFSET - 13]   # 0–110

    if len(data) >= SESSION_TAIL_OFFSET + SESSION_TAIL.size:
        v = SESSION_TAIL.unpack_from(data, SESSION_TAIL_OFFSET)
        # 合理性校验：这几个字段的取值范围是死的，超了就说明偏移算错了
        ok = v[4] <= 3 and v[5] <= 3 and v[10] <= 2 and v[15] <= 7 and v[24] <= 2 and v[25] <= 3
        if ok:
            out.update({
                "pitStopWindowIdealLap": v[0],
                "pitStopWindowLatestLap": v[1],
                "pitStopRejoinPosition": v[2],
                "steeringAssist": bool(v[3]),
                "brakingAssist": _enum(BRAKE_ASSIST, v[4]),
                "gearboxAssist": _enum(GEARBOX_ASSIST, v[5]),
                "pitAssist": bool(v[6]),
                "pitReleaseAssist": bool(v[7]),
                "ersAssist": bool(v[8]),
                "drsAssist": bool(v[9]),
                "dynamicRacingLine": _enum(RACING_LINE, v[10]),
                "dynamicRacingLineType": "3D" if v[11] else "2D",
                "ruleSet": v[13],
                "timeOfDayMin": v[14],
                "sessionLength": _enum(SESSION_LENGTH, v[15]),
                "sessionLengthId": v[15],
                "numSafetyCarPeriods": v[20],
                "numVirtualSafetyCarPeriods": v[21],
                "numRedFlagPeriods": v[22],
                "equalCarPerformance": bool(v[23]),
                "recoveryMode": _enum(RECOVERY_MODE, v[24]),
                "flashbackLimit": _enum(FLASHBACK_LIMIT, v[25]),
                "surfaceTypeId": v[26],
                "lowFuelMode": "困难" if v[27] else "简单",
                "raceStarts": "辅助" if v[28] else "手动",
                "tyreTemperatureMode": "表面+胎体" if v[29] else "仅表面",
                "pitLaneTyreSim": "关" if v[30] else "开",
                "carDamageLevel": _enum(CAR_DAMAGE_LEVEL, v[31]),
                # ↑ 名字必须叫 carDamageLevel，不能叫 carDamage ——
                #   那个键是车损包（包 10）的真实数据，撞名会把 bridge 的 LIVE 覆盖成字符串
            })
            out["sessionTailOk"] = True
        else:
            out["sessionTailOk"] = False
    return out


def parse_lap_data(data, player_idx, fmt=2025):
    base = HEADER.size + player_idx * LAP_DATA.size
    if base + LAP_DATA.size > len(data):
        return None
    v = LAP_DATA.unpack_from(data, base)
    return {
        "lastLapTimeMs": v[0],
        "lastLapTime": ms_to_time(v[0]),
        "currentLapTimeMs": v[1],
        "currentLapTime": ms_to_time(v[1]),
        "sector1": sector_to_ms(v[2], v[3]),
        "sector2": sector_to_ms(v[4], v[5]),
        "deltaToCarInFrontMs": sector_to_ms(v[6], v[7]),
        "deltaToLeaderMs": sector_to_ms(v[8], v[9]),
        "lapDistanceM": round(v[10], 1),
        "totalDistanceM": round(v[11], 1),
        "safetyCarDelta": round(v[12], 3),
        "position": v[13],
        "currentLapNum": v[14],
        "pitStatus": _enum(PIT_STATUS, v[15]),
        "pitStatusId": v[15],
        "numPitStops": v[16],
        "sector": v[17] + 1,
        "currentLapInvalid": bool(v[18]),
        "penaltiesSec": v[19],
        "totalWarnings": v[20],
        "cornerCuttingWarnings": v[21],
        # 这两个之前漏了：5 秒 / 10 秒停走罚时在游戏界面上看不见，只能从这里读
        "numUnservedDriveThroughPens": v[22],
        "numUnservedStopGoPens": v[23],
        "gridPosition": v[24],
        "driverStatus": _enum(DRIVER_STATUS, v[25]),
        "resultStatus": _enum(RESULT_STATUS, v[26]),
        "pitLaneTimerActive": bool(v[27]),
        "pitLaneTimeInLaneMs": v[28],
        "pitStopTimerMs": v[29],
        "speedTrapFastestKph": round(v[31], 1),
        "speedTrapFastestLap": None if v[32] == 255 else v[32],
    }


def parse_car_telemetry(data, player_idx, fmt=2025):
    st = CAR_TELEM_2026 if fmt == 2026 else CAR_TELEM
    base = HEADER.size + player_idx * st.size
    if base + st.size > len(data):
        return None
    v = st.unpack_from(data, base)
    return {
        "speedKph": v[0],
        "throttle": round(v[1], 3),
        "steer": round(v[2], 3),
        "brake": round(v[3], 3),
        "clutch": v[4],
        "gear": v[5],
        "rpm": v[6],
        "drs": bool(v[7]),
        "engineTempC": v[22],
        "brakesTempC": list(v[10:14]),
        "tyresSurfaceTempC": list(v[14:18]),
        "tyresInnerTempC": list(v[18:22]),
        "tyresPressurePsi": [round(x, 2) for x in v[23:27]],
        "surfaceType": list(v[27:31]),
    }


def parse_car_status(data, player_idx, fmt=2025):
    st = CAR_STATUS_2026 if fmt == 2026 else CAR_STATUS
    base = HEADER.size + player_idx * st.size
    if base + st.size > len(data):
        return None
    v = st.unpack_from(data, base)
    # 2026：+50 多了 ersHarvestLimitPerLap，ersDeployedThisLap 挪到 v[24]
    deployed_idx, harvest_idx = (24, 23) if fmt == 2026 else (23, None)
    return {
        "tractionControl": v[0],
        "antiLockBrakes": v[1],
        "fuelMix": _enum(FUEL_MIX, v[2]),
        "frontBrakeBias": v[3],
        "pitLimiterOn": bool(v[4]),
        "fuelInTankKg": round(v[5], 2),
        "fuelCapacityKg": round(v[6], 2),
        "fuelRemainingLaps": round(v[7], 2),
        "maxRpm": v[8],
        "idleRpm": v[9],
        "maxGears": v[10],
        "drsAllowed": bool(v[11]),
        "drsActivationDistanceM": v[12],
        # 配方（actual，物理分组用这个）与视觉（visual，只决定颜色）必须分开存。
        # 下游要显示"黄胎/白胎"只能读 visualTyreCompoundId —— 由 C 号推颜色是错的
        # （C3 巴西=黄、维加斯=白，见 tyre_labels.py）。
        "actualTyreCompoundId": v[13],
        "actualTyreCompound": _enum(TYRE_COMPOUND, v[13]),
        "visualTyreCompoundId": v[14],
        "visualTyreCompound": VISUAL_TYRE.get(v[14], str(v[14])),
        "tyresAgeLaps": v[15],
        "fiaFlags": v[16],
        "fiaFlag": FIA_FLAG.get(v[16], "未知"),
        "enginePowerIceW": round(v[17], 1),
        "enginePowerMgukW": round(v[18], 1),
        "ersStoreJoules": round(v[19], 1),
        # 🔴 2026-11-06（改进表 P2-1）：电池容量按 4 MJ 写死，而且**没有上限**——
        #    实测出现过 >4 MJ 的帧，算出来就是 120%，这个数还被 coach 拿去出建议。
        #    单帧只有一个焦耳值，反推不出真实容量（不知道满电是多少），所以：
        #    夹到 [0,100]，并标一个 assumed 让下游知道"这是按 4 MJ 估的"。
        "ersStorePercent": (round(min(100.0, max(0.0, v[19] / 4000000.0 * 100)), 1)
                            if v[19] > 0 else 0.0),
        "ersCapAssumed": True,          # True = 百分比是按 4 MJ 假设算的，不是实测容量
        "ersDeployMode": _enum(ERS_MODE_2026 if fmt == 2026 else ERS_MODE, v[20]),
        # 原始 id 也留着：ers.py 的快照要按 id 比较模式，按字符串比会在改名后崩
        "ersDeployModeId": v[20],
        "ersHarvestedThisLapMgukJ": round(v[21], 1),
        "ersHarvestedThisLapMguhJ": round(v[22], 1),
        "ersHarvestLimitPerLapJ": round(v[harvest_idx], 1) if harvest_idx is not None else None,
        "ersDeployedThisLapJ": round(v[deployed_idx], 1),
    }


def parse_car_damage(data, player_idx, fmt=2025):
    if player_idx >= grid_count(fmt):
        return None
    base = HEADER.size + player_idx * CAR_DAMAGE.size
    if base + CAR_DAMAGE.size > len(data):
        return None
    v = CAR_DAMAGE.unpack_from(data, base)
    # 2026-12-26：四个故障/爆缸标志改成明确的 bool（coach.fault_call 本来就是按真假读），
    # 并把键显式写出来 —— 以前用名字列表循环填，udpcover 的 AST 扫不到，误报成"还没解"。
    return {
        "tyresWearPercent": [round(x, 2) for x in v[0:4]],
        "tyresDamagePercent": list(v[4:8]),
        "brakesDamagePercent": list(v[8:12]),
        "tyreBlistersPercent": list(v[12:16]),
        "frontLeftWingDamage": v[16],
        "frontRightWingDamage": v[17],
        "rearWingDamage": v[18],
        "floorDamage": v[19],
        "diffuserDamage": v[20],
        "sidepodDamage": v[21],
        "drsFault": bool(v[22]),
        "ersFault": bool(v[23]),
        "gearBoxDamage": v[24],
        "engineDamage": v[25],
        "engineMguhWear": v[26],
        "engineEsWear": v[27],
        "engineCeWear": v[28],
        "engineIceWear": v[29],
        "engineMgukWear": v[30],
        "engineTcWear": v[31],
        "engineBlown": bool(v[32]),
        "engineSeized": bool(v[33]),
    }


def parse_event(data, player_idx=0):
    """事件包（id=3）：只看两种。

    PENA 处罚：官方规格里有，但**这游戏的工程师自己会念罚时**，
             所以我们不用它播报，只用来提前知道"有罚单了"。
    FLBK 回退：玩家用了 flashback。这一下之后，罚时/圈速/操作记录都作废，
             必须立刻把我们的状态清掉——比等 15 秒猜"他退没退"可靠得多。
    """
    if len(data) < HEADER.size + 4:
        return None
    code = data[HEADER.size:HEADER.size + 4].decode("ascii", "replace")
    out = {"code": code, "player": False}
    d = HEADER.size + 4
    # 官方规格只给了事件码的含义，没逐个给数据区布局。
    # 没把握的码（SPTP / FTUP / RTMT…）先原样留 12 字节 hex，等真实数据到手再解，
    # 不靠猜。
    out["rawData"] = data[d:d + 12].hex()
    if code == "PENA" and len(data) >= d + 7:
        ptype, infr, veh, other, secs, lapn, places = struct.unpack_from("<7B", data, d)
        # m_time 是 uint8。实测 drive-through / 停走这类不按秒算的罚，
        # 这里会给 255（当成 -1 理解）。直接念出来就是"罚单 255 秒"，一眼假。
        out.update(penaltyType=ptype, penaltyTypeText=_enum(PENALTY_TYPE, ptype),
                   infringementType=infr,
                   vehicleIdx=veh, otherVehicleIdx=other,
                   penaltySec=(None if secs >= 250 else secs),
                   lapNum=lapn, placesGained=places,
                   player=(veh == player_idx))
    elif code == "SPTP" and len(data) >= d + 12:
        # 速度陷阱：全场只有这一个字段能横向比"谁的直道最快"
        veh, spd, overall, driver_best, fastest_veh, fastest_spd = \
            struct.unpack_from("<BfBBBf", data, d)
        out.update(vehicleIdx=veh, speedKph=round(spd, 1),
                   overallFastest=bool(overall), driverFastest=bool(driver_best),
                   fastestVehicleIdx=fastest_veh,
                   fastestSpeedKph=round(fastest_spd, 1),
                   player=(veh == player_idx))
    elif code == "RTMT" and len(data) >= d + 2:
        veh, reason = struct.unpack_from("<2B", data, d)
        out.update(vehicleIdx=veh, retireReason=reason, player=(veh == player_idx))
    elif code == "FLBK" and len(data) >= d + 8:
        # 回退（Flashback）。官方联合体（2025/2026 都是 12 字节）：
        #   uint32 flashbackFrameIdentifier;  // 回到哪一帧
        #   float  flashbackSessionTime;      // 回到哪个 sessionTime
        # 事件包自身头部带的是**回退前**的 fid/st（实测巴西包 13650：fid 1679 / st 23.94，
        # 载荷 1146 / 15.054，下一包 fid 才变 1146）——所以目标只能从载荷取。
        # 联合体里没有车号：`player` 不参与 FLBK 判定，别拿它判"是谁回退的"。
        fb_fid, fb_st = struct.unpack_from("<If", data, d)
        out.update(flashbackFrameId=fb_fid,
                   flashbackSessionTime=round(fb_st, 3))
    elif code == "FTUP" and len(data) >= d + 9:
        # 换胎事件。官方规格**没有给这个结构**，按社区已知布局试解，
        # 并且校验：六个配方号必须都落在合法取值里，否则宁可不认。
        veh = data[d]
        actual = list(data[d + 1:d + 5])
        visual = list(data[d + 5:d + 9])
        legal = set(TYRE_COMPOUND) | {0}
        if all(x in legal for x in actual + visual):
            out.update(vehicleIdx=veh,
                       newTyres=[_enum(TYRE_COMPOUND, x) if x else None for x in actual],
                       newVisual=[VISUAL_TYRE.get(x, x) if x else None for x in visual])
        else:
            out.update(vehicleIdx=veh, newTyres=None, undecoded=True)
    elif code == "OVTK" and len(data) >= d + 2:
        # 超车事件。游戏自己报的，不用靠名次变化反推 —— 反推既晚又可能漏。
        overtaker, overtaken = struct.unpack_from("<2B", data, d)
        out.update(overtakingVehicleIdx=overtaker, beingOvertakenVehicleIdx=overtaken,
                   involvesPlayer=(player_idx in (overtaker, overtaken)))
    elif code == "COLL" and len(data) >= d + 2:
        # 碰撞。缠斗里"碰到没碰到"是定性结论，比任何距离推算都硬。
        c1, c2 = struct.unpack_from("<2B", data, d)
        out.update(vehicle1Idx=c1, vehicle2Idx=c2,
                   involvesPlayer=(player_idx in (c1, c2)))
    elif code == "SCAR" and len(data) >= d + 2:
        sc_type, sc_event = struct.unpack_from("<2B", data, d)
        out.update(safetyCarType=sc_type, safetyCarEvent=sc_event)
    return out


def parse_session_history(data):
    if len(data) < HEADER.size + HIST_HEAD.size:
        return None
    car_idx, num_laps, num_stints, bl_lap, bl_s1, bl_s2, bl_s3 = \
        HIST_HEAD.unpack_from(data, HEADER.size)
    off = HEADER.size + HIST_HEAD.size
    laps = []
    for i in range(min(num_laps, HIST_MAX_LAPS)):
        if off + HIST_LAP.size > len(data):
            break
        t, s1m, s1min, s2m, s2min, s3m, s3min, flags = HIST_LAP.unpack_from(data, off)
        off += HIST_LAP.size
        if t or s1m or s2m or s3m:
            laps.append({
                "lap": i + 1,
                "lapTimeMs": t,
                "lapTime": ms_to_time(t),
                "sector1Ms": sector_to_ms(s1m, s1min),
                "sector2Ms": sector_to_ms(s2m, s2min),
                "sector3Ms": sector_to_ms(s3m, s3min),
                "lapValid": bool(flags & 0x01),
            })
    stints = []
    for i in range(min(num_stints, HIST_MAX_STINTS)):
        if off + HIST_STINT.size > len(data):
            break
        end_lap, actual, visual = HIST_STINT.unpack_from(data, off)
        off += HIST_STINT.size
        stints.append({
            "endLap": end_lap,
            "compound": _enum(TYRE_COMPOUND, actual),
            "compoundId": actual,
        })
    return {
        "carIdx": car_idx,
        "numLaps": num_laps,
        "bestLapTimeLapNum": bl_lap,
        "bestSector1LapNum": bl_s1,
        "bestSector2LapNum": bl_s2,
        "bestSector3LapNum": bl_s3,
        "laps": laps,
        "tyreStints": stints,
    }


# 需要"按玩家车辆索引取数据"的包
PER_CAR_PARSERS = {
    2: ("lapData", parse_lap_data),
    6: ("carTelemetry", parse_car_telemetry),
    7: ("carStatus", parse_car_status),
    10: ("carDamage", parse_car_damage),
}

GRID_MAX = 22          # 2025；2026 是 24（运行时用 grid_count(fmt) 取）


def grid_count(fmt=2025):
    return GRID_BY_FORMAT.get(fmt, GRID_MAX)


def parse_grid_lap(data, fmt=2025):
    """22（2025）/ 24（2026）台车的圈数据——只取做 undercut/overcut 要用的那几个字段。

    整张表 ×57 字节本来就在包里，不解析等于白扔。有了它才知道
    "前车进没进站、他跑第几圈、上一圈多快"。
    """
    out = []
    base = HEADER.size
    cars = grid_count(fmt)
    for i in range(cars):
        off = base + i * LAP_DATA.size
        if off + LAP_DATA.size > len(data):
            break
        v = LAP_DATA.unpack_from(data, off)
        out.append({"carIdx": i, "position": v[13], "lap": v[14],
                    "pit": v[15], "lastLapMs": v[0],
                    # 赛道上的位置（米）。多车对比必须靠它对齐：
                    # 不知道对手在一圈的哪个位置，就没法说"他这个弯比我快"。
                    "lapDistanceM": round(v[10], 1),
                    "gapAheadMs": sector_to_ms(v[6], v[7]),
                    # 到领跑者的差距。有了全场的它，才能反推出"后车离我多远"
                    # —— 后车就是 leaderMs 比我大、且差值最小的那台。
                    "leaderMs": sector_to_ms(v[8], v[9]),
                    # 2026-12-26 对照 TAsteroid 补：完赛/退赛状态（他们用 >1 筛有效车）。
                    # 原始 id；文字要显示再查 RESULT_STATUS。
                    "resultStatus": v[26]})
    return out


def parse_grid_telemetry(data, fmt=2025):
    """全场每台车的车遥测——整张表都在包里，只解析自己那一行等于白扔 21 台车。

    为什么需要：单车视角只能看到"我刹早了"，看不到"他把刹车点推后了 12 米"。
    要做对手对比、找出"在哪一段被拉开"，必须有全场每一台车的速度与输入。

    只取对比要用的六个量，不搬温度/胎压（那些 60Hz×22 台太占体积，
    对手的轮胎温度在 CarStatus/Damage 里另有来源）。
    """
    st = CAR_TELEM_2026 if fmt == 2026 else CAR_TELEM
    out = []
    base = HEADER.size
    for i in range(grid_count(fmt)):
        off = base + i * st.size
        if off + st.size > len(data):
            break
        v = st.unpack_from(data, off)
        out.append({"carIdx": i,
                    "speedKph": v[0],
                    "throttle": round(v[1], 3),
                    "brake": round(v[3], 3),
                    "gear": v[5],
                    "drs": bool(v[7])})
    return out


def parse_grid_status(data, fmt=2025):
    """22 / 24 台车的轮胎状态（配方 + 胎龄）——判断对手的胎有多旧。"""
    st = CAR_STATUS_2026 if fmt == 2026 else CAR_STATUS
    out = []
    base = HEADER.size
    for i in range(grid_count(fmt)):
        off = base + i * st.size
        if off + st.size > len(data):
            break
        v = st.unpack_from(data, off)
        out.append({"carIdx": i, "compoundId": v[13],
                    "compound": _enum(TYRE_COMPOUND, v[13]),
                    "ageLaps": v[15]})
    return out


def parse_grid_damage(data, fmt=2025):
    """22 / 24 台车的磨损（四轮取最差）。

    有了它才谈得上"预测别人什么时候进站"——不然只知道自己这套胎的情况。
    """
    out = []
    base = HEADER.size
    for i in range(grid_count(fmt)):
        off = base + i * CAR_DAMAGE.size
        if off + CAR_DAMAGE.size > len(data):
            break
        v = CAR_DAMAGE.unpack_from(data, off)
        wear = [round(x, 1) for x in v[0:4]]
        out.append({"carIdx": i, "wear": wear, "wearMax": max(wear) if wear else None})
    return out


# Motion Ex 包（13）里最前面的 6 组四轮数据，共 96 字节
# 车轮顺序固定 RL, RR, FL, FR（左后、右后、左前、右前）
# 官方 PacketMotionExData 一共 61 个 float（28 个字段，其中 8 个是 float[4]）。
# 以前只开了前 24 个（轮速/滑移率/滑移角），悬挂、离地高度、局部速度全部浪费了。
MOTIONEX_WHEELS = struct.Struct("<61f")

# Motion 包（0）：2025 每车 60 字节。以前整包丢掉，等于白扔了 g 值。
MOTION = struct.Struct("<3f3f3h3h6f")
# 2026：54 字节/车 —— g 值由 float 改 int16（÷1000，+36/+38/+40），yaw/pitch/roll 在 +42..53
MOTION_2026 = struct.Struct("<3f3f3h3h3h3f")

# Participants 包（4）：2025 每车 57 字节（含 32 字节 UTF-8 名字）
PARTICIPANT = struct.Struct("<7B32sBBHBB12B")
# 2026：60 字节/车 —— driverId/networkId/teamId 变 u16，name 移到 +10；尾部 18B 未解析
PARTICIPANT_2026 = struct.Struct("<BHHHBBB32s18s")

# TyreSets 包（12）：1 字节车号 + 20 套胎（每套 10 字节）+ 1 字节当前套装车
# 每套布局（官方规格 spec p.15 "Tyre Set Data"，本模块 TYRE_SET 逐字段对得上）：
#   +0 m_actualTyreCompound uint8   +1 m_visualTyreCompound uint8   +2 m_wear uint8
#   +3 m_available uint8            +4 m_recommendedSession uint8   +5 m_lifeSpan uint8
#   +6 m_usableLife uint8           +7 m_lapDeltaTime int16(LE)     +9 m_fitted uint8
# 全部 20 套固定 10 字节 → 10*20 = 200；包体总长 1+200+1 = 202，包总长 29+202 = 231（= 规格的 231）
TYRE_SET = struct.Struct("<7BhB")
TYRE_SET_COUNT = 20
# visual → 展示名。⚠️ 只用来写字/上色，**绝不参与配方分组**；配方看 TYRE_COMPOUND。
# 这里没有、也不许有"C 号 → 颜色"的表：C3 在巴西是黄、在维加斯是白。
VISUAL_TYRE = {16: "软", 17: "中", 18: "硬", 7: "半雨", 8: "全雨"}

# CarSetups 包（5）：每车 50 字节
CAR_SETUP = struct.Struct("<4B4f9B4fBf")

# FinalClassification（8）：每车 46 字节
FINAL_CLASS = struct.Struct("<7BId3B8B8B8B")

RESULT_STATUS = {0: "无效", 1: "未参赛", 2: "在跑", 3: "完赛", 4: "未完赛",
                 5: "取消资格", 6: "未分类", 7: "退赛"}


def _setup_plausible(v):
    """一条调校数据像不像真的。文档算出来是 1129 字节、实测 1133，
    差 4 字节 —— 只能靠"解出来的值合不合理"判断该按哪个偏移读。

    字段位置（<4B4f9B4fBf）：0-3 翼/差速，4-7 倾角前束，8-16 悬挂刹车，
    17-20 四个胎压，21 压舱，22 油量。
    """
    front_wing, rear_wing = v[0], v[1]
    brake_bias = v[15]
    psi = (v[17], v[18], v[19], v[20])
    fuel = v[22]
    return (0 <= front_wing <= 50 and 0 <= rear_wing <= 50
            and 40 <= brake_bias <= 70
            and 0.0 <= fuel <= 120.0
            and all(10.0 <= p <= 35.0 for p in psi))


def parse_car_setups(data, fmt=2025):
    """调校包（5）：22（2025）/ 24（2026）台车的翼角、胎压、刹车偏置、悬挂、油量。

    官方文档按 50 字节/车算出 1129，实测包长 1133 —— 多 4 字节。
    所以这里**不写死偏移**：分别按 29 和 33 解一遍，谁解出来的值合理用谁，
    多出来的字节原样留着（`trailing`），等以后对出来再说。
    """
    cars_n = grid_count(fmt)
    if len(data) < HEADER.size + CAR_SETUP.size:
        return None
    best = None
    for off in (HEADER.size, HEADER.size + 4):
        if off + CAR_SETUP.size > len(data):
            continue
        score = 0
        for i in range(cars_n):
            o = off + i * CAR_SETUP.size
            if o + CAR_SETUP.size > len(data):
                break
            if _setup_plausible(CAR_SETUP.unpack_from(data, o)):
                score += 1
        if best is None or score > best[0]:
            best = (score, off)
    if not best or not best[0]:
        return {"offsetGuessed": None, "cars": []}
    off = best[1]
    cars = []
    for i in range(cars_n):
        o = off + i * CAR_SETUP.size
        if o + CAR_SETUP.size > len(data):
            break
        v = CAR_SETUP.unpack_from(data, o)
        cars.append({
            "carIdx": i,
            "frontWing": v[0], "rearWing": v[1],
            "diffOnThrottle": v[2], "diffOffThrottle": v[3],
            "frontCamber": round(v[4], 2), "rearCamber": round(v[5], 2),
            "frontToe": round(v[6], 2), "rearToe": round(v[7], 2),
            "frontSuspension": v[8], "rearSuspension": v[9],
            "frontAntiRollBar": v[10], "rearAntiRollBar": v[11],
            "frontRideHeight": v[12], "rearRideHeight": v[13],
            "brakePressure": v[14], "brakeBias": v[15],
            "engineBraking": v[16],
            "tyrePressurePsi": [round(v[17], 1), round(v[18], 1),
                                round(v[19], 1), round(v[20], 1)],
            "ballast": v[21], "fuelLoadKg": round(v[22], 1),
        })
    end = off + cars_n * CAR_SETUP.size
    out = {"offsetGuessed": off - HEADER.size,
           "trailing": data[end:].hex() if len(data) > end else "",
           "cars": cars}
    # 2026-12-26 对照 TAsteroid 补：22×50 字节之后紧跟的 4 字节是 nextFrontWingValue
    # （float32，下一次进站的前翼调整量）。只有按标准偏移 29 解出来时才算数。
    if off == HEADER.size and len(data) >= end + 4:
        out["nextFrontWingValue"] = round(struct.unpack_from("<f", data, end)[0], 2)
    return out


def parse_final_classification(data, fmt=2025):
    """成绩单（8）：整场跑完才来一次，给的是官方结果 —— 名次、积分、最快圈、罚时、几段胎。"""
    if len(data) < HEADER.size + 1:
        return None
    num = data[HEADER.size]
    base = HEADER.size + 1
    cars = []
    for i in range(grid_count(fmt)):
        o = base + i * FINAL_CLASS.size
        if o + FINAL_CLASS.size > len(data):
            break
        v = FINAL_CLASS.unpack_from(data, o)
        if not v[0] and not v[2] and not v[7]:
            continue
        cars.append({
            "carIdx": i,
            "position": v[0], "numLaps": v[1], "gridPosition": v[2],
            "points": v[3], "numPitStops": v[4],
            "resultStatus": _enum(RESULT_STATUS, v[5]),
            "resultReasonId": v[6],
            "bestLapMs": v[7], "bestLap": ms_to_time(v[7]) if v[7] else None,
            "totalRaceTimeSec": round(v[8], 3),
            "penaltySec": v[9], "numPenalties": v[10],
            "numTyreStints": v[11],
            "stintCompounds": [_enum(TYRE_COMPOUND, x) for x in v[12:20] if x][:v[11]],
            "stintEndLaps": [x for x in v[20:28] if x][:v[11]],
        })
    return {"numCars": num, "cars": cars}


def parse_tyre_sets(data, fmt=2025):
    """TyreSets（包 12）：这位车手还剩哪些胎、每套磨到什么程度。

    以前这个包只解析了包头，包体直接扔掉 —— 一场 30 分钟白收 19768 个。
    长赛距要不要两停、进站该上哪一套，全靠这张表。

    字段口径（2026-12-12 按官方规格 F1-25-udp-spec.txt 核实，并拿两场 raw 验证过）：

    | 本模块键 | 规格字段 | 类型/单位 | 实测结论 |
    |---|---|---|---|
    | actual / actualId | m_actualTyreCompound | uint8，C 号 | 物理配方，拟合只能用这个 |
    | visual / visualId | m_visualTyreCompound | uint8，16/17/18/7/8 | 只决定颜色 |
    | wear | m_wear | uint8，% | — |
    | available | m_available | uint8→bool | — |
    | recommendedSessionId | m_recommendedSession | uint8 | — |
    | lifeSpanLaps | **m_lifeSpan** | uint8，**圈** | 这套胎还剩几圈：随使用**递减**（实测 C5 用到 wear 3 时 9→8），未用过的套 == usableLifeLaps |
    | usableLifeLaps | **m_usableLife** | uint8，**圈** | 这个配方建议跑多少圈：**常数**，同一场里不随使用变化（实测 C5=9~10、C4=13~14、C3=15~16、半雨=23~25、全雨=16~17） |
    | lapDeltaMs | m_lapDeltaTime | **int16**，**毫秒** | **不是"该套胎相对基准的圈速差"** —— 见下面的警告 |
    | fitted | m_fitted | uint8→bool | — |

    ⚠️ `lapDeltaMs` 的语义（实测推翻了旧注释里"官方答案，比自己拟合准"的说法）：
      规格原文就写 "Lap delta time in milliseconds **compared to fitted set**"。
      拉斯维加斯 12-11 正赛 raw 验证：
        · 装着的那套（fitted=True）**恒为 0**，哪怕它已经从 wear 0 磨到 19；
        · 一套**从未装车、wear 恒为 0** 的 C3，它的这个值在一个 stint 里从 +558
          单调漂到 -626，进站后又复位到 +563。
      说明它 = "这套胎**此刻**相对**当前装着的那套**快/慢多少（含当前那套的磨损）"，
      是个随时间漂移的活值，**不能**当成"轮胎性能差/退化"来用（会把当前轮胎的
      退化算两遍）。唯一能安全用的是：同一时刻两套**都没装车**的胎相减 ——
      那一项把"当前套"的磨损消掉，剩下的才是配方差（实测维加斯 C3-C5 = +897 ms/圈，
      玩家车，1477/1514 帧稳定）。
    """
    if len(data) < HEADER.size + 1:
        return None
    car = data[HEADER.size]
    base = HEADER.size + 1
    sets = []
    for i in range(TYRE_SET_COUNT):
        off = base + i * TYRE_SET.size
        if off + TYRE_SET.size > len(data):
            break
        v = TYRE_SET.unpack_from(data, off)
        sets.append({
            "idx": i,
            "actualId": v[0],
            "actual": _enum(TYRE_COMPOUND, v[0]),
            "visualId": v[1],
            "visual": VISUAL_TYRE.get(v[1], str(v[1])),
            "wear": v[2],
            "available": bool(v[3]),
            "recommendedSessionId": v[4],
            "lifeSpanLaps": v[5],
            "usableLifeLaps": v[6],
            "lapDeltaMs": v[7],
            "fitted": bool(v[8]),
        })
    fi = base + TYRE_SET_COUNT * TYRE_SET.size
    return {"carIdx": car, "sets": sets,
            "fittedIdx": data[fi] if len(data) > fi else None}


def parse_motion(data, player_idx, fmt=2025):
    """Motion（包 0）：玩家车的横向/纵向 g 值与姿态。

    为什么值得解：CarTelemetry 只有"打了多少方向"，这里才有"车真的转了多少、
    横向吃了几个 g"。同一个弯，横向 g 掉下去 0.15 就是真的慢了，比看速度更直接。

    2026：g 值是 int16 ÷1000（2026 格式把 G 量化了）；yaw/pitch/roll 仍在尾部。
    """
    st = MOTION_2026 if fmt == 2026 else MOTION
    base = HEADER.size + player_idx * st.size
    if base + st.size > len(data):
        return None
    v = st.unpack_from(data, base)
    scale = 1000.0 if fmt == 2026 else 1.0
    return {
        "gLateral": round(v[12] / scale, 3),
        "gLongitudinal": round(v[13] / scale, 3),
        "gVertical": round(v[14] / scale, 3),
        "yaw": round(v[15], 4),
        "pitch": round(v[16], 4),
        "roll": round(v[17], 4),
        "worldX": round(v[0], 2),
        "worldY": round(v[1], 2),
        "worldZ": round(v[2], 2),
    }


def parse_grid_motion(data, fmt=2025):
    """22（2025）/ 24（2026）台车的世界坐标 —— 判"并排、贴身、谁把谁挤出线"只能靠它。

    为什么非它不可：`m_lapDistance` 只给沿赛道的进度。两车进度一样，
    可能是一个在弯心一个在弯口，也可能是真正并排。差的是横向位置，
    而全场横向位置只有这个包有。

    ⚠️ 官方规格写的是 "Data for all cars on track"，但**对手车这几个值
    是否真被填充，得实测**（F1 系列历史上对 AI 车有给过全 0 的情况）。
    读出来如果 22 台车坐标一模一样，就是没填，别当成"大家都在一块儿"。
    """
    out = []
    st = MOTION_2026 if fmt == 2026 else MOTION
    base = HEADER.size
    for i in range(grid_count(fmt)):
        off = base + i * st.size
        if off + st.size > len(data):
            break
        v = st.unpack_from(data, off)
        out.append({"carIdx": i,
                    "x": round(v[0], 2), "y": round(v[1], 2), "z": round(v[2], 2)})
    return out


def parse_participants(data, fmt=2025):
    """Participants（包 4）：22（2025）/ 24（2026）台车是谁。

    没有这个，所有对手分析只能叫"P1 那台车"；有了它才能说"P1 是勒克莱尔"。
    """
    if len(data) < HEADER.size + 1:
        return None
    num = data[HEADER.size]
    base = HEADER.size + 1
    out = []
    if fmt == 2026:
        # 2026：60B/车，driverId/networkId/teamId 变 u16，name 在 +10。
        # 尾部 18 字节（原 telemetryPublic/platform 一带）未核，不输出，不猜。
        for i in range(grid_count(fmt)):
            off = base + i * PARTICIPANT_2026.size
            if off + PARTICIPANT_2026.size > len(data):
                break
            v = PARTICIPANT_2026.unpack_from(data, off)
            name = v[7].split(b"\x00")[0].decode("utf-8", "replace").strip()
            out.append({
                "carIdx": i, "name": name,
                "ai": bool(v[0]), "aiControlled": bool(v[0]),
                "driverId": v[1], "networkId": v[2],
                "teamId": v[3], "team": TEAMS.get(v[3], "车队%d" % v[3]),
                "myTeam": bool(v[4]), "raceNumber": v[5], "nationality": v[6],
            })
        return {"numActive": num, "drivers": out}
    for i in range(GRID_MAX):
        off = base + i * PARTICIPANT.size
        if off + PARTICIPANT.size > len(data):
            break
        v = PARTICIPANT.unpack_from(data, off)
        name = v[7].split(b"\x00")[0].decode("utf-8", "replace").strip()
        out.append({
            "carIdx": i,
            "name": name,
            # 2026-12-26 对照 TAsteroid 补：aiControlled（保留旧键 ai）、networkId、myTeam。
            # myTeam 只有玩家那台是 1，靠它能在 22 台里直接认出自己，不用等 playerCarIndex。
            "ai": bool(v[0]),
            "aiControlled": bool(v[0]),
            "driverId": v[1],
            "networkId": v[2],
            "teamId": v[3],
            "team": TEAMS.get(v[3], "车队%d" % v[3]),
            "myTeam": bool(v[4]),
            "raceNumber": v[5],
            "nationality": v[6],
            # 玩家的遥测公开设置：0=受限、1=公开。
            # 这条决定了"别人能不能看到你的轮胎数据"，也解释了为什么单机 AI 的
            # 配方是 0（AI 没有公开设置这回事）。2026-12-11 查证时补上。
            "telemetryPublic": bool(v[8]),
            "platform": v[11],
        })
    return {"numActive": num, "drivers": out}


def parse_lap_positions(data, fmt=2025):
    """LapPositions（包 15）：每一圈、每一台车（22/24）的名次。

    这是唯一能事后重建"第几圈被谁超过"的字段 —— 每圈名次都存着，
    不用靠圈速反推。
    """
    if len(data) < HEADER.size + 2:
        return None
    num = data[HEADER.size]
    start = data[HEADER.size + 1]
    base = HEADER.size + 2
    cars = grid_count(fmt)
    laps = []
    for i in range(min(num, 50)):
        off = base + i * cars
        if off + cars > len(data):
            break
        pos = list(data[off:off + cars])
        # pos[carIdx] = 该车这一圈的名次（0 = 无记录）
        order = [c for c, p in sorted(enumerate(pos), key=lambda x: (x[1] or 99))
                 if p]
        laps.append({"lap": start + i + 1, "byCar": pos, "order": order})
    return {"numLaps": num, "lapStart": start, "laps": laps}


def parse_motion_ex(data):
    """Motion Ex（包 13）：每轮的轮速、滑移率、滑移角。

    判"锁死"就看这个：刹车踩下去、某个轮的轮速掉到明显低于车速、
    滑移率变成很大的负数 —— 那个轮就是锁死了。
    只有玩家自己的车有这些数据，其它车没有。
    """
    base = HEADER.size
    if base + MOTIONEX_WHEELS.size > len(data):
        return None
    v = MOTIONEX_WHEELS.unpack_from(data, base)
    r4 = lambda a, b: [round(x, 3) for x in v[a:b]]
    return {
        # 悬挂行程：压路肩没压路肩，这是最客观的依据（比看路面类型细）
        "suspensionPosition": r4(0, 4),
        "suspensionVelocity": r4(4, 8),
        "wheelSpeedMs": r4(12, 16),
        "wheelSlipRatio": r4(16, 20),
        "wheelSlipAngle": r4(20, 24),
        "wheelLatForce": r4(24, 28),
        "wheelLongForce": r4(28, 32),
        # 重心离地高度：判断托底、飞起
        "heightOfCogM": round(v[32], 4),
        # 车身坐标系速度：算侧滑比世界坐标直观
        "localVelocityMs": [round(x, 3) for x in v[33:36]],
        "angularVelocity": [round(x, 3) for x in v[36:39]],
        "angularAcceleration": [round(x, 3) for x in v[39:42]],
        "frontWheelsAngleRad": round(v[42], 4),
        "wheelVertForce": r4(43, 47),
        "frontAeroHeightM": round(v[47], 4),
        "rearAeroHeightM": round(v[48], 4),
        "frontRollAngle": round(v[49], 4),
        "rearRollAngle": round(v[50], 4),
        "chassisYaw": round(v[51], 4),
        "chassisPitch": round(v[52], 4),
        "wheelCamber": r4(53, 57),
    }


def parse_packet(data):
    """解析一个 UDP 包，返回 (packetId, dict)。无法解析时返回 (packetId, None)。"""
    h = parse_header(data)
    if h is None:
        return None, None
    pid = h["packetId"]
    fmt = h["packetFormat"]
    out = dict(h)
    out["packetName"] = PACKET_NAMES.get(pid, "Unknown(%d)" % pid)
    out["bytes"] = len(data)
    sizes = KNOWN_SIZES_BY_FORMAT.get(fmt, {})
    out["sizeOk"] = sizes.get(pid) == len(data)
    out["expectedBytes"] = sizes.get(pid)
    out["formatOk"] = fmt in SUPPORTED_FORMATS
    if not out["formatOk"]:
        # 格式不认识（非 2025/2026）就**不按任何布局碰包体**，只返回包头 + 诊断字段；
        # 契约仍是 (pid, dict)；bridge._reject_packet 看 formatOk=False 照样拒绝/告警/留档。
        return pid, out

    if pid in PER_CAR_PARSERS:
        key, fn = PER_CAR_PARSERS[pid]
        out[key] = fn(data, h["playerCarIndex"], fmt)
        # 顺手把整张表也解析一份：做 undercut/overcut 要看对手的状态
        if pid == 2:
            out["gridLap"] = parse_grid_lap(data, fmt)
            # 🔴 2026-11-06（改进表 P2-2）：以前只返回 list，调用方拿不到"少了几台"。
            #    包短了 / 回放里只有 21 车时，gridLap 悄悄少一条，谁也不报错。
            #    这里把实际解析出来的台数一并给出，由 bridge 决定要不要告警。
            out["gridCount"] = len(out["gridLap"])
            out["gridExpected"] = grid_count(fmt)
        elif pid == 6:
            # 全场每台车的速度/油门/刹车/挡位/DRS。
            # 以前只解析玩家那一行，回放里"看所有车"的价值就接不上。
            out["gridTelemetry"] = parse_grid_telemetry(data, fmt)
        elif pid == 7:
            out["gridStatus"] = parse_grid_status(data, fmt)
        elif pid == 10:
            out["gridDamage"] = parse_grid_damage(data, fmt)
    elif pid == 1:
        s = parse_session(data)
        if s:
            out.update(s)
    elif pid == 3:
        # 事件包：以前压根没接进来 —— parse_event 定义了却没人调用，
        # 所以 FLBK（回退）和 PENA（罚单）两个分支从来不会触发。
        e = parse_event(data, h["playerCarIndex"])
        if e:
            out.update(e)
    elif pid == 11:
        out["sessionHistory"] = parse_session_history(data)
    elif pid == 13:
        m = parse_motion_ex(data)
        if m:
            # 🔴 必须同时挂到 "motionEx" 这个键下。以前只 out.update(m)（摊平在顶层），
            # 而 bridge 和 analysis 都是 state["motionEx"].get("wheelSlipRatio") 这样取的 ——
            # 于是 LIVE["motionEx"] 从来没被赋值过，导致：
            #   · 滑移率一次都没采到（库里 166 圈 slip_p95 全 NULL）
            #   · _track_incidents() 拿不到轮速，锁死/打滑/压草从来没算过
            # 顶层那份保留，Recorder 和面板还在用。
            out["motionEx"] = m
            out.update(m)
    elif pid == 0:
        m = parse_motion(data, h["playerCarIndex"], fmt)
        if m:
            out["motion"] = m
        # 全场世界坐标。判并排/贴身只能靠它，别只解玩家那一行。
        out["gridMotion"] = parse_grid_motion(data, fmt)
    elif pid == 4:
        p = parse_participants(data, fmt)
        if p:
            out["participants"] = p
    elif pid == 15:
        lp = parse_lap_positions(data, fmt)
        if lp:
            out["lapPositions"] = lp
    elif pid == 12:
        ts = parse_tyre_sets(data, fmt)
        if ts:
            out["tyreSets"] = ts
    elif pid == 5:
        cs = parse_car_setups(data, fmt)
        if cs:
            cs["playerIdx"] = h["playerCarIndex"]
            out["carSetups"] = cs
    elif pid == 8:
        fc = parse_final_classification(data, fmt)
        if fc:
            fc["playerIdx"] = h["playerCarIndex"]
            out["finalClassification"] = fc
    return pid, out
