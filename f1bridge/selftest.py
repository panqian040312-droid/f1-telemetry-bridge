# -*- coding: utf-8 -*-
"""
冒烟测试：把每一种包的解析都跑一遍，确保不会炸

为什么要有：
    2026-10-18 出过一次事故 —— 新增一个枚举叫 CAR_DAMAGE，把车损包的结构体同名覆盖了，
    结果桥每收到一个车损包就抛异常，收包线程直接死掉，整场冲刺排位赛一圈都没录到。
    改动 packets.py 之后先跑这个，就能在开局前发现问题。

用法：
    python selftest.py
全部通过返回 0，有失败返回 1。
"""

import struct
import sys

import packets as pk


def header(pid, fmt=2025):
    return pk.HEADER.pack(fmt, 25, 1, 1, 1, pid, 123456789, 100.0, 0, 0, 4, 255)


def main():
    bad = 0
    print("=" * 66)
    print("  解析冒烟测试")
    print("=" * 66)
    for fmt in pk.SUPPORTED_FORMATS:
        table = pk.KNOWN_SIZES_BY_FORMAT[fmt]
        print("\n  ---- UDP 格式 %d（%d 种包）----" % (fmt, len(table)))
        for pid in sorted(table):
            size = table[pid]
            buf = bytearray(size)
            buf[0:pk.HEADER.size] = header(pid, fmt)
            name = pk.PACKET_NAMES.get(pid, "?")
            try:
                got, out = pk.parse_packet(bytes(buf))
                ok = (got == pid) and isinstance(out, dict)
                print("  %s 包 %-2d %-18s %d 字节  -> %s"
                      % ("✓" if ok else "✗", pid, name, size,
                         "解析正常" if ok else "返回异常"))
                if not ok:
                    bad += 1
            except Exception as e:
                bad += 1
                print("  ✗ 包 %-2d %-18s %d 字节  -> %s: %s"
                      % (pid, name, size, type(e).__name__, str(e)[:70]))

    # 覆盖率检查：不炸 ≠ 解析了。
    # 2026-10-19 出过事故：事件包（3）在 parse_packet 里根本没有分支，
    # 只解了包头就返回，于是 FLBK/PENA 两个分支一直是死代码，跑了很久没人发现。
    # 所以这里要求每个"号称支持"的包必须真的产出业务字段。
    cover = {0: "motion", 1: "totalLaps", 2: "lapData", 3: "code", 4: "participants",
             5: "carSetups", 6: "carTelemetry", 7: "carStatus", 8: "finalClassification",
             10: "carDamage", 11: "sessionHistory", 12: "tyreSets",
             13: "wheelSpeedMs", 15: "lapPositions"}
    unsupported = {9: "LobbyInfo", 14: "TimeTrial"}
    for fmt in pk.SUPPORTED_FORMATS:
        print("\n  业务字段覆盖率（格式 %d）：" % fmt)
        table = pk.KNOWN_SIZES_BY_FORMAT[fmt]
        for pid in sorted(cover):
            if pid not in table:
                continue
            buf = bytearray(table[pid])
            buf[0:pk.HEADER.size] = header(pid, fmt)
            _, out = pk.parse_packet(bytes(buf))
            key = cover[pid]
            if isinstance(out, dict) and key in out:
                print("    ✓ 包 %-2d %-18s -> 产出 %s" % (pid, pk.PACKET_NAMES.get(pid, "?"), key))
            else:
                print("    ✗ 包 %-2d %-18s -> 没有产出 %s（只解了包头？）"
                      % (pid, pk.PACKET_NAMES.get(pid, "?"), key))
                bad += 1
    for pid in sorted(unsupported):
        print("    · 包 %-2d %-18s    未接（有意为之）" % (pid, unsupported[pid]))

    # 再检查一遍：解析用的结构体必须真的是 struct.Struct（防同名覆盖）
    print("\n  结构体自检：")
    expected = ("HEADER", "CAR_TELEM", "CAR_TELEM_2026", "CAR_STATUS_2026",
                "LAP_DATA", "CAR_STATUS", "CAR_DAMAGE",
                "SESSION_HEAD", "SESSION_TAIL", "HIST_HEAD", "HIST_LAP",
                "HIST_STINT", "MOTIONEX_WHEELS", "MOTION", "MOTION_2026",
                "PARTICIPANT", "PARTICIPANT_2026", "TYRE_SET")
    for nm in expected:
        v = getattr(pk, nm, None)
        if v is None:
            print("    ✗ %s 不存在" % nm)
            bad += 1
        elif not isinstance(v, struct.Struct):
            print("    ✗ %s 不是 struct.Struct（被同名覆盖了？类型是 %s）"
                  % (nm, type(v).__name__))
            bad += 1
    if not bad:
        print("    %d 个结构体全部正常" % len(expected))

    print("\n结果：%s" % ("全部通过" if bad == 0 else "%d 项失败" % bad))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
