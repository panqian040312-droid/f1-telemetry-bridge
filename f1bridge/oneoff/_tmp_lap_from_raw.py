# -*- coding: utf-8 -*-
"""临时：从 raw 原始包里按游戏给的 lastLapTimeMs 重建圈速。

为什么不用 trace：trace 里没有圈速字段，只能靠 t 差推算，
而用户反复重进赛道 / flashback 会让 t 回退，推算出来的圈速完全不可信。
raw 里有 LapData 原始字节，解析出来的 lastLapTimeInMS 是游戏自己给的，权威。
"""
import glob
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import packets as pk

HDR = struct.Struct("<dH")

def main(path):
    buf = open(path, "rb").read()
    print("文件 %s  %.0f MB" % (os.path.basename(path), len(buf) / 1e6))
    i = 0
    n = 0
    prev_uid = None
    prev_lt = None
    out = []
    while i + HDR.size <= len(buf):
        ts, ln = HDR.unpack_from(buf, i)
        i += HDR.size
        payload = buf[i:i + ln]
        i += ln
        n += 1
        if ln < 29:
            continue
        try:
            h = pk.parse_header(payload)
        except Exception:
            continue
        if not h:
            continue
        if h.get("packetId") != 2:
            continue
        uid = h.get("sessionUID")
        if uid != prev_uid:
            prev_uid = uid
            prev_lt = None
        try:
            d = pk.parse_lap_data(payload, h.get("playerCarIndex") or 0)
        except Exception:
            continue
        lt = d.get("lastLapTimeMs")
        if lt and lt != prev_lt:
            out.append({
                "uid": uid,
                "sess_t": h.get("sessionTime"),
                "lap": d.get("currentLapNum"),
                "lt": lt,
                "invalid": d.get("currentLapInvalid"),
                "pos": d.get("position"),
            })
            prev_lt = lt
    print("总记录 %d，圈速变化 %d 次\n" % (n, len(out)))
    print("圈 | 圈速      | 位置 | 有效")
    for r in out:
        ms = r["lt"]
        t = "%d:%06.3f" % (ms // 60000, (ms % 60000) / 1000.0)
        print("%2s | %s | %4s | %s" % (r["lap"], t, r["pos"], "否" if r["invalid"] else "是"))

if __name__ == "__main__":
    p = sys.argv[1] if len(sys.argv) > 1 else sorted(glob.glob("raw/raw_*.bin"))[-1]
    main(p)
