# -*- coding: utf-8 -*-
"""每条赛道一份 ERS 预算（赛前算，赛中按对手动态改）。

为什么不能套公式
----------------
同一个"每圈放 2 MJ"放到摩纳哥和蒙扎就是两回事：蒙扎两段长直道能吃 2.5 MJ，
摩纳哥根本没地方放。所以预算必须按**这条赛道的直道布局**算，且赛前单独生成。

算法（全从遥测来）
  1. 读一份该赛道的 raw（练习/排位/上一场都行）
  2. 量：每圈回收多少（Mguk + Mguh）、实际放了多少、跨线剩多少
  3. 预算 = 回收量 + (起始余量 − 留底) ，按直道全油门时长分配
  4. 输出 plans/ers_<trackId>.json，含三段式规则（巡航/进攻/防守）

用法
    python ers_plan.py --raw raw/xxx.bin --track 31
    python ers_plan.py --raw raw/xxx.bin --track 31 --show
"""
import argparse
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import packets as pk          # noqa: E402
import trackmap               # noqa: E402

HDR = struct.Struct("<dH")
OUT_DIR = os.path.join(HERE, "plans")
PLAYER = 4
CAP_MJ = 4.0
RESERVE_PCT = 20.0            # 留底：任何时候不低于 20%
DEFEND_RESERVE = 30.0         # 被追 1 秒内时，留到 30%


def measure(path):
    """量每圈的回收/投放/跨线余量。返回 {lap: {...}}。"""
    out = {}
    lap, last_dep, last_st, last_lap = 0, None, None, 0
    with open(path, "rb") as fh:
        while True:
            h = fh.read(10)
            if len(h) < 10:
                break
            _t, ln = HDR.unpack(h)
            d = fh.read(ln)
            if len(d) < ln or len(d) < 7:
                continue
            pid = d[6]
            if pid == 2:
                ld = pk.parse_lap_data(d, PLAYER)
                if ld:
                    lap = ld.get("currentLapNum") or lap
            elif pid == 7:
                cs = pk.parse_car_status(d, PLAYER)
                st = struct.unpack_from("<f", d, 15)[0]
                if not cs:
                    continue
                dep = cs.get("ersDeployedThisLapJ")
                hv = (cs.get("ersHarvestedThisLapMgukJ") or 0) + \
                     (cs.get("ersHarvestedThisLapMguhJ") or 0)
                if dep is not None and lap:
                    r = out.setdefault(lap, {"deploy": 0.0, "harvest": 0.0,
                                             "linePct": None, "st": st})
                    # 取本圈最大值（这三个字段都是"本圈累计"）
                    r["deploy"] = max(r["deploy"], dep / 1e6)
                    r["harvest"] = max(r["harvest"], hv / 1e6)
                    r["linePct"] = cs.get("ersStorePercent")
                last_dep, last_st, last_lap = dep, st, lap
    return out


def plan(path, track_id, straight_map):
    per = measure(path)
    good = [v for v in per.values() if v["deploy"] > 0.3]
    if not good:
        return None
    avg_dep = sum(v["deploy"] for v in good) / len(good)
    avg_hv = sum(v["harvest"] for v in good) / len(good)
    # 预算：回收 + 可用余量（跨线余量 − 留底）
    spare = [max(0.0, (v["linePct"] or RESERVE_PCT) - RESERVE_PCT) / 100.0 * CAP_MJ
             for v in good]
    spare_mj = sum(spare) / len(spare)
    # 预算只按"实测投放 + 可用余量"算，不拿回收量当上限：
    # 实测每圈回收约 5.3 MJ 却只放 2.3 MJ，而跨线余量只有 55–70%（没有充满），
    # 说明 ersHarvested 这两个字段的口径还没对上（可能不是"本圈累计"）。
    # 在没验清之前，用它算预算会得出"你还能放 6 MJ"这种不可能的数。
    budget = round(avg_dep + spare_mj, 2)
    suspicious = avg_hv > avg_dep + 2.0
    if not straight_map:
        return {"trackId": track_id, "budgetMJ": round(avg_dep, 2),
                "harvestMJ": round(avg_hv, 2), "spareMJ": round(spare_mj, 2),
                "zones": [], "note": "没有直道图，先跑 trackmap.py"}
    secs = [max(0.5, (s["pct1"] - s["pct0"]) / 100.0 * 96.0) for s in straight_map]
    tot = sum(secs)
    zones = []
    for s, t in zip(straight_map, secs):
        share = budget * t / tot
        zones.append({"name": s["name"], "pct0": s["pct0"], "pct1": s["pct1"],
                      "fullThrottleSec": round(t, 1),
                      "shareMJ": round(share, 2),
                      "kw": round(share * 1000 / t / 1000, 0)})
    return {"trackId": track_id, "budgetMJ": round(budget, 2),
            "harvestMJ": round(avg_hv, 2), "spareMJ": round(spare_mj, 2),
            "measuredDeployMJ": round(avg_dep, 2),
            "harvestUnverified": suspicious,
            "reservePct": RESERVE_PCT, "defendReservePct": DEFEND_RESERVE,
            "zones": zones,
            "rules": {
                "cruise": "按 zones 里的 shareMJ 分配，跨线不低于 20%",
                "attack": "前车 1.0 秒内：进入最长的那个 zone 前把电提到 60% 以上，全放",
                "defend": "后车 1.0 秒内：最后一段直道末端留 30%，等他 DRSE 再放",
                "sc": "安全车/红旗：不放，全回收；重启圈按 cruise 重新算",
            }}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", required=True)
    ap.add_argument("--track", type=int, required=True)
    ap.add_argument("--show", action="store_true")
    args = ap.parse_args()

    tpath = os.path.join(HERE, "tracks", "track_%d.json" % args.track)
    straights = []
    if os.path.exists(tpath):
        with open(tpath, encoding="utf-8") as f:
            straights = json.load(f).get("straights") or []
    p = plan(args.raw, args.track, straights)
    if not p:
        print("样本不足，量不出预算（需要至少一圈有投放数据）")
        return 1
    text = json.dumps(p, ensure_ascii=False, indent=1)
    print(text)
    if not args.show:
        os.makedirs(OUT_DIR, exist_ok=True)
        out = os.path.join(OUT_DIR, "ers_%d.json" % args.track)
        with open(out, "w", encoding="utf-8") as f:
            json.dump(p, f, ensure_ascii=False, indent=1)
        print("\n已写 %s" % out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
