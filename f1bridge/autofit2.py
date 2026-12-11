# -*- coding: utf-8 -*-
"""用 OSM 路网做配准：把官方 gates 拟合到道路网络上。

思路：
  1. 把 bbox 内所有 highway=* 的 way 画成掩膜（白线）
  2. distanceTransform → 每个像素离最近道路多远
  3. 遍历 (lat, lon)，把 gates 投影上去，取 gates 各点处的距离均值
  4. 均值最小的那组参数 = gates 最贴合路网的位置

这比之前用 Canny 边缘靠谱：Canny 会把建筑轮廓也算进去，路网掩膜是纯道路。
"""
import json
import math
import os
import sys
import xml.etree.ElementTree as ET

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
Z = 17
TX0, TY0, TX1, TY1 = 23586, 51412, 23611, 51437
W = (TX1 - TX0 + 1) * 256
H = (TY1 - TY0 + 1) * 256


def deg2px(lat, lon):
    n = 2.0 ** Z
    fx = (lon + 180.0) / 360.0 * n
    fy = (1.0 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2.0 * n
    return (fx - TX0) * 256, (fy - TY0) * 256


def build_road_mask():
    mask = np.zeros((H, W), np.uint8)
    root = ET.parse(os.path.join(HERE, "map", "osm_raw.xml")).getroot()
    nodes = {n.get("id"): (float(n.get("lat")), float(n.get("lon"))) for n in root.findall("node")}
    n = 0
    for w in root.findall("way"):
        tags = {t.get("k"): t.get("v") for t in w.findall("tag")}
        if not tags.get("highway"):
            continue
        pts = [nodes[nd.get("ref")] for nd in w.findall("nd") if nd.get("ref") in nodes]
        if len(pts) < 2:
            continue
        for a, b in zip(pts, pts[1:]):
            p, q = deg2px(*a), deg2px(*b)
            cv2.line(mask, (int(p[0]), int(p[1])), (int(q[0]), int(q[1])), 255, 5)
        n += 1
    print("路网 way %d 条，掩膜覆盖率 %.1f%%" % (n, 100.0 * (mask > 0).sum() / mask.size))
    return mask


def load_gates():
    d = json.load(open(os.path.join(HERE, "map", "spline_31.json"), encoding="utf-8"))
    g = [(x["position"]["x"], x["position"]["z"]) for x in d["track"]["gates"]["gate"]]
    chunk, cur = [], [g[0]]
    for a, b in zip(g, g[1:]):
        if math.hypot(b[0] - a[0], b[1] - a[1]) > 60:
            chunk.append(cur); cur = [b]
        else:
            cur.append(b)
    chunk.append(cur)
    return np.array(max(chunk, key=lambda c: sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(c, c[1:]))), dtype=np.float64)


def project(G, xc, zc, lat_c, lon_c, sx, sz, rot):
    m_lon = 111320.0 * math.cos(math.radians(lat_c)) * sx
    m_lat = 110540.0 * sz
    dx = G[:, 0] - xc
    dz = -(G[:, 1] - zc)
    a = math.radians(rot)
    ca, sa = math.cos(a), math.sin(a)
    rx = dx * ca - dz * sa
    rz = dx * sa + dz * ca
    lat = lat_c + rz / m_lat
    lon = lon_c + rx / m_lon
    fxn = 2.0 ** Z
    fx = (lon + 180.0) / 360.0 * fxn
    fy = (1.0 - np.log(np.tan(np.radians(lat)) + 1 / np.cos(np.radians(lat))) / np.pi) / 2.0 * fxn
    return ((fx - TX0) * 256).astype(np.int32), ((fy - TY0) * 256).astype(np.int32)


def score(dist, xs, ys):
    ok = (xs >= 0) & (xs < W) & (ys >= 0) & (ys < H)
    if ok.sum() < len(xs) * 0.95:
        return 1e9
    return float(dist[ys[ok], xs[ok]].mean())


def main():
    mask = build_road_mask()
    dist = cv2.distanceTransform(255 - mask, cv2.DIST_L2, 5)
    G = load_gates()
    xc = (G[:, 0].min() + G[:, 0].max()) / 2.0
    zc = (G[:, 1].min() + G[:, 1].max()) / 2.0
    print("gates %d 点，中心 (%.0f, %.0f)" % (len(G), xc, zc))

    best = None
    for lat in np.arange(36.104, 36.126, 0.0006):
        for lon in np.arange(-115.182, -115.152, 0.0006):
            for sx in (0.75, 0.85, 0.95, 1.0):
                xs, ys = project(G, xc, zc, float(lat), float(lon), sx, sx, 6.7)
                s = score(dist, xs, ys)
                if best is None or s < best[0]:
                    best = (s, float(lat), float(lon), sx)
    print("粗搜: 距离 %.1f px | lat %.5f lon %.5f scale %.2f" % best)

    s0, lat0, lon0, sc0 = best
    for lat in np.arange(lat0 - 0.0006, lat0 + 0.0006, 0.00012):
        for lon in np.arange(lon0 - 0.0006, lon0 + 0.0006, 0.00012):
            for sc in np.arange(sc0 - 0.08, sc0 + 0.08, 0.02):
                for rot in (0.0, 6.7, -6.7, 13.0, -13.0):
                    xs, ys = project(G, xc, zc, float(lat), float(lon), float(sc), float(sc), rot)
                    s = score(dist, xs, ys)
                    if s < best[0]:
                        best = (s, float(lat), float(lon), float(sc))
    print("细搜: 距离 %.1f px | lat %.6f lon %.6f scale %.3f" % best)

    cfg = json.load(open(os.path.join(HERE, "map", "align_31.json"), encoding="utf-8"))
    cfg.update({"lat": round(best[1], 6), "lon": round(best[2], 6),
                "scale_x": round(best[3], 4), "scale_z": round(best[3], 4),
                "rot_deg": 6.7, "score_px": round(best[0], 2), "xc": float(xc), "zc": float(zc)})
    json.dump(cfg, open(os.path.join(HERE, "map", "align_31.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps(cfg, ensure_ascii=False))


if __name__ == "__main__":
    main()
