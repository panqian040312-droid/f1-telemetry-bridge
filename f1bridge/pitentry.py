#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""算"真正开始进站"的那个点：从哪一米起你脱离了正常行车线。

为什么不用 pitStatus：
    游戏把 pitStatus 翻成"维修区"的时候，车已经在维修通道里了 ——
    实测英特拉格斯是 4268 米，而真正开始离开赛车线的地方在 3970 米左右，
    差了将近 300 米（约 4 秒）。按 4268 播报"还有多远进站"，
    等你说完那句"这圈进站"，车已经过口了。

怎么算：
    1. 用最快那一圈当参考线（按 5 米分桶取中位数坐标）
    2. 进站那一圈逐点算它跟参考线的横向距离
    3. 从后往前找"连续 3 个点都超过阈值"的第一处 —— 那就是脱离点

用法：
    python pitentry.py                      最新录制，自动认赛道
    python pitentry.py --track 16           指定赛道 id
    python pitentry.py trace/x.jsonl --thresh 3
"""

import argparse
import glob
import json
import math
import os
import statistics
import sys

import atomicio

HERE = os.path.dirname(os.path.abspath(__file__))
TRACE_DIR = os.path.join(HERE, "trace")
PITS_FILE = os.path.join(HERE, "pits.json")
STEP = 5.0


def load_laps(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
            except Exception:
                continue
            if (r.get("dist") is None or r.get("x") is None
                    or r.get("z") is None or r.get("spd") is None):
                continue
            rows.append(r)
    laps, cur, prev = [], [], None
    for r in rows:
        d = r["dist"]
        if prev is not None and prev > 4000 and d < 300 and cur:
            laps.append(cur)
            cur = []
        cur.append(r)
        prev = d
    if cur:
        laps.append(cur)
    return [l for l in laps if l[-1]["dist"] > 4000 and (l[-1]["t"] - l[0]["t"]) > 30]


def to_line(lap):
    b = {}
    # 水平面是 x/z；y 是海拔（2026-12-27 实测卢赛尔一圈 y 只在 25~29 m 之间，
    # x-z 轨迹长 5371 m 约等于赛道长）。以前写成 (x, y)，等于拿"横向 + 高度"
    # 算偏离 —— 直道沿 z 走时碰巧结果一样，换个走向的赛道就会算错。
    for r in lap:
        b.setdefault(int(r["dist"] // STEP), []).append((r["x"], r["z"]))
    return {k: (statistics.median(p[0] for p in v), statistics.median(p[1] for p in v))
            for k, v in b.items()}


def dev_profile(ref, lap):
    """逐点算跟参考线的距离，返回 [(距离, 偏离)]（按赛道距离升序）。"""
    mine = to_line(lap)
    out = []
    for k in sorted(mine):
        if k not in ref:
            continue
        dx = mine[k][0] - ref[k][0]
        dy = mine[k][1] - ref[k][1]
        out.append((k * STEP, math.hypot(dx, dy)))
    return out


def onset(prof, thresh=3.0, need=3, tail_from=None):
    """从后往前找脱离点：连续 need 个点都超过阈值的第一处。"""
    seq = [(d, v) for d, v in prof if tail_from is None or d >= tail_from]
    if not seq:
        return None, None
    last = len(seq) - 1
    i = last
    while i >= 0 and seq[i][1] > thresh:
        i -= 1
    start = i + 1
    if start <= last - need + 1:
        return seq[start][0], seq[last][1]
    return None, seq[last][1] if seq else None


def all_laps(paths):
    """把多个录制里的圈全捞出来（进站圈和参考圈往往不在同一个文件里）。"""
    out = []
    for p in paths:
        try:
            out.extend(load_laps(p))
        except Exception:
            continue
    return out


def median_line(laps):
    """多圈取中位数 → 一条"正常赛车线"。单圈当参考容易被那一圈自己的毛病带偏。"""
    acc = {}
    for lap in laps:
        for k, xy in to_line(lap).items():
            acc.setdefault(k, []).append(xy)
    return {k: (statistics.median(p[0] for p in v), statistics.median(p[1] for p in v))
            for k, v in acc.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?")
    ap.add_argument("--track", type=int)
    ap.add_argument("--thresh", type=float, default=3.0)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--ref", type=int, help="参考圈序号（--list 看）")
    ap.add_argument("--pit", type=int, help="进站圈序号")
    a = ap.parse_args()

    if a.file:
        files = [a.file]
    else:
        files = [f for f in sorted(glob.glob(os.path.join(TRACE_DIR, "*.jsonl")),
                                   key=os.path.getmtime)
                 if os.path.getsize(f) > 200000]
        if not files:
            print("trace/ 里没有够大的录制")
            return 1
    laps = all_laps(files)
    if len(laps) < 2:
        print("录制里找不到两圈以上（需要正常圈当参考 + 一圈进站）")
        return 1

    if a.list:
        print("序号  时长     覆盖距离   来自")
        for i, lap in enumerate(laps, 1):
            print("%3d  %6.1f  %5.0f→%-5.0f  %s"
                  % (i, lap[-1]["t"] - lap[0]["t"], lap[0]["dist"], lap[-1]["dist"],
                     os.path.basename(getattr(lap, "_src", ""))))
        return 0

    if a.ref is None or a.pit is None:
        print("要指定哪圈当参考线、哪圈是进站圈（防止自动挑错把假值写进 pits.json）")
        print("先跑一次 --list 看序号，再：--ref 3 --pit 2")
        return 1
    if not (1 <= a.ref <= len(laps) and 1 <= a.pit <= len(laps)):
        print("序号超范围（共 %d 圈）" % len(laps))
        return 1
    ref = median_line([laps[a.ref - 1]])
    pit_lap = laps[a.pit - 1]
    print("参考圈 %.1f 秒｜进站圈 %.1f 秒"
          % (laps[a.ref - 1][-1]["t"] - laps[a.ref - 1][0]["t"],
             pit_lap[-1]["t"] - pit_lap[0]["t"]))
    prof = dev_profile(ref, pit_lap)
    # 只在后半段找：进站一定发生在接近终点的地方
    last_d = prof[-1][0]
    enter, dev_end = onset(prof, a.thresh, 3, tail_from=last_d - 600)
    if enter is None:
        print("这条录制里没找到明显的脱离点（偏离最大 %.1f 米）" % (dev_end or 0))
        return 1
    print("脱离赛车线：%.0f 米（终点 %.0f 米前 %.0f 米）｜到终点时偏离 %.1f 米"
          % (enter, last_d, last_d - enter, dev_end))

    data = {}
    if os.path.exists(PITS_FILE):
        try:
            with open(PITS_FILE, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
    tid = str(a.track) if a.track is not None else None
    if tid is None:
        # 猜：取现有条目里唯一那个赛道；猜不到就让用户指定
        if len(data) == 1:
            tid = list(data)[0]
        else:
            print("不知道是哪条赛道，用 --track 指定")
            return 1
    old = data.get(tid)
    gate = old if isinstance(old, int) else (old or {}).get("gate")
    data[tid] = {"entry": round(enter), "gate": gate}
    # 走 atomicio（改进表 P2-10）：这里以前自己抄了一份 .tmp + fsync + replace，
    # 现在统一到一处 —— 临时名带 pid、被占用会自动重试
    atomicio.write_json_atomic(PITS_FILE, data, indent=1)
    print("已写入 pits.json：赛道 %s → entry %.0f 米（gate 保留 %s）"
          % (tid, enter, gate))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
