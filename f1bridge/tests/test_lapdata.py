# -*- coding: utf-8 -*-
"""统一取数适配层 `lapdata.load_laps` 的回归测试（无 pytest，直接 python 跑）。

    python tests\test_lapdata.py             # 全部
    python tests\test_lapdata.py --no-raw    # 只测库路径（快）

覆盖：
  A. normalize_compound：库里两套写法（C2/C3/C5 与 软/中/硬）必须分清，
     视觉名一律 compoundId=None（不许推 C 号）。
  B. 库取数：圈数与库内 valid 圈一致（不写死数字 —— 桥在跑，库每天在长）、
     契约字段齐全、track 筛选、胎龄 0 合法、圈尾油量口径；
     并且**只读**打开（不改 mtime、不做 schema 迁移）。
  C. raw 现算：巴西片段能读出圈、配方=C3 且颜色=黄、圈首/圈尾油量都在。

退出码 0 = 全通过。
"""
import os
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import lapdata

SNAPSHOT = lapdata.find_snapshot_db()
COPY = os.path.join(ROOT, "_t.db")
RAW_BR = lapdata.find_raw("raw_20261025_151531_00.bin")
RAW_LIMIT = 150000          # 只读前 15 万包（约 3 圈），够验证字段、又不用等一分钟
CONTRACT = ("session", "sessionUID", "lap", "lapTimeMs", "compoundId",
            "compoundName", "visualId", "visualColor", "tyreAgeLaps", "fuelKg",
            "pitStatus", "invalid", "wearRL", "wearRR", "wearFL", "wearFR",
            "trackId")


class Checker(object):
    def __init__(self):
        self.ok = self.bad = self.skip = 0

    def check(self, name, cond, detail=""):
        if cond:
            self.ok += 1
            print("  ✓ %s" % name)
        else:
            self.bad += 1
            print("  ✗ %s  %s" % (name, detail))

    def skipped(self, name, why=""):
        self.skip += 1
        print("  · 跳过 %s  %s" % (name, why))

    def report(self):
        print("\n结果：%d 通过，%d 失败，%d 跳过" % (self.ok, self.bad, self.skip))
        return 0 if self.bad == 0 else 1


# ---------------------------------------------------------------- A
def test_normalize(c):
    print("[A] normalize_compound")
    cases = [
        (18, (18, "C3", None, False)),
        ("18", (18, "C3", None, False)),        # 库里是 TEXT
        ("C3", (18, "C3", None, False)),
        ("C2", (19, "C2", None, False)),
        ("C5", (16, "C5", None, False)),
        ("半雨胎", (7, "半雨胎", None, False)),
        (8, (8, "全雨胎", None, False)),
        ("软", (None, None, "红", True)),
        ("中", (None, None, "黄", True)),
        ("硬", (None, None, "白", True)),
        (None, (None, None, None, True)),
        ("", (None, None, None, True)),
        ("C9", (None, None, None, True)),
        ("未知硬胎", (None, None, None, True)),
    ]
    for raw, want in cases:
        got = lapdata.normalize_compound(raw)
        c.check("normalize(%r) -> %r" % (raw, want), got == want, "得到 %r" % (got,))
    c.check("四个返回值长度固定", len(lapdata.normalize_compound("硬")) == 4)
    c.check("视觉名一律 compoundUnknown=True",
            all(lapdata.normalize_compound(x)[3] is True for x in ("软", "中", "硬")))


# ---------------------------------------------------------------- B
def test_db(c):
    print("\n[B] 快照库取数")
    if not os.path.exists(SNAPSHOT):
        c.skipped("库路径", "快照不存在：%s" % SNAPSHOT)
        return
    before = (os.path.getmtime(SNAPSHOT), os.path.getsize(SNAPSHOT))
    laps = lapdata.load_laps(db_path=SNAPSHOT)
    after = (os.path.getmtime(SNAPSHOT), os.path.getsize(SNAPSHOT))
    c.check("只读取数不改库（mtime/大小不变）", before == after,
            "%r -> %r" % (before, after))
    # 2026-12-13：原来写死 153 圈（G0 快照），桥一录新场次就红 → 改成与库内 valid 圈比
    import sqlite3
    con = sqlite3.connect("file:%s?mode=ro" % SNAPSHOT.replace("\\", "/"), uri=True)
    expect = con.execute("select count(*) from laps where valid=1").fetchone()[0]
    con.close()
    c.check("圈数 == 库内 valid 圈数（%d）" % expect, len(laps) == expect,
            "%d vs %d" % (len(laps), expect))
    c.check("契约字段齐全", not [k for k in CONTRACT if k not in laps[0]],
            repr([k for k in CONTRACT if k not in laps[0]]))
    c.check("按圈号排序（同场内递增）",
            all(laps[i]["lap"] <= laps[i + 1]["lap"]
                for i in range(len(laps) - 1)
                if laps[i]["session"] == laps[i + 1]["session"]))

    lv = lapdata.load_laps(db_path=SNAPSHOT, track_id=31)
    br = lapdata.load_laps(db_path=SNAPSHOT, track_id=16)
    c.check("track 31 只有拉斯维加斯", lv and all(x["trackId"] == 31 for x in lv),
            "%d 圈" % len(lv))
    c.check("track 16 只有英特拉格斯", br and all(x["trackId"] == 16 for x in br),
            "%d 圈" % len(br))
    c.check("两个 track 相加不超总数", len(lv) + len(br) <= len(laps))

    c.check("胎龄 0 是合法值", any(x["tyreAgeLaps"] == 0 for x in laps))
    c.check("胎龄未知是 None 而不是 0",
            all(x["tyreAgeLaps"] is None or isinstance(x["tyreAgeLaps"], int)
                for x in laps))
    c.check("fuelKg 有覆盖率（>80% 的圈有油量）",
            sum(1 for x in laps if x["fuelKg"] is not None) > len(laps) * 0.8,
            "%d/%d" % (sum(1 for x in laps if x["fuelKg"] is not None), len(laps)))
    c.check("库路径不给 fuelAtStartKg（库里只有圈尾）",
            all(x["fuelAtStartKg"] is None for x in laps))

    # 同一 stint 内油量应单调下降 —— 证明 fuelKg 是"圈尾剩余"，不是"圈首"或"油耗"
    st = [x for x in laps if x["trackId"] == 31][:6]
    fuels = [x["fuelKg"] for x in st]
    c.check("同段内油量逐圈下降（圈尾油箱）",
            all(fuels[i] > fuels[i + 1] for i in range(len(fuels) - 1)
                if None not in (fuels[i], fuels[i + 1])), repr(fuels))

    # 两套写法分组
    groups = {}
    for x in laps:
        groups.setdefault(x["compoundRaw"], []).append(x)
    print("     库里 compound 原始值分布：%r"
          % ({k: len(v) for k, v in groups.items()},))
    visual = [x for x in laps if x["compoundRaw"] in ("软", "中", "硬")]
    actual = [x for x in laps if isinstance(x["compoundRaw"], str)
              and x["compoundRaw"].startswith("C")]
    c.check("视觉名组：compoundId=None 且带颜色",
            visual and all(x["compoundId"] is None and x["visualColor"] in
                           ("红", "黄", "白") for x in visual), "%d 圈" % len(visual))
    c.check("C 号组：compoundId 有值且不标 unknown",
            actual and all(x["compoundId"] is not None and not x["compoundUnknown"]
                           for x in actual), "%d 圈" % len(actual))
    c.check("两组口径不会互相污染（没有一圈既 unknown 又有 compoundId）",
            all(not (x["compoundUnknown"] and x["compoundId"] is not None)
                for x in laps))
    print("     维加斯（视觉名组）样例：%r"
          % ({k: visual[0][k] for k in ("lap", "compoundRaw", "compoundId",
                                        "visualColor", "compoundUnknown")}
             if visual else None,))
    print("     巴西（C 号组）样例：%r"
          % ({k: actual[0][k] for k in ("lap", "compoundRaw", "compoundId",
                                        "compoundName")} if actual else None,))

    # 用副本再读一遍：确认换个路径也一致（正式库全程没被写）
    if os.path.exists(COPY):
        a = lapdata.load_laps(db_path=SNAPSHOT, track_id=31)
        b = lapdata.load_laps(db_path=COPY, track_id=31)
        c.check("副本与快照结果一致", [x["lap"] for x in a] == [x["lap"] for x in b],
                "%d vs %d" % (len(a), len(b)))
    else:
        c.skipped("副本对照", "%s 不存在" % COPY)


# ---------------------------------------------------------------- C
def test_raw(c):
    print("\n[C] raw 现算（巴西片段）")
    if not os.path.exists(RAW_BR):
        c.skipped("raw 路径", RAW_BR)
        return
    t0 = time.time()
    laps = lapdata._load_from_raw(RAW_BR, max_packets=RAW_LIMIT)
    print("     读 %d 包用 %.1f 秒，得到 %d 圈" % (RAW_LIMIT, time.time() - t0, len(laps)))
    c.check("从 raw 读出圈", len(laps) > 0, "%d 圈" % len(laps))
    if not laps:
        return
    c.check("契约字段齐全", not [k for k in CONTRACT if k not in laps[0]])
    c.check("巴西配方是 C3 且颜色是黄",
            all(x["compoundName"] == "C3" and x["visualColor"] == "黄" for x in laps),
            repr({(x["compoundName"], x["visualColor"]) for x in laps}))
    c.check("raw 记录带 trackId=16", all(x["trackId"] in (16, None) for x in laps),
            repr({x["trackId"] for x in laps}))
    c.check("raw 同时给圈首和圈尾油量",
            all(x["fuelAtStartKg"] is not None and x["fuelKg"] is not None
                for x in laps),
            repr([(x["fuelAtStartKg"], x["fuelKg"]) for x in laps]))
    c.check("圈尾油量 < 圈首油量（一箱油在掉）",
            all(x["fuelKg"] < x["fuelAtStartKg"] for x in laps),
            repr([(x["fuelAtStartKg"], x["fuelKg"]) for x in laps]))
    c.check("胎龄逐圈 +1", [x["tyreAgeLaps"] for x in laps]
            == list(range(laps[0]["tyreAgeLaps"], laps[0]["tyreAgeLaps"] + len(laps))),
            repr([x["tyreAgeLaps"] for x in laps]))
    c.check("raw 里 compoundUnknown 为 False（知道配方）",
            all(not x["compoundUnknown"] for x in laps))

    other = lapdata._load_from_raw(RAW_BR, track_id=31, max_packets=RAW_LIMIT)
    c.check("拿维加斯的 trackId 去筛巴西 raw -> 空", other == [], "%d 圈" % len(other))
    same = lapdata._load_from_raw(RAW_BR, track_id=16, max_packets=RAW_LIMIT)
    c.check("用 trackId=16 筛巴西 raw -> 圈数不变（同进程重复调用走缓存）",
            len(same) == len(laps), "%d vs %d" % (len(same), len(laps)))


def main(argv):
    no_raw = "--no-raw" in argv
    c = Checker()
    test_normalize(c)
    test_db(c)
    if no_raw:
        c.skipped("raw 路径", "指定了 --no-raw")
    else:
        test_raw(c)
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
