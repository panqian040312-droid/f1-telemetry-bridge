# -*- coding: utf-8 -*-
"""开发期探针：从 raw/*.bin 里重建"按配方分组的每圈实测"（圈速 / 胎龄 / 四轮磨损 / 油）。

为什么要有：2026-12-11 自检发现 laps 表里拉斯维加斯 0 圈（analysis.py 的 NameError 把
        圈记录吞了），但 raw 里包是全的 —— 退化率必须从 raw 重算，别再靠估。

用法：
    python _tyre_raw.py raw/xxx.bin [raw/yyy.bin ...]
只读，不写任何文件。
"""
import struct
import sys
import os

import packets as pk

HDR = struct.Struct("<dH")
COMPOUND = {16: "软C5", 17: "中C4", 18: "硬C3", 7: "半雨", 8: "全雨", 9: "中性旧"}


def scan(path):
    info = {"track": None, "total": None, "weather": None}
    laps = []
    cur_lap = None
    snap = {"cmp": None, "age": None, "wear": None, "fuel": None}
    prev = {"cmp": None, "age": None, "wear": None, "fuel": None}
    n = 0
    with open(path, "rb") as f:
        while True:
            h = f.read(10)
            if len(h) < 10:
                break
            _t, ln = HDR.unpack(h)
            data = f.read(ln)
            if len(data) < ln:
                break
            n += 1
            try:
                hd = pk.parse_header(data)
            except Exception:
                continue
            pid = hd.get("packetId")
            idx = hd.get("playerCarIndex", 0)
            try:
                if pid == 1:
                    s = pk.parse_session(data)
                    if info["track"] is None:
                        info["track"] = s.get("trackId")
                        info["total"] = s.get("totalLaps")
                        info["weather"] = s.get("weatherId")
                elif pid == 2:
                    ld = pk.parse_lap_data(data, idx)
                    prev = dict(snap)
                    cur_lap = ld.get("currentLapNum")
                    if cur_lap is not None and (not laps or laps[-1]["lap"] != cur_lap):
                        if laps:
                            laps[-1]["end"] = prev
                        laps.append({"lap": cur_lap, "lastMs": ld.get("lastLapTimeMs"),
                                     "start": dict(snap), "end": None})
                elif pid == 7:
                    st = pk.parse_car_status(data, idx)
                    snap["cmp"] = st.get("visualTyreCompound") or st.get("actualTyreCompound")
                    snap["age"] = st.get("tyresAgeLaps")
                    snap["fuel"] = st.get("fuelInTankKg")
                elif pid == 10:
                    dm = pk.parse_car_damage(data, idx)
                    snap["wear"] = dm.get("tyresWearPercent")
            except Exception:
                continue
    if laps:
        laps[-1]["end"] = prev or snap
    return info, laps, n


def show(path, info, laps):
    print("=" * 78)
    print(os.path.basename(path), " packages=%d" % 0)
    print("track=%s totalLaps=%s weather=%s" % (info["track"], info["total"], info["weather"]))
    by = {}
    for L in laps:
        e = L.get("end") or {}
        cmp_ = e.get("cmp")
        if L.get("lastMs") is None or L["lastMs"] <= 0:
            continue
        rec = (L["lap"], L["lastMs"] / 1000.0, e.get("age"), e.get("wear"), e.get("fuel"))
        by.setdefault(cmp_, []).append(rec)
    for cmp_, rows in by.items():
        print("  配方 %s（%d 圈）" % (COMPOUND.get(cmp_, cmp_), len(rows)))
        print("    %-4s %-9s %-5s %-10s %-7s" % ("圈", "圈速", "胎龄", "后轮磨损", "油"))
        for lap, t, age, wear, fuel in rows:
            w = "-"
            if isinstance(wear, (list, tuple)) and len(wear) >= 2:
                w = "%.1f%%" % max(wear[0], wear[1])
            print("    %-4d %.3f     %-5s %-10s %-7s" % (lap, t, age if age is not None else "-", w,
                                                         ("%.1f" % fuel) if fuel else "-"))


def main():
    for p in sys.argv[1:]:
        info, laps, n = scan(p)
        show(p, info, laps)
        print("  包数（读到的）: ", n)


if __name__ == "__main__":
    main()
