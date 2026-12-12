# -*- coding: utf-8 -*-
"""轮胎标签 / 字段布局 / 真实分布 的回归测试（无 pytest，直接 python 跑）。

    python tests\test_tyre_labels.py            # 全部
    python tests\test_tyre_labels.py --no-raw   # 跳过 raw 统计（快，约 1 秒）

覆盖三件事：
  A. 标签规则：颜色只来自 visual，同一 C 号在巴西是黄、在维加斯是白；不要写死映射。
  B. 字节布局：按官方规格 F1-25-udp-spec.txt 手工构造 CarStatus / TyreSets 包，
     验证 m_actualTyreCompound(+25) / m_visualTyreCompound(+26) / m_tyresAgeLaps(+27)
     以及每套胎 10 字节的各字段偏移，与 packets.py 的解析一致。
  C. 真实 raw 分布：巴西 / 拉斯维加斯两场的 actual × visual 统计（G1 的硬证据）。

退出码 0 = 全通过。
"""
import collections
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import packets as pk
import tyre_labels as tl
import lapdata

RAW_BR = lapdata.find_raw("raw_20261025_151531_00.bin")
RAW_LV = lapdata.find_raw("raw_20261211_134449_08412_00.bin")
RAW_HDR = struct.Struct("<dH")


class Checker(object):
    def __init__(self):
        self.ok = 0
        self.bad = 0
        self.skip = 0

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


# ---------------------------------------------------------------- A 标签规则
def test_labels(c):
    print("[A] 配方 / 颜色标签")
    c.check("actual 18 -> C3", tl.actual_name(18) == "C3")
    c.check("actual 16 -> C5", tl.actual_name(16) == "C5")
    c.check("actual 7 -> 半雨胎", tl.actual_name(7) == "半雨胎")
    c.check("actual 8 -> 全雨胎", tl.actual_name(8) == "全雨胎")
    c.check("actual 未知 -> None", tl.actual_name(19 * 0 + 3) is None
            and tl.actual_name(None) is None)
    c.check("visual 16/17/18/7/8 -> 红/黄/白/绿/蓝",
            [tl.visual_color(x) for x in (16, 17, 18, 7, 8)]
            == ["红", "黄", "白", "绿", "蓝"])
    c.check("visual 未知 -> None", tl.visual_color(19) is None
            and tl.visual_color(None) is None)

    br = tl.tyre_label(18, 17)
    lv = tl.tyre_label(18, 18)
    c.check("巴西 (18,17) -> 黄胎(C3)", br["short"] == "黄胎(C3)", repr(br))
    c.check("维加斯 (18,18) -> 白胎(C3)", lv["short"] == "白胎(C3)", repr(lv))
    c.check("同一个 C3，颜色必须可以不同", br["color"] != lv["color"])
    c.check("(18,None) 只有配方没有颜色",
            tl.tyre_label(18, None)["short"] == "C3"
            and tl.tyre_label(18, None)["color"] is None)
    c.check("tyre_label 返回契约键",
            set(tl.tyre_label(18, 17)) == {"compoundId", "compoundName",
                                           "visualId", "color", "short"})
    # 红线：视觉名绝不许推出 C 号
    c.check("不支持由视觉名反推 C 号",
            all(tl.actual_id_of(x) is None for x in ("软", "中", "硬", "红", "黄", "白")))


# ---------------------------------------------------------------- B 字节布局
def _hdr(pid, player=4, stime=100.0):
    return pk.HEADER.pack(2025, 25, 1, 1, 1, pid, 123456789, stime, 0, 0, player, 255)


def test_car_status_layout(c):
    print("\n[B1] CarStatus（包 7）轮胎字段偏移")
    size = pk.KNOWN_SIZES[7]
    c.check("包长 1239 = 29 + 55*22", size == 29 + 55 * 22, str(size))
    buf = bytearray(size)
    buf[0:pk.HEADER.size] = _hdr(7, player=4)
    base = pk.HEADER.size + 4 * pk.CAR_STATUS.size
    # 官方规格：CarStatusData +25 actual / +26 visual / +27 tyresAgeLaps
    buf[base + 25] = 18          # C3
    buf[base + 26] = 17          # medium（视觉=中/黄）
    buf[base + 27] = 8           # 胎龄 8 圈
    pid, out = pk.parse_packet(bytes(buf))
    st = out.get("carStatus") or {}
    c.check("解出 packetId=7", pid == 7)
    c.check("actualTyreCompoundId(+25) == 18", st.get("actualTyreCompoundId") == 18,
            repr(st.get("actualTyreCompoundId")))
    c.check("actualTyreCompound(+25) == 'C3'", st.get("actualTyreCompound") == "C3",
            repr(st.get("actualTyreCompound")))
    c.check("visualTyreCompoundId(+26) == 17", st.get("visualTyreCompoundId") == 17,
            repr(st.get("visualTyreCompoundId")))
    c.check("tyresAgeLaps(+27) == 8", st.get("tyresAgeLaps") == 8,
            repr(st.get("tyresAgeLaps")))
    c.check("C3 + visual 17 应显示黄胎",
            tl.tyre_label(st.get("actualTyreCompoundId"),
                          st.get("visualTyreCompoundId"))["short"] == "黄胎(C3)")


def test_tyre_sets_layout(c):
    print("\n[B2] TyreSets（包 12）每套胎布局")
    size = pk.KNOWN_SIZES[12]
    c.check("包长 231 = 29 + 1 + 20*10 + 1", size == 231, str(size))
    c.check("TYRE_SET 结构 10 字节", pk.TYRE_SET.size == 10, str(pk.TYRE_SET.size))
    buf = bytearray(size)
    buf[0:pk.HEADER.size] = _hdr(12)
    buf[pk.HEADER.size] = 3                       # m_carIdx
    # 第 0 套：写成一组能区分"偏移错位"的值
    off = pk.HEADER.size + 1
    struct.pack_into("<7BhB", buf, off,
                     18,      # +0 actual = C3
                     18,      # +1 visual = hard（白）
                     7,       # +2 wear
                     1,       # +3 available
                     4,       # +4 recommendedSession
                     5,       # +5 lifeSpan
                     6,       # +6 usableLife
                     -1234,   # +7 lapDeltaTime（int16，毫秒）
                     1)       # +9 fitted
    buf[off + 20 * 10] = 0                          # m_fittedIdx
    pid, out = pk.parse_packet(bytes(buf))
    ts = out.get("tyreSets") or {}
    c.check("解出 packetId=12", pid == 12)
    c.check("m_carIdx", ts.get("carIdx") == 3, repr(ts.get("carIdx")))
    c.check("共 20 套", len(ts.get("sets") or []) == 20, str(len(ts.get("sets") or [])))
    s0 = (ts.get("sets") or [{}])[0]
    c.check("actualId/visualId = 18/18", (s0.get("actualId"), s0.get("visualId")) == (18, 18),
            repr((s0.get("actualId"), s0.get("visualId"))))
    c.check("lifeSpanLaps = 5（uint8，圈）", s0.get("lifeSpanLaps") == 5,
            repr(s0.get("lifeSpanLaps")))
    c.check("usableLifeLaps = 6（uint8，圈）", s0.get("usableLifeLaps") == 6,
            repr(s0.get("usableLifeLaps")))
    c.check("lapDeltaMs = -1234（int16，毫秒）", s0.get("lapDeltaMs") == -1234,
            repr(s0.get("lapDeltaMs")))
    c.check("fitted/available 是 bool",
            s0.get("fitted") is True and s0.get("available") is True)
    c.check("维加斯式 18+18 -> 白胎(C3)",
            tl.tyre_label(s0.get("actualId"), s0.get("visualId"))["short"] == "白胎(C3)")


# ---------------------------------------------------------------- C 真实分布
def scan_distribution(path, max_packets=None, minute=0):
    """只读扫 raw，统计 CarStatus 里 (actualId, visualId) 的出现次数。

    minute>0 时另外只统计"第 N 分钟之后"的样本，用来观察同一场里配方/颜色的变化。
    """
    cnt = collections.Counter()
    n = 0
    with open(path, "rb") as f:
        while max_packets is None or n < max_packets:
            h = f.read(RAW_HDR.size)
            if len(h) < RAW_HDR.size:
                break
            _t, ln = RAW_HDR.unpack(h)
            data = f.read(ln)
            if len(data) < ln:
                break
            n += 1
            pid, out = pk.parse_packet(data)
            if pid != 7 or not out:
                continue
            if minute and (out.get("sessionTime") or 0) < minute * 60:
                continue
            st = out.get("carStatus") or {}
            cnt[(st.get("actualTyreCompoundId"), st.get("visualTyreCompoundId"))] += 1
    return cnt, n


def _show(cnt, n):
    print("     扫描 %d 包，CarStatus 的 actual×visual 分布：" % n)
    for (a, v), k in cnt.most_common():
        label = tl.tyre_label(a, v)["short"]
        print("       actual=%-3s visual=%-3s -> %-8s %7d 次  (%.1f%%)"
              % (a, v, label or "?", k, 100.0 * k / max(1, sum(cnt.values()))))


def test_raw_brazil(c, max_packets=400000):
    print("\n[C1] 巴西 raw_20261025_151531_00.bin（前 %d 包）" % max_packets)
    if not os.path.exists(RAW_BR):
        c.skipped("巴西 raw 分布", RAW_BR)
        return
    cnt, n = scan_distribution(RAW_BR, max_packets)
    _show(cnt, n)
    pairs = {(a, v) for (a, v) in cnt}
    c.check("预期 C3(18) 配 visual=中(17) → 黄胎",
            (18, 17) in pairs and tl.tyre_label(18, 17)["color"] == "黄",
            repr(sorted(pairs)))
    c.check("巴西 C3 不是白胎（证明没有写死 C3=白）",
            "白" not in {tl.tyre_label(a, v)["color"] for (a, v) in pairs if a == 18},
            repr(sorted(pairs)))
    c.check("出现雨胎 7（半雨）", any(a == 7 for (a, _v) in pairs), repr(sorted(pairs)))


def test_raw_vegas(c, max_packets=None):
    print("\n[C2] 拉斯维加斯 raw_20261211_134449_08412_00.bin（全文件）")
    if not os.path.exists(RAW_LV):
        c.skipped("维加斯 raw 分布", RAW_LV)
        return
    cnt, n = scan_distribution(RAW_LV, max_packets)
    _show(cnt, n)
    pairs = {(a, v) for (a, v) in cnt}
    c.check("预期 C5(16) 配 visual=软(16) → 红胎",
            (16, 16) in pairs and tl.tyre_label(16, 16)["color"] == "红",
            repr(sorted(pairs)))
    c.check("预期 C3(18) 配 visual=硬(18) → 白胎",
            (18, 18) in pairs and tl.tyre_label(18, 18)["color"] == "白",
            repr(sorted(pairs)))
    same_c3 = [(18, 17) in pairs, (18, 18) in pairs]
    if same_c3[1]:
        c.check("同一 C3 在维加斯是白胎（与巴西的黄胎形成对照）",
                tl.tyre_label(18, 18)["color"] == "白"
                and tl.tyre_label(18, 17)["color"] == "黄")


def main(argv):
    no_raw = "--no-raw" in argv
    c = Checker()
    test_labels(c)
    test_car_status_layout(c)
    test_tyre_sets_layout(c)
    if no_raw:
        c.skipped("raw 分布统计", "指定了 --no-raw")
    else:
        test_raw_brazil(c)
        test_raw_vegas(c)
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
