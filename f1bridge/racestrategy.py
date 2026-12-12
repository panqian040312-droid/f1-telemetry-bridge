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


def predict(total_laps, start_comp, rates, prior=None):
    """按"这套胎能撑多久"给停站窗口 —— 不是按纯时间最优。

    为什么不按纯时间最优：C3 的掉速只有 0.05 s/圈，纯时间最优会算出
    "第 4 圈就换掉软胎"，因为它没给"进站掉位置"定价。现实中早进=吃车流，
    所以这里用**物理寿命**定窗口，时间最优只作为参考一并给出。

    窗口 = [寿命−2, 寿命]，再夹在 [MIN_STINT, T−MIN_STINT] 之间。
    """
    life = life_laps(start_comp, rates)
    if life >= total_laps:                 # 一套胎能跑完 → 理论上可以不停
        return {"start": start_comp, "lifeLaps": round(life, 1), "stops": 0,
                "window": None, "pitLaps": [],
                "timeOptimal1": {"pitLap": best_one_stop(total_laps, start_comp, rates)[1]},
                "timeOptimal2": {},
                "mathSays": "起跑 %s，实测能撑 %.0f 圈 ≥ 全程 %d 圈 → 理论上可以零停。"
                            % (start_comp, life, total_laps)}
    hi = int(min(total_laps - MIN_STINT, round(life)))
    lo = max(MIN_STINT, hi - 2)
    # 剩下那段要跑完：如果白胎也扛不住，才需要第二停
    rest = total_laps - hi
    second_life = max(life_laps(c, rates) for c in rates)
    stops = 1 if rest <= second_life else 2
    one = best_one_stop(total_laps, start_comp, rates)
    two = best_two_stop(total_laps, start_comp, rates)
    # 有先验就用先验的停站圈（AI 按剧本跑，物理只当上限校验）
    if prior and len(prior.get("firstStop") or []) >= 5:
        fs = prior["firstStop"]
        med = fs[len(fs) // 2]
        lo2, hi2 = max(MIN_STINT, med - 2), min(hi, med + 2)
        return {"start": start_comp, "lifeLaps": round(life, 1),
                # 二停样本太少（今天只有 1 台车）就不硬说二停
                "stops": (2 if len(prior.get("secondStop") or []) >= 3 else stops),
                "window": [lo2, hi2], "pitLaps": [med],
                "prior": {"firstStopMedian": med, "samples": prior.get("sample"),
                          "secondStopMedian": (prior["secondStop"][len(prior["secondStop"]) // 2]
                                                if prior.get("secondStop") else None)},
                "mathSays": ("起跑 %s：物理能撑 %.0f 圈，但这款游戏的 AI 按剧本跑 —— "
                             "上一场他们第 %d 圈前后首次进站、%s 第二次。"
                             % (start_comp, life, med,
                                ("第 %d 圈" % prior["secondStop"][len(prior["secondStop"]) // 2])
                                if prior.get("secondStop") else "没有第二次"))}
    return {"start": start_comp, "lifeLaps": round(life, 1),
            "stops": stops, "window": [lo, hi],
            "pitLaps": [hi],
            "timeOptimal1": {"pitLap": one[1], "cost": round(one[0], 1)},
            "timeOptimal2": {"pitLaps": [two[1], two[1] + two[2]],
                             "cost": round(two[0], 1)},
            "mathSays": ("起跑 %s，实测最多撑 %.0f 圈 → 第 %d–%d 圈必须进（%d 停）。"
                         "纯时间最优会算第 %d 圈，但那要吃掉车流，不推荐。"
                         % (start_comp, life, lo, hi, stops, one[1]))}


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
    prior = _prior(args.track)
    for idx in sorted(comps):
        p = predict(args.laps, comps[idx], rates, prior)
        if idx == PLAYER:
            continue
        print("%-6d %-5s %-6.0f %-10s %s" % (
            idx, p["start"], p["lifeLaps"], "%d 停" % p["stops"],
            "%d–%d" % tuple(p["window"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
