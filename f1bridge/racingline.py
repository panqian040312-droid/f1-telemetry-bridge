# -*- coding: utf-8 -*-
"""racingline —— 由赛道中心线算一条「几何参考走线」。

⚠️ 已被 racenet.py 取代，别再用来做分析。

作废原因：2026-10-22 从 EA Racenet 接口拿到了**官方标准行车线**
（spline 里的门就是行车线，实测车手走线离它平均 1.07 m），
本文件是"没有真数据时用几何法猜一条"，精度和可信度都不如前者。
真实宽度也不再需要假设 12 m —— 接口给了每条门的左右边界（7.3–18.7 m）。
保留代码只为记录当时怎么想的，输出页 racing-line.html 同样作废。

---- 以下为原始说明 ----

原理（不联网、不装包）：走线的本质是「在固定宽度里让路径转角最平缓」。
曲率 κ 越大的地方越往弯心贴，直道回中线，前后各留一段过渡，自然形成外—内—外。

输入：map/ring.json（中心线经纬度 326 点）、map/segments.json（弯角名）
输出：map/复盘/racing-line.html（中心线灰、参考线黄、弯名与最大内偏米数）

假设：赛道全宽 12 m（英特拉格斯实际 12–15 m，可在 TRACK_W 改）。
"""
from __future__ import annotations

import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAP = HERE / "map"
OUT = MAP / "复盘" / "racing-line.html"

TRACK_W = 12.0      # 赛道宽度（米）
INSIDE_RATIO = 0.85  # 最多贴到离边缘 15% 的位置
LAG = 12            # 曲率前移点数：让「贴内」提前发生，形成出弯外放
SMOOTH = 9          # 平滑窗口


def project(ring: list[list[float]]) -> tuple[list[float], list[float], float]:
    lat0 = sum(p[0] for p in ring) / len(ring)
    kx = math.cos(math.radians(lat0)) * 111320.0
    ky = 110540.0
    lon0 = min(p[1] for p in ring)
    lat_min = min(p[0] for p in ring)
    xs = [(p[1] - lon0) * kx for p in ring]
    ys = [(p[0] - lat_min) * ky for p in ring]
    return xs, ys, kx


def curvature(xs: list[float], ys: list[float]) -> list[float]:
    """三点法曲率（1/m），带符号：正=左弯，负=右弯。"""
    n = len(xs)
    k = [0.0] * n
    for i in range(n):
        a, b, c = (i - 1) % n, i, (i + 1) % n
        ax, ay = xs[a], ys[a]
        bx, by = xs[b], ys[b]
        cx, cy = xs[c], ys[c]
        area2 = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        la = math.hypot(bx - ax, by - ay)
        lb = math.hypot(cx - bx, cy - by)
        lc = math.hypot(cx - ax, cy - ay)
        denom = la * lb * lc
        if denom > 1e-9:
            k[i] = 2.0 * area2 / denom
    return k


def smooth(v: list[float], win: int) -> list[float]:
    n = len(v)
    half = win // 2
    out = []
    for i in range(n):
        s = sum(v[(i + j) % n] for j in range(-half, half + 1))
        out.append(s / (2 * half + 1))
    return out


def build() -> dict:
    ring = json.loads((MAP / "ring.json").read_text(encoding="utf-8"))["ring"]
    xs, ys, _ = project(ring)
    n = len(xs)
    k = smooth(curvature(xs, ys), SMOOTH)

    # 偏移量：曲率越大越往弯心贴；向弯心方向 = 法线方向 * sign(k)
    kmax = max(abs(v) for v in k) or 1e-9
    half = TRACK_W / 2.0
    offs = []
    for i in range(n):
        kk = k[(i + LAG) % n]
        # 归一化到 0..1，平方让直道更贴中线、弯心更明显
        w = min(1.0, abs(kk) / kmax) ** 0.7
        offs.append(w * half * INSIDE_RATIO * (1 if kk >= 0 else -1))

    # 法线（切线逆时针转 90°）
    rx, ry = [], []
    for i in range(n):
        a, b = (i - 1) % n, (i + 1) % n
        tx, ty = xs[b] - xs[a], ys[b] - ys[a]
        L = math.hypot(tx, ty) or 1.0
        nx, ny = -ty / L, tx / L
        rx.append(xs[i] + nx * offs[i])
        ry.append(ys[i] + ny * offs[i])

    # 弯角：给每个弯报一个「参考线相对中线最大内偏」
    segs = json.loads((MAP / "segments.json").read_text(encoding="utf-8"))
    corners = []
    for s in segs:
        pts = s.get("pts") or []
        if not pts:
            continue
        # 用弯角各点的质心定位到环上一点，再只看它前后 ±10 点，避免把邻近弯算进来
        clat = sum(p[0] for p in pts) / len(pts)
        clon = sum(p[1] for p in pts) / len(pts)
        j0 = min(range(n), key=lambda q: (ring[q][0] - clat) ** 2 + (ring[q][1] - clon) ** 2)
        near = [(j0 + d) % n for d in range(-10, 11)]
        best = max(abs(offs[j]) for j in near)
        name = s.get("name") or "未命名弯"
        corners.append({"name": name, "max_off": round(best, 1)})

    return {"xs": xs, "ys": ys, "rx": rx, "ry": ry, "offs": offs,
            "corners": corners, "kmax": kmax}


def to_svg(d: dict) -> str:
    xs, ys, rx, ry = d["xs"], d["ys"], d["rx"], d["ry"]
    allx, ally = xs + rx, ys + ry
    minx, maxx = min(allx), max(allx)
    miny, maxy = min(ally), max(ally)
    W, H, pad = 1000.0, 620.0, 46.0
    s = min((W - 2 * pad) / (maxx - minx), (H - 2 * pad) / (maxy - miny))

    def tx(x): return pad + (x - minx) * s
    def ty(y): return H - pad - (y - miny) * s

    mid = "M " + " L ".join(f"{tx(x):.1f},{ty(y):.1f}" for x, y in zip(xs, ys)) + " Z"
    line = "M " + " L ".join(f"{tx(x):.1f},{ty(y):.1f}" for x, y in zip(rx, ry)) + " Z"
    rows = "".join(
        f"<tr><td>{c['name']}</td><td>{c['max_off']} m</td></tr>" for c in d["corners"])
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>几何参考走线 · 英特拉格斯</title><style>
html,body{{margin:0;height:100%;background:#0d1117;color:#e6edf3;
 font-family:"Segoe UI","Microsoft YaHei",sans-serif;overflow:hidden}}
.wrap{{display:flex;height:100vh;gap:18px;padding:16px;box-sizing:border-box}}
.map{{flex:1;display:flex;align-items:center;justify-content:center}}
.map svg{{width:100%;height:100%}}
.side{{width:330px;flex:0 0 auto;overflow:auto}}
h1{{font-size:16px;margin:0 0 8px;font-weight:500}}
.sub{{font-size:12px;color:#8b949e;line-height:1.8;margin-bottom:12px}}
.lg{{font-size:12.5px;color:#8b949e;margin-bottom:12px}}
.k{{display:inline-block;width:16px;height:3px;vertical-align:middle;margin-right:6px;border-radius:2px}}
table{{border-collapse:collapse;width:100%;font-size:12.5px}}
th{{color:#8b949e;font-weight:500;text-align:left;padding:5px 4px;border-bottom:1px solid #30363d}}
td{{padding:5px 4px;border-bottom:1px solid #21262d}}
.note{{margin-top:12px;font-size:12px;color:#8b949e;line-height:1.7;
 background:#161b22;border:1px solid #21262d;border-radius:8px;padding:10px}}
</style></head><body><div class="wrap">
<div class="map"><svg viewBox="0 0 {W:.0f} {H:.0f}">
<path d="{mid}" fill="none" stroke="#2c3440" stroke-width="14" stroke-linejoin="round"/>
<path d="{mid}" fill="none" stroke="#4b5563" stroke-width="1" stroke-dasharray="4 4"/>
<path d="{line}" fill="none" stroke="#facc15" stroke-width="1.8"/>
</svg></div>
<div class="side">
<h1>几何参考走线</h1>
<div class="sub">英特拉格斯 · 圈长 4494.9 m · 由中心线曲率算出<br>
不是 EA 的标准线，是「在 12 m 宽赛道里让转角最平缓」的数学解</div>
<div class="lg"><span class="k" style="background:#4b5563"></span>赛道中线
<span class="k" style="background:#facc15"></span>几何参考线</div>
<table><tr><th>弯</th><th>最大内偏</th></tr>{rows}</table>
<div class="note"><b>怎么用</b>：黄线离灰线越远的地方，就是你可以往里贴的余地。
内偏 0.5 m 的弯不必刻意，内偏 4 m 以上的弯才是真正要「先外后内」的地方。</div>
</div></div></body></html>
"""


def main() -> int:
    d = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(to_svg(d), encoding="utf-8")
    top = sorted(d["corners"], key=lambda c: -c["max_off"])[:5]
    print(f"已生成 {OUT}（{len(d['xs'])} 点，最大曲率 {d['kmax']:.4f} 1/m）")
    print("内偏最大的五个弯：" + "、".join(f"{c['name']} {c['max_off']}m" for c in top))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
