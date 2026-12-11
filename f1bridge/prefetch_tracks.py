# -*- coding: utf-8 -*-
"""一次性把所有赛道的卫星瓦片下到本地，以后谁都不用再联网。

目录结构：
    map/tracks/<trackId>/meta.json     中心点、z、瓦片范围、瓦片文件名
    map/tracks/<trackId>/<z>_<x>_<y>.png

坐标是各赛道的地理中心（人工整理，误差几十到几百米）。瓦片范围给 ±2 km，
足够把 6 km 级别的赛道整个盖住；不够就把 SPAN_KM 调大重跑（已下载的会跳过）。

用法：
    python prefetch_tracks.py          # 全部
    python prefetch_tracks.py 31       # 只下拉斯维加斯
"""
import json
import math
import os
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "map", "tracks")
Z = 16            # 1.93 m/px
SPAN_KM = 2.6     # 中心到边缘的距离
TILE_URL = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/%d/%d/%d"

# trackId: (中文名, 纬度, 经度)
TRACKS = {
    0:  ("墨尔本 Albert Park", -37.8497, 144.9683),
    2:  ("上海国际赛车场", 31.3389, 121.2200),
    3:  ("巴林 Sakhir", 26.0325, 50.5106),
    4:  ("加泰罗尼亚", 41.5700, 2.2611),
    5:  ("摩纳哥", 43.7347, 7.4206),
    6:  ("蒙特利尔 Gilles Villeneuve", 45.5000, -73.5225),
    7:  ("银石", 52.0786, -1.0169),
    9:  ("匈牙利 Hungaroring", 47.5789, 19.2486),
    10: ("斯帕 Spa", 50.4372, 5.9714),
    11: ("蒙扎", 45.6156, 9.2811),
    12: ("新加坡 Marina Bay", 1.2914, 103.8640),
    13: ("铃鹿", 34.8431, 136.5406),
    14: ("阿布扎比 Yas Marina", 24.4672, 54.6031),
    15: ("奥斯汀 COTA", 30.1328, -97.6411),
    16: ("英特拉格斯", -23.7017, -46.6969),
    17: ("红牛环", 47.2197, 14.7647),
    19: ("墨西哥城", 19.4042, -99.0906),
    20: ("巴库", 40.3725, 49.8533),
    26: ("赞德福特", 52.3888, 4.5408),
    27: ("伊莫拉", 44.3411, 11.7131),
    29: ("吉达", 21.6319, 39.1044),
    30: ("迈阿密", 25.9581, -80.2389),
    31: ("拉斯维加斯", 36.1145, -115.1650),
    32: ("卢赛尔 Losail", 25.4900, 51.4542),
}


def deg2num(lat, lon, z):
    n = 2.0 ** z
    x = (lon + 180.0) / 360.0 * n
    y = (1.0 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2.0 * n
    return x, y


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read()


def do_track(tid, name, lat, lon):
    d = os.path.join(OUT, str(tid))
    os.makedirs(d, exist_ok=True)
    meta_p = os.path.join(d, "meta.json")
    if os.path.exists(meta_p):
        try:
            m = json.load(open(meta_p, encoding="utf-8"))
            if m.get("z") == Z and m.get("done"):
                print("  [跳过] %s 已有 %d 张" % (name, m.get("tiles", 0)))
                return m.get("tiles", 0)
        except Exception:
            pass

    dlat = SPAN_KM / 110.54
    dlon = SPAN_KM / (111.32 * math.cos(math.radians(lat)))
    x0, y0 = deg2num(lat + dlat, lon - dlon, Z)
    x1, y1 = deg2num(lat - dlat, lon + dlon, Z)
    tx0, ty0, tx1, ty1 = int(x0), int(y0), int(x1), int(y1)
    total = (tx1 - tx0 + 1) * (ty1 - ty0 + 1)
    print("  %s  z%d %d×%d = %d 张" % (name, Z, tx1 - tx0 + 1, ty1 - ty0 + 1, total))
    ok = 0
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            p = os.path.join(d, "%d_%d_%d.png" % (Z, tx, ty))
            if os.path.exists(p) and os.path.getsize(p) > 1024:
                ok += 1
                continue
            try:
                open(p, "wb").write(fetch(TILE_URL % (Z, ty, tx)))
                ok += 1
            except Exception as e:
                print("    失败 %d/%d: %s" % (tx, ty, e))
    json.dump({"id": tid, "name": name, "lat": lat, "lon": lon, "z": Z,
               "x0": tx0, "y0": ty0, "x1": tx1, "y1": ty1,
               "tiles": ok, "done": ok == total},
              open(meta_p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return ok


def main():
    only = None
    if len(sys.argv) > 1:
        only = {int(x) for x in sys.argv[1:]}
    total = 0
    for tid in sorted(TRACKS):
        if only and tid not in only:
            continue
        name, lat, lon = TRACKS[tid]
        total += do_track(tid, name, lat, lon)
    print("完成，累计 %d 张瓦片，位置 %s" % (total, OUT))


if __name__ == "__main__":
    main()
