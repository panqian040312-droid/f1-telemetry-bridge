# -*- coding: utf-8 -*-
"""开赛推演：用对手的起跑胎 + 我们的实测退化，算他几停、大概第几圈进。

思路（纯数学，不猜 AI 心理）
--------------------------
已知：
  · 每套胎的实测磨损率（%/圈）与掉速（s/圈）—— 来自 stints.json，这条赛道自己量的
  · 到 75% 的寿命（cliff 前）
  · 总圈数 T、进站净损失 pit_loss
求：
  · 从「起跑那套胎」出发，1 停和 2 停各自的时间成本，取最小
  · 每套 stint 的成本 ≈ 掉速 × L²/2（线性退化的积分），再乘上"超过 75% 之后加倍"
  · 停站成本 = 停几次 × pit_loss

输出：每个起跑配方的「数学最优停站圈」+ 一个 ±1 圈的窗口。
这不预言 AI 的选择，只给"他按这条赛道的物理，最晚/最早该在哪停"。

用法
    python racestrategy.py --raw raw/xxx.bin        # 读起跑胎，出全车推演
    python racestrategy.py --compound C5 --laps 25   # 单车手算
    python racestrategy.py --selftest
"""
import argparse
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import packets as pk          # noqa: E402

HDR = struct.Struct("<dH")
PLAYER = 4
CLIFF = 75.0                  # 磨损到 75% 视为该换
PIT_LOSS = 22.0               # 进站净损失（秒）
MIN_STINT = 4                 # 一段胎至少跑几圈（否则数学会给出"1 圈就换"的荒谬答案）

# 默认值 = 拉斯维加斯实测（stints.json）；其它赛道请先跑 stint_fit
DEFAULT = {
    "C5": {"wear": 6.0, "degr": 0.45},
    "C4": {"wear": 4.0, "degr": 0.30},
    "C3": {"wear": 2.9, "degr": 0.05},
}


def load_rates(path=None):
    path = path or os.path.join(HERE, "stints.json")
    rates = dict(DEFAULT)
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        for x in d.get("fits") or []:
            c = (x.get("compound") or "").split("_")[-1]
            if c in rates:
                rates[c] = {"wear": x.get("wear_pct_per_lap_rear") or rates[c]["wear"],
                            "degr": x.get("degr_s_per_lap") or rates[c]["degr"]}
    except Exception:
        pass
    return rates


def life_laps(comp, rates):
    return CLIFF / rates[comp]["wear"]


def stint_cost(comp, laps, rates):
    """一段 stint 的累计掉速成本（秒）：线性退化，积分 = degr × L²/2。"""
    r = rates[comp]
    x = min(laps, life_laps(comp, rates))
    cost = r["degr"] * x * x / 2.0
    over = laps - x
    if over > 0:                       # 过 cliff 之后加倍掉
        cost += r["degr"] * x * over + r["degr"] * over * over
    return cost


def best_one_stop(total, start, rates, second="C3"):
    best = None
    for L in range(MIN_STINT, total - MIN_STINT + 1):
        cost = stint_cost(start, L, rates) + stint_cost(second, total - L, rates) + PIT_LOSS
        if best is None or cost < best[0]:
            best = (cost, L)
    return best


def best_two_stop(total, start, rates, mid="C4", last="C5"):
    best = None
    for L1 in range(MIN_STINT, total - 2 * MIN_STINT + 1):
        for L2 in range(MIN_STINT, total - L1 - MIN_STINT + 1):
            cost = (stint_cost(start, L1, rates) + stint_cost(mid, L2, rates)
                    + stint_cost(last, total - L1 - L2, rates) + 2 * PIT_LOSS)
            if best is None or cost < best[0]:
                best = (cost, L1, L2)
    return best


def learn_ai_stops(path, track_id):
    """学 AI 的*策略*停站 —— 必须把红旗/安全车的免费停站排除掉。

    🔴 2026-12-12 纠正：上一版把"第 8 圈 18 台车同时进站"当成了 AI 习惯，
    那其实是红旗 —— 全场免费换胎。拿它学，学到的是事故，不是策略。

    判据：某圈的圈速 > 该车中位圈速的 1.8 倍（或 +60 s）→ 这一圈是
    暂停/红旗/长时间停站，**不计入策略停站**。
    """
    import rivals
    tr = rivals.RivalTracker()
    with open(path, "rb") as fh:
        while True:
            h = fh.read(10)
            if len(h) < 10:
                break
            _t, ln = HDR.unpack(h)
            d = fh.read(ln)
            if len(d) < ln or len(d) < 7:
                break
            if d[6] == 11:
                tr.ingest_history(pk.parse_session_history(d), player_idx=PLAYER)

    def median(xs):
        xs = sorted(xs)
        return xs[len(xs) // 2] if xs else None

    first, second, free = [], [], []
    for idx, c in tr.cars.items():
        laps = dict(c.get("laps") or [])
        med = median([t for t in laps.values() if t])
        if not med:
            continue
        stops = c.get("stops") or []
        real = []
        for lap in stops:
            t = laps.get(lap) or laps.get(lap - 1)
            if t and (t > med * 1.8 or t > med + 60000):
                free.append(lap)                 # 红旗/暂停造成的"免费停站"
            else:
                real.append(lap)
        if real:
            first.append(real[0])
        if len(real) > 1:
            second.append(real[1])

    if not first and not second and not free:
        return None
    out = {"trackId": track_id, "sample": len(first),
           "firstStop": sorted(first), "secondStop": sorted(second),
           "freeStopsExcluded": sorted(set(free)),
           "note": "已剔除红旗/暂停造成的免费停站；样本不足时不要硬用"}
    os.makedirs(os.path.join(HERE, "plans"), exist_ok=True)
    with open(os.path.join(HERE, "plans", "ai_stops_%d.json" % track_id), "w",
              encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return out


def _prior(track_id):
    try:
        with open(os.path.join(HERE, "plans", "ai_stops_%d.json" % track_id),
                  encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _plan_cost(total_laps, stints, rates, stops_extra=0.0):
    """一套方案的累计时间成本：各 stint 退化积分 + 每次进站(损失+掉位置)。"""
    cost = sum(stint_cost(c, L, rates) for c, L in stints)
    cost += (len(stints) - 1) * (PIT_LOSS + stops_extra)
    return cost


def predict(total_laps, start_comp, rates, prior=None, position_cost=3.0):
    """纯物理预测：这套起跑胎 + 我们的实测退化，他该怎么停。

    不依赖"AI 习惯库"（那玩意儿被红旗污染过，也不该用来预测）。
    做的是工程师真正做的事：把每种停站次数的总时间算出来，取最小。

    边际判据同时也给出：当"每圈多损失 × 剩余圈数"超过一次进站的代价，
    就该考虑进站了 —— 这条对实时判断对手"快撑不住了"最有用。
    """
    cands = []
    for n in (0, 1, 2, 3):
        if n == 0:
            if life_laps(start_comp, rates) < total_laps:
                continue
            cands.append({"stops": 0, "pitLaps": [],
                          "cost": _plan_cost(total_laps, [(start_comp, total_laps)], rates)})
            continue
        second = "C3" if start_comp != "C3" else "C4"
        if n == 1:
            for L in range(MIN_STINT, total_laps - MIN_STINT + 1):
                c = _plan_cost(total_laps, [(start_comp, L), (second, total_laps - L)],
                               rates, position_cost)
                cands.append({"stops": 1, "pitLaps": [L], "cost": round(c, 1)})
        elif n == 2:
            for L1 in range(MIN_STINT, total_laps - 2 * MIN_STINT + 1):
                for L2 in range(MIN_STINT, total_laps - L1 - MIN_STINT + 1):
                    c = _plan_cost(total_laps, [(start_comp, L1), (second, L2),
                                                (second, total_laps - L1 - L2)],
                                   rates, position_cost)
                    cands.append({"stops": 2, "pitLaps": [L1, L1 + L2],
                                  "cost": round(c, 1)})
    if not cands:
        return None
    cands.sort(key=lambda x: x["cost"])
    best = cands[0]
    # 同一档停站次数里，最早/最晚窗口（成本在最优 +1.5 s 以内的都算合理）
    same = [c for c in cands if c["stops"] == best["stops"] and c["cost"] <= best["cost"] + 1.5]
    laps = sorted(c["pitLaps"][0] if c["pitLaps"] else total_laps for c in same)
    win = [laps[0], laps[-1]] if laps else None
    life = life_laps(start_comp, rates)

    # 边际判据：每圈多损失 × 剩余圈数，什么时候超过"进站一次"的代价
    marginal = []
    r = rates[start_comp]["degr"]
    for L in range(1, total_laps):
        extra = r * (L - 1) * (total_laps - L)
        if extra >= PIT_LOSS + position_cost:
            marginal.append(L)
    return {"start": start_comp, "lifeLaps": round(life, 1),
            "stops": best["stops"], "pitLaps": best["pitLaps"],
            "window": win, "cost": best["cost"],
            "marginalPitFrom": marginal[0] if marginal else None,
            "alternatives": cands[:3],
            "mathSays": ("起跑 %s（实测寿命 %.0f 圈）：最优 %d 停，%s；"
                         "按边际算，第 %s 圈之后每圈损失就超过一次进站。"
                         % (start_comp, life, best["stops"],
                            ("第 %s 圈进" % "、".join(str(x) for x in best["pitLaps"]))
                            if best["pitLaps"] else "一套胎跑完",
                            (marginal[0] if marginal else "—")))}


def predict_next_stop(current_lap, total_laps, age_now, comp, pace_loss_s_per_lap,
                      rates):
    """实时：他还撑得住吗、大概第几圈进。

    用户要的那种"根据他现在的圈速表现推测"——用他自己的掉速，不是我们的。
    """
    remain = max(0, total_laps - current_lap)
    if remain <= 0:
        return None
    life_left = max(0.0, life_laps(comp, rates) - age_now)
    # 他现在的掉速如果持续，剩余圈数里累计多损失多少
    extra = pace_loss_s_per_lap * remain * (remain + 1) / 2.0
    need = extra >= (PIT_LOSS * 0.8)
    return {"lapsLeftPhys": round(life_left, 1),
            "projectedLoss": round(extra, 1),
            "shouldPitSoon": need,
            "note": ("按他当前的掉速 %.2f s/圈，剩余 %d 圈要多损失 %.1f 秒 %s"
                     % (pace_loss_s_per_lap, remain, extra,
                        "→ 该进了（超过进站损失八成）" if need else "→ 还能撑"))}


def read_start_compounds(path, at_lap=3):
    """从 TyreSets（包 12）读每车在开赛几圈时装的是什么胎。"""
    out = {}
    lap = 0
    with open(path, "rb") as fh:
        while True:
            h = fh.read(10)
            if len(h) < 10:
                break
            _t, ln = HDR.unpack(h)
            d = fh.read(ln)
            if len(d) < ln or len(d) < 7:
                continue
            if d[6] == 2:
                ld = pk.parse_lap_data(d, PLAYER)
                if ld:
                    lap = ld.get("currentLapNum") or lap
            elif d[6] == 12:
                ts = pk.parse_tyre_sets(d)
                if not ts:
                    continue
                for x in ts.get("sets") or []:
                    if x.get("fitted") and x.get("actual"):
                        out.setdefault(ts["carIdx"], x["actual"])
            if lap > at_lap + 2 and len(out) >= 18:
                break
    return out


def selftest():
    rates = load_rates()
    bad = 0
    p = predict(25, "C5", rates)
    print("  软胎起跑:", p["mathSays"])
    print("  时间最优参考:", p["timeOptimal1"], p["timeOptimal2"])
    ok1 = abs(p["lifeLaps"] - 12.5) < 1.0
    p2 = predict(25, "C3", rates)
    print("  白胎起跑:", p2["mathSays"])
    print("  白胎结论:", "零停" if p2["stops"] == 0 else p2["window"])
    ok2 = (p2["stops"] == 0) or ((p2["window"] or [0, 0])[1] > p["window"][1])
    # 软胎寿命短于白胎
    ok3 = life_laps("C5", rates) < life_laps("C3", rates)
    for name, cond in (("软胎寿命 12–13 圈", ok1), ("白胎起跑可更晚停", ok2),
                       ("软比白寿命短", ok3)):
        print("  %s %s" % ("✓" if cond else "✗", name))
        bad += 0 if cond else 1
    print("\n结果：%d 通过，%d 失败" % (3 - bad, bad))
    return 0 if bad == 0 else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw")
    ap.add_argument("--compound")
    ap.add_argument("--laps", type=int, default=25)
    ap.add_argument("--learn", metavar="RAW", help="从这场比赛的 raw 学 AI 停站习惯")
    ap.add_argument("--track", type=int, default=31)
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    rates = load_rates()

    if args.learn:
        out = learn_ai_stops(args.learn, args.track)
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    if args.selftest:
        return selftest()
    if args.compound:
        p = predict(args.laps, args.compound, rates)
        print(json.dumps(p, ensure_ascii=False, indent=1))
        return 0
    if not args.raw:
        print(__doc__)
        return 0

    comps = read_start_compounds(args.raw)
    if not comps:
        print("没读到起跑胎（包 12 还没轮到）")
        return 1
    print("总圈数 %d｜每车起跑胎：%s" % (args.laps, comps))
    print("%-6s %-5s %-6s %-10s %s" % ("车号", "起跑", "寿命", "最优停站", "窗口"))
    for idx in sorted(comps):
        p = predict(args.laps, comps[idx], rates)
        if idx == PLAYER:
            continue
        print("%-6d %-5s %-6.0f %-10s %s" % (
            idx, p["start"], p["lifeLaps"], "%d 停" % p["stops"],
            "%d–%d" % tuple(p["window"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
