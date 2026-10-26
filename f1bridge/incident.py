# -*- coding: utf-8 -*-
"""
异常行为分析：把撞车、冲出去、异常停车这些事件单独拎出来看

和 drive.py 的分工：
    drive.py   只看"有效的跑法"，倒带之前的尝试会被丢掉
    incident.py 专门看"被丢掉的那些"——它们往往才是真正值得分析的东西

为什么要单独做：
    用了倒带，游戏会把时间往回拨，那一次尝试就不算数了。但它不是"垃圾数据"，
    它是一次真实发生过的失误。把它当噪声扔掉，就永远不知道为什么失误。

用法：
    python incident.py                 用最新的录制
    python incident.py trace/xxx.jsonl
    python incident.py --clean-lap 4   指定拿哪一圈当"正常对照"（默认自动挑最快完整圈）
"""

import argparse
import glob
import json
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WHEELS = ["左后", "右后", "左前", "右前"]


def load(path):
    out = []
    with open(path, encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if ln:
                try:
                    out.append(json.loads(ln))
                except Exception:
                    pass
    return out


def split_by_rewind(frames):
    """按倒带切成若干次"尝试"：每次倒带之前的那段，就是一次被放弃的尝试"""
    seg, start = [], 0
    for i in range(1, len(frames)):
        t0, t1 = frames[i - 1].get("t"), frames[i].get("t")
        if t0 is not None and t1 is not None and t1 < t0 - 0.05:
            seg.append((start, i, frames[i]))       # (起, 止, 倒带后的第一帧)
            start = i
    seg.append((start, len(frames), None))
    return seg


def clean_laps(frames):
    """完整的圈：帧数接近 60×圈速，且距离覆盖 0~赛道长"""
    by = {}
    for f in frames:
        lap = f.get("lap")
        if lap is None:
            continue
        by.setdefault(lap, []).append(f)
    out = {}
    for lap, g in by.items():
        ds = [f["dist"] for f in g if f.get("dist") is not None]
        if len(g) > 3000 and ds and min(ds) < 60 and max(ds) > 4100:
            out[lap] = sorted(g, key=lambda x: x["dist"])
    return out


def analyse_attempt(frames, a, b, reboot):
    """分析一次出错尝试：找到停住/大幅掉速的地方，把它前后的操作列出来"""
    seg = frames[a:b]
    seg = [f for f in seg if (f.get("dist") or -1) >= 0 and f.get("spd") is not None]
    if len(seg) < 120:
        return None
    # 找速度最低点
    lo = min(seg, key=lambda f: f["spd"])
    if lo["spd"] > 40:
        return None                     # 没停下来，不算异常
    # 从最低点往前找刹车段
    pre = [f for f in seg if f["dist"] <= lo["dist"]]
    # 只取「紧挨着停车点」的那一次刹车，不要把前面直道上的刹车也算进来
    i = len(pre) - 1
    while i >= 0 and (pre[i].get("brk") or 0) <= 0.05:
        i -= 1
    j = i
    while j >= 0 and (pre[j].get("brk") or 0) > 0.05:
        j -= 1
    event = pre[j + 1:i + 1]
    bstart = event[0] if event else None
    bend = event[-1] if event else None
    peak = max((f.get("brk") or 0) for f in event) if event else 0
    # 进入速度取「踩刹车那一刻」的速度，不是整段最高速
    entry = bstart if bstart else max(seg, key=lambda f: f["spd"])
    # 刹车过程中用过的最低挡（降挡过多的信号）
    gear_min = min((f.get("gear") for f in event if f.get("gear")), default=None)
    # 松刹之后到最低点之间的速度损失
    after = [f for f in seg if (bend["dist"] if bend else lo["dist"]) <= f["dist"] <= lo["dist"]]
    coast_drop = (after[0]["spd"] - after[-1]["spd"]) if after else 0
    # 挡位变化
    gears = [f.get("gear") for f in seg if f.get("gear") is not None]
    steer = [f.get("steer") or 0 for f in seg]
    slip = [max(abs(x) for x in (f.get("sr") or [0])) for f in seg]
    return {
        "lap": lo.get("lap"),
        "t": lo.get("t"),
        "dist_lo": lo["dist"],
        "spd_lo": lo["spd"],
        "entry_spd": entry["spd"],
        "entry_dist": entry["dist"],
        "brake_start": bstart["dist"] if bstart else None,
        "brake_end": bend["dist"] if bend else None,
        "brake_peak": peak,
        "coast_drop": coast_drop,
        "gear_at_low": lo.get("gear"),
        "gears": sorted({g for g in gears if g}),
        "steer_range": (min(steer), max(steer)),
        "slip_peak": max(slip) if slip else 0,
        "reboot_after": reboot is not None,
        "reboot_dist": reboot.get("dist") if reboot else None,
    }


def describe(ev, ref):
    """把一次异常和正常跑法对比，指出差别最大的那几项"""
    lines = []
    lines.append("  圈 %s ｜ 会话时间 %s ｜ 停住位置 %.0f 米 ｜ 最低速度 %.0f km/h"
                 % (ev["lap"], ("%.1f 秒" % ev["t"]) if ev["t"] is not None else "?",
                    ev["dist_lo"], ev["spd_lo"]))
    lines.append("  进入速度 %.0f km/h（第 %.0f 米）→ 峰值刹车 %.2f → 松刹后仍掉速 %.0f km/h"
                 % (ev["entry_spd"], ev["entry_dist"], ev["brake_peak"], ev["coast_drop"]))
    lines.append("  用到的挡位 %s（停住时在 %s 挡）｜ 方向摆幅 %.2f → %.2f ｜ 最大滑移率 %.2f"
                 % ("/".join(str(g) for g in ev["gears"]), ev["gear_at_low"],
                    ev["steer_range"][0], ev["steer_range"][1], ev["slip_peak"]))
    if ref:
        lines.append("  对照（第 %s 圈同一段）：挡位 %s，松刹后速度变化 %+.0f km/h，滑移率最大 %.2f"
                     % (ref["lap"], "/".join(str(g) for g in ref["gears"]),
                        ref["coast_drop"], ref["slip_peak"]))
        if ev["gear_at_low"] and ref["gears"] and ev["gear_at_low"] < min(ref["gears"]):
            lines.append("  ▲ 差别：这里比正常跑法低了 %d 个挡（%s 挡 vs %s 挡）"
                         % (min(ref["gears"]) - ev["gear_at_low"],
                            ev["gear_at_low"], min(ref["gears"])))
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="异常行为分析：撞车 / 冲出去 / 异常停车")
    ap.add_argument("file", nargs="?", help="录制文件（不给就用最新的）")
    ap.add_argument("--clean-lap", type=int, help="用哪一圈当正常对照")
    args = ap.parse_args()

    path = args.file
    if not path:
        cand = sorted(glob.glob(os.path.join(HERE, "trace", "*.jsonl")), key=os.path.getmtime)
        if not cand:
            print("找不到录制文件"); return 1
        path = cand[-1]
    frames = load(path)
    print("=" * 74)
    print("  异常行为分析")
    print("=" * 74)
    print("  文件 %s（%d 帧）" % (os.path.basename(path), len(frames)))

    segs = split_by_rewind(frames)
    print("  尝试次数 %d（其中 %d 次用了倒带）" % (len(segs), len(segs) - 1))

    laps = clean_laps(frames)
    ref_lap = args.clean_lap or (max(laps, key=lambda k: len(laps[k])) if laps else None)

    found = 0
    for a, b, reboot in segs[:-1]:
        ev = analyse_attempt(frames, a, b, reboot)
        if not ev:
            continue
        found += 1
        ref = None
        if ref_lap in laps:
            g = laps[ref_lap]
            w = [f for f in g if ev["dist_lo"] - 400 <= f["dist"] <= ev["dist_lo"] + 100]
            if w:
                ge = [f.get("gear") for f in w if f.get("gear")]
                sl = [max(abs(x) for x in (f.get("sr") or [0])) for f in w]
                # 正常圈同段的速度变化（取松刹后 60 米）
                nz = [f for f in w if (f.get("brk") or 0) > 0.05]
                if nz:
                    z = nz[-1]
                    after = [f for f in w if z["dist"] <= f["dist"] <= z["dist"] + 60]
                    cd = (after[0]["spd"] - after[-1]["spd"]) if len(after) > 1 else 0
                else:
                    cd = 0
                ref = {"lap": ref_lap, "gears": sorted({g for g in ge if g}),
                       "coast_drop": cd, "slip_peak": max(sl) if sl else 0}
        print("\n  ── 异常 %d ──" % found)
        print(describe(ev, ref))

    if not found:
        print("\n  没有发现异常停车事件。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已中断。")
        sys.exit(1)
