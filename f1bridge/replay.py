# -*- coding: utf-8 -*-
"""把一场真实比赛一圈圈喂回去，看这套系统会播什么、算力花在哪。

为什么要有：
    改完播报规则（静音、冷却、优先级、TR 文案）之后，光看代码不知道实际会念几句。
    这个脚本用真实圈数据重放，把"每一圈会触发什么"列出来，同时量出本地计算的耗时。

数据来源：garage.db 的圈记录（圈级）。逐帧录里有更多，但圈级已经够测策略与播报。

⚠️ 限制（输出里会标注）：圈记录没有
    · 天气预报（weatherForecast）→ 雨预报类播报测不出来
    · 安全车状态、旗标 → 安全车/红旗类测不出来
    · 胎温/刹车温、胎体损伤、起泡 → 这几个在 S22 之后才落库
   所以这个脚本测的是"策略与轮胎/油量/差距"这一半，天气和事件那一半要等新数据。

用法：
    python replay.py            重放最近一场正赛
    python replay.py 22         指定 session_id
"""
import statistics
import sys
import time

import analysis
import coach
import garage
import mode

GAP = 300.0     # 模拟 5 分钟冷却，避免同一个 key 反复出现把统计灌水


def load(sid):
    con = garage.sqlite3.connect(garage.DB_PATH if hasattr(garage, "DB_PATH") else "garage.db")
    rows = con.execute(
        "SELECT lap,lap_ms,s1_ms,s2_ms,s3_ms,invalid,compound,tyre_age,fuel_kg,"
        "wear_rl,wear_rr,wear_fl,wear_fr,pit_status,position,ers_at_line,ers_mj,"
        "gap_ahead,gap_leader,gap_behind,weather_id,track_temp "
        "FROM laps WHERE session_id=? ORDER BY lap", (sid,)).fetchall()
    con.close()
    keys = ("lap", "lapMs", "s1", "s2", "s3", "invalid", "compound", "age", "fuel",
            "wrl", "wrr", "wfl", "wfr", "pit", "pos", "ers", "ersMj",
            "gapA", "gapL", "gapB", "wid", "temp")
    return [dict(zip(keys, r)) for r in rows]


def to_state(r, total):
    """把一行圈记录还原成"跨线那一刻"的 state。"""
    return {
        "session": {"trackId": 16, "totalLaps": total, "sessionTypeId": 15,
                    "weatherId": r["wid"], "trackTemperatureC": r["temp"],
                    "weatherForecast": []},
        "lapData": {"currentLapNum": r["lap"], "position": r["pos"],
                    "deltaToCarInFrontMs": r["gapA"] or 0,
                    "deltaToLeaderMs": r["gapL"] or 0,
                    "lastLapTimeMs": r["lapMs"], "currentLapInvalid": 0,
                    "pitStatus": r["pit"] or "在赛道", "speedKph": 200},
        "carStatus": {"fuelInTankKg": r["fuel"], "actualTyreCompound": r["compound"],
                      "tyresAgeLaps": r["age"], "ersStorePercent": r["ers"],
                      "ersDeployedThisLapJ": (r["ersMj"] or 0) * 1e6},
        "carDamage": {"tyresWearPercent": [r["wrl"], r["wrr"], r["wfl"], r["wfr"]]},
    }


def as_lap_record(r):
    return {"lap": r["lap"], "lapTimeMs": r["lapMs"], "sector1Ms": r["s1"],
            "sector2Ms": r["s2"], "sector3Ms": r["s3"], "invalid": bool(r["invalid"]),
            "compound": r["compound"], "tyreAgeLaps": r["age"],
            "tyresWearPercent": [r["wrl"], r["wrr"], r["wfl"], r["wfr"]],
            "fuelInTankKg": r["fuel"], "fuelUsedKg": 1.4,
            "pitStatus": r["pit"], "position": r["pos"],
            "ersAtLinePercent": r["ers"], "ersDeployedLapMJ": r["ersMj"],
            "gapAheadMs": r["gapA"], "gapLeaderMs": r["gapL"],
            "gapBehindMs": r["gapB"], "weatherId": r["wid"],
            "trackTempC": r["temp"], "recordedAt": 0}


def main():
    sid = int(sys.argv[1]) if len(sys.argv) > 1 else 22
    rows = load(sid)
    if not rows:
        print("session %d 没有圈数据" % sid)
        return 1
    total = 36
    log = analysis.LapLog()
    cool = {}
    fired = []
    t_strategy = []
    wx_last = [None]

    print("=" * 78)
    print("  重放 session %d：%d 圈" % (sid, len(rows)))
    print("=" * 78)
    print(" 圈  胎      胎龄 油     判定（会播的）")
    for r in rows:
        st = to_state(r, total)
        # 换胎检测：真实运行时由 update() 每帧做（compound 变了 / 胎龄回退），
        # 这里一圈只有一帧，得手动补上，否则 stint_start_wear 永远是 None、
        # 退化率算不出来、"还能跑几圈"全是空 —— 第一版就是这么漏的。
        comp = st["carStatus"]["actualTyreCompound"]
        wear = (st["carDamage"] or {}).get("tyresWearPercent")
        if log.stint_compound != comp:
            log.stint_compound = comp
            log.stint_start_lap = r["lap"]
            log.stint_start_wear = max(wear) if wear else None
        t0 = time.perf_counter()
        s = log.strategy(st)
        t_strategy.append((time.perf_counter() - t0) * 1000)

        # 复刻 bridge 的播报判断：正赛、第 4 圈起、P1 以上、冷却
        said = []
        if 4 <= r["lap"] <= total and mode.allows(1, 15):
            for v in (s.get("verdict") or []):
                # 注意：verdict 里的"建议第 N 圈进站"是长期计划，bridge 已经不播了，
                # 这里也照同样规则跳过（只播"燃油不够"这种当下要处理的）
                if "燃油不够" in v and time.time() - cool.get("fuel", 0) > GAP:
                    cool["fuel"] = time.time()
                    said.append(("fuel", v))
            call = coach.pit_call(st, s)
            if call and time.time() - cool.get("pit_call", 0) > 60:
                cool["pit_call"] = time.time()
                said.append(("pit_call", call))
            call = coach.tyre_critical(st, s)
            if call and time.time() - cool.get("tyre_cliff", 0) > 180:
                cool["tyre_cliff"] = time.time()
                said.append(("tyre_cliff", call))
            # 追击：trend 是"每圈追近多少秒"（正数=在追近），
            # gapTrendMs 是"这圈比上圈被拉远多少"（正数=被拉远）→ 取反
            tr = -((s.get("gapTrendMs") or 0) / 1000.0)
            call = coach.chase_warning(st, s, tr) if tr else None
            if call and time.time() - cool.get("chase", 0) > 60:
                cool["chase"] = time.time()
                said.append(("chase", call))
        # 天气切换：真实运行时用 weatherId 变化 + 6 秒稳定窗口触发，
        # 这里一圈一帧，直接用圈级 weather_id 的跳变模拟
        wid = r["wid"]
        if wx_last[0] is not None and wid != wx_last[0]:
            if wid is not None and wid >= 3 and wx_last[0] < 3:
                c = coach.rain_start(st, s) or "雨来了。"
                said.append(("rain_on", c))
            elif wid is not None and wid < 3 and wx_last[0] >= 3:
                c = coach.rain_stop(st, s) or "雨停了。"
                said.append(("rain_off", c))
        wx_last[0] = wid

        for k, txt in said:
            fired.append((r["lap"], k, txt))

        mark = "；".join("%s: %s" % (k, t[:34]) for k, t in said) if said else ""
        print("%3d  %-6s %3s  %5.1f  %s" % (r["lap"], r["compound"], r["age"],
                                            r["fuel"] or 0, mark))
        log.laps.append(as_lap_record(r))

    print()
    print("-" * 78)
    print("  统计")
    print("-" * 78)
    print("  圈数              %d" % len(rows))
    print("  会播报的条数      %d" % len(fired))
    by = {}
    for lap, k, _ in fired:
        by[k] = by.get(k, 0) + 1
    for k, n in sorted(by.items(), key=lambda x: -x[1]):
        print("    %-12s %d 次" % (k, n))
    print("  策略计算耗时      中位 %.2f ms｜单次最慢 %.2f ms｜全场 %.1f ms"
          % (statistics.median(t_strategy), max(t_strategy), sum(t_strategy)))
    if fired:
        print()
        print("  每一条明细：")
        for lap, k, txt in fired:
            print("    第 %2d 圈  [%-11s]  %s" % (lap, k, txt))
    print()
    print("  对比：昨天的实际播报是 74 条（那时没有静音和冷却规则）")
    print("  注意：本地计算全部在内存里，不联网、不调 AI。")
    print("        AI 只在**你主动提问**时调用，这条重放不产生任何 AI 请求。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
