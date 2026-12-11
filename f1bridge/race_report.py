# -*- coding: utf-8 -*-
"""赛后报告：一场比赛发生了什么、跑得怎么样、胎怎么掉的。

为什么单独一个入口
------------------
赛后要回答三类问题，散在三个地方：
  · 出了什么事（红旗/黄旗/安全车/罚单）→ garage.db 的 events 表
  · 跑了多快（有效圈、分段、进站圈）    → garage.db 的 laps 表
  · 胎怎么掉的（每段磨损/掉速）        → stint_fit 的拟合

以前要分别查库、跑 stint_fit、翻 laps.txt。这里一次出完。

口径（2026-12-11 定）
  · 红旗/跳号那两圈标 invalid，**不进任何平均**，只作为事件出现
  · 平均圈速只算"有效 + 在赛道"的圈
  · 进站圈单独列，不混进平均

用法
    python race_report.py                       # 最新一场正赛
    python race_report.py --db race_x.db --uid 123
    python race_report.py --md 报告.md           # 同时导出 Markdown
"""
import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import garage          # noqa: E402
import stint_fit       # noqa: E402

EVENT_CN = {"red_flag": "红旗", "yellow_flag": "黄旗", "safety_car": "安全车",
            "vsc": "虚拟安全车", "penalty": "罚单"}


def _t(ms):
    if not ms:
        return "-"
    return "%d:%06.3f" % (ms // 60000, (ms % 60000) / 1000.0)


def pick_session(g, uid=None):
    if uid:
        uid = int(uid) & 0x7FFFFFFFFFFFFFFF
        return g.db.execute("SELECT id,uid,track_name,session_type FROM sessions WHERE uid=?",
                            (uid,)).fetchone()
    row = g.db.execute(
        "SELECT s.id,s.uid,s.track_name,s.session_type FROM sessions s "
        "JOIN laps l ON l.session_id=s.id GROUP BY s.id "
        "ORDER BY s.id DESC LIMIT 1").fetchone()
    return row


def build(g, sid, uid):
    laps = g.laps_for_uid(uid, include_invalid=True)
    evs = list(g.db.execute(
        "SELECT kind,lap,detail FROM events WHERE session_id=? ORDER BY lap,id", (sid,)))
    out = {"laps": laps, "events": [], "stats": {}}

    # ---- 事件时间轴（同类同圈合并，别让 20 条黄旗刷屏）
    merged = []
    for kind, lap, detail in evs:
        cn = EVENT_CN.get(kind, kind)
        if merged and merged[-1]["kind"] == kind and merged[-1]["lap"] == lap:
            merged[-1]["n"] += 1
            continue
        import json as _json
        try:
            d = _json.loads(detail or "{}")
        except Exception:
            d = {}
        label = cn
        if d.get("state") == "start":
            label += "开始"
        elif d.get("state") == "end":
            label += "结束"
        merged.append({"kind": kind, "cn": label, "lap": lap, "n": 1, "detail": detail})
    out["events"] = merged

    # ---- 圈速口径
    good = [l for l in laps
            if l.get("lapTimeMs") and not l.get("invalid")
            and (l.get("pitStatus") in (None, "在赛道"))]
    bad = [l for l in laps if l.get("invalid")]          # 无圈速的占位也算无效
    times = [l["lapTimeMs"] for l in good]
    if times:
        out["stats"].update({
            "lapsDone": len(laps),
            "lapsValid": len(good),
            "invalid": len(bad),
            "best": min(times),
            "bestLap": next(l["lap"] for l in good if l["lapTimeMs"] == min(times)),
            "avg": sum(times) / float(len(times)),
            "worst": max(times),
        })
    # ---- 分段拟合（按配方切段）。注意字段名要转：库是 lapTimeMs/tyreAgeLaps，
    #      stint_fit 要的是 ms/age/wearRear —— 之前直接传库行，结果永远是"样本不足"。
    norm = []
    for l in laps:
        w = l.get("tyresWearPercent") or []
        rear = max([x for x in w[:2] if x is not None], default=None)
        norm.append({"lap": l.get("lap"), "ms": l.get("lapTimeMs"),
                     "compound": l.get("compound"), "age": l.get("tyreAgeLaps"),
                     "invalid": bool(l.get("invalid")),
                     "pit": (l.get("pitStatus") not in (None, "在赛道")),
                     "wearRear": rear, "fuel": l.get("fuelInTankKg")})
    fits, drop = stint_fit.analyse(norm, min_laps=3)
    out["fits"] = fits
    out["drop"] = drop
    out["invalidLaps"] = [(l["lap"], l.get("lapTimeMs")) for l in bad]
    # 玩家自己的罚单（vehicleIdx 或 player 标记）
    import json as _json
    pens = []
    for kind, lap, detail in evs:
        if kind != "penalty":
            continue
        try:
            d = _json.loads(detail or "{}")
        except Exception:
            continue
        if d.get("vehicleIdx") == 4 or d.get("player"):
            pens.append({"lap": lap, "type": d.get("penaltyTypeText") or d.get("type"),
                         "sec": d.get("sec")})
    out["playerPenalties"] = pens
    return out


def render(g, sess, data):
    sid, uid, track, stype = sess
    st = data["stats"]
    L = []
    L.append("# 赛后报告 · %s %s" % (track or "未知赛道", stype or ""))
    L.append("")
    L.append("| 项 | 值 |")
    L.append("|---|---|")
    L.append("| 完成圈数 | %s |" % st.get("lapsDone", "-"))
    L.append("| 有效圈（计入统计） | %s |" % st.get("lapsValid", "-"))
    L.append("| 标记无效（红旗/出线） | %s |" % st.get("invalid", "-"))
    if st.get("best"):
        L.append("| 最快圈 | %s（第 %d 圈） |" % (_t(st["best"]), st["bestLap"]))
        L.append("| 平均（仅有效圈） | %s |" % _t(st["avg"]))
    L.append("")

    L.append("## 一、比赛事件")
    L.append("")
    if data["events"]:
        L.append("| 圈 | 事件 | 次数 |")
        L.append("|---|---|---|")
        for e in data["events"]:
            L.append("| %s | %s | %d |" % (e["lap"] or "-", e["cn"], e["n"]))
    else:
        L.append("（这一场没有记录到红旗/黄旗/安全车/罚单）")
    L.append("")

    L.append("## 二、逐圈")
    L.append("")
    L.append("| 圈 | 圈速 | 配方 | 胎龄 | 磨损(后轴) | 油量 | 状态 |")
    L.append("|---|---|---|---|---|---|---|")
    for l in data["laps"]:
        w = l.get("tyresWearPercent") or []
        rear = max([x for x in w[:2] if x is not None], default=None)
        flag = "有效"
        if l.get("invalid"):
            flag = "无效"
        if l.get("pitStatus") not in (None, "在赛道"):
            flag += "·进站"
        L.append("| %s | %s | %s | %s | %s | %s | %s |" % (
            l.get("lap"), _t(l.get("lapTimeMs")), l.get("compound") or "-",
            l.get("tyreAgeLaps") if l.get("tyreAgeLaps") is not None else "-",
            ("%.0f%%" % rear) if rear is not None else "-",
            ("%.1f" % l["fuelInTankKg"]) if l.get("fuelInTankKg") is not None else "-",
            flag))
    L.append("")

    L.append("## 三、轮胎（按配方切段拟合）")
    L.append("")
    if data["fits"]:
        L.append("| 配方 | 圈数 | 磨损/圈 | 掉速 s/圈 | R² |")
        L.append("|---|---|---|---|---|")
        for f in data["fits"]:
            L.append("| %s | %d | %s | %s | %s |" % (
                f["compound_cn"], f["laps"],
                "-" if f["wear_per_lap"] is None else "%.2f%%" % f["wear_per_lap"],
                "-" if f["degr_s_per_lap"] is None else "%+.3f" % f["degr_s_per_lap"],
                "-" if f["degr_r2"] is None else "%.2f" % f["degr_r2"]))
        L.append("")
        L.append("剔除：出线 %d、进站 %d、离群 %d" % (
            data["drop"]["invalid"], data["drop"]["pit"], data["drop"]["outlier"]))
    else:
        L.append("样本不足，不出拟合。")
    L.append("")

    if data.get("playerPenalties"):
        L.append("## 四、你自己吃到的罚单")
        L.append("")
        for p in data["playerPenalties"]:
            L.append("- 第 %s 圈：%s%s" % (p.get("lap"), p.get("type"),
                                          "，%s 秒" % p["sec"] if p.get("sec") else ""))
        L.append("")

    if data["invalidLaps"]:
        L.append("## 四、无效圈（不进任何平均）")
        L.append("")
        for lap, ms in data["invalidLaps"]:
            L.append("- 第 %d 圈：%s" % (lap, _t(ms) if ms else "无圈速（红旗跳号占位）"))
        L.append("")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(HERE, "garage.db"))
    ap.add_argument("--uid", type=int)
    ap.add_argument("--md", metavar="路径")
    args = ap.parse_args()

    g = garage.Garage(args.db)
    sess = pick_session(g, args.uid)
    if not sess:
        print("库里没有带圈的场次")
        return 1
    data = build(g, sess[0], sess[1])
    text = render(g, sess, data)
    print(text)
    if args.md:
        with open(args.md, "w", encoding="utf-8") as f:
            f.write(text)
        print("\n已导出 %s" % args.md)
    g.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
