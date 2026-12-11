# -*- coding: utf-8 -*-
"""把遥测轨迹叠到拉斯维加斯卫星底图上。

对齐思路：
  遥测给的是游戏世界坐标 x/z（米），没有经纬度。拉斯维加斯街道赛道的实际占地
  约 1.2 km × 2.0 km（Strip 与 Koval Lane 之间的细长环），和遥测包围盒吻合。
  所以用「包围盒中心 = 赛道地理中心 + 按米换算经纬度」做线性映射，
  再看轨迹有没有落在道路上，不对就调 OFFSET / FLIP。

底图瓦片是 z=15 的 Esri World Imagery，缓存在 map/tiles/。
"""
import base64
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
Z = 15
TX0, TY0, TX1, TY1 = 5900, 12852, 5903, 12858

# 赛道地理中心（先按 Strip 与 Koval 之间估），以及映射参数
LAT_C, LON_C = 36.1050, -115.1630
FLIP_X = False     # x 轴是否需要反向
FLIP_Z = False     # z 轴是否需要反向


def deg2px(lat, lon):
    """经纬度 → 底图像素坐标（Web Mercator）。"""
    n = 2.0 ** Z
    fx = (lon + 180.0) / 360.0 * n
    fy = (1.0 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2.0 * n
    return (fx - TX0) * 256, (fy - TY0) * 256


def pick_lap(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                d = json.loads(line)
            except Exception:
                continue
            if d.get("t") is None:
                continue
            rows.append(d)
    # 最后一段（最后一场）
    segs = [[]]
    for r in rows:
        if segs[-1] and r["t"] < segs[-1][-1]["t"] - 1:
            segs.append([])
        segs[-1].append(r)
    best = None
    for seg in segs:
        for lap in sorted({r.get("lap") for r in seg if r.get("lap")}):
            pts = [r for r in seg if r.get("lap") == lap and r.get("x") is not None
                   and r.get("dist") is not None and 0 <= r["dist"] <= 6300]
            if len(pts) > 400:
                span = max(p["dist"] for p in pts) - min(p["dist"] for p in pts)
                if best is None or span > best[0]:
                    best = (span, pts)
    return best[1] if best else []


def build(pts):
    xs = [p["x"] for p in pts]
    zs = [p["z"] for p in pts]
    xc = (min(xs) + max(xs)) / 2.0
    zc = (min(zs) + max(zs)) / 2.0
    m_per_lon = 111320.0 * math.cos(math.radians(LAT_C))
    m_per_lat = 110540.0

    W = (TX1 - TX0 + 1) * 256
    H = (TY1 - TY0 + 1) * 256
    out = ['<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
           'width="%d" height="%d">' % (W, H)]
    for tx in range(TX0, TX1 + 1):
        for ty in range(TY0, TY1 + 1):
            p = os.path.join(HERE, "map", "tiles", "%d_%d_%d.png" % (Z, tx, ty))
            if not os.path.exists(p):
                continue
            b = base64.b64encode(open(p, "rb").read()).decode()
            out.append('<image x="%d" y="%d" width="256" height="256" '
                       'xlink:href="data:image/png;base64,%s"/>' % ((tx - TX0) * 256, (ty - TY0) * 256, b))

    # 轨迹：先做一层黑描边，再按速度上色
    coords = []
    for p in pts:
        dx = -(p["x"] - xc) if FLIP_X else (p["x"] - xc)
        dz = -(p["z"] - zc) if FLIP_Z else (p["z"] - zc)
        lon = LON_C + dx / m_per_lon
        lat = LAT_C + dz / m_per_lat
        px, py = deg2px(lat, lon)
        coords.append((px, py, p.get("spd") or 0, p["dist"]))

    poly = " ".join("%.1f,%.1f" % (c[0], c[1]) for c in coords)
    out.append('<polyline points="%s" fill="none" stroke="#000" stroke-opacity="0.55" '
               'stroke-width="9" stroke-linejoin="round" stroke-linecap="round"/>' % poly)
    # 按速度分段上色：<200 红、200-260 橙、>260 绿
    def col(s):
        if s < 120:
            return "#ff3b30"
        if s < 200:
            return "#ff9500"
        if s < 260:
            return "#ffd60a"
        return "#30d158"
    seg, cur = [], None
    for c in coords:
        k = col(c[2])
        if k != cur:
            if len(seg) >= 2:
                out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="5" '
                           'stroke-linejoin="round"/>' % (" ".join("%.1f,%.1f" % (q[0], q[1]) for q in seg), cur))
            seg = [seg[-1], c] if seg else [c]
            cur = k
        else:
            seg.append(c)
    if len(seg) >= 2 and cur:
        out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="5"/>'
                   % (" ".join("%.1f,%.1f" % (q[0], q[1]) for q in seg), cur))
    # 起终点 + 距离刻度
    p0 = coords[0]
    out.append('<circle cx="%.1f" cy="%.1f" r="8" fill="#fff" stroke="#000" stroke-width="2"/>' % (p0[0], p0[1]))
    for d in range(1000, 6300, 1000):
        near = min(coords, key=lambda c: abs(c[3] - d))
        out.append('<circle cx="%.1f" cy="%.1f" r="4" fill="#fff" stroke="#000"/>' % (near[0], near[1]))
        out.append('<text x="%.1f" y="%.1f" fill="#fff" font-size="16" font-family="sans-serif" '
                   'stroke="#000" stroke-width="3" paint-order="stroke">%dm</text>' % (near[0] + 10, near[1] - 8, d))
    out.append("</svg>")
    return "\n".join(out), coords


if __name__ == "__main__":
    trace = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "trace", "trace_20261210_154951.jsonl")
    pts = pick_lap(trace)
    print("取到帧", len(pts))
    svg, coords = build(pts)
    path = os.path.join(HERE, "map", "lv_track.svg")
    open(path, "w", encoding="utf-8").write(svg)
    print("写出", path, "%.0f KB" % (os.path.getsize(path) / 1024))
    print("像素范围 x %.0f-%.0f  y %.0f-%.0f" % (
        min(c[0] for c in coords), max(c[0] for c in coords),
        min(c[1] for c in coords), max(c[1] for c in coords)))
