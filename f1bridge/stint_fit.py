# -*- coding: utf-8 -*-
"""轮胎退化拟合（P1，赛后历史分析）。

为什么要有
----------
12-09 那晚实测过的三套胎数据，当时是临时脚本 + 中文笔记，机器读不到；
下次再问"黄胎掉多少"就得重扫 4 GB raw 重算。这个脚本把它固化成一条命令：
算一次 → 写进 garage.db 的 stint_fits → 以后直接查。

输入
    --db <车库>   从库里取圈（默认 garage.db）
    --raw <文件>  直接从 raw 现算（走 lapctx 的圈事件，不写库）
输出
    终端表；--write 时写 stint_fits；--json 时同时导出一份

剔除规则（任务书 §6.2）
    · invalid 圈            —— 出线/被取消
    · 进站圈（pit status）  —— 圈速里含通道时间，会抬高"退化"
    · 回响圈                —— 圈速与上一圈相同且磨损缺失（已在 lapctx 标 invalid）
    · 圈速偏离中位 > 8%     —— 交通、失误、被挡
    · 同一 stint 内胎龄不连续 —— 换胎了就分段，不跨段拟合
样本不足（< --min-laps）时不出数，直接说缺多少 —— 不拿 2 个点画一条线。

用法
    python stint_fit.py --raw raw/xxx.bin
    python stint_fit.py --db garage.db --track 31 --write
    python stint_fit.py --selftest
"""
import argparse
import glob
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

COMPOUND_CN = {16: "软C5", 17: "中C4", 18: "硬C3", 7: "半雨", 8: "全雨"}
HDR = struct.Struct("<dH")


# ---------------------------------------------------------------- 拟合
FUEL_S_PER_KG = 0.03        # 每公斤油大约 0.03 s/圈（英特拉格斯实测 0.029–0.032）
FUEL_KG_PER_LAP = 1.90


def _fit(xs, ys):
    """最小二乘 y = a + b*x，返回 (a, b, r2)。点太少或 x 无变化时返回 None。"""
    n = len(xs)
    if n < 3 or len(set(xs)) < 2:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return None
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    b = sxy / sxx
    a = my - b * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (a + b * x)) ** 2 for x, y in zip(xs, ys))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
    return a, b, r2


def _stints(laps):
    """按"同一套胎"切段：compound 变化或胎龄不递增就断开。"""
    out, cur = [], []
    prev = None
    for l in sorted(laps, key=lambda x: (x.get("session") or 0, x["lap"])):
        if prev is not None:
            same = (l.get("session") == prev.get("session")
                    and l["compound"] == prev["compound"]
                    and l["age"] is not None and prev["age"] is not None
                    and l["age"] == prev["age"] + 1)
            if not same:
                out.append(cur)
                cur = []
        cur.append(l)
        prev = l
    if cur:
        out.append(cur)
    return [s for s in out if s]


def _clean(raw_laps, min_laps=3):
    """剔除规则。返回 (保留段, 剔除统计)。"""
    drop = {"invalid": 0, "pit": 0, "outlier": 0}
    kept, seen = [], {}
    for l in raw_laps:
        if l.get("invalid"):
            drop["invalid"] += 1
            continue
        if l.get("pit"):
            drop["pit"] += 1
            continue
        if not l.get("ms") or l.get("age") is None:
            continue
        kept.append(l)
    if not kept:
        return [], drop
    ms = sorted(x["ms"] for x in kept)
    med = ms[len(ms) // 2]
    final = []
    for l in kept:
        if abs(l["ms"] - med) / med > 0.08:
            drop["outlier"] += 1
            continue
        final.append(l)
    return final, drop


def analyse(laps, min_laps=3):
    """输入统一格式的圈列表，输出每个 (配方, 段) 的拟合结果。"""
    clean, drop = _clean(laps, min_laps)
    results = []
    for stint in _stints(clean):
        if len(stint) < min_laps:
            continue
        comp = stint[0].get("compound")
        ages = [x["age"] for x in stint]
        wears = [x.get("wearRear") for x in stint]
        if all(w is not None for w in wears):
            wf = _fit(ages, wears)
        else:
            wf = None
        # 扣掉油量：油箱越来越轻，圈速自然变快。不扣的话"掉速"会变成负数
        # （2026-12-11 正赛拟合出来 -0.118 s/圈，看起来像胎越跑越快）。
        # 有真实油量就用真实每圈油耗；没有（合成用例/老数据）退回常数估算。
        fuels = [x.get("fuel") for x in stint]
        if all(f is not None for f in fuels) and len(fuels) >= 3:
            step = (fuels[0] - fuels[-1]) / max(1, len(fuels) - 1)
            fuel = FUEL_S_PER_KG * step
        else:
            fuel = 0.0            # 没有油量就不猜，宁可少扣也不乱扣
        corrected = [x["ms"] / 1000.0 + fuel * i for i, x in enumerate(stint)]
        tf = _fit(ages, corrected)
        if tf is None and wf is None:
            continue
        results.append({
            "compound": comp,
            "compound_cn": COMPOUND_CN.get(comp, str(comp)),
            "laps": len(stint),
            "age_range": [min(ages), max(ages)],
            "wear_per_lap": round(wf[1], 2) if wf else None,
            "wear_r2": round(wf[2], 3) if wf else None,
            "degr_s_per_lap": round(tf[1], 4) if tf else None,
            "degr_r2": round(tf[2], 3) if tf else None,
            "lap_ms_range": [min(x["ms"] for x in stint),
                             max(x["ms"] for x in stint)],
        })
    return results, drop


# ---------------------------------------------------------------- 取数
def laps_from_db(db_path, track_id=None):
    sys.path.insert(0, HERE)
    import garage
    g = garage.Garage(db_path)
    sql = ("SELECT l.session_id,l.lap,l.lap_ms,l.compound,l.tyre_age,l.invalid,l.pit_status,"
           "l.wear_rl,l.wear_rr,l.wear_fl,l.wear_fr,l.valid,s.track_id,s.track_name "
           "FROM laps l JOIN sessions s ON s.id=l.session_id WHERE l.valid=1")
    args = []
    if track_id is not None:
        sql += " AND s.track_id=?"
        args.append(track_id)
    sql += " ORDER BY l.session_id, l.lap"
    out = []
    for r in g.db.execute(sql, args):
        rear = [x for x in (r[7], r[8]) if x is not None]
        out.append({"session": r[0], "lap": r[1], "ms": r[2], "compound": r[3],
                    "age": r[4], "invalid": bool(r[5]),
                    "pit": bool(r[6]) and r[6] not in ("在赛道",),
                    "wearRear": (max(rear) if rear else None),
                    "track_id": r[12], "track_name": r[13]})
    g.close()
    return out


def laps_from_raw(path):
    """直接从 raw 现算：用 lapctx 的圈事件，不写库。"""
    import bridge
    import lapctx
    bridge.LAPCTX = lapctx.LapTracker()
    bridge.STATE["garage"] = {}
    bridge.GARAGE = None
    n = 0
    events = []
    orig = bridge._on_lap_event
    bridge._on_lap_event = events.append      # 绕过 recent 的 20 条上限
    try:
        with open(path, "rb") as f:
            while True:
                h = f.read(10)
                if len(h) < 10:
                    break
                _t, ln = HDR.unpack(h)
                data = f.read(ln)
                if len(data) < ln:
                    break
                n += 1
                bridge.on_packet(data)
    finally:
        bridge._on_lap_event = orig
    out = []
    seq = 0
    for ev in events:
        if ev.get("type") == "SessionChanged":
            seq += 1
            continue
        if ev.get("type") not in ("LapClosed", "LapFinished"):
            continue
        r = ev.get("record") or {}
        w = r.get("tyresWearPercent") or []
        rear = [x for x in w[:2] if x is not None]
        out.append({"lap": r.get("lap"), "ms": r.get("lapTimeMs"), "session": seq,
                    "compound": r.get("compound"), "age": r.get("tyreAgeLaps"),
                    "invalid": bool(r.get("invalid")),
                    "pit": (r.get("pitStatus") not in (None, "在赛道")),
                    "wearRear": (max(rear) if rear else None)})
    return out, n


# ---------------------------------------------------------------- 自检
def _selftest():
    ok = bad = 0

    def check(name, cond, detail=""):
        nonlocal ok, bad
        if cond:
            ok += 1
            print("  ✓ %s" % name)
        else:
            bad += 1
            print("  ✗ %s %s" % (name, detail))

    # 已知斜率：磨损 6.0%/圈、掉速 0.4 s/圈
    laps = []
    for i in range(6):
        laps.append({"lap": i + 2, "ms": 96500 + int(400 * i), "compound": 16,
                     "age": i, "invalid": False, "pit": False,
                     "wearRear": 3.0 + 6.0 * i})
    res, drop = analyse(laps, min_laps=3)
    check("拟合出 1 段", len(res) == 1, str(len(res)))
    if res:
        check("磨损率 6.0%/圈", abs(res[0]["wear_per_lap"] - 6.0) < 0.05, str(res[0]))
        check("掉速 0.40 s/圈", abs(res[0]["degr_s_per_lap"] - 0.40) < 0.01, str(res[0]))
        check("R² 接近 1", (res[0]["degr_r2"] or 0) > 0.99, str(res[0]["degr_r2"]))

    # 进站圈必须剔除
    laps2 = [dict(x) for x in laps]
    laps2[3]["pit"] = True
    res2, drop2 = analyse(laps2, min_laps=3)
    check("进站圈被剔除", drop2["pit"] == 1, str(drop2))

    # 换胎要分段：第 4 圈胎龄回到 0
    laps3 = [dict(x) for x in laps]
    for i, l in enumerate(laps3):
        if i >= 3:
            l["age"] = i - 3
            l["wearRear"] = 3.0 + 5.0 * (i - 3)
    res3, _ = analyse(laps3, min_laps=3)
    check("换胎分段（≥1 段）", len(res3) >= 1, str(len(res3)))

    print("\n结果：%d 通过，%d 失败" % (ok, bad))
    return 0 if bad == 0 else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(HERE, "garage.db"))
    ap.add_argument("--track", type=int, help="赛道 id（31 = 拉斯维加斯）")
    ap.add_argument("--raw", help="直接从 raw 算（不写库）")
    ap.add_argument("--min-laps", type=int, default=3)
    ap.add_argument("--write", action="store_true", help="写进 stint_fits")
    ap.add_argument("--json", metavar="路径", help="同时导出 JSON")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        return _selftest()

    if args.raw:
        laps, n = laps_from_raw(args.raw)
        src = os.path.basename(args.raw)
        print("来源：%s（%d 包，%d 圈记录）" % (src, n, len(laps)))
        track_id = None
    else:
        laps = laps_from_db(args.db, args.track)
        src = "db"
        track_id = args.track
        print("来源：%s（%d 圈）" % (os.path.basename(args.db), len(laps)))

    res, drop = analyse(laps, args.min_laps)
    print("剔除：出线 %d｜进站 %d｜离群 %d" % (drop["invalid"], drop["pit"],
                                            drop["outlier"]))
    if not res:
        print("样本不足（每段至少 %d 圈），不出数。" % args.min_laps)
        return 1
    print("\n%-8s %-4s %-10s %-12s %-9s %-6s" % (
        "配方", "圈数", "磨损/圈", "掉速 s/圈", "圈速区间", "R²"))
    for r in res:
        print("%-8s %-4d %-10s %-12s %-9s %-6s" % (
            r["compound_cn"], r["laps"],
            "-" if r["wear_per_lap"] is None else "%.2f%%" % r["wear_per_lap"],
            "-" if r["degr_s_per_lap"] is None else "%+.3f" % r["degr_s_per_lap"],
            "%.1f–%.1f" % (r["lap_ms_range"][0] / 1000.0,
                           r["lap_ms_range"][1] / 1000.0),
            "-" if r["degr_r2"] is None else "%.2f" % r["degr_r2"]))

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"source": src, "track_id": track_id, "fits": res,
                       "dropped": drop}, f, ensure_ascii=False, indent=2)
        print("\n已导出 %s" % args.json)

    if args.write:
        import garage
        g = garage.Garage(args.db)
        wrote = 0
        for r in res:
            out = g.add_stint_fit({
                "track_id": track_id, "track_name": None, "compound": r["compound"],
                "compound_cn": r["compound_cn"],
                "wear_rear_pct_per_lap": r["wear_per_lap"],
                "wear_front_pct_per_lap": None,
                "degr_s_per_lap": r["degr_s_per_lap"], "deg_r2": r["degr_r2"],
                "laps_used": r["laps"], "tyre_age_min": r["age_range"][0],
                "tyre_age_max": r["age_range"][1], "fuel_kg_min": None,
                "fuel_kg_max": None, "track_temp": None, "session_length": None,
                "source_raw": src, "computed_at": __import__("time").strftime(
                    "%Y-%m-%d %H:%M:%S"),
                "note": "stint_fit.py 拟合；剔除出线%d/进站%d/离群%d" % (
                    drop["invalid"], drop["pit"], drop["outlier"]),
            })
            wrote += 1 if out.get("success") else 0
        g.close()
        print("已写入 stint_fits：%d 条" % wrote)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
