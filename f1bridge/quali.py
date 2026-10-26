#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""排位赛分析：三节排位跑完，告诉你时间丢在哪一段、哪一圈。

排位和正赛看的东西完全不同：
    正赛看衰减（胎还能跑几圈），排位只看**单圈峰值** —— 一圈定生死。
    所以这里不算退化率，只算：
      1. 每圈分段成绩，排成表
      2. **理论最佳圈** = 你三段的最好成绩拼起来（你没跑出来过，但它说明你有多少潜力）
      3. 每圈离理论圈差多少，误差落在哪一段
      4. 哪一段最不稳（最好与次好的差距最大 → 那里是薄弱环节）
      5. 赛道演化（越跑越快的斜率）：排位里赛道一直在变快，早跑吃亏
      6. ERS 用得是否一致（每圈放电量忽高忽低 = 策略没定）

用法：
    python quali.py                 最近一场有数据的赛段
    python quali.py --id 12         指定赛段
    python quali.py --all           列出所有赛段，一行一场（三节排位对比用）
    python quali.py --db xxx.db     指定数据库
"""

import argparse
import os
import sqlite3
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.path.join(HERE, "garage.db")


def fmt_ms(ms):
    if not ms:
        return "  -  "
    return "%d:%06.3f" % (ms // 60000, (ms % 60000) / 1000.0)


def sec(ms):
    return "%.3f" % (ms / 1000.0)


def sessions(con):
    """所有赛段，按开始时间排。带每场有效圈数。"""
    rows = con.execute(
        "SELECT s.id, s.track_name, s.session_type, s.weather, s.track_temp,"
        "       s.started_at, COUNT(l.id),"
        "       SUM(CASE WHEN l.lap_ms IS NOT NULL AND l.invalid = 0 THEN 1 ELSE 0 END)"
        "  FROM sessions s LEFT JOIN laps l ON l.session_id = s.id"
        " GROUP BY s.id ORDER BY s.started_at").fetchall()
    return [{"id": r[0], "track": r[1], "type": r[2], "weather": r[3],
             "trackTemp": r[4], "started": r[5], "laps": r[6] or 0,
             "clean": r[7] or 0} for r in rows]


def laps_of(con, sid):
    """取一场的圈，按圈号合并重复行。

    老数据里有同一圈写了好几行的情况（去重逻辑是后来才加的），
    这里按"同一圈取每个字段最后出现的非空值"合并，不然后面全是重复行。
    """
    rows = con.execute(
        "SELECT lap, lap_ms, s1_ms, s2_ms, s3_ms, invalid, compound, tyre_age,"
        "       pit_status, ers_at_line, ers_mj, recorded_at"
        "  FROM laps WHERE session_id = ? ORDER BY id", (sid,)).fetchall()
    keys = ("lap", "lapMs", "s1", "s2", "s3", "invalid", "compound",
            "tyreAge", "pit", "ersPct", "ersMj", "at")
    merged = {}
    for r in rows:
        d = dict(zip(keys, r))
        lap = d.get("lap")
        if lap is None:
            continue
        if lap not in merged:
            merged[lap] = d
            continue
        for k, v in d.items():
            if v is not None:
                merged[lap][k] = v
    # 老数据里 S3 是空的（桥是后来才开始自己减出来的），这里补算：
    # 圈速 = S1 + S2 + S3，所以 S3 能精确还原，不是估的。
    for d in merged.values():
        if not d.get("s3") and d.get("lapMs") and d.get("s1") and d.get("s2"):
            rest = d["lapMs"] - d["s1"] - d["s2"]
            if rest > 0:
                d["s3"] = rest
    return [merged[k] for k in sorted(merged)]


def best_sectors(laps):
    """三段各自的最好值 —— 拼起来就是理论最佳圈。"""
    out = {}
    for k in ("s1", "s2", "s3"):
        vals = [l[k] for l in laps if l.get(k) and not l.get("invalid")]
        out[k] = min(vals) if vals else None
    return out


def evolution(laps):
    """赛道演化：有效圈速对"第几个飞驰圈"做线性回归，返回秒/圈。"""
    clean = [l for l in laps if l.get("lapMs") and not l.get("invalid")]
    if len(clean) < 4:
        return None
    xs = list(range(len(clean)))
    ys = [l["lapMs"] for l in clean]
    mx, my = statistics.mean(xs), statistics.mean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = sum((x - mx) ** 2 for x in xs)
    if not den:
        return None
    return num / den / 1000.0        # 负 = 越跑越快


def weak_sector(best):
    """哪一段最不稳：最好成绩与次好成绩差得最多。
    差距大＝这一段你还没稳定下来，比"平均慢"更值得练。"""
    gaps = {}
    for k in ("s1", "s2", "s3"):
        v = sorted(x for x in best.get(k + "_all") or [] if x)
        gaps[k] = (v[1] - v[0]) if len(v) >= 2 else None
    return gaps


def report(con, s, laps):
    name = {"s1": "S1", "s2": "S2", "s3": "S3"}
    print("=" * 66)
    print("%s ｜ %s ｜ %s ｜ 赛道 %s℃" % (s["track"], s["type"], s["weather"], s["trackTemp"]))
    print("%s 开始 ｜ 共 %d 圈（有效 %d）" % (s["started"], s["laps"], s["clean"]))
    print("=" * 66)

    bs = best_sectors(laps)
    theo = (bs["s1"] or 0) + (bs["s2"] or 0) + (bs["s3"] or 0) if all(bs.values()) else None

    print("\n圈  时间         S1         S2         S3      配方 胎龄   离理论")
    print("-" * 66)
    for l in laps:
        if not l.get("lapMs"):
            continue
        delta = ""
        if theo and l.get("s1") and l.get("s2") and l.get("s3"):
            d = (l["s1"] + l["s2"] + l["s3"]) - theo
            delta = ("+%.3f" % (d / 1000.0)) if d > 0 else "  最快"
        flag = "✗" if l.get("invalid") else " "
        print("%-3s %s  %s  %s  %s  %-4s %-4s %s %s"
              % (l["lap"], fmt_ms(l["lapMs"]), fmt_ms(l["s1"]), fmt_ms(l["s2"]),
                 fmt_ms(l["s3"]), l.get("compound") or "-",
                 l.get("tyreAge") if l.get("tyreAge") is not None else "-",
                 delta, flag))

    if theo:
        print("\n理论最佳圈：%s（S1 %s + S2 %s + S3 %s）"
              % (fmt_ms(theo), sec(bs["s1"]), sec(bs["s2"]), sec(bs["s3"])))
        best_real = min((l for l in laps if l.get("lapMs") and not l.get("invalid")),
                        key=lambda x: x["lapMs"], default=None)
        if best_real:
            print("实际最好圈：%s（第 %d 圈）→ 差 %.3f 秒没拼起来"
                  % (fmt_ms(best_real["lapMs"]), best_real["lap"],
                     (best_real["lapMs"] - theo) / 1000.0))

    # 每段的最好与次好差多少 → 哪一段最不稳
    allb = {}
    for k in ("s1", "s2", "s3"):
        allb[k] = [l[k] for l in laps if l.get(k) and not l.get("invalid")]
    print("\n分段稳定性（最好与次好差）：")
    for k in ("s1", "s2", "s3"):
        v = sorted(allb[k])
        if len(v) >= 2:
            print("  %s  最好 %s  次好 %s  差 %.3f 秒%s"
                  % (name[k], sec(v[0]), sec(v[1]), (v[1] - v[0]) / 1000.0,
                     "   ← 这一段最不稳" if allb[k] and
                     (v[1] - v[0]) == max((sorted(allb[x])[1] - sorted(allb[x])[0])
                                          for x in allb if len(allb[x]) >= 2) else ""))

    ev = evolution(laps)
    if ev is not None:
        print("\n赛道演化：每圈 %+.3f 秒（负=越跑越快）" % ev)

    ers = [l["ersMj"] for l in laps if l.get("ersMj")]
    if len(ers) >= 3:
        print("ERS 每圈放电：平均 %.2f MJ，波动 ±%.2f"
              % (statistics.mean(ers), statistics.pstdev(ers)))

    clean = [l for l in laps if l.get("lapMs") and not l.get("invalid")]
    if clean:
        best = min(clean, key=lambda x: x["lapMs"])
        print("\n结论：")
        if theo:
            print("  · 最好一圈 %s，理论最佳 %s，潜力差 %.3f 秒"
                  % (fmt_ms(best["lapMs"]), fmt_ms(theo),
                     (best["lapMs"] - theo) / 1000.0))
        else:
            print("  · 最好一圈 %s（这场没有分段成绩，拼不出理论最佳圈）"
                  % fmt_ms(best["lapMs"]))
        print("  · 有效圈 %d 个，无效 %d 个" % (len(clean), len(laps) - len(clean)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--id", type=int)
    ap.add_argument("--all", action="store_true")
    a = ap.parse_args()
    if not os.path.exists(a.db):
        print("没有数据库：%s" % a.db)
        return 1
    con = sqlite3.connect(a.db)
    ss = [s for s in sessions(con) if s["laps"]]

    if a.all or not ss:
        print("赛段一览（按时间）：")
        print(" id  时间                 类型            有效圈  最好圈")
        for s in ss:
            laps = laps_of(con, s["id"])
            clean = [l["lapMs"] for l in laps if l.get("lapMs") and not l.get("invalid")]
            print(" %-3d %-20s %-14s %5d  %s"
                  % (s["id"], s["started"], s["type"], s["clean"],
                     fmt_ms(min(clean)) if clean else "  -  "))
        return 0

    if a.id:
        s = next((x for x in ss if x["id"] == a.id), None)
        if not s:
            print("没有 id=%d 且带数据的赛段" % a.id)
            return 1
    else:
        s = ss[-1]
    report(con, s, laps_of(con, s["id"]))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
