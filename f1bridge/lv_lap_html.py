# -*- coding: utf-8 -*-
"""拉斯维加斯圈速复盘 HTML：卫星瓦片 + 遥测轨迹叠加（照 brake-map.html 的做法）。

结构：.mapbox 里放多张绝对定位的瓦片 <img>，上面再盖一层 <svg> 画轨迹。
不用 leaflet、不用 PIL，浏览器直接拼。

对齐参数 LAT_C/LON_C 见下方，偏移就调这两个。
"""
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
Z = 17
TX0, TY0, TX1, TY1 = 23602, 51412, 23611, 51424
W = (TX1 - TX0 + 1) * 256
H = (TY1 - TY0 + 1) * 256

LAT_C, LON_C = 36.1154, -115.1670
FLIP_X = False; FLIP_Z = True
SCALE = 0.76   # 实测：真实赛道东西约 900m、南北约 1470m，游戏坐标 1181×1948，等比压到 0.76


def deg2px(lat, lon):
    n = 2.0 ** Z
    fx = (lon + 180.0) / 360.0 * n
    fy = (1.0 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2.0 * n
    return (fx - TX0) * 256, (fy - TY0) * 256


def load_lap(path, want_lap=None):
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
        laps = sorted({r.get("lap") for r in seg if r.get("lap")})
        for lap in (reversed(laps) if want_lap is None else [want_lap]):
            pts = [r for r in seg if r.get("lap") == lap and r.get("x") is not None
                   and r.get("dist") is not None]
            if len(pts) > 500:
                pts.sort(key=lambda r: r["t"])
                # 只认「从 0 米起步、跨满整圈」的，且 x/z 跨度正常
                # （进站或切场景后游戏会重置世界坐标原点，那种圈的 x/z 会缩成一百多米）
                if pts[0]["dist"] < 0 or pts[-1]["dist"] - pts[0]["dist"] < 5500:
                    continue
                dxx = max(p["x"] for p in pts) - min(p["x"] for p in pts)
                dzz = max(p["z"] for p in pts) - min(p["z"] for p in pts)
                if dxx < 800 or dzz < 800:
                    continue
                return pts
    return []


def main():
    trace = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "trace", "trace_20261210_154951.jsonl")
    pts = load_lap(trace)
    if not pts:
        print("没找到完整圈")
        return
    print("圈 %s，帧 %d，dist %.0f-%.0f" % (pts[0].get("lap"), len(pts), pts[0]["dist"], pts[-1]["dist"]))

    xs = [p["x"] for p in pts]
    zs = [p["z"] for p in pts]
    xc, zc = (min(xs) + max(xs)) / 2.0, (min(zs) + max(zs)) / 2.0
    m_lon = 111320.0 * math.cos(math.radians(LAT_C)) / SCALE
    m_lat = 110540.0 / SCALE

    coords = []
    for p in pts:
        dx = -(p["x"] - xc) if FLIP_X else (p["x"] - xc)
        dz = -(p["z"] - zc) if FLIP_Z else (p["z"] - zc)
        px, py = deg2px(LAT_C + dz / m_lat, LON_C + dx / m_lon)
        coords.append((px, py, p.get("spd") or 0, p.get("thr") or 0, p.get("brk") or 0, p["dist"]))

    # 抽稀：每 6 米一个点
    keep, last = [], None
    for c in coords:
        if last is None or c[5] - last >= 6:
            keep.append(c)
            last = c[5]
    if keep[-1] is not coords[-1]:
        keep.append(coords[-1])

    def col(s):
        if s < 120:
            return "#ff3b30"
        if s < 200:
            return "#ff9500"
        if s < 260:
            return "#ffd60a"
        return "#30d158"

    segs = []
    cur, curk = [keep[0]], col(keep[0][2])
    for c in keep[1:]:
        k = col(c[2])
        if k != curk:
            segs.append((cur, curk))
            cur, curk = [cur[-1], c], k
        else:
            cur.append(c)
    segs.append((cur, curk))

    svg = ['<svg viewBox="0 0 %d %d" width="%d" height="%d" xmlns="http://www.w3.org/2000/svg">' % (W, H, W, H)]
    svg.append('<polyline points="%s" fill="none" stroke="#000" stroke-opacity="0.6" stroke-width="8" '
               'stroke-linejoin="round" stroke-linecap="round"/>'
               % " ".join("%.1f,%.1f" % (c[0], c[1]) for c in keep))
    for seg, k in segs:
        if len(seg) < 2:
            continue
        svg.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="4.5" stroke-linejoin="round"/>'
                   % (" ".join("%.1f,%.1f" % (c[0], c[1]) for c in seg), k))
    p0 = coords[0]
    svg.append('<circle cx="%.1f" cy="%.1f" r="7" fill="#fff" stroke="#000" stroke-width="2"/>' % (p0[0], p0[1]))
    for d in range(1000, 6300, 1000):
        near = min(coords, key=lambda c: abs(c[5] - d))
        svg.append('<circle cx="%.1f" cy="%.1f" r="3.5" fill="#fff" stroke="#000" stroke-width="1.5"/>' % (near[0], near[1]))
        svg.append('<text x="%.1f" y="%.1f" fill="#fff" font-size="14" font-family="sans-serif" stroke="#000" '
                   'stroke-width="3" paint-order="stroke">%dm</text>' % (near[0] + 9, near[1] - 7, d))
    svg.append("</svg>")

    imgs = []
    for tx in range(TX0, TX1 + 1):
        for ty in range(TY0, TY1 + 1):
            f = "tiles/%d_%d_%d.png" % (Z, tx, ty)
            if not os.path.exists(os.path.join(HERE, "map", f)):
                continue
            imgs.append('<img src="%s" style="left:%dpx;top:%dpx;width:256px;height:256px">'
                        % (f, (tx - TX0) * 256, (ty - TY0) * 256))

    html = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>拉斯维加斯 · 圈速与速度分布</title><style>
body{margin:0;background:#0d1117;color:#e6edf3;font-family:"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{padding:16px}
h1{font-size:19px;margin:0 0 6px}
.sub{color:#8b949e;font-size:13px;margin-bottom:12px;line-height:1.7}
.mapbox{position:relative;width:__W__px;height:__H__px;border:1px solid #30363d;border-radius:10px;
overflow:hidden;background:#20262e;transform-origin:top left}
.mapbox img{position:absolute;display:block}
.mapbox svg{position:absolute;left:0;top:0;width:__W__px;height:__H__px}
.lg{font-size:13px;color:#8b949e;margin:10px 0}
.k{display:inline-block;width:14px;height:5px;border-radius:2px;vertical-align:middle;margin:0 5px 0 14px}
</style></head><body><div class="wrap">
<h1>拉斯维加斯 · 圈速与速度分布</h1>
<div class="sub">圈 9，__N__ 帧（闭环，dist __D0__→__D1__ m）｜底图 Esri World Imagery z15（约 3.9 m/像素）｜轨迹按速度着色</div>
<div class="lg"><span class="k" style="background:#30d158"></span>&gt;260 km/h<span class="k" style="background:#ffd60a"></span>200–260<span class="k" style="background:#ff9500"></span>120–200<span class="k" style="background:#ff3b30"></span>&lt;120</div>
<div class="mapbox" id="mb">
__IMGS__
__SVG__
</div>
</div>
<script>
// 按窗口宽度整体缩放地图，避免只能看局部
(function(){var mb=document.getElementById('mb'),w=__W__,h=__H__;
function fit(){var s=Math.min((window.innerWidth-60)/w,1.6);mb.style.transform='scale('+s+')';
document.querySelector('.wrap').style.height=(h*s+120)+'px';}
fit();window.addEventListener('resize',fit);})();
</script>
</body></html>"""
    html = (html.replace("__W__", str(W)).replace("__H__", str(H))
            .replace("__N__", str(len(pts))).replace("__D0__", "%.0f" % pts[0]["dist"])
            .replace("__D1__", "%.0f" % pts[-1]["dist"])
            .replace("__IMGS__", "\n".join(imgs)).replace("__SVG__", "\n".join(svg)))
    out = os.path.join(HERE, "map", "lv_lap.html")
    open(out, "w", encoding="utf-8").write(html)
    print("写出", out, "%.0f KB" % (os.path.getsize(out) / 1024))
    print("像素范围 x %.0f-%.0f y %.0f-%.0f（底图 %dx%d）" % (
        min(c[0] for c in coords), max(c[0] for c in coords),
        min(c[1] for c in coords), max(c[1] for c in coords), W, H))


if __name__ == "__main__":
    main()
