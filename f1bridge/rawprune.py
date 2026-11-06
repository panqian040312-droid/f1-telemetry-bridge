# -*- coding: utf-8 -*-
"""原始包存档的清理：按「最近 N 场 + M 天」给出可删清单。

    python rawprune.py               只看清单，**不动任何文件**
    python rawprune.py --apply       真正移走（移到 raw/_trash/，不是直接删）

为什么默认不动手：
    这份 raw 是唯一能回答「当时游戏到底发了什么」的底账。删掉就永远没有第二次。
    所以这里只做两件事：算清楚哪些该删、以及把删除做得可撤销（进 _trash 而不是消失）。
    真觉得占地方，过几天自己把 _trash 清掉。

规则（改进表 P2-8 的建议值，未经实测，可以按需调）：
    留最近 KEEP_SESSIONS 场，而且每场至少留 KEEP_DAYS 天；
    再老的进候选。同一场 = 文件名时间戳相差不到 90 分钟的相邻文件。

删之前请自己确认这三件事（脚本判断不了）：
    ① 这一场的 trace 还在（trace/trace_<同一时间戳>.jsonl）
    ② 这一场已经进过 garage.db（有对应 session）
    ③ 需要看的东西已经导出/复盘过
"""
import argparse
import os
import shutil
import time

HERE = os.path.dirname(os.path.abspath(__file__))
KEEP_SESSIONS = 3
KEEP_DAYS = 30
SESSION_GAP_S = 90 * 60      # 相邻文件时间差超过 90 分钟就算另一场


def _stamp_from_name(name):
    """raw_20261025_151531_12345_00.bin -> (时间戳, 序号)。取不到就返回 None。"""
    stem = name[:-4] if name.lower().endswith(".bin") else name
    parts = stem.split("_")
    if len(parts) < 3 or parts[0] != "raw":
        return None
    try:
        return time.mktime(time.strptime(parts[1] + parts[2], "%Y%m%d%H%M%S"))
    except ValueError:
        return None


def group_sessions(items):
    """items: [(时间戳, 路径)]，按时间排序后按间隔切场。返回 [[路径...], ...]"""
    items = sorted(items)
    groups = []
    for ts, path in items:
        if groups and ts - groups[-1][0] <= SESSION_GAP_S:
            groups[-1][1].append(path)
            groups[-1][0] = ts
        else:
            groups.append([ts, [path]])
    return [g[1] for g in groups]


def main():
    ap = argparse.ArgumentParser(description="原始包存档的清理清单")
    ap.add_argument("--dir", default=os.path.join(HERE, "raw"))
    ap.add_argument("--keep-sessions", type=int, default=KEEP_SESSIONS)
    ap.add_argument("--keep-days", type=int, default=KEEP_DAYS)
    ap.add_argument("--apply", action="store_true", help="真的移走（进 raw/_trash/）")
    args = ap.parse_args()

    if not os.path.isdir(args.dir):
        print("没有这个目录：%s" % args.dir)
        return 1

    items = []
    total = 0
    for name in os.listdir(args.dir):
        if not name.lower().endswith(".bin"):
            continue
        p = os.path.join(args.dir, name)
        ts = _stamp_from_name(name)
        if ts is None:
            ts = os.path.getmtime(p)
        items.append((ts, p))
        total += os.path.getsize(p)

    if not items:
        print("%s 里没有 raw_*.bin" % args.dir)
        return 0

    groups = group_sessions(items)
    cutoff = time.time() - args.keep_days * 86400
    keep = groups[-args.keep_sessions:] if args.keep_sessions > 0 else []
    keep_set = {p for g in keep for p in g}

    doomed = []
    for g in groups:
        if any(p in keep_set for p in g):
            continue
        # 整场都比 cutoff 老才动；只要还有新鲜文件就整场留着
        if all(ts < cutoff for ts, p in [x for x in items if x[1] in set(g)]):
            doomed.extend(g)

    print("目录：%s" % args.dir)
    print("共 %d 个文件，%.1f GB，切成 %d 场" % (len(items), total / 2 ** 30, len(groups)))
    empties = [p for _ts, p in items if os.path.getsize(p) == 0]
    if empties:
        print("")
        print("其中 %d 个是 0 字节空文件 —— 老代码一启动就建文件留下的，删了不影响任何数据："
              % len(empties))
        for p in empties[:6]:
            print("    %s" % os.path.basename(p))
        if len(empties) > 6:
            print("    …还有 %d 个" % (len(empties) - 6))
    print("")
    print("保留：最近 %d 场 + %d 天" % (args.keep_sessions, args.keep_days))
    print("")

    if not doomed:
        print("没有可清理的文件。")
        return 0

    freed = 0
    print("建议清理（%d 个）：" % len(doomed))
    for p in sorted(doomed):
        sz = os.path.getsize(p)
        freed += sz
        print("  %8.1f MB  %s" % (sz / 1048576.0, os.path.basename(p)))
    print("")
    print("合计可释放 %.2f GB" % (freed / 2 ** 30))
    print("")
    print("删之前先确认（脚本判断不了）：")
    print("  ① 这些场的 trace 还在")
    print("  ② 已经进过 garage.db")
    print("  ③ 需要的东西已经导出 / 复盘过")
    print("")

    if not args.apply:
        print("现在什么都没删。要真的移走，加 --apply（会移到 %s）"
              % os.path.join(args.dir, "_trash"))
        return 0

    trash = os.path.join(args.dir, "_trash")
    os.makedirs(trash, exist_ok=True)
    moved = 0
    for p in doomed:
        try:
            shutil.move(p, os.path.join(trash, os.path.basename(p)))
            moved += 1
        except OSError as exc:
            print("  移不动 %s：%s" % (os.path.basename(p), exc))
    print("已移走 %d 个到 %s（没删，随时可以搬回来）" % (moved, trash))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
