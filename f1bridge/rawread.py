# -*- coding: utf-8 -*-
"""读原始包存档（raw_*.bin），把里面的包还原出来。

用法：
    python rawread.py raw\\raw_20261021_150000_00.bin --list
        列出每种包各收了多少条、时间跨度、总量

    python rawread.py raw\\raw_xxx.bin --pid 10 --out car_damage.bin
        把某一种包的原始负载按顺序导出来（可以再喂给 packets.py 解析）

    python rawread.py raw\\raw_xxx.bin --pid 3 --hex
        直接看某一种包的内容（罚时事件就这么查）

格式定义在 rawdump.py 的文件头：<d 时间戳><H 长度><负载>
"""
import os
import struct
import sys

HDR = struct.Struct("<dH")
NAMES = {0: "Motion", 1: "Session", 2: "LapData", 3: "Event", 4: "Participants",
         5: "CarSetups", 6: "CarTelemetry", 7: "CarStatus", 8: "FinalCls",
         9: "Lobby", 10: "CarDamage", 11: "SessHistory", 12: "TyreSets",
         13: "MotionEx", 14: "TimeTrial", 15: "LapPositions"}


def iter_packets(path, stats=None):
    """逐条产出 (时间戳, 负载)。文件坏了就停在坏的地方，不抛异常。

    stats（可选）：传一个 dict 进来，函数会往里填
        records          —— 读成功的条数
        truncated_bytes  —— 尾部没读成的字节数（0 表示文件完整）

    🔴 2026-11-06（改进表 P2-9）：以前尾部半条包是静默 return 的，
       文件被 taskkill 截断时你根本不知道少了多少条。现在可以要一份账，
       由调用方决定要不要提示。
    """
    if stats is not None:
        stats["records"] = 0
        stats["truncated_bytes"] = 0
    with open(path, "rb") as f:
        while True:
            head = f.read(HDR.size)
            if len(head) < HDR.size:
                if head and stats is not None:
                    stats["truncated_bytes"] = len(head)      # 连包头都不完整
                return
            t, n = HDR.unpack(head)
            body = f.read(n)
            if len(body) < n:
                if stats is not None:
                    stats["truncated_bytes"] = len(head) + len(body)
                return
            if stats is not None:
                stats["records"] += 1
            yield t, body


def pid_of(body):
    """包 ID 在 header 的**偏移 6**（0 起）。

    真实包头：format(2) year(1) major(1) minor(1) **version(1)** **packetId(1)** ...
    偏移 5 是 m_packetVersion（永远是 1），偏移 6 才是 m_packetId。
    第一版写成 body[5]，结果 50 万条包全被统计成"Session"，等于这份存档没法用。
    """
    return body[6] if len(body) > 6 else -1


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    path = sys.argv[1]
    if not os.path.exists(path):
        print("找不到 %s" % path)
        return 1

    want = None
    if "--pid" in sys.argv:
        want = int(sys.argv[sys.argv.index("--pid") + 1])
    show_hex = "--hex" in sys.argv

    # 🔴 2026-11-05（改进表 P1-6）：--out 以前写在 for 循环体内，
    #    50 万包就开关文件 50 万次；而且模式是 "ab"，对已存在的文件静默追加，
    #    同一条命令跑第二遍，导出文件直接翻倍。
    #    现在循环外只开一次，"wb" 覆盖写，覆盖前明确告诉你。
    out_f = None
    if want is not None and "--out" in sys.argv:
        out_path = sys.argv[sys.argv.index("--out") + 1]
        if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
            print("注意：%s 已存在（%d 字节），将被覆盖"
                  % (out_path, os.path.getsize(out_path)))
        out_f = open(out_path, "wb")

    stat = {}
    t0 = t1 = None
    _st = {}                      # iter_packets 往里填 records / truncated_bytes
    try:
        for t, body in iter_packets(path, _st):
            p = pid_of(body)
            s = stat.setdefault(p, {"n": 0, "bytes": 0})
            s["n"] += 1
            s["bytes"] += len(body)
            if t0 is None:
                t0 = t
            t1 = t
            if want is not None and p == want:
                if show_hex:
                    print("%.3f  %s" % (t, body[:48].hex()))
                elif out_f is not None:
                    out_f.write(body)
    finally:
        if out_f is not None:
            out_f.close()
            print("已导出到 %s（%d 字节）"
                  % (sys.argv[sys.argv.index("--out") + 1], os.path.getsize(
                      sys.argv[sys.argv.index("--out") + 1])))

    if want is None:
        total = sum(v["bytes"] for v in stat.values())
        print("%-14s %8s %10s" % ("包", "条数", "MB"))
        for p in sorted(stat):
            v = stat[p]
            print("%-14s %8d %10.2f" % (NAMES.get(p, "包%d" % p), v["n"],
                                        v["bytes"] / 1048576.0))
        print("-" * 34)
        print("%-14s %8d %10.2f MB（%.1f 分钟）"
              % ("合计", sum(v["n"] for v in stat.values()), total / 1048576.0,
                 ((t1 - t0) / 60.0) if (t0 and t1) else 0))

    # 改进表 P2-9：尾部被截断要说出来。以前是静默丢掉，出事后不知道少了多少
    if _st.get("truncated_bytes"):
        print("\n⚠ 文件尾部有 %d 字节不完整（最后一条包被截断，多半是 taskkill 时正在写），"
              "已忽略。前面 %d 条都是完整的。"
              % (_st["truncated_bytes"], _st.get("records", 0)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
