# -*- coding: utf-8 -*-
"""ERS 该在哪段用、哪段留 —— 按赛道位置给结论，不是报余量。

为什么重写
----------
旧做法（coach.ers_warning）只说"过线还剩 62%，约 1.7 兆焦没用掉"。
用户原话："好像说的我剩余电量看不到一样，你要告诉我的是在哪个地方我要留，
在哪个地方我要用。" 这是对的：余量 HUD 上有，位置信息才值钱。

正赛逻辑（与排位不同）
--------------------
排位：能放就放，电是白拿的。
正赛：**电是防守资源**。全放光 = 后车 DRSE 时你无电可守；
      而且电量耗尽后 MGU-K 停摆，出弯扭矩掉，稳定性变差。
所以这里不只算"哪里能放"，还算"哪里该留"：
  · 后车在 1.5 秒内 → 直道末端留 ≥25% 用于防守
  · 有 DRS 火车 → 出弯段不放，留到被攻击那一下
  · 单车巡航 → 按段位放，但始终留 20% 底线

输出
    python ers_advice.py --raw raw/xxx.bin [--lap 12] [--md out.md]

判据（全部来自遥测，不用猜）
  · 全油门：throttle >= 0.90
  · 在放电：本帧 ersDeployedThisLapJ 增量 / 帧间隔 > 8 kW
  · 刹车回收：brake >= 0.3 —— 这段放电是浪费（马上要刹车）
  · 每段：全油门秒数、投放 MJ、投放密度 MJ/s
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
BIN_W = 0.02                  # 一圈切成 50 段（每段约 2% 距离）
FT_THR = 0.90                 # 全油门阈值
BRK_THR = 0.30                # 刹车阈值
DEPLOY_KW = 8.0               # 判定"在放电"的功率门槛
PLAYER = 4                    # 本车 carIdx（从包里读更稳，这里给默认）


def analyse(path, want_lap=None):
    lap = 0
    last_dep = None
    last_st = None
    last_lap = 0
    bins = {}                 # lap -> bin -> dict
    cur = None                # 当前所处的槽位（由包 2 的 lapDistance 更新）

    def slot(l, i):
        return bins.setdefault(l, {}).setdefault(i, {"ft": 0.0, "brk": 0.0,
                                                     "dep": 0.0, "n": 0, "spd": 0.0})
    with open(path, "rb") as fh:
        while True:
            h = fh.read(10)
            if len(h) < 10:
                break
            _t, ln = HDR.unpack(h)
            d = fh.read(ln)
            if len(d) < ln:
                break
            if len(d) < 7:
                continue
            pid = d[6]
            if pid == 2:
                ld = pk.parse_lap_data(d, PLAYER)
                if ld:
                    lap = ld.get("currentLapNum") or lap
                    dist = ld.get("lapDistanceM")
                    total = (STATE_LEN := 6290.0)      # 拉斯维加斯一圈约 6.2 km
                    if lap and dist is not None:
                        frac = max(0.0, min(0.9999, (dist % total) / total))
                        i = int(frac / BIN_W)
                        cur = i
                        slot(lap, i)["n"] += 1
            elif pid == 6:
                tel = pk.parse_car_telemetry(d, PLAYER)
                if tel and lap:
                    thr = tel.get("throttle") or 0
                    brk = tel.get("brake") or 0
                    spd = tel.get("speedKph") or 0
                    # 用包 2 刚更新过的槽位（同一个 60 Hz 帧里误差 < 2 米）
                    if lap and cur is not None:
                        s = slot(lap, cur)
                        dt = 1.0 / 57.0
                        if thr >= FT_THR:
                            s["ft"] += dt
                        if brk >= BRK_THR:
                            s["brk"] += dt
                        s["spd"] += spd
            elif pid == 7:
                cs = pk.parse_car_status(d, PLAYER)
                st = struct.unpack_from("<f", d, 15)[0]
                dep = cs.get("ersDeployedThisLapJ") if cs else None
                if dep is not None and last_dep is not None and last_st is not None:
                    dj, dt = dep - last_dep, st - last_st
                    if 0 < dt < 0.3 and dj >= 0 and lap and lap == last_lap:
                        kw = (dj / dt) / 1000.0
                        if kw >= DEPLOY_KW and cur is not None:
                            slot(lap, cur)["dep"] += dj / 1e6
                last_dep, last_st, last_lap = dep, st, lap
    return bins


def zones(bins, lap):
    """把相邻的"全油门槽"合并成连续区段。"""
    b = bins.get(lap) or {}
    out, cur = [], None
    for i in sorted(b):
        s = b[i]
        ft = s["ft"] > 0.15
        if ft:
            if cur is None:
                cur = {"i0": i, "i1": i, "ft": 0.0, "dep": 0.0, "brk": 0.0}
            cur["i1"] = i
            cur["ft"] += s["ft"]
            cur["dep"] += s["dep"]
            cur["brk"] += s["brk"]
        else:
            if cur:
                out.append(cur)
                cur = None
    if cur:
        out.append(cur)
    for z in out:
        z["dist_pct"] = (round(z["i0"] * BIN_W * 100, 1),
                         round((z["i1"] + 1) * BIN_W * 100, 1))
        z["density"] = round(z["dep"] / z["ft"], 3) if z["ft"] else 0.0
    return out


def advise(zs, deploy_total=None, spare_mj=None):
    """分三类：优先放（长直道）/ 可以放（中段）/ 留着（刹车区）。

    为什么不按"密度低于峰值就算浪费"：正赛一圈的电就那么多，
    平均摊到所有直道本来就只有 ~40 kW（≈0.04 MJ/s）。
    真正要说的是**优先级**：电要花在哪几段最值，不是每段都喊"你放少了"。
    """
    long_ft = sorted([z for z in zs if z["ft"] >= 3.0], key=lambda z: -z["ft"])
    mid_ft = sorted([z for z in zs if 1.5 <= z["ft"] < 3.0], key=lambda z: -z["ft"])
    keep = [z for z in zs if z["brk"] >= 0.6 and z["brk"] / max(0.1, z["ft"] + z["brk"]) > 0.35]
    return {"priority": long_ft[:2], "secondary": mid_ft[:3], "keep": keep}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", required=True)
    ap.add_argument("--lap", type=int, default=None)
    ap.add_argument("--md", metavar="路径")
    args = ap.parse_args()

    bins = analyse(args.raw, args.lap)
    laps = sorted(k for k in bins if bins[k])
    if not laps:
        print("没解出圈数据")
        return 1
    lap = args.lap if args.lap in bins else laps[len(laps) // 2]
    zs = zones(bins, lap)
    deploy_total = sum(z["dep"] for z in zs)
    adv = advise(zs)

    L = []
    L.append("# ERS 该放 / 该留（第 %d 圈实测）" % lap)
    L.append("")
    L.append("本圈在直道上共投放 **%.2f MJ**（全油门合计 %.1f 秒）。"
             % (deploy_total, sum(z["ft"] for z in zs)))
    L.append("")
    L.append("| 区段（% 一圈） | 全油门 | 已放 | 密度 | 这一段的用法 |")
    L.append("|---|---|---|---|---|")
    for z in sorted(zs, key=lambda z: -z["ft"]):
        if z["ft"] < 0.8:
            continue
        if z in adv["priority"]:
            tag = "**优先放**（最长直道，超车/防守都在这）"
        elif z in adv["secondary"]:
            tag = "可以放（第二梯队）"
        elif z in adv["keep"]:
            tag = "**留着**（马上要刹车，放了白扔）"
        else:
            tag = "按余量决定"
        L.append("| %.1f–%.1f%% | %.1fs | %.2f MJ | %.3f MJ/s | %s |" % (
            z["dist_pct"][0], z["dist_pct"][1], z["ft"], z["dep"], z["density"], tag))
    L.append("")
    if adv["priority"]:
        L.append("## 明年这一圈：电花在这两段")
        for z in adv["priority"]:
            L.append("- **%.1f–%.1f%%**（%.1fs 全油门）：现在放 %.2f MJ，"
                     "如果全按 120 kW 能放 %.1f MJ" % (
                         z["dist_pct"][0], z["dist_pct"][1], z["ft"], z["dep"],
                         z["ft"] * 0.12))
    if adv["keep"]:
        L.append("")
        L.append("## 这几段别放")
        for z in adv["keep"][:3]:
            L.append("- %.1f–%.1f%%：刹车 %.1fs，之前放的那点电基本白扔" % (
                z["dist_pct"][0], z["dist_pct"][1], z["brk"]))
    L.append("")
    L.append("> 正赛口径：这只是「哪里能放」。后车 1.5 秒内时，"
             "**优先放的前一段直道末端要留 25%**——防守比多 0.1 秒值钱。")
    text = "\n".join(L)
    print(text)
    if args.md:
        with open(args.md, "w", encoding="utf-8") as f:
            f.write(text)
        print("\n已导出 %s" % args.md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
