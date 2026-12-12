# -*- coding: utf-8 -*-
"""赛道轮廓：从遥测里自动找出每个弯和每段直道（不靠手写表）。

为什么要它
----------
"52–82% 全油门"这种话对开车的人没用。要能说"T4 出弯到 T5 那段"。
每条赛道的弯位不一样，所以必须**从数据里认**，不能写死。

做法（一条 raw 就够）
  1. 取一圈的 (lapDistance, speed, throttle) 序列
  2. 速度局部低谷 + 低于峰值 75% → 记为一个弯（含入弯/出弯边界）
  3. 两个弯之间、油门 >90% 且持续 >1.5 s → 记为一段直道
  4. 多圈平均后写成 tracks/<trackId>.json

用法
    python trackmap.py --raw raw/xxx.bin            # 生成 tracks/<id>.json
    python trackmap.py --raw raw/xxx.bin --show      # 只看不写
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
OUT_DIR = os.path.join(HERE, "tracks")
PLAYER = 4


def lap_length(path, scan=300000):
    """一圈长度 = lapDistance 的最大值（跨线会归零，取全文件最大值即可）。"""
    best, n = 0.0, 0
    with open(path, "rb") as fh:
        while n < scan:
            h = fh.read(10)
            if len(h) < 10:
                break
            _t, ln = HDR.unpack(h)
            d = fh.read(ln)
            n += 1
            if len(d) < ln or len(d) < 7 or d[6] != 2:
                continue
            ld = pk.parse_lap_data(d, PLAYER)
            if ld and ld.get("lapDistanceM"):
                best = max(best, ld["lapDistanceM"])
    return best or 6200.0


def profile(path, total):
    """按 5 m 一格，累积多圈的速度/油门样本（距离取最近一次包 2 的值）。"""
    grid = {}
    last_d = 0.0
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
                if ld and ld.get("lapDistanceM") is not None:
                    last_d = ld["lapDistanceM"]
            elif pid == 6:
                tel = pk.parse_car_telemetry(d, PLAYER)
                if not tel:
                    continue
                b = int((last_d % total) // 5)
                s = grid.setdefault(b, {"spd": [], "thr": []})
                s["spd"].append(tel.get("speedKph") or 0)
                s["thr"].append(tel.get("throttle") or 0)
    return grid


def detect(grid, total):
    n = int(total // 5) + 1
    spd, thr = [0.0] * n, [0.0] * n
    for b, s in grid.items():
        if b < n and s["spd"]:
            spd[b] = sorted(s["spd"])[len(s["spd"]) // 2]
            thr[b] = sum(s["thr"]) / len(s["thr"])
    peak = max(spd) or 1.0
    # 弯：速度 < 75% 峰值
    is_corner = [x < peak * 0.75 for x in spd]
    zones, i = [], 0
    while i < n:
        if is_corner[i]:
            j = i
            while j + 1 < n and is_corner[j + 1]:
                j += 1
            if (j - i) >= 8:                     # 至少 40 m 才算弯
                seg = spd[i:j + 1]
                apex = i + seg.index(min(seg))
                zones.append({"type": "corner", "i0": i, "i1": j,
                              "minSpeed": round(min(seg), 1),
                              "pct0": round(i * 5.0 / total * 100, 1),
                              "pct1": round(j * 5.0 / total * 100, 1),
                              "apexPct": round(apex * 5.0 / total * 100, 1)})
            i = j + 1
        else:
            i += 1
    # 直道：弯与弯之间，油门 >0.9 的点够多
    straights, prev_end = [], 0
    for z in zones + [{"type": "end", "i0": n, "i1": n}]:
        gap0, gap1 = prev_end, z["i0"]
        if gap1 - gap0 >= 20:                    # 至少 100 m
            sub = thr[gap0:gap1]
            hot = sum(1 for x in sub if x >= 0.9) / float(len(sub))
            if hot >= 0.5:
                straights.append({"type": "straight", "i0": gap0, "i1": gap1,
                                  "pct0": round(gap0 * 5.0 / total * 100, 1),
                                  "pct1": round(gap1 * 5.0 / total * 100, 1),
                                  "fullThrottleFrac": round(hot, 2)})
        if z["type"] == "corner":
            prev_end = z["i1"] + 1
    # 编号：弯按顺序 T1..Tn；直道用"T{a} 出弯 → T{b} 入弯"
    corners = [z for z in zones]
    for k, z in enumerate(corners, 1):
        z["name"] = "T%d" % k
    for s in straights:
        a = max([z for z in corners if z["i1"] <= s["i0"]], key=lambda z: z["i1"],
                default=None)
        b = min([z for z in corners if z["i0"] >= s["i1"]], key=lambda z: z["i0"],
                default=None)
        s["name"] = ("%s 出弯 → %s 入弯" % (a["name"] if a else "起点",
                                            b["name"] if b else "终点"))
    return corners, straights


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", required=True)
    ap.add_argument("--track", type=int, help="赛道 id（不给就写 unknown）")
    ap.add_argument("--show", action="store_true")
    args = ap.parse_args()

    total = lap_length(args.raw)
    grid = profile(args.raw, total)
    corners, straights = detect(grid, total)
    print("一圈 %.0f m｜弯 %d 个｜直道 %d 段" % (total, len(corners), len(straights)))
    for z in corners:
        print("  %-4s %.1f–%.1f%% 最低速 %.0f km/h" % (z["name"], z["pct0"], z["pct1"],
                                                      z["minSpeed"]))
    for s in straights:
        print("  直道 %-22s %.1f–%.1f%%（油门占比 %.0f%%）" % (
            s["name"], s["pct0"], s["pct1"], s["fullThrottleFrac"] * 100))
    if args.show:
        return 0
    os.makedirs(OUT_DIR, exist_ok=True)
    out = os.path.join(OUT_DIR, "track_%s.json" % (args.track or "unknown"))
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"trackId": args.track, "lengthM": round(total, 1),
                   "corners": corners, "straights": straights}, f,
                  ensure_ascii=False, indent=1)
    print("已写 %s" % out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
