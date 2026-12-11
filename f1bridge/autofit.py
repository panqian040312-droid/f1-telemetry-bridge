# -*- coding: utf-8 -*-
"""自动对齐：把官方 gates 中心线贴到卫星图的路网上，网格搜索最优经纬度+缩放。

做法：
  1. 拼接 z17 瓦片成一张大图
  2. Canny 提边缘 → distanceTransform，得到「每个像素离最近边缘多远」的查找表
  3. 给一组 (lat, lon, scale)，把 454 个 gate 投影到像素，取这些点处的距离平均值
  4. 平均值越小 = 行车线越贴合路网 → 那组参数就是最优

这样不靠人猜中心点，靠数据说话。搜索完把参数写进 map/align_lv.json。
"""
import glob
import json
import math
import os
import sys

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
Z = 17
TX0, TY0, TX1, TY1 = 23602, 51412, 23611, 51425


def build_base():
    W = (TX1 - TX0 + 1) * 256
    H = (TY1 - TY0 + 1) * 256
    img = np.zeros((H, W, 3), np.uint8)
    n = 0
    for tx in range(TX0, TX1 + 1):
        for ty in range(TY0, TY1 + 1):
            p = os.path.join(HERE, "map", "tiles", "%d_%d_%d.png" % (Z, tx, ty))
            im = cv2.imread(p)
            if im is None:
                continue
            if im.shape[0] != 256 or im.shape[1] != 256:
                im = cv2.resize(im, (256, 256))
            img[(ty - TY0) * 256:(ty - TY0 + 1) * 256, (tx - TX0) * 256:(tx - TX0 + 1) * 256] = im
            n += 1
    print("拼接瓦片 %d 张 -> %dx%d" % (n, W, H))
    return img


def build_dist(img):
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    edges = cv2.Canny(gray, 45, 130)
    # 道路边缘一般是长条，先膨胀让"路边"变成一宽带，容差更大
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=1)
    inv = 255 - edges
    d = cv2.distanceTransform(inv, cv2.DIST_L2, 5)
    print("边缘像素 %d 个" % int((edges > 0).sum()))
    return d


def load_gates():
    d = json.load(open(os.path.join(HERE, "map", "spline_31.json"), encoding="utf-8"))
    g = d["track"]["gates"]["gate"]
    return np.array([[x["position"]["x"], x["position"]["z"]] for x in g], dtype=np.float64)


def project(gates, xc, zc, lat_c, lon_c, scale, flip_z=True):
    """游戏坐标 → 瓦片像素坐标。"""
    n = 2.0 ** Z
    m_lon = 111320.0 * math.cos(math.radians(lat_c)) * scale
    m_lat = 110540.0 * scale
    dx = gates[:, 0] - xc
    dz = gates[:, 1] - zc
    if flip_z:
        dz = -dz
    lon = lon_c + dx / m_lon
    lat = lat_c + dz / m_lat
    fx = (lon + 180.0) / 360.0 * n
    fy = (1.0 - np.log(np.tan(np.radians(lat)) + 1 / np.cos(np.radians(lat))) / np.pi) / 2.0 * n
    return ((fx - TX0) * 256).astype(np.int32), ((fy - TY0) * 256).astype(np.int32)


def score(dist, xs, ys, H, W):
    ok = (xs >= 0) & (xs < W) & (ys >= 0) & (ys < H)
    if ok.sum() < len(xs) * 0.9:
        return 1e9
    return float(dist[ys[ok], xs[ok]].mean())


def search(dist, gates, H, W):
    xc = (gates[:, 0].min() + gates[:, 0].max()) / 2.0
    zc = (gates[:, 1].min() + gates[:, 1].max()) / 2.0
    best = None
    # 粗搜
    for lat in np.arange(36.108, 36.124, 0.0008):
        for lon in np.arange(-115.178, -115.154, 0.0008):
            for sc in (0.68, 0.72, 0.76, 0.80, 0.84):
                for fz in (True, False):
                    xs, ys = project(gates, xc, zc, float(lat), float(lon), sc, fz)
                    s = score(dist, xs, ys, H, W)
                    if best is None or s < best[0]:
                        best = (s, float(lat), float(lon), sc, fz)
    print("粗搜最优: 距离 %.2f px | lat %.5f lon %.5f scale %.2f flipZ %s" % best)
    # 细搜
    s0, lat0, lon0, sc0, fz0 = best
    for lat in np.arange(lat0 - 0.0008, lat0 + 0.0008, 0.00015):
        for lon in np.arange(lon0 - 0.0008, lon0 + 0.0008, 0.00015):
            for sc in np.arange(max(0.5, sc0 - 0.05), sc0 + 0.05, 0.01):
                xs, ys = project(gates, xc, zc, float(lat), float(lon), float(sc), fz0)
                s = score(dist, xs, ys, H, W)
                if s < best[0]:
                    best = (s, float(lat), float(lon), float(sc), fz0)
    print("细搜最优: 距离 %.2f px | lat %.5f lon %.5f scale %.3f flipZ %s" % best)
    return best, xc, zc


def main():
    img = build_base()
    dist = build_dist(img)
    gates = load_gates()
    best, xc, zc = search(dist, gates, img.shape[0], img.shape[1])
    out = {"z": Z, "tx0": TX0, "ty0": TY0, "tx1": TX1, "ty1": TY1,
           "lat": round(best[1], 6), "lon": round(best[2], 6), "scale": round(best[3], 4),
           "flip_z": bool(best[4]), "score_px": round(best[0], 2),
           "xc": round(float(xc), 3), "zc": round(float(zc), 3)}
    p = os.path.join(HERE, "map", "align_31.json")
    json.dump(out, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("参数已写入", p)
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
