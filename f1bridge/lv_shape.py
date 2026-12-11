# -*- coding: utf-8 -*-
"""拉斯维加斯赛道形状图（无底图，坐标来自遥测，形状精确）+ 分段速度着色。"""
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def load(path):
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
    segs = [[]]
    for r in rows:
        if segs[-1] and r["t"] < segs[-1][-1]["t"] - 1:
            segs.append([])
        segs[-1].append(r)
    for seg in reversed(segs):
        for lap in sorted({r.get("lap") for r in seg if r.get("lap")}, reverse=True):
            p = [r for r in seg if r.get("lap") == lap and r.get("x") is not None and r.get("dist") is not None]
            if len(p) < 500:
                continue
            p.sort(key=lambda r: r["t"])
            if p[0]["dist"] < 0 or p[-1]["dist"] - p[0]["dist"] < 5500:
                continue
            if max(q["x"] for q in p) - min(q["x"] for q in p) < 800:
                continue
            return p
    return []


def main():
    pts = load(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "trace", "trace_20261209_222209.jsonl"))
    if not pts:
        print("没找到完整圈"); return
    W, H, PAD = 700, 900, 70
    xs = [p["x"] for p in pts]; zs = [p["z"] for p in pts]
    x0, x1, z0, z1 = min(xs), max(xs), min(zs), max(zs)
    s = min((W - 2*PAD) / (x1 - x0), (H - 2*PAD) / (z1 - z0))
    ox = PAD + ((W - 2*PAD) - (x1 - x0)*s) / 2
    oy = PAD + ((H - 2*PAD) - (z1 - z0)*s) / 2

    def T(p):
        return ox + (p["x"] - x0)*s, H - oy - (p["z"] - z0)*s

    # 抽稀 + 断点：相邻采样点若在平面上相距 > 60 米，说明中间丢帧了，
    # 必须断开，否则会画成一条横穿建筑的直线（用户当场指出过这个假象）。
    keep, last = [], None
    for p in pts:
        if last is None or p["dist"] - last >= 8:
            keep.append(p); last = p["dist"]
    if keep[-1] is not pts[-1]:
        keep.append(pts[-1])
    chunks, cur = [], [keep[0]]
    for a, b in zip(keep, keep[1:]):
        if math.hypot(b["x"] - a["x"], b["z"] - a["z"]) > 60:
            chunks.append(cur); cur = [b]
        else:
            cur.append(b)
    chunks.append(cur)
    keep = chunks

    def col(v):
        if v < 120: return "#ff3b30"
        if v < 200: return "#ff9500"
        if v < 260: return "#ffd60a"
        return "#30d158"

    out = ['<svg viewBox="0 0 %d %d" xmlns="http://www.w3.org/2000/svg">' % (W, H),
           '<rect width="%d" height="%d" fill="#0d1117"/>' % (W, H)]
    for ck in keep:
        if len(ck) < 2:
            continue
        poly = " ".join("%.1f,%.1f" % T(p) for p in ck)
        out.append('<polyline points="%s" fill="none" stroke="#1f2630" stroke-width="16" stroke-linejoin="round" stroke-linecap="round"/>' % poly)
    for ck in keep:
        seg, cur = [ck[0]], col(ck[0]["spd"] or 0)
        for p in ck[1:]:
            k = col(p["spd"] or 0)
            if k != cur:
                if len(seg) >= 2:
                    out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="9" stroke-linejoin="round" stroke-linecap="round"/>'
                               % (" ".join("%.1f,%.1f" % T(q) for q in seg), cur))
                seg, cur = [seg[-1], p], k
            else:
                seg.append(p)
        if len(seg) >= 2:
            out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="9" stroke-linejoin="round" stroke-linecap="round"/>'
                       % (" ".join("%.1f,%.1f" % T(q) for q in seg), cur))
    a, b = T(pts[0])
    out.append('<circle cx="%.1f" cy="%.1f" r="10" fill="#fff" stroke="#000" stroke-width="3"/>' % (a, b))
    out.append('<text x="%.1f" y="%.1f" fill="#fff" font-size="15" font-family="sans-serif" font-weight="bold">起点/终点</text>' % (a + 14, b + 5))
    for d in range(1000, 6300, 1000):
        n = min(pts, key=lambda q: abs(q["dist"] - d))
        x, y = T(n)
        out.append('<circle cx="%.1f" cy="%.1f" r="5" fill="#fff" stroke="#000" stroke-width="2"/>' % (x, y))
        out.append('<text x="%.1f" y="%.1f" fill="#e6edf3" font-size="14" font-family="sans-serif">%dm</text>' % (x + 10, y - 8, d))
    out.append("</svg>")
    svg = "\n".join(out)

    html = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>拉斯维加斯 · 赛道形状与速度分布</title>
<style>body{margin:0;background:#0d1117;color:#e6edf3;font-family:"Segoe UI","Microsoft YaHei",sans-serif;padding:18px}
h1{font-size:19px;margin:0 0 4px}.sub{color:#8b949e;font-size:13px;margin-bottom:10px;line-height:1.6}
svg{width:100%;max-width:760px;height:auto;display:block}
.lg{font-size:13px;color:#8b949e;margin:8px 0 4px}.k{display:inline-block;width:16px;height:6px;border-radius:2px;vertical-align:middle;margin:0 6px 0 16px}
</style></head><body><h1>拉斯维加斯 · 赛道形状与速度分布</h1>
<div class="sub">圈 9，__N__ 帧，dist 0–6200 m（闭环）｜坐标来自游戏世界坐标，形状精确</div>
<div class="lg"><span class="k" style="background:#30d158"></span>&gt;260 km/h<span class="k" style="background:#ffd60a"></span>200–260<span class="k" style="background:#ff9500"></span>120–200<span class="k" style="background:#ff3b30"></span>&lt;120</div>
__SVG__
</body></html>"""
    html = html.replace("__N__", str(len(pts))).replace("__SVG__", svg)
    p = os.path.join(HERE, "map", "lv_shape.html")
    open(p, "w", encoding="utf-8").write(html)
    print("写出", p, "%.0f KB" % (os.path.getsize(p) / 1024))


if __name__ == "__main__":
    main()
