# -*- coding: utf-8 -*-
"""临时：从 raw 包重建每圈的 ERS 电量曲线。

为什么：用户说"电不够用"，得看每圈从多少电开始、什么时候见底、
部署了多少 MJ。CarStatus 包(7)给 ersStoreJoules / ersDeployedThisLapJ，
LapData 包(2)给圈号，两者同一个 frameIdentifier，可以对齐。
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
    laps = []      # (uid, t, lap)
    ers = []       # (uid, t, store, mode, deployed)
    last_lap = {}
    n = 0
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
        pid = h.get("packetId")
        uid = h.get("sessionUID")
        t = h.get("sessionTime")
        if pid == 2:
            try:
                d = pk.parse_lap_data(payload, h.get("playerCarIndex") or 0)
            except Exception:
                continue
            lap = d.get("currentLapNum")
            if lap and last_lap.get(uid) != lap:
                last_lap[uid] = lap
                laps.append((uid, t, lap))
        elif pid == 7:
            try:
                d = pk.parse_car_status(payload, h.get("playerCarIndex") or 0)
            except Exception:
                continue
            store = d.get("ersStoreJoules")
            if store is None:
                continue
            ers.append((uid, t, store, d.get("ersDeployMode"), d.get("ersDeployedThisLapJ") or 0))
    print("总记录 %d | 跨线 %d 次 | ERS 样本 %d" % (n, len(laps), len(ers)))

    # 按 sessionUID 分段，用跨线时刻切圈
    out = []
    for uid in dict.fromkeys(x[0] for x in laps):
        seg_laps = [x for x in laps if x[0] == uid]
        seg_ers = [x for x in ers if x[0] == uid]
        if len(seg_laps) < 2 or not seg_ers:
            continue
        for k in range(len(seg_laps) - 1):
            t0, t1 = seg_laps[k][1], seg_laps[k + 1][1]
            lapno = seg_laps[k + 1][2] - 1
            if not (60 < t1 - t0 < 300):
                continue
            samples = [e for e in seg_ers if t0 <= e[1] <= t1]
            if len(samples) < 20:
                continue
            stores = [e[2] / 1e6 for e in samples]
            modes = {}
            for e in samples:
                modes[e[3]] = modes.get(e[3], 0) + 1
            out.append({
                "lap": lapno,
                "dur": t1 - t0,
                "start": stores[0],
                "min": min(stores),
                "min_t": samples[stores.index(min(stores))][1] - t0,
                "end": stores[-1],
                "dep": max(e[4] for e in samples) / 1e6,
                "modes": sorted(modes.items(), key=lambda kv: -kv[1])[:3],
            })
    print()
    print("圈 | 圈速    | 起点MJ | 最低MJ(圈内秒) | 终点MJ | 本圈部署MJ | 模式")
    for r in out:
        print("%2d | %d:%06.3f | %5.2f | %4.2f @%3.0fs | %5.2f | %5.2f | %s" % (
            r["lap"], r["dur"] // 60, r["dur"] % 60, r["start"], r["min"], r["min_t"],
            r["end"], r["dep"], ','.join('%s:%d' % m for m in r["modes"])))


if __name__ == "__main__":
    p = sys.argv[1] if len(sys.argv) > 1 else sorted(glob.glob("raw/raw_*.bin"))[-1]
    main(p)
