#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把一圈切成弯：每个弯的弯心、刹车点、刹车距离、挡位、进出弯速度。

为什么要有它：
    "你在第 7 弯外了 1.4 米"这种话，前提是先把弯切出来。游戏不给弯道几何，
    所以只能从自己的数据里找 —— **速度降到局部最低的地方就是弯心**，
    **弯心之前那段连续踩刹车的地方就是刹车区**。

    上一版把"往前找刹车"写成"往前 600 米里只要有刹车就算"，结果取到了上一个弯的
    刹车点，算出 410/510/590 米这种不可能的距离。这一版只认**紧挨着弯心的那一段
    连续刹车**，中间一断就停。

用法：
    python corners.py                最新录制里的最快一圈
    python corners.py trace/x.jsonl  指定文件
    python corners.py --lap 5        指定第几个跨线段（从 1 数）
    python corners.py --all          只列每圈的弯数和最慢弯心
"""

import argparse
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TRACE_DIR = os.path.join(HERE, "trace")
BIN = 5.0             # 每 5 米一个桶
WIN = 16              # 判定局部最小的窗口（16 个桶 = 80 米，够罩住长弯）
DROP_KMH = 18         # 比两侧最高速低这么多，才算一个真弯
MERGE_M = 50          # 相邻两个谷离得太近，算同一个弯组
BRAKE_ON = 0.15       # 刹车踏到这个比例算"在刹"


def load_laps(path):
    """切圈：**距离跨线 或 圈号变化** 都算换圈。

    只看距离跨线会出事：车在车库待一会儿再出去，记录里同一个距离会出现两次
    （实测 2150 米处同时有 lap1 的 218 km/h 和 lap2 的 213 km/h）。
    混在一起按桶取最低速，速度和刹车都会被污染。
    """
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
            except Exception:
                continue
            # 倒带标记要留着（下面靠它切分段），别当坏行丢掉
            if r.get("mark"):
                rows.append(r)
                continue
            if r.get("dist") is None or r.get("spd") is None:
                continue
            rows.append(r)
    laps, cur, prev, cur_lap = [], [], None, None
    for r in rows:
        # 倒带：当前这一段作废。文件里两段都在（原始数据不删），
        # 但算圈速只能取最后重跑的那一版，否则会把"倒带前 + 重跑后"拼成一圈。
        if r.get("mark") == "flashback":
            # 只丢当前这段，**cur_lap 必须保留** —— 后面切段靠 `lp != cur_lap`，
            # 清成 None 之后 changed 永远 False，倒带之后整段都切不出来
            # （2026-10-25 实测：36 圈只切出 1 圈）。
            cur, prev = [], None
            continue
        d = r["dist"]
        lp = r.get("lap")
        crossed = prev is not None and prev > 4000 and d < 300
        changed = cur and lp is not None and cur_lap is not None and lp != cur_lap
        if (crossed or changed) and cur:
            laps.append(cur)
            cur = []
        cur.append(r)
        prev = d
        cur_lap = lp
    if cur:
        laps.append(cur)
    return laps


def clean(lap):
    """同一个时间戳只留一条，再按距离排序。

    录制里会出现重复帧（实测 100 Hz > 游戏的 60 Hz），不去重会在速度曲线上
    造出假平台，切弯就会连着报两个弯。
    """
    seen, out = set(), []
    for r in lap:
        k = round(r.get("t", 0), 3)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    out.sort(key=lambda r: r["dist"])
    return out


def bin_lap(lap, step=BIN):
    """按距离分桶：每桶取最低速（弯心判断要最低速）、最大油门、最大刹车。"""
    bins = {}
    for r in lap:
        b = int(r["dist"] // step)
        cur = bins.get(b)
        if cur is None:
            bins[b] = {"d": r["dist"], "spd": r["spd"], "thr": r.get("thr") or 0.0,
                       "brk": r.get("brk") or 0.0, "gear": r.get("gear")}
            continue
        cur["thr"] = max(cur["thr"], r.get("thr") or 0.0)
        cur["brk"] = max(cur["brk"], r.get("brk") or 0.0)
        if r["spd"] < cur["spd"]:
            cur["spd"] = r["spd"]
            cur["gear"] = r.get("gear")
    return [bins[k] for k in sorted(bins)]


def smooth(b, k=1):
    if k <= 0:
        return [x["spd"] for x in b]
    out = []
    for i in range(len(b)):
        w = [b[j]["spd"] for j in range(max(0, i - k), min(len(b), i + k + 1))]
        out.append(sum(w) / len(w))
    return out


def find_apexes(b):
    """速度的局部极小（窗口内最低 + 两侧高得够多）。返回索引列表。"""
    s = smooth(b)
    idx = []
    for i in range(WIN, len(b) - WIN):
        if s[i] != min(s[max(0, i - WIN):i + WIN + 1]):
            continue
        left = max(s[max(0, i - WIN):i + 1])
        right = max(s[i:i + WIN + 1])
        if max(left, right) - s[i] < DROP_KMH:
            continue
        if idx and b[i]["d"] - b[idx[-1]]["d"] < MERGE_M:
            if s[i] < s[idx[-1]]:
                idx[-1] = i
            continue
        idx.append(i)
    return idx


def brake_start(b, apex, look=30):
    """弯心往前找到"这一段进弯"的刹车起点。

    两个要点：
    1. 只认连续刹车段，中间一松就停（不能跨过直道取到上一个弯）
    2. 但要允许"刹完抬起来滑行到弯心"——雨天尤其常见：先重刹、再松刹车靠抓地力滑进去。
       所以先往后找最近的一个刹车块（最多 look 个桶 = 150 米），再从那里往前扩展到段的开头。
       上一版只认"紧贴弯心"的连续刹车，遇到"刹—滑—弯心"就说没刹车，把干燥赛道的
       正常进弯误判成"全油门通过"。
    """
    end = None
    j = apex
    while j >= 0 and (apex - j) <= look:
        if b[j]["brk"] >= BRAKE_ON:
            end = j
            break
        j -= 1
    if end is None:
        return None
    start = end
    while start - 1 >= 0 and b[start - 1]["brk"] >= BRAKE_ON:
        start -= 1
    return b[start]["d"]


def corners_of(lap):
    b = bin_lap(clean(lap))
    out = []
    for i in find_apexes(b):
        bs = brake_start(b, i)
        entry = b[min(i + WIN * 2, len(b) - 1)]["spd"] if bs is None else None
        exit_spd = max(x["spd"] for x in b[i:min(len(b), i + 30)])
        out.append({
            "dist": b[i]["d"], "apex": b[i]["spd"], "gear": b[i]["gear"],
            "brakeFrom": bs,
            "brakeLen": (b[i]["d"] - bs) if bs is not None else None,
            "exit": exit_spd,
            "entry": entry,
        })
    return out


def lap_time(lap):
    return lap[-1]["t"] - lap[0]["t"]


def pick(path=None, which=None):
    if path is None:
        files = sorted(glob.glob(os.path.join(TRACE_DIR, "*.jsonl")),
                       key=os.path.getmtime)
        files = [f for f in files if os.path.getsize(f) > 10000]
        if not files:
            print("trace/ 里没有可用的录制（都是空文件）")
            return None, []
        path = files[-1]
    laps = load_laps(path)
    full = [l for l in laps if l[-1]["dist"] > 4000 and lap_time(l) > 30]
    if not full:
        print("%s 里没有完整的一圈" % os.path.basename(path))
        return path, []
    if which:
        if which > len(full):
            print("只有 %d 个完整圈" % len(full))
            return path, []
        return path, [full[which - 1]]
    return path, [min(full, key=lap_time)]


def show(path, laps):
    print("文件：%s" % os.path.basename(path))
    for lap in laps:
        cs = corners_of(lap)
        print("\n这一圈：%.3f 秒｜切出 %d 个弯" % (lap_time(lap), len(cs)))
        print("  距离     弯心    挡位   刹车点    刹车距离   出弯速度")
        for c in cs:
            print("  %6.0f m  %3.0f    %s    %s   %s   %3.0f"
                  % (c["dist"], c["apex"], c["gear"],
                     ("%5.0f m" % c["brakeFrom"]) if c["brakeFrom"] is not None else "   -  ",
                     ("%4.0f m" % c["brakeLen"]) if c["brakeLen"] is not None else "  -  ",
                     c["exit"]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?")
    ap.add_argument("--lap", type=int)
    ap.add_argument("--all", action="store_true")
    a = ap.parse_args()
    path, laps = pick(a.file, a.lap)
    if not laps:
        return 1
    if a.all:
        for i, lap in enumerate(laps, 1):
            cs = corners_of(lap)
            slow = min((c["apex"] for c in cs), default=0)
            print("第 %d 圈 %.3f 秒｜%d 个弯｜最慢弯心 %.0f km/h"
                  % (i, lap_time(lap), len(cs), slow))
        return 0
    show(path, laps)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
