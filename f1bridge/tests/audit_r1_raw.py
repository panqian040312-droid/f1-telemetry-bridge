# -*- coding: utf-8 -*-
"""R1 独立审计：字节布局 / 字段语义 / 时间对齐（只读 raw，不信任何代码注释）。

为什么要有
----------
任务书 §4「C：独立审计」要求从原始字段硬啃一遍：包头偏移、Car Status 配方
偏移、Car Damage 四轮顺序、sessionTime 与墙上时钟的关系。这里的每个偏移都
**从 F1-25 官方规格原文推出**，再用真实 raw 交叉验证，不 import packets.py
的任何常量（除了 KNOWN_SIZES 只用来做"已知包长"的对照，见下）。

用法
    python tests/audit_r1_raw.py
    python tests/audit_r1_raw.py --raw E:\\workbody\\F1\\f1bridge\\raw
全部通过返回 0，有失败返回 1；raw 不存在时明确 SKIP（返回 0），不假报通过。
"""
import glob
import os
import struct
import sys

# rawdump.py 文件头：<d 收包墙钟><H 负载长度><负载>
REC = struct.Struct("<dH")
# 官方规格 PacketHeader：format u16, year u8, major u8, minor u8, version u8,
# pid u8, sessionUID u64, sessionTime f32, frame u32, overall u32, player u8, secondary u8
HEADER_SIZE = 29
PID_OFF = 6          # 规格字段顺序：偏移 5 是 m_packetVersion（恒为 1），6 才是 m_packetId
FMT_OFF = 0
VER_OFF = 5

# 官方规格里写明的包大小（spec: "Size: N bytes"），只用于交叉对照。
SPEC_SIZES = {
    0: 1349, 1: 753, 2: 1285, 3: 45, 4: 1284, 5: 1133, 6: 1352, 7: 1239,
    8: 1042, 9: 954, 10: 1041, 11: 1460, 12: 231, 13: 273, 14: 101, 15: 1131,
}

# CarStatusData 内偏移（规格：5*u8 + 3*f32 + 2*u16 + 2*u8 + u16 + 3*u8 ...）
CS_ACTUAL = 25
CS_VISUAL = 26
CS_AGE = 27
CS_FUEL = 5
CS_SIZE = 55
# CarDamageData：float m_tyresWear[4] 在最前
CD_SIZE = 46
# SessionHistory：header(29) + 7 + lapHistoryData[100]*14 之后才是轮胎段
SH_STINT_OFF = HEADER_SIZE + 7 + 100 * 14

OK, BAD, SKIP = "✓", "✗", "⊘"
_n = {"ok": 0, "bad": 0, "skip": 0}


def check(name, cond, detail=""):
    if cond:
        _n["ok"] += 1
        print("  %s %s" % (OK, name))
    else:
        _n["bad"] += 1
        print("  %s %s  %s" % (BAD, name, detail))
    return bool(cond)


def skip(name, why):
    _n["skip"] += 1
    print("  %s %s  （跳过：%s）" % (SKIP, name, why))


def iter_packets(path):
    with open(path, "rb") as f:
        while True:
            h = f.read(REC.size)
            if len(h) < REC.size:
                return
            t, ln = REC.unpack(h)
            body = f.read(ln)
            if len(body) < ln:
                return
            yield t, body


def find_raw(rawdir, *needles):
    for n in needles:
        p = os.path.join(rawdir, n)
        if os.path.exists(p) and os.path.getsize(p) > 1 << 20:
            return p
    return None


# ---------------------------------------------------------------- 1 包头
def case_header(rawdir):
    print("\n[1] 包头布局：pid 在偏移 6，格式在偏移 0，包长字段只在 raw 帧头")
    files = []
    for pat in ("raw_20261025_1515*.bin", "raw_20261211_1344*.bin",
                "raw_20261209_2226*.bin"):
        files.extend(sorted(glob.glob(os.path.join(rawdir, pat))))
    files = [f for f in files if os.path.getsize(f) > 1 << 20]
    if not files:
        skip("包头布局 200 连包验证", "找不到可读的 raw")
        return
    for path in files[:3]:
        recs = []
        for i, (t, b) in enumerate(iter_packets(path)):
            recs.append(b)
            if len(recs) >= 200:
                break
        bad_len = []
        for b in recs:
            pid = b[PID_OFF]
            if SPEC_SIZES.get(pid) != len(b):
                bad_len.append((pid, len(b)))
        fmt = set(struct.unpack_from("<H", b, FMT_OFF)[0] for b in recs)
        ver = set(b[VER_OFF] for b in recs)
        pids5 = set(b[5] for b in recs)
        pids6 = set(b[PID_OFF] for b in recs)
        check("%s 连续 %d 包：m_packetFormat(偏移0)=2025"
              % (os.path.basename(path), len(recs)), fmt == {2025}, str(fmt))
        check("%s 偏移 5 恒为 1（= m_packetVersion，所以读偏移 5 会把所有包判成 Session）"
              % os.path.basename(path), pids5 == {1}, str(pids5))
        check("%s 偏移 6 的取值随包变化（= m_packetId，0..15）"
              % os.path.basename(path),
              len(pids6) >= 3 and max(pids6) <= 15, str(sorted(pids6)))
        check("%s 200 连包负载长度 == 规格声明包长" % os.path.basename(path),
              not bad_len, "不符 %d 例：%s" % (len(bad_len), bad_len[:5]))


# ---------------------------------------------------------------- 2 配方偏移
def scan_compounds(path):
    pairs = {}
    ages = {}
    for _t, b in iter_packets(path):
        if b[PID_OFF] == 7 and len(b) >= HEADER_SIZE + CS_SIZE:
            o = HEADER_SIZE
            k = (b[o + CS_ACTUAL], b[o + CS_VISUAL])
            pairs[k] = pairs.get(k, 0) + 1
            ages[b[o + CS_AGE]] = ages.get(b[o + CS_AGE], 0) + 1
    return pairs, ages


def scan_sh_stints(path):
    pairs = {}
    for _t, b in iter_packets(path):
        if b[PID_OFF] != 11 or len(b) < SH_STINT_OFF + 3:
            continue
        nst = b[HEADER_SIZE + 2]
        for k in range(min(nst, 8)):
            o = SH_STINT_OFF + k * 3
            a, v = b[o + 1], b[o + 2]
            if a or v:
                pairs[(a, v)] = pairs.get((a, v), 0) + 1
    return pairs


def case_compounds(rawdir):
    print("\n[2] Car Status actual/visual 偏移与取值范围（C 号 ≠ 颜色）")
    br = find_raw(rawdir, "raw_20261025_151531_00.bin")
    lv = find_raw(rawdir, "raw_20261211_134449_08412_00.bin")
    if not br or not lv:
        skip("配方偏移验证", "缺少巴西或拉斯维加斯 raw")
        return
    brp, brage = scan_compounds(br)
    lvp, lvage = scan_compounds(lv)
    legal_actual = set(range(16, 23)) | {7, 8}
    legal_visual = {16, 17, 18, 7, 8}
    check("巴西：偏移 25(actual) 取值 ⊆ {16..22,7,8}",
          set(k[0] for k in brp) <= legal_actual, str(sorted(brp)))
    check("巴西：偏移 26(visual) 取值 ⊆ {16,17,18,7,8}",
          set(k[1] for k in brp) <= legal_visual, str(sorted(brp)))
    check("拉斯维加斯：(18,18) 出现（C3 显示白）", (18, 18) in lvp, str(sorted(lvp)))
    check("巴西：(18,17) 出现（同一个 C3 显示黄）", (18, 17) in brp, str(sorted(brp)))
    check("同一 actual=18 在两个赛道映射到两种 visual → 颜色不能由 C 号推导",
          (18, 17) in brp and (18, 18) in lvp,
          "巴西 %s / 拉斯维加斯 %s" % (sorted(brp), sorted(lvp)))
    check("胎龄字段（偏移 27）实测含 0（0 是合法值，不能当缺失）",
          0 in brage and 0 in lvage, "巴西 %s" % sorted(brage.items())[:3])
    # 换一个完全独立的包（SessionHistory）交叉验证同一组 (actual, visual)
    sh_br = scan_sh_stints(br)
    sh_lv = scan_sh_stints(lv)
    check("SessionHistory 轮胎段（偏移 %d）复现同一组配对" % SH_STINT_OFF,
          set(brp) & set(sh_br) and set(lvp) & set(sh_lv),
          "CarStatus %s / SessionHistory %s" % (sorted(brp), sorted(sh_br)))
    print("      巴西分布 %s；拉斯维加斯分布 %s" % (sorted(brp.items()), sorted(lvp.items())))


# ---------------------------------------------------------------- 3 磨损顺序
def scan_wear(path):
    sums = [0.0] * 4
    n = 0
    equal = 0
    for _t, b in iter_packets(path):
        if b[PID_OFF] != 10 or len(b) < HEADER_SIZE + CD_SIZE:
            continue
        w = struct.unpack_from("<4f", b, HEADER_SIZE)
        if not all(0.0 <= x <= 100.0 for x in w):
            continue
        n += 1
        if len(set(w)) == 1:
            equal += 1
        for k in range(4):
            sums[k] += w[k]
    return ([s / n for s in sums] if n else None), n, equal


def case_wear_order(rawdir):
    print("\n[3] Car Damage tyresWear[4] 顺序 = RL, RR, FL, FR（物理常识交叉验证）")
    for name, needle in (("巴西", "raw_20261025_155438_01.bin"),
                         ("拉斯维加斯", "raw_20261211_134449_08412_00.bin")):
        path = find_raw(rawdir, needle)
        if not path:
            skip("%s 磨损顺序" % name, "缺 raw")
            continue
        mean, n, equal = scan_wear(path)
        if not mean:
            skip("%s 磨损顺序" % name, "没有合法磨损样本")
            continue
        rear = (mean[0] + mean[1]) / 2.0
        front = (mean[2] + mean[3]) / 2.0
        check("%s：前轮均值 %.2f%% < 后轮均值 %.2f%%（后轮驱动磨损更快，符合 RL/RR/FL/FR）"
              % (name, front, rear), front < rear, "样本 %d" % n)
        check("%s：四轮不全等（顺序可辨）" % name, equal < n * 0.9,
              "全等 %d/%d" % (equal, n))


# ---------------------------------------------------------------- 4 时间对齐
def scan_time(path):
    prev = None
    jumps = []
    backs = []
    n = 0
    ratios = []
    for t, b in iter_packets(path):
        if b[PID_OFF] != 1 or len(b) < HEADER_SIZE:
            continue
        # sessionTime 偏移 = 2+1+1+1+1+1+8 = 15（规格字段顺序算出，不是抄常量）
        st = struct.unpack_from("<f", b, 15)[0]
        uid = struct.unpack_from("<Q", b, 7)[0]
        n += 1
        if st <= 0:
            continue
        if prev is not None and prev[1] > 0:
            d = st - prev[1]
            dw = t - prev[0]
            if d > 50:
                jumps.append((round(prev[1], 1), round(st, 1), round(dw, 1), uid == prev[2]))
            elif d < -1:
                backs.append((round(prev[1], 1), round(st, 1), round(dw, 1)))
            elif 0.2 < dw < 5:
                ratios.append(d / dw)
        prev = (t, st, uid)
    return n, jumps, backs, ratios


def case_time(rawdir):
    print("\n[4] sessionTime 与墙上时钟（红旗/倒带会跳变，不能当墙钟用）")
    path = find_raw(rawdir, "raw_20261211_134449_08412_00.bin")
    if not path:
        skip("时间对齐", "缺拉斯维加斯正赛 raw")
        return
    n, jumps, backs, ratios = scan_time(path)
    check("同一 sessionUID 内 sessionTime 前跳 > 50 s（红旗/暂停把游戏时钟往前推）",
          any(j[3] for j in jumps), str(jumps[:3]))
    if jumps:
        a, b, dw, _same = jumps[0]
        check("跳变的墙上时长远小于 sessionTime 增量（%.1f s vs %.1f s）"
              % (dw, b - a), dw < (b - a) / 5, "Δst=%.1f Δwall=%.1f" % (b - a, dw))
        print("      实测：sessionTime %.1f → %.1f，墙上只过了 %.1f s"
              % (a, b, dw))
    check("存在 sessionTime 回退（Flashback），时间不是单调的", bool(backs),
          str(backs[:2]))
    if ratios:
        avg = sum(ratios) / len(ratios)
        check("正常段 ΔsessionTime/Δ墙钟 ≈ 1（%.3f）" % avg,
              0.9 <= avg <= 1.1, "样本 %d" % len(ratios))


def main():
    rawdir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "raw")
    # worktree 里没有 raw（被 .gitignore 掉），回落到主仓库的只读副本
    if not os.path.isdir(rawdir):
        alt = r"E:\workbody\F1\f1bridge\raw"
        if os.path.isdir(alt):
            rawdir = alt
    if "--raw" in sys.argv:
        rawdir = sys.argv[sys.argv.index("--raw") + 1]
    print("=" * 70)
    print("  R1 审计 · 字节布局与字段语义（独立于 packets.py）")
    print("  raw 目录：%s" % rawdir)
    print("=" * 70)
    if not os.path.isdir(rawdir):
        print("  %s 找不到 raw 目录，全部跳过" % SKIP)
        return 0
    case_header(rawdir)
    case_compounds(rawdir)
    case_wear_order(rawdir)
    case_time(rawdir)
    print("\n结果：%d 通过，%d 失败，%d 跳过" % (_n["ok"], _n["bad"], _n["skip"]))
    return 0 if _n["bad"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
