# -*- coding: utf-8 -*-
"""拉斯维加斯赛道纯几何图（不依赖卫星底图）。

坐标全部来自 Racenet 官方 gates（346 点，6140 m）和你的遥测。
赛道形状与游戏里完全一致——没有底图，所以不存在"贴不上去"的问题。
"""
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def load_main_gates():
    d = json.load(open(os.path.join(HERE, "map", "spline_31.json"), encoding="utf-8"))
    g = d["track"]["gates"]["gate"]
    pts = [(x["position"]["x"], x["position"]["z"]) for x in g]
    chunk, cur = [], [pts[0]]
    for a, b in zip(pts, pts[1:]):
        if math.hypot(b[0] - a[0], b[1] - a[1]) > 60:
            chunk.append(cur); cur = [b]
        else:
            cur.append(b)
    chunk.append(cur)
    return max(chunk, key=lambda c: sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(c, c[1:])))


def load_lap(trace):
    rows = []
    with open(trace, encoding="utf-8") as f:
        for line in f:
            try:
                d = json.loads(line)
            except Exception:
                continue
            if d.get("t") is None:
                continue
            rows.append(d)
    rows.sort(key=lambda r: r["t"])
    segs = [[]]
    for r in rows:
        if segs[-1] and r["t"] < segs[-1][-1]["t"] - 1:
            segs.append([])
        segs[-1].append(r)
    best = None
    for seg in segs:
        for lap in sorted({r.get("lap") for r in seg if r.get("lap")}):
            p = [r for r in seg if r.get("lap") == lap and r.get("x") is not None and r.get("dist") is not None]
            if not (1500 <= len(p) <= 5200):
                continue
            p.sort(key=lambda r: r["t"])
            dx = max(q["x"] for q in p) - min(q["x"] for q in p)
            dz = max(q["z"] for q in p) - min(q["z"] for q in p)
            if 900 <= dx <= 1400 and 1600 <= dz <= 2200 and max(q["dist"] for q in p) - min(q["dist"] for q in p) >= 5500:
                if best is None or len(p) > len(best):
                    best = p
    return best or []


def main():
    trace = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "trace", "trace_20261209_222209.jsonl")
    gates = load_main_gates()
    lap = load_lap(trace)
    print("gates %d 点 | 遥测 %d 帧" % (len(gates), len(lap)))

    allx = [g[0] for g in gates] + [p["x"] for p in lap]
    allz = [g[1] for g in gates] + [p["z"] for p in lap]
    x0, x1, z0, z1 = min(allx), max(allx), min(allz), max(allz)

    W, H, PAD = 620, 940, 46
    s = min((W - 2 * PAD) / (x1 - x0), (H - 2 * PAD) / (z1 - z0))
    ox = (W - (x1 - x0) * s) / 2
    oy = (H - (z1 - z0) * s) / 2

    def T(x, z):
        return ox + (x - x0) * s, H - oy - (z - z0) * s

    def col(v):
        if v < 120: return "#ff3b30"
        if v < 200: return "#ff9500"
        if v < 260: return "#ffd60a"
        return "#30d158"

    out = ['<svg viewBox="0 0 %d %d" width="%d" height="%d" xmlns="http://www.w3.org/2000/svg">' % (W, H, W, H),
           '<rect width="%d" height="%d" fill="#0d1117"/>' % (W, H)]

    # 官方行车线：深灰底 + 浅灰线
    gp = [T(*g) for g in gates]
    out.append('<polyline points="%s" fill="none" stroke="#161b22" stroke-width="20" stroke-linejoin="round" stroke-linecap="round"/>'
               % " ".join("%.1f,%.1f" % p for p in gp))
    out.append('<polyline points="%s" fill="none" stroke="#4b5563" stroke-width="10" stroke-linejoin="round" stroke-linecap="round"/>'
               % " ".join("%.1f,%.1f" % p for p in gp))

    # 遥测：按速度着色
    keep, last = [], None
    for p in lap:
        if last is None or p["dist"] - last >= 5:
            keep.append(p); last = p["dist"]
    chunks, cur = [], [keep[0]]
    for a, b in zip(keep, keep[1:]):
        if math.hypot(b["x"] - a["x"], b["z"] - a["z"]) > 60:
            chunks.append(cur); cur = [b]
        else:
            cur.append(b)
    chunks.append(cur)
    for ck in chunks:
        seg, c0 = [ck[0]], col(ck[0]["spd"] or 0)
        for p in ck[1:]:
            c = col(p["spd"] or 0)
            if c != c0:
                if len(seg) >= 2:
                    out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="6" stroke-linejoin="round"/>'
                               % (" ".join("%.1f,%.1f" % T(q["x"], q["z"]) for q in seg), c0))
                seg, c0 = [seg[-1], p], c
            else:
                seg.append(p)
        if len(seg) >= 2:
            out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="6" stroke-linejoin="round"/>'
                       % (" ".join("%.1f,%.1f" % T(q["x"], q["z"]) for q in seg), c0))

    # 距离刻度（沿 gates 累计）
    acc, marks = 0.0, []
    for a, b in zip(gates, gates[1:]):
        acc += math.hypot(b[0] - a[0], b[1] - a[1])
        marks.append((acc, b))
    for d in range(500, 6200, 500):
        near = min(marks, key=lambda m: abs(m[0] - d))
        x, y = T(*near[1])
        big = d % 1000 == 0
        out.append('<circle cx="%.1f" cy="%.1f" r="%d" fill="#e6edf3"/>' % (x, y, 4 if big else 2.5))
        if big:
            out.append('<text x="%.1f" y="%.1f" fill="#8b949e" font-size="13" font-family="sans-serif">%dm</text>'
                       % (x + 8, y - 6, d))

    # 弯角标注（方向变化 >30°，沿赛道顺序编号）
    dists = [0.0]
    for a, b in zip(gates, gates[1:]):
        dists.append(dists[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    def _hd(i, j):
        return math.atan2(gates[j][1] - gates[i][1], gates[j][0] - gates[i][0])
    corners, lastd = [], -999
    for i in range(4, len(gates) - 4, 2):
        h1, h2 = _hd(i - 4, i), _hd(i, i + 4)
        da = (h2 - h1 + math.pi) % (2 * math.pi) - math.pi
        if abs(da) > math.radians(30) and dists[i] - lastd > 60:
            lastd = dists[i]
            corners.append((dists[i], gates[i], math.degrees(da)))
    for k, (dd, pt, ang) in enumerate(corners, 1):
        cx, cy = T(*pt)
        out.append('<circle cx="%.1f" cy="%.1f" r="13" fill="#1f6feb" stroke="#fff" stroke-width="2"/>' % (cx, cy))
        out.append('<text x="%.1f" y="%.1f" fill="#fff" font-size="12" font-family="sans-serif" '
                   'font-weight="bold" text-anchor="middle">T%d</text>' % (cx, cy + 4, k))
        out.append('<text x="%.1f" y="%.1f" fill="#8b949e" font-size="10" font-family="sans-serif" '
                   'text-anchor="middle">%s%d°</text>' % (cx, cy + 26, 'R' if ang < 0 else 'L', abs(ang)))
    # 起终点
    sx, sy = T(*gates[0])
    out.append('<circle cx="%.1f" cy="%.1f" r="9" fill="#fff" stroke="#000" stroke-width="3"/>' % (sx, sy))
    out.append('<text x="%.1f" y="%.1f" fill="#e6edf3" font-size="14" font-family="sans-serif" font-weight="bold">起终点</text>'
               % (sx + 14, sy + 5))

    out.append('<text x="18" y="30" fill="#e6edf3" font-size="17" font-family="sans-serif" font-weight="bold">拉斯维加斯 · 官方行车线</text>')
    out.append('<text x="18" y="52" fill="#8b949e" font-size="12.5" font-family="sans-serif">346 个 gate，6140 m｜彩色=你的第 9 圈速度</text>')
    out.append("</svg>")
    svg = "\n".join(out)

    html = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>拉斯维加斯赛道</title>
<style>body{margin:0;background:#0d1117;color:#e6edf3;font-family:"Segoe UI","Microsoft YaHei",sans-serif;padding:14px}
.lg{font-size:13px;color:#8b949e;margin:6px 0 10px}
.k{display:inline-block;width:16px;height:6px;border-radius:2px;vertical-align:middle;margin:0 6px 0 16px}
svg{width:100%;max-width:680px;height:auto;display:block}
</style></head><body>
<div class="lg"><span class="k" style="background:#30d158"></span>&gt;260<span class="k" style="background:#ffd60a"></span>200–260<span class="k" style="background:#ff9500"></span>120–200<span class="k" style="background:#ff3b30"></span>&lt;120 km/h</div>
__SVG__
</body></html>"""
    p = os.path.join(HERE, "map", "lv_clean.html")
    open(p, "w", encoding="utf-8").write(html.replace("__SVG__", svg))
    print("写出", p, "%.0f KB" % (os.path.getsize(p) / 1024))


if __name__ == "__main__":
    main()
