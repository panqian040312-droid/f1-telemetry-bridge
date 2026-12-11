# -*- coding: utf-8 -*-
"""
逐帧跑法分析：锁死、跑出赛道、逐圈速度对比

数据来源是桥用 --record 录下来的 JSONL（60Hz）。每帧有：
    赛道位置(dist)、车速、油门、刹车、挡位、四轮轮速/滑移率/滑移角、四轮地面类型
因为记了赛道位置，所以每一次锁死都能定位到具体的弯。

用法：
    python drive.py                      自动找 trace/ 下最新的文件
    python drive.py trace/xxx.jsonl      指定文件
    python drive.py --lock 0.78          调锁死判据（默认轮速 < 车速的 78%）
    python drive.py --list               列出所有录制文件
"""

import argparse
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TRACE_DIR = os.path.join(HERE, "trace")

WHEELS = ["左后", "右后", "左前", "右前"]          # 游戏里的固定顺序

# 地面类型（EA 官方规格枚举）
SURFACE = {0: "柏油", 1: "路肩", 2: "水泥", 3: "岩石", 4: "砂石",
           5: "泥", 6: "沙", 7: "草", 8: "水", 9: "石板", 10: "金属", 11: "条纹"}
OFFROAD = {4, 5, 6, 7, 8}                          # 这几个算真出赛道

DEFAULTS = {
    "brake_min": 0.40,      # 刹车小于这个值不算锁死（滑行时轮速本来就低）
    "lock_ratio": 0.78,     # 某轮轮速 < 车速的 78% 才算“明显慢”
    "lock_slip": -0.15,     # 滑移率要同时是明显负数才算锁死，避免误判
    "min_speed": 15,        # 车速低于这个（km/h）不判，避免起步/停车误报
    "spin_ratio": 1.15,     # 轮速 > 车速的 1.15 倍 = 打滑（后轮空转）
    "spin_ratio_max": 2.00,  # 超过这个倍数不是打滑，是车快停了/轮子离地，别当证据
    "spin_min_speed": 40,    # 判打滑的最低车速（km/h）。太低会出假阳性
    "spin_brake_max": 0.25,  # 刹车大于这个值就不算打滑（刹车时轮速本来就该低）
    "gap": 6,               # 相隔几帧以内算同一次事件
}


def fmt_t(sec):
    return "%d:%05.2f" % (int(sec) // 60, sec % 60)


def drop_rewound(frames):
    """丢掉倒带（Flashback）之前的帧。

    用了倒带，游戏会把会话时间往回拨，之前那一次尝试就被放弃了 ——
    那一撞、那一停、那一堆打滑，全都不算数。不倒掉的话，
    分析结果会混进"已经不存在的历史"，同一段赛道还会出现两次互相打架的数据。

    做法：按圈切成段，段内找最后一次时间倒退，只保留倒退点之后的部分。
    """
    segs, cur_lap, cur = [], object(), []
    for f in frames:
        if f.get("lap") != cur_lap:
            if cur:
                segs.append(cur)
            cur_lap, cur = f.get("lap"), []
        cur.append(f)
    if cur:
        segs.append(cur)

    out = []
    for seg in segs:
        cut = 0
        for i in range(1, len(seg)):
            t0, t1 = seg[i - 1].get("t"), seg[i].get("t")
            if t0 is not None and t1 is not None and t1 < t0 - 0.05:
                cut = i
        out.extend(seg[cut:])
    return out


def load(path):
    frames = []
    with open(path, encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if ln:
                try:
                    frames.append(json.loads(ln))
                except Exception:
                    pass
    raw = len(frames)
    frames = drop_rewound(frames)
    if len(frames) != raw:
        print("  （检测到倒带，丢掉了 %d 帧倒带前的数据）" % (raw - len(frames)))
    return frames


def merge_events(frames, hit, gap=6):
    """按帧序号合并，隔得近的算一次"""
    out, cur, last_i = [], None, None
    for i, f in enumerate(frames):
        if hit(f):
            if cur is not None and last_i is not None and i - last_i <= gap:
                cur["idx"].append(i)
            else:
                if cur:
                    out.append(cur)
                cur = {"idx": [i]}
            last_i = i
    if cur:
        out.append(cur)
    return out


def event_info(frames, ev):
    fs = [frames[i] for i in ev["idx"]]
    d0, d1 = min(f["dist"] or 0 for f in fs), max(f["dist"] or 0 for f in fs)
    return {
        "lap": fs[0].get("lap"),
        "dist0": d0, "dist1": d1,
        "sec0": fs[0]["t"], "sec1": fs[-1]["t"],
        "n": len(fs),
        "frames": fs,
    }


# ---------------------------------------------------------------- 检 测
def locking_wheels(f, cfg):
    """这一帧有没有轮子锁死。返回 [(轮子, 轮速/车速, 滑移率), ...]"""
    if (f.get("brk") or 0) < cfg["brake_min"]:
        return []
    # 单位写明（改进表 P2-3）：阈值 min_speed 是 km/h，而轮速比要用 m/s。
    # 以前写成 `spd = kmh/3.6` 紧跟着 `spd*3.6 < 阈值` —— 同一个变量两套单位，
    # 今天算得对，但谁日后补一句 `if spd < cfg["min_speed"]` 就静默错 3.6 倍。
    spd_kmh = f.get("spd") or 0
    if spd_kmh < cfg["min_speed"]:
        return []
    spd = spd_kmh / 3.6                             # 往下算轮速比要用 m/s
    ws, sr = f.get("ws") or [0] * 4, f.get("sr") or [0] * 4
    bad = []
    for i in range(4):
        if not ws[i] or ws[i] <= 0:
            continue
        ratio = ws[i] / spd if spd > 0 else 1.0
        if ratio < cfg["lock_ratio"] and sr[i] < cfg["lock_slip"]:
            bad.append((WHEELS[i], ratio, sr[i]))
    return bad


def offroad_surfaces(f):
    surf = f.get("surf") or [0] * 4
    return [(WHEELS[i], s) for i, s in enumerate(surf) if s in OFFROAD]


def spinning_wheels(f, cfg):
    """驱动轮打滑：没在刹车、轮子转得比车速快很多。

    这和锁死是**相反**的方向，很多人（包括我第一版）只查"轮速比车速低"，
    就会漏掉出弯打滑 —— 而打滑同样有很明显的轮胎尖叫。

    两个上限保护：
      - 车速要够高（spin_min_speed）：车快停下时比值会虚高
      - 比值不能太离谱（spin_ratio_max>2）：轮子离地/打转时会飙到几倍，不是油门问题
    """
    if (f.get("brk") or 0) > cfg["spin_brake_max"]:
        return []
    spd_kmh = f.get("spd") or 0
    if spd_kmh < cfg["spin_min_speed"]:              # 阈值是 km/h，直接比
        return []
    spd = spd_kmh / 3.6                              # 往下算轮速比要用 m/s
    ws = f.get("ws") or [0] * 4
    out = []
    # 只看后轮（0=左后 1=右后）：F1 是后驱，只有后轮会被油门打转。
    # 前轮出现"转得比车快"只可能是车身横着滑/数据抖动，不算油门打滑。
    for i in (0, 1):
        if ws[i] <= 0:
            continue
        r = ws[i] / spd
        if cfg["spin_ratio"] < r <= cfg["spin_ratio_max"]:
            out.append((WHEELS[i], r))
    return out


# ---------------------------------------------------------------- 报 告
def report(path, frames, cfg):
    if not frames:
        print("文件是空的：", path)
        return 1

    laps = sorted({f["lap"] for f in frames if f.get("lap")})
    print("=" * 74)
    print("  逐帧跑法分析")
    print("=" * 74)
    print("  文件      %s" % os.path.basename(path))
    print("  帧数      %d（约 %.1f 秒，60Hz）" % (len(frames), len(frames) / 60.0))
    print("  圈数      %s" % (laps or "—"))
    print("  赛道位置  %.0f ~ %.0f 米"
          % (min(f.get("dist") or 0 for f in frames), max(f.get("dist") or 0 for f in frames)))

    # ---- 锁死 ----
    lock_events = merge_events(frames, lambda f: bool(locking_wheels(f, cfg)), cfg["gap"])
    print("\n【一】锁死（刹车踩着、某个轮明显转得比车速慢）\n")
    if not lock_events:
        print("  没有检测到锁死。")
    else:
        print("  共 %d 次\n" % len(lock_events))
        print("  %-4s %-9s %-15s %-6s %-22s %s"
              % ("圈", "时间", "赛道位置", "帧数", "锁死的轮", "最严重"))
        print("  " + "-" * 70)
        for ev in lock_events:
            info = event_info(frames, ev)
            wheels, worst = [], None
            for f in info["frames"]:
                for name, ratio, slip in locking_wheels(f, cfg):
                    if name not in wheels:
                        wheels.append(name)
                    if worst is None or ratio < worst[1]:
                        worst = (name, ratio, slip)
            print("  %-4s %-9s %5.0f ~ %-6.0f  %-6d %-22s %s 轮速只有车速的 %.0f%%，滑移率 %.2f"
                  % (info["lap"], fmt_t(info["sec0"]), info["dist0"], info["dist1"],
                     info["n"], "、".join(wheels),
                     worst[0], worst[1] * 100, worst[2]))

    # ---- 驱动轮打滑 ----
    spin_events = merge_events(frames, lambda f: bool(spinning_wheels(f, cfg)), cfg["gap"])
    print("\n【二】驱动轮打滑（出弯油门过大，轮子空转）\n")
    if not spin_events:
        print("  没有检测到打滑。")
    else:
        print("  共 %d 处\n" % len(spin_events))
        print("  %-4s %-9s %-15s %-6s %-16s %s"
              % ("圈", "时间", "赛道位置", "帧数", "哪个轮", "最严重"))
        print("  " + "-" * 70)
        for ev in spin_events:
            info = event_info(frames, ev)
            wheels, worst = [], None
            for f in info["frames"]:
                for name, ratio in spinning_wheels(f, cfg):
                    if name not in wheels:
                        wheels.append(name)
                    if worst is None or ratio > worst[1]:
                        worst = (name, ratio)
            print("  %-4s %-9s %5.0f ~ %-6.0f  %-6d %-16s %s 转到车速的 %.0f%%"
                  % (info["lap"], fmt_t(info["sec0"]), info["dist0"], info["dist1"],
                     info["n"], "、".join(wheels), worst[0], worst[1] * 100))

    # ---- 出赛道 ----
    off_events = merge_events(frames, lambda f: bool(offroad_surfaces(f)), cfg["gap"])
    print("\n【三】跑出赛道（轮子压到草地/砂石/泥/沙/水）\n")
    if not off_events:
        print("  没有检测到跑出赛道。")
    else:
        print("  共 %d 次\n" % len(off_events))
        print("  %-4s %-9s %-15s %-6s %s" % ("圈", "时间", "赛道位置", "帧数", "哪个轮压到什么"))
        print("  " + "-" * 62)
        for ev in off_events:
            info = event_info(frames, ev)
            detail = []
            for f in info["frames"]:
                for name, s in offroad_surfaces(f):
                    t = "%s-%s" % (name, SURFACE.get(s, str(s)))
                    if t not in detail:
                        detail.append(t)
            print("  %-4s %-9s %5.0f ~ %-6.0f  %-6d %s"
                  % (info["lap"], fmt_t(info["sec0"]), info["dist0"], info["dist1"],
                     info["n"], "、".join(detail)))

    # ---- 逐圈速度对比 ----
    if len(laps) >= 2:
        print("\n【四】逐圈速度对比（同一位置谁更快）\n")
        bins = {}
        for f in frames:
            if f.get("lap") is None or f.get("dist") is None or not f.get("spd"):
                continue
            b = int(f["dist"] // 25) * 25
            bins.setdefault(b, {}).setdefault(f["lap"], []).append(f["spd"])
        rows = []
        for b in sorted(bins):
            per = {lap: max(v) for lap, v in bins[b].items()}
            if len(per) >= 2:
                rows.append((b, per))
        if rows:
            print("  %-8s %s" % ("位置", "  ".join("第%s圈" % l for l in laps)))
            print("  " + "-" * (8 + 9 * len(laps)))
            for b, per in rows[:40]:
                print("  %-8s %s" % ("%dm" % b,
                                     "  ".join("%7.0f" % per[l] if l in per else "      -"
                                               for l in laps)))
            print("\n  （数值是该位置的最大车速 km/h。差得最多的位置就是最该练的地方）")
        else:
            print("  圈数或位置不够做对比。")
    else:
        print("\n【四】逐圈速度对比：只有 1 圈，先跳过（跑两圈以上才能对比）")

    # ---- 概览 ----
    print("\n" + "=" * 74)
    print("  判据说明")
    print("=" * 74)
    print("""
  ● 锁死：刹车 > %.2f、车速 > %d km/h、某个轮轮速 < 车速的 %.0f%%，且滑移率 < %.2f。
    三个条件同时满足才算，避免把过弯的内侧轮和滑行误判成锁死。
  ● 打滑：刹车 < %.2f、车速 > %d km/h、某个轮轮速 > 车速的 %.0f%%。
    这是和锁死相反的方向（轮子转太快），出弯油门过大时后轮空转，
    听起来同样是轮胎尖叫，但轮速不会低于车速，所以不会被判成锁死。
  ● 出赛道：某个轮的地面类型是 4 砂石 / 5 泥 / 6 沙 / 7 草 / 8 水。
    压路肩（1）和水泥（2）属正常，不算。
  ● 赛道位置用 lapDistance（米）定位，所以"第 340 米"对应的就是那个弯。
  ● 事件合并：相隔 %d 帧（0.1 秒）以内的算同一次。
""" % (cfg["brake_min"], cfg["min_speed"], cfg["lock_ratio"] * 100,
            cfg["lock_slip"], cfg["spin_brake_max"], cfg["min_speed"],
            cfg["spin_ratio"] * 100, cfg["gap"]))
    return 0


def main():
    ap = argparse.ArgumentParser(description="逐帧跑法分析：锁死 / 出赛道 / 逐圈对比")
    ap.add_argument("file", nargs="?", help="trace 文件（不给就找最新的）")
    ap.add_argument("--list", action="store_true", help="列出所有录制文件")
    ap.add_argument("--brake-min", type=float, help="判锁死的最低刹车（默认 0.40）")
    ap.add_argument("--lock", type=float, help="轮速/车速 低于这个算锁死（默认 0.78）")
    ap.add_argument("--slip", type=float, help="滑移率低于这个算锁死（默认 -0.15）")
    args = ap.parse_args()

    files = sorted(glob.glob(os.path.join(TRACE_DIR, "*.jsonl")), key=os.path.getmtime)
    if args.list:
        if not files:
            print("还没有录制文件。启动桥时加 --record 就会录。")
            return 0
        for p in files:
            n = sum(1 for _ in open(p, encoding="utf-8"))
            print("  %s   %d 帧   %s" % (os.path.basename(p), n,
                                         __import__("time").strftime(
                                             "%Y-%m-%d %H:%M", __import__("time").localtime(
                                                 os.path.getmtime(p)))))
        return 0

    path = args.file or (files[-1] if files else None)
    if not path:
        print("找不到录制文件。")
        print("先这样启动桥：python bridge.py --record   （或者双击 start-bridge.cmd，现在默认就带录制）")
        return 1
    if not os.path.exists(path):
        print("文件不存在：", path)
        return 1

    cfg = dict(DEFAULTS)
    for k, v in (("brake_min", args.brake_min), ("lock_ratio", args.lock),
                 ("lock_slip", args.slip)):
        if v is not None:
            cfg[k] = v
    return report(path, load(path), cfg)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已中断。")
        sys.exit(1)
