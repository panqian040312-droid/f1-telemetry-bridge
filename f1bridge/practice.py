# -*- coding: utf-8 -*-
"""
练习赛三组长距离 → 比赛策略

读遥测桥记录的逐圈数据，做三件事：
  1. 按「一套胎」把圈分组（换胎/换配方/中断就切一组）
  2. 每组算出：基准圈速、退化速率、磨损速率、能跑几圈
  3. 三组对比 → 枚举一停/两停方案 → 给出总时间最短的进站策略

用法：
    python practice.py --live                从正在运行的桥抓数据（默认）
    python practice.py --live --archive laps.json   抓数据并追加存档（防丢）
    python practice.py --file laps.json      读存档分析
    python practice.py --demo                用模拟数据跑一遍，看输出长什么样

怎么读数据、哪些是实测哪些是估值，报告末尾会写清楚。
"""

import argparse
import atomicio
import json
import math
import os
import statistics
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))

DEFAULTS = {
    # 桥
    "bridge": "http://127.0.0.1:8765",
    "timeout": 6,

    # 圈速处理
    "drop_first_laps": 2,          # 每组前几圈当作出场圈+暖胎圈，不进统计
    "min_lap_fraction": 0.80,      # 比本组中位数短这么多的圈，当成残圈砍掉（跳过出场圈/一键回库会留残圈）
    "outlier_sec": 0.8,            # 偏离拟合线超过这个秒数，当异常圈剔掉
    "outlier_rounds": 2,           # 异常圈剔除迭代几轮

    # 油量换算
    "fuel_effect_s_per_kg": 0.030,  # 每公斤油对圈速的影响（秒）。默认值是经验估计，见报告说明
    "fuel_same_tolerance_kg": 1.5,  # 三组起跑油量差在这个范围内，就认为油量一致，不做修正

    # 轮胎
    "wear_limit_percent": 75.0,     # 磨损到这个百分比就算该换了。
                                    # 社区攻略的共识是 65~75% 之后抓地力掉得很快，
                                    # 所以默认 75（不是 100）。游戏里真实悬崖点未知，可调。
    "pace_drop_limit_s": 1.0,       # 圈速比该组基准慢这么多秒，也算这套胎该换了

    # 进站
    "pit_loss_s": 22.0,             # 一次进站的总时间损失（秒）。默认是经验值
    "pit_loss_auto": True,          # 能从你自己的进站圈算出来，就用自己的

    # 比赛
    "race_laps": 0,                 # 正赛总圈数，0 = 从遥测里取
    "mandatory_compounds": 2,       # 干地规则：至少要用几种配方
    "max_stops": 3,                 # 最多考虑几次进站

    # 模拟
    "demo": False,
}


# ----------------------------------------------------------------------------
# 基础工具
# ----------------------------------------------------------------------------
def fmt_ms(ms):
    if not ms:
        return "--:--.---"
    ms = int(round(ms))
    return "%d:%06.3f" % (ms // 60000, (ms % 60000) / 1000.0)


def parse_ms(v):
    """既吃 92345 这样的毫秒整数，也吃 '1:32.345' 这样的字符串"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v) if v > 0 else None
    s = str(v).strip()
    if not s or s.startswith("--"):
        return None
    try:
        if ":" in s:
            m, rest = s.split(":", 1)
            return float(m) * 60000 + float(rest) * 1000
        return float(s) * 1000
    except ValueError:
        return None


def linfit(xs, ys):
    """最小二乘回归，返回 (斜率, 截距, R²)"""
    n = len(xs)
    if n < 2:
        return None, None, None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None, None, None
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx
    inter = my - slope * mx
    ss_res = sum((y - (inter + slope * x)) ** 2 for x, y in zip(xs, ys))
    ss_tot = sum((y - my) ** 2 for y in ys)
    r2 = 1 - ss_res / ss_tot if ss_tot > 0 else 0.0
    return slope, inter, r2


def mad(vals):
    if not vals:
        return 0.0
    med = statistics.median(vals)
    return statistics.median([abs(v - med) for v in vals])


# ----------------------------------------------------------------------------
# 取数据
# ----------------------------------------------------------------------------
def _get_json(url, timeout):
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with op.open(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def fetch_live(cfg):
    base = cfg["bridge"].rstrip("/")
    laps = _get_json(base + "/laps", cfg["timeout"])
    try:
        state = _get_json(base + "/state", cfg["timeout"])
    except Exception:
        state = {}
    return laps, state


def archive(path, laps):
    """把逐圈数据追加到存档文件里，桥重启也不会丢"""
    data = []
    if os.path.exists(path):
        try:
            data = json.load(open(path, encoding="utf-8"))
        except Exception:
            data = []
    known = {(l.get("lap"), l.get("recordedAt")) for l in data}
    added = 0
    for l in laps:
        key = (l.get("lap"), l.get("recordedAt"))
        if key not in known:
            data.append(l)
            known.add(key)
            added += 1
    data.sort(key=lambda x: (x.get("recordedAt") or 0))
    # 这里是「读全量 → 追加 → 整份重写」，写一半断掉会把历史练习数据整份毁掉，必须原子写
    atomicio.write_json_atomic(path, data, indent=1)
    return added, len(data)


def demo_laps():
    """造三套胎的数据，用来验证分析逻辑（退化率故意设成三种，方便对数）"""
    out = []
    t = 0.0
    specs = [("C3", 91.0, 0.075, 5.0), ("C2", 91.6, 0.050, 3.6), ("C1", 92.2, 0.032, 2.4)]
    lap_no = 0
    for comp, base, deg, wear_per_lap in specs:
        fuel = 40.0
        for age in range(1, 16):
            lap_no += 1
            lap_time = base + deg * age
            if age <= 2:                      # 出场圈/暖胎圈，故意慢
                lap_time += 4.5
            if age == 9:                      # 造一个被阻挡的异常圈
                lap_time += 2.2
            out.append({
                "lap": lap_no,
                "lapTimeMs": int(round(lap_time * 1000)),
                "lapTime": fmt_ms(lap_time * 1000),
                "sector1Ms": int(round(lap_time * 330)),
                "sector2Ms": int(round(lap_time * 340)),
                "invalid": False,
                "position": 3,
                "compound": comp,
                "tyreAgeLaps": age,
                "fuelInTankKg": round(fuel - (age - 1) * 1.7, 3),
                "fuelUsedKg": 1.7,
                "tyresWearPercent": [min(99.0, wear_per_lap * (age - 1))] * 4,
                "pitStatus": "在赛道" if age > 1 else "维修区",
                "recordedAt": t,
            })
            t += 92.0
    return out


# ----------------------------------------------------------------------------
# 分组 + 清洗 + 拟合
# ----------------------------------------------------------------------------
def stintify(laps):
    """把逐圈数据切成一套胎一组。
    换胎的标志：配方变了 / 胎龄归零 / 圈号断了 / 中途进过站。"""
    laps = [l for l in laps if l.get("lapTimeMs")]
    laps.sort(key=lambda x: (x.get("lap") or 0))
    groups, cur, last = [], [], None
    pit_after_first = False       # 这一组跑起来之后，有没有回过维修区
    for l in laps:
        comp = l.get("compound")
        age = l.get("tyreAgeLaps")
        lap = l.get("lap")
        new = last is None
        if last is not None:
            if comp != last.get("compound"):
                new = True
            elif age is not None and last.get("tyreAgeLaps") is not None and age <= last["tyreAgeLaps"]:
                new = True          # 胎龄归零 = 换了一套新胎
            elif lap is not None and last.get("lap") is not None and lap - last["lap"] > 2:
                new = True          # 圈号断了 = 中间出过场
            elif pit_after_first:
                new = True          # 这一组中途回过维修区
        if new and cur:
            groups.append(cur)
            cur = []
            pit_after_first = False
        cur.append(l)
        # 第一圈本身就是出场圈，不算"中途回站"
        if len(cur) >= 2 and l.get("pitStatus") not in (None, "在赛道"):
            pit_after_first = True
        last = l
    if cur:
        groups.append(cur)
    return groups


def analyse_stint(laps, cfg, index):
    """算一组胎的各项指标"""
    pit_phase = [l for l in laps if l.get("pitStatus") not in (None, "在赛道")]
    racing = [l for l in laps if l.get("pitStatus") in (None, "在赛道")]

    # 前几圈是出场圈/暖胎圈
    drop = cfg["drop_first_laps"]
    usable = [l for l in racing if (l.get("tyreAgeLaps") or 99) > drop]
    if len(usable) < 3:
        usable = racing[-max(3, len(racing) - drop):]

    # 有效圈（去掉赛道外/无效）
    usable = [l for l in usable if not l.get("invalid") and l.get("lapTimeMs")]

    # 物理下限：用「跳过出场圈 / 一键返回车库」这类快捷功能，会在数据里留下残圈
    # （一圈没跑完，时间明显偏短，而且游戏不一定把它标成无效）。这种圈直接砍掉。
    short_count = 0
    if usable:
        med = statistics.median([l["lapTimeMs"] for l in usable])
        thr = med * cfg.get("min_lap_fraction", 0.80)
        kept = [l for l in usable if l["lapTimeMs"] >= thr]
        short_count = len(usable) - len(kept)
        if kept:
            usable = kept

    res = {
        "index": index,
        "compound": (laps[0].get("compound") if laps else "?"),
        "laps_raw": len(laps),
        "laps_used": 0,
        "dropped_short": short_count,
        "start_lap": laps[0].get("lap") if laps else None,
        "end_lap": laps[-1].get("lap") if laps else None,
        "fuel_at_start": next((l.get("fuelInTankKg") for l in laps if l.get("fuelInTankKg")), None),
        "fuel_per_lap": None,
        "wear_per_lap": None,
        "base_pace_ms": None,
        "avg_pace_ms": None,
        "best_pace_ms": None,
        "deg_s_per_lap": None,
        "r2": None,
        "note": "",
        "dropped": 0,
        "pit_phase_laps": len(pit_phase),
        "times": [],
        "ages": [],
    }
    if not usable:
        res["note"] = "有效圈不足"
        return res

    # --- 油量：如果三组起跑油量一致，下面会跳过修正 ---
    times = [l["lapTimeMs"] for l in usable]
    ages = [l.get("tyreAgeLaps") or (i + 1) for i, l in enumerate(usable)]

    # --- 一轮：先粗拟合，按残差剔异常圈；再拟合 ---
    keep = list(range(len(times)))
    for _ in range(max(1, cfg["outlier_rounds"])):
        if len(keep) < 3:
            break
        s, b, _r2 = linfit([ages[i] for i in keep], [times[i] for i in keep])
        if s is None:
            break
        resid = [times[i] - (b + s * ages[i]) for i in keep]
        m = mad(resid)
        # 注意单位：times 是毫秒，所以阈值也要乘 1000
        floor = cfg["outlier_sec"] * 1000.0
        lim = max(floor, 3.0 * m)
        nk = [i for i in keep if abs(times[i] - (b + s * ages[i])) <= lim]
        if len(nk) == len(keep):
            break
        keep = nk
    if len(keep) < 2:
        keep = list(range(len(times)))

    xs = [ages[i] for i in keep]
    ys = [times[i] for i in keep]
    slope, inter, r2 = linfit(xs, ys)

    res["laps_used"] = len(keep)
    res["times"] = [times[i] for i in keep]
    res["ages"] = xs
    # slope 的单位是「毫秒/每增加一圈胎龄」，换算成秒
    res["deg_s_per_lap"] = round(slope / 1000.0, 4) if slope is not None else None
    # 基准圈速取拟合线在「胎龄 = 0（全新胎）」处的值，这样后面按胎龄逐圈累加才是自洽的
    res["base_pace_ms"] = inter
    res["avg_pace_ms"] = statistics.mean(ys)
    res["best_pace_ms"] = min(ys)
    res["r2"] = round(r2, 3) if r2 is not None else None
    res["dropped"] = len(times) - len(keep)

    # 磨损速率
    wear = [(l.get("tyreAgeLaps") or 0, max(l["tyresWearPercent"]))
            for l in usable if l.get("tyresWearPercent")]
    if len(wear) >= 2:
        ws, _wi, _wr = linfit([w[0] for w in wear], [w[1] for w in wear])
        if ws is not None and ws != 0:
            res["wear_per_lap"] = round(abs(ws), 3)

    # 退化速率算出来太平（甚至为负）基本不正常，多半是有东西混进来了，明说
    if res["deg_s_per_lap"] is not None and res["deg_s_per_lap"] <= 0.01:
        res["note"] = "退化速率接近 0 或为负，不正常 —— 可能混进了残圈，或者燃油变轻把轮胎退化抵消掉了"

    # 油耗
    fueled = [l["fuelUsedKg"] for l in usable if l.get("fuelUsedKg") and 0 < l["fuelUsedKg"] < 10]
    if fueled:
        res["fuel_per_lap"] = round(statistics.median(fueled), 3)

    # 进站损失：需要「进站那一圈 + 出站那一圈」都比正常圈慢，两个加起来才是完整损失
    if cfg["pit_loss_auto"] and len(pit_phase) >= 2 and racing:
        normal = statistics.median([l["lapTimeMs"] for l in racing])
        pit_times = [l["lapTimeMs"] for l in pit_phase if l.get("lapTimeMs")]
        if len(pit_times) >= 2:
            est = (sum(pit_times) - len(pit_times) * normal) / 1000.0
            if 3.0 < est < 120.0:          # 落在这个范围才当数
                res["pit_loss_measured"] = round(est, 1)

    return res


def apply_fuel_correction(stints, cfg):
    """三组起跑油量差得多就做油量修正；差得少就不做（这时候系数不影响结论）"""
    fuels = [s["fuel_at_start"] for s in stints if s["fuel_at_start"]]
    if len(fuels) < 2:
        return None, "起跑油量读不到，跳过油量修正"
    spread = max(fuels) - min(fuels)
    if spread <= cfg["fuel_same_tolerance_kg"]:
        return None, ("三组起跑油量差只有 %.1f 公斤，视为一致 —— **油量修正会互相抵消，"
                      "所以这里不需要用到系数**，结论不受系数取值影响" % spread)
    ref = statistics.mean(fuels)
    k = cfg["fuel_effect_s_per_kg"]
    for s in stints:
        if not s["fuel_at_start"] or s["base_pace_ms"] is None:
            continue
        delta = s["fuel_at_start"] - ref
        s["base_pace_ms"] -= delta * k * 1000
        s["avg_pace_ms"] -= delta * k * 1000
        s["best_pace_ms"] -= delta * k * 1000
        s["fuel_corrected"] = True
    return k, ("三组起跑油量差 %.1f 公斤，已按 **%.3f 秒/公斤** 修正到同一油量。"
               "这个系数是估值，报告末尾有敏感度分析。" % (spread, k))


# ----------------------------------------------------------------------------
# 能跑几圈
# ----------------------------------------------------------------------------
def usable_laps(s, cfg):
    """这套胎从全新跑到不能用，能撑几圈 = 两个限制里更严的那个

    磨损限制：磨损百分比从 0 跑到 wear_limit，除以每圈磨损速率
    圈速限制：圈速累计掉 pace_drop_limit 秒，除以每圈退化秒数
    """
    opts = {}
    if s.get("wear_per_lap"):
        opts["磨损限制"] = cfg["wear_limit_percent"] / s["wear_per_lap"]
    if s.get("deg_s_per_lap") and s["deg_s_per_lap"] > 0:
        opts["圈速限制"] = cfg["pace_drop_limit_s"] / s["deg_s_per_lap"]
    if not opts:
        return None, {}
    name = min(opts, key=opts.get)
    return opts[name], opts


# ----------------------------------------------------------------------------
# 策略枚举
# ----------------------------------------------------------------------------
def plan_strategy(stints, cfg, race_laps):
    """枚举停站次数 × 每段用哪套胎 × 每段几圈，找总时间最短的"""
    avail = {}
    for s in stints:
        if s["base_pace_ms"] is None or not s["times"]:
            continue
        life, _ = usable_laps(s, cfg)
        if life is None:
            life = max(6, s["laps_used"])
        key = s["compound"]
        # 同配方跑了两组，取更快的那个
        cand = {"compound": key, "base": s["base_pace_ms"], "deg": s["deg_s_per_lap"] or 0.0,
                "life": int(max(4, min(life, 40))), "stint_no": s["index"]}
        if key not in avail or cand["base"] < avail[key]["base"]:
            avail[key] = cand

    if len(avail) < 2:
        return None, "能用的配方不到两个，没法枚举方案（至少要有两组有效数据）"

    comps = list(avail.values())
    pit_loss = cfg.get("pit_loss_used", cfg["pit_loss_s"])

    def stint_time(c, laps):
        # 这段的总时间 = 逐圈求和（基准圈速 + 退化 × 胎龄）；base 是毫秒，deg 是秒/圈
        return sum(c["base"] + c["deg"] * 1000.0 * (i + 1) for i in range(laps)) / 1000.0

    results = []
    n = len(comps)
    max_stops = min(cfg["max_stops"], max(1, race_laps // 8))

    for stops in range(0, max_stops + 1):
        segs = stops + 1
        if segs > race_laps:
            continue
        # 每段用哪套胎（可重复，顺序影响不大但用组合避免重复排列）
        import itertools
        for combo in itertools.product(range(n), repeat=segs):
            used = {comps[i]["compound"] for i in combo}
            if len(used) < min(cfg["mandatory_compounds"], n):
                continue
            # 每段圈数：每套胎不超过寿命，用穷举切分
            def rec(seg, left, cur, out):
                if seg == segs - 1:
                    c = comps[combo[seg]]
                    if left <= c["life"] and left > 0:
                        out.append(cur + [left])
                    return
                c = comps[combo[seg]]
                for x in range(1, min(c["life"], left - (segs - seg - 1)) + 1):
                    rec(seg + 1, left - x, cur + [x], out)
            parts = []
            rec(0, race_laps, [], parts)
            for p in parts:
                total = sum(stint_time(comps[combo[i]], p[i]) for i in range(segs)) + stops * pit_loss
                results.append({
                    "stops": stops,
                    "plan": [(comps[combo[i]]["compound"], p[i]) for i in range(segs)],
                    "total_s": total,
                })

    if not results:
        return None, "没有可行的方案（圈数太少或者轮胎寿命不够）"
    results.sort(key=lambda x: x["total_s"])
    best_overall = results[0]

    # 每种停站次数各取最优，再按总时间排；这样能直接看出"多停一次到底值不值"
    best_by = {}
    for r in results:
        best_by.setdefault(r["stops"], r)
    top = sorted(best_by.values(), key=lambda x: x["total_s"])

    # 再补一条：赢家所在停站次数里的次优方案，用来看最优方案稳不稳
    alt = None
    for r in results:
        if r["stops"] == best_overall["stops"] and r is not best_overall \
                and r["total_s"] - best_overall["total_s"] > 0.05:
            alt = r
            break
    if alt:
        alt["is_alt"] = True
        top.append(alt)

    for r in top:
        r["delta_s"] = r["total_s"] - best_overall["total_s"]
    for r in top:
        r["is_best"] = (r is best_overall)
    return top, None


# ----------------------------------------------------------------------------
# 报告
# ----------------------------------------------------------------------------
def report(stints, cfg, race_laps, fuel_note, plan, plan_err, state):
    W = 78
    print("\n" + "=" * W)
    print("  练习赛长距离分析 —— 三组轮胎对比")
    print("=" * W)

    sess = (state or {}).get("session") or {}
    if sess:
        print("  场次 %s ｜ 赛道 %s ｜ 总圈数 %s ｜ 天气 %s ｜ 赛道温度 %s"
              % (sess.get("sessionTypeName", "?"), sess.get("trackName", "?"),
                 sess.get("totalLaps", "?"), sess.get("weatherName", "?"),
                 sess.get("trackTempC", "?")))

    print("\n【一】三组数据\n")
    hdr = "  %-4s %-6s %5s %5s %10s %10s %9s %8s %8s %6s"
    print(hdr % ("组", "配方", "圈数", "有效", "新胎基准", "平均圈速", "退化/圈", "磨损/圈", "油耗/圈", "R²"))
    print("  " + "-" * (W - 4))
    for s in stints:
        life, _ = usable_laps(s, cfg)
        print(hdr % (
            s["index"] + 1, s["compound"], s["laps_raw"], s["laps_used"],
            fmt_ms(s["base_pace_ms"]) if s["base_pace_ms"] else "--",
            fmt_ms(s["avg_pace_ms"]) if s["avg_pace_ms"] else "--",
            ("%.3f" % s["deg_s_per_lap"]) if s["deg_s_per_lap"] is not None else "--",
            ("%.2f%%" % s["wear_per_lap"]) if s["wear_per_lap"] else "--",
            ("%.2f" % s["fuel_per_lap"]) if s["fuel_per_lap"] else "--",
            ("%.2f" % s["r2"]) if s["r2"] is not None else "--",
        ))
    print()
    for s in stints:
        life, opts = usable_laps(s, cfg)
        extra = []
        if s["deg_s_per_lap"] and s["deg_s_per_lap"] > 0:
            extra.append("每圈慢 %.3f 秒" % s["deg_s_per_lap"])
        if life is not None:
            extra.append("最长约 %d 圈" % int(life))
        if s.get("pit_loss_measured"):
            extra.append("实测进站损失约 %.1f 秒" % s["pit_loss_measured"])
        if s.get("dropped_short"):
            extra.append("剔了 %d 个残圈（一圈没跑完）" % s["dropped_short"])
        if s.get("dropped"):
            extra.append("剔了 %d 个异常圈" % s["dropped"])
        if s.get("note"):
            extra.append(s["note"])
        print("  第%d组（%s）：%s" % (s["index"] + 1, s["compound"], "；".join(extra) or "—"))

    if fuel_note:
        print("\n  【油量】" + fuel_note)

    print("\n【二】三组对比\n")
    if len(stints) >= 2:
        rows = sorted(stints, key=lambda s: s["avg_pace_ms"] or 1e9)
        fast = rows[0]
        print("  长距离平均圈速从快到慢：%s"
              % " > ".join("%s(%s)" % (s["compound"], fmt_ms(s["avg_pace_ms"])) for s in rows if s["avg_pace_ms"]))
        d = fast["deg_s_per_lap"] or 0
        for s in rows[1:]:
            if s["deg_s_per_lap"] and d and s["deg_s_per_lap"] < d:
                cross = (s["avg_pace_ms"] - fast["avg_pace_ms"]) / 1000.0 / (d - s["deg_s_per_lap"])
                if 0 < cross < 60:
                    print("  ⚑ %s 虽然起步慢 %.2f 秒，但每圈少掉 %.3f 秒，约第 %d 圈反超 %s"
                          % (s["compound"], (s["avg_pace_ms"] - fast["avg_pace_ms"]) / 1000.0,
                             d - s["deg_s_per_lap"], int(cross), fast["compound"]))
    else:
        print("  （数据不够做对比）")

    print("\n【三】进站方案（正赛 %d 圈）\n" % race_laps)
    if plan_err:
        print("  " + plan_err)
    else:
        print("  每次进站按 %.1f 秒算 —— %s\n"
              % (cfg.get("pit_loss_used", cfg["pit_loss_s"]), cfg.get("pit_loss_source", "")))
        print("  %-4s %-44s %12s %9s" % ("名次", "方案", "总时间", "落后"))
        print("  " + "-" * (78 - 4))
        for rank, r in enumerate(plan, 1):
            desc = " → ".join("%s %d圈" % (c, n) for c, n in r["plan"])
            tag = "%d 停" % r["stops"]
            if r.get("is_best"):
                tag += " ★最优"
            elif r.get("is_alt"):
                tag += " （同停次数次优，供参考）"
            print("  %-4s %-44s %12s %9s" % (
                "%d" % rank, tag + "：" + desc,
                "%d:%06.3f" % (int(r["total_s"]) // 60, r["total_s"] % 60),
                "—" if r.get("is_best") else "+%.2f 秒" % r["delta_s"]))
        best = next((r for r in plan if r.get("is_best")), plan[0])
        others = [r for r in plan if r is not best]
        if others:
            print("\n  结论：**%d 停最优**。比第二好的方案（%d 停）快 %.2f 秒。"
                  % (best["stops"], others[0]["stops"], others[0]["delta_s"]))
        if best["plan"]:
            segs = "、".join("%s 跑 %d 圈" % (c, n) for c, n in best["plan"])
            print("  起跑用 **%s**，%s。" % (best["plan"][0][0], segs))
        print("\n  提醒：这里只算了每套胎按直线退化外推的时间。真实比赛里轮胎到后半段"
              "\n        往往掉得比直线快，所以**保守一点的选择是把每段圈数比算出来的缩短 1-2 圈**。")

    print("\n" + "=" * W)
    print("  口径说明（哪些是实测、哪些是假设）")
    print("=" * W)
    print("""
  ● 实测数据：圈速、分段、胎龄、磨损比例、油量、进站圈 —— 全部来自游戏 UDP 遥测，
    字段定义以 EA 官方规格为准。圈速与磨损都剔除了出场圈、进站圈、无效圈和异常圈。

  ● 每圈慢多少秒（退化速率）：用你自己的逐圈数据做线性回归得出，是实测。
    注意这个数是**净的**：轮胎越跑越慢，但油越来越少车越来越轻（往快的方向拉），
    两个抵消之后剩下的才是它。做圈速预测用这个净值是对的——比赛里这两种效果同时存在。

  ● 残圈会怎么处理：「跳过出场圈」「一键返回车库」这类快捷功能会留下没跑完一圈的残圈，
    而且游戏不一定把它标成无效。工具按两道规则砍：比本组中位数短 80%% 以上的、
    以及偏离拟合趋势太远的。报告里「剔了 N 个残圈」就是它。如果这个数明显偏大，
    或者某组的退化速率接近 0，说明数据里有问题，把 --min-lap-fraction 调紧一点再审。

  ● 取不到、只能估的：
      - 一次进站的时间损失：本次用的是 %.1f 秒（%s）。
        它需要"进站圈 + 出站圈"两圈都记到才能量出来，量不出来就退回经验值。
      - 油量换算系数：默认 %.3f 秒/公斤（经验值）。**只有在三组起跑油量不一致时才用得上**，
        而且它只影响绝对圈速，不影响方案之间的排序 —— 因为无论什么策略，
        总耗油量是一样的，这一项在比较里会抵消。
      - 轮胎"寿命"临界点：按"磨损到 %.0f%%"或"圈速比基准慢 %.1f 秒"来定，两个取更严的。
        游戏真正的性能悬崖位置我不知道，这两个阈值可以在命令行里改。
""" % (cfg.get("pit_loss_used", cfg["pit_loss_s"]), cfg.get("pit_loss_source", "经验值"),
            cfg["fuel_effect_s_per_kg"],
            cfg["wear_limit_percent"], cfg["pace_drop_limit_s"]))
    print("""  ● 结论的可信度怎么看：
      - 每组至少 5 圈有效数据才算数；不够的话这一列会显示"有效"圈数偏小。
      - R² 低于 0.7 说明这一组有干扰（交通、赛道演化、驾驶波动），别太当真。
      - **练习赛的长距离圈数通常不足以覆盖整个正赛 stint**，退化率是外推的，
        真实比赛到后半段轮胎可能掉得比直线预测更快。这是方法的固有局限，不是算错了。
""")


# ----------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="练习赛三组长距离分析 → 进站策略")
    ap.add_argument("--live", action="store_true", help="从正在运行的桥抓数据（默认）")
    ap.add_argument("--file", help="从存档 json 读")
    ap.add_argument("--archive", metavar="文件", help="抓完数据后追加存到这个文件，防止桥重启丢数据")
    ap.add_argument("--demo", action="store_true", help="用模拟数据跑一遍，看输出样子")
    ap.add_argument("--race-laps", type=int, help="正赛总圈数（默认从遥测读，读不到就按 50）")
    ap.add_argument("--fuel-effect", type=float, help="油量换算系数（秒/公斤）")
    ap.add_argument("--pit-loss", type=float, help="一次进站的时间损失（秒）")
    ap.add_argument("--wear-limit", type=float, help="磨损到多少算用完（%%）")
    ap.add_argument("--pace-drop", type=float, help="圈速比基准慢多少秒算该换胎")
    ap.add_argument("--drop-first", type=int,
                    help="每组前几圈不算（默认 2）。用跳过出场圈的快捷功能时，建议设成 3")
    ap.add_argument("--min-lap-fraction", type=float,
                    help="比本组中位数短这个比例的圈算残圈（默认 0.80）")
    ap.add_argument("--outlier-sec", type=float,
                    help="偏离趋势超过这个秒数算异常圈（默认 0.8）。"
                         "怀疑有残圈溜过去时，调到 0.5~0.6 再跑一遍")
    ap.add_argument("--bridge", help="遥测桥地址")
    args = ap.parse_args()

    cfg = dict(DEFAULTS)
    for k, v in [("fuel_effect_s_per_kg", args.fuel_effect), ("pit_loss_s", args.pit_loss),
                 ("wear_limit_percent", args.wear_limit), ("pace_drop_limit_s", args.pace_drop),
                 ("drop_first_laps", args.drop_first), ("min_lap_fraction", args.min_lap_fraction),
                 ("outlier_sec", args.outlier_sec),
                 ("bridge", args.bridge)]:
        if v is not None:
            cfg[k] = v

    state = {}
    if args.demo:
        laps = demo_laps()
        print("【模拟数据】造了 3 套胎、各 15 圈（C3 掉 0.075 秒/圈、C2 掉 0.050、C1 掉 0.032）")
    elif args.file:
        laps = json.load(open(args.file, encoding="utf-8"))
        print("从存档读了 %d 圈：%s" % (len(laps), args.file))
    else:
        try:
            laps, state = fetch_live(cfg)
        except Exception as e:
            print("连不上桥（%s）。" % str(e)[:80])
            print("先双击 start-bridge.cmd 把桥开起来，或者用 --file 读存档 / --demo 看示例。")
            return 1
        print("从桥读了 %d 圈。" % len(laps))
        if args.archive and laps:
            added, total = archive(args.archive, laps)
            print("存档 %s：新增 %d 圈，累计 %d 圈。" % (args.archive, added, total))

    if not laps:
        print("一条圈都没有。游戏里要把 UDP 端口改成 20777，并且真的跑完几圈才会记录。")
        return 1

    groups = stintify(laps)
    stints = [analyse_stint(g, cfg, i) for i, g in enumerate(groups)]
    stints = [s for s in stints if s["times"]]

    if not stints:
        print("数据切不出完整的组（每组至少要有 3 圈有效数据）。")
        return 1

    print("切出 %d 组：%s" % (len(stints), "、".join(
        "第%d组 %s（%d 圈）" % (s["index"] + 1, s["compound"], s["laps_used"]) for s in stints)))

    _k, fuel_note = apply_fuel_correction(stints, cfg)

    # 进站损失：能从数据里量出来就用实测的，量不出来才用经验值
    measured = [s["pit_loss_measured"] for s in stints if s.get("pit_loss_measured")]
    if measured:
        cfg["pit_loss_used"] = round(statistics.median(measured), 1)
        cfg["pit_loss_source"] = "实测（各组量到 %s 秒）" % "、".join("%.1f" % m for m in measured)
    else:
        cfg["pit_loss_used"] = cfg["pit_loss_s"]
        cfg["pit_loss_source"] = "经验值（数据里没凑齐进出站两圈）"

    race_laps = args.race_laps or cfg["race_laps"] or (state.get("session") or {}).get("totalLaps") or 50
    try:
        race_laps = int(race_laps)
    except Exception:
        race_laps = 50
    if race_laps <= 0:
        race_laps = 50

    plan, plan_err = plan_strategy(stints, cfg, race_laps)
    report(stints, cfg, race_laps, fuel_note, plan, plan_err, state)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已中断。")
        sys.exit(1)
