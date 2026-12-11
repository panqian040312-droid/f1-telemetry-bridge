# -*- coding: utf-8 -*-
"""拉斯维加斯赛道图 —— 官方 gates 中心线 + 遥测速度着色 + 卫星底图。

坐标体系说明（重要）：
    Racenet 的 spline 接口返回的 gate position 是**游戏世界坐标**（x/z，米），
    跟遥测同一套；trackLimits 也给出同一范围（x -592..589, z -996..957）。
    所以 gates 和遥测可以直接叠加，不需要任何换算。

    贴卫星图才需要经纬度，用一个等比缩放把游戏坐标压到真实地理范围：
    真实赛道东西约 900 m、南北约 1470 m，游戏坐标是 1181 × 1948，比例 0.76。
    中心点 (36.1154, -115.1670) 来自 Nominatim 查到的 Harmon / Koval / Sands 路口。
"""
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

# --- 底图：z17，只覆盖赛道周边 ---
Z = 17
TX0, TY0, TX1, TY1 = 23596, 51412, 23611, 51425

# 对齐参数由 autofit.py 用「官方行车线贴合路网」搜索得出（平均 1.1 px）
_cfg = json.load(open(os.path.join(HERE, "map", "align_31.json"), encoding="utf-8"))
LAT_C, LON_C = _cfg["lat"], _cfg["lon"]
SCALE_X = _cfg.get("scale_x", _cfg["scale"])   # 东西：真实 720m / 游戏 1181m = 0.61
SCALE_Z = _cfg.get("scale_z", _cfg["scale"])   # 南北：真实 1470m / 游戏 1948m = 0.755
FLIP_Z = bool(_cfg["flip_z"])
XC, ZC = _cfg["xc"], _cfg["zc"]


def deg2px(lat, lon):
    n = 2.0 ** Z
    fx = (lon + 180.0) / 360.0 * n
    fy = (1.0 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2.0 * n
    return (fx - TX0) * 256, (fy - TY0) * 256


ROT = _cfg.get("rot_deg", 0.0)


def game2px(x, z, xc, zc):
    m_lon = 111320.0 * math.cos(math.radians(LAT_C)) * SCALE_X
    m_lat = 110540.0 * SCALE_Z
    dx, dz = x - xc, -(z - zc) if FLIP_Z else (z - zc)
    if ROT:
        a = math.radians(ROT)
        ca, sa = math.cos(a), math.sin(a)
        dx, dz = dx * ca - dz * sa, dx * sa + dz * ca
    return deg2px(LAT_C + dz / m_lat, LON_C + dx / m_lon)


def load_gates():
    """赛道中心线（由左右边界取中点算出），不是车手的行车线。

    Racenet 的 gate 本身是 EA 行车线（切弯走线），偏离中心线中位 2.2 m、
    弯里最多 5.7 m，直接拿去配路网会「直道对、弯道偏」。用每个 gate 的
    left/right racing_limit 横向距离取中点，得到真正贴着路中间的中心线。
    """
    C = json.load(open(os.path.join(HERE, "map", "gates_centerline.json"), encoding="utf-8"))["centers"]
    pts = [(p[0], p[1]) for p in C]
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
    # 选圈要严：进站或切场景后游戏会重置世界坐标，那种圈的 x/z 会缩成一百多米，
    # 画出来就跟官方行车线完全错开。这里要求 x 跨度 900–1400、z 跨度 1600–2200，
    # 并且 dist 跨满整圈，取帧数最多的那一圈。
    best = None
    for seg in segs:
        for lap in sorted({r.get("lap") for r in seg if r.get("lap")}):
            p = [r for r in seg if r.get("lap") == lap and r.get("x") is not None and r.get("dist") is not None]
            if not (1500 <= len(p) <= 5200):   # 一个 30Hz 的圈约 2900 帧，超过就是混了多圈
                continue
            p.sort(key=lambda r: r["t"])      # 按时间排！按 dist 排序会在跨线处乱序
            dx = max(q["x"] for q in p) - min(q["x"] for q in p)
            dz = max(q["z"] for q in p) - min(q["z"] for q in p)
            dd = max(q["dist"] for q in p) - min(q["dist"] for q in p)
            if 900 <= dx <= 1400 and 1600 <= dz <= 2200 and dd >= 5500:
                if best is None or len(p) > len(best):
                    best = p
    return best or []


def main():
    trace = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "trace", "trace_20261209_222209.jsonl")
    gates = load_gates()
    lap = load_lap(trace)
    if not gates or not lap:
        print("数据不全"); return

    xc, zc = XC, ZC   # 必须和 autofit 搜索时用的中心一致，否则整体平移会错开
    print("gates %d 点 | 遥测 %d 帧" % (len(gates), len(lap)))

    def col(v):
        if v < 120: return "#ff3b30"
        if v < 200: return "#ff9500"
        if v < 260: return "#ffd60a"
        return "#30d158"

    # 先把所有点转成像素，算包围盒，视图只显示赛道本身（四周留 30 px）
    gp_all = [game2px(x, z, xc, zc) for x, z in gates]
    lp_all = [game2px(q["x"], q["z"], xc, zc) for q in lap]
    allpx = gp_all + lp_all
    PAD = 34
    vx = min(p[0] for p in allpx) - PAD
    vy = min(p[1] for p in allpx) - PAD
    vw = max(p[0] for p in allpx) - vx + PAD
    vh = max(p[1] for p in allpx) - vy + PAD
    print("视图 %.0fx%.0f px" % (vw, vh))
    W, H = vw, vh
    svg = ['<svg viewBox="%.0f %.0f %.0f %.0f" width="%.0f" height="%.0f" xmlns="http://www.w3.org/2000/svg">'
           % (vx, vy, vw, vh, vw, vh)]

    # 官方 gates：粗灰底
    gp = [game2px(x, z, xc, zc) for x, z in gates]
    svg.append('<polyline points="%s" fill="none" stroke="#111" stroke-opacity="0.7" stroke-width="16" '
               'stroke-linejoin="round"/>' % " ".join("%.1f,%.1f" % p for p in gp))
    svg.append('<polyline points="%s" fill="none" stroke="#8b949e" stroke-opacity="0.55" stroke-width="11" '
               'stroke-linejoin="round"/>' % " ".join("%.1f,%.1f" % p for p in gp))

    # 遥测轨迹：按速度着色
    keep, last = [], None
    for p in lap:
        if last is None or p["dist"] - last >= 6:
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
                    svg.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="5" stroke-linejoin="round"/>'
                               % (" ".join("%.1f,%.1f" % game2px(q["x"], q["z"], xc, zc) for q in seg), c0))
                seg, c0 = [seg[-1], p], c
            else:
                seg.append(p)
        if len(seg) >= 2:
            svg.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="5" stroke-linejoin="round"/>'
                       % (" ".join("%.1f,%.1f" % game2px(q["x"], q["z"], xc, zc) for q in seg), c0))

    # 把 F1 围场建筑（Grand Prix Plaza）标出来，方便判断它的真实位置
    PIT_LAT, PIT_LON = 36.1103205, -115.161337
    px_, py_ = deg2px(PIT_LAT, PIT_LON)
    svg.append('<rect x="%.0f" y="%.0f" width="150" height="150" fill="none" stroke="#ff2d55" '
               'stroke-width="4" stroke-dasharray="10 6"/>' % (px_ - 75, py_ - 75))
    svg.append('<text x="%.0f" y="%.0f" fill="#ff2d55" font-size="46" font-family="sans-serif" '
               'font-weight="bold" stroke="#000" stroke-width="6" paint-order="stroke">F1 PIT BUILDING</text>'
               % (px_ - 70, py_ - 90))
    p0 = game2px(lap[0]["x"], lap[0]["z"], xc, zc)
    svg.append('<circle cx="%.1f" cy="%.1f" r="10" fill="#fff" stroke="#000" stroke-width="3"/>' % p0)
    svg.append("</svg>")

    imgs = []
    for tx in range(TX0, TX1 + 1):
        for ty in range(TY0, TY1 + 1):
            f = "tiles/%d_%d_%d.png" % (Z, tx, ty)
            if not os.path.exists(os.path.join(HERE, "map", f)):
                continue
            px, py = (tx - TX0) * 256 - vx, (ty - TY0) * 256 - vy
            imgs.append('<img src="%s" style="left:%.0fpx;top:%.0fpx;width:256px;height:256px">' % (f, px, py))

    html = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>拉斯维加斯 · 官方行车线 + 你的速度</title><style>
body{margin:0;background:#0d1117;color:#e6edf3;font-family:"Segoe UI","Microsoft YaHei",sans-serif;padding:14px}
h1{font-size:18px;margin:0 0 4px}.sub{color:#8b949e;font-size:12.5px;margin-bottom:8px;line-height:1.6}
.lg{font-size:12.5px;color:#8b949e;margin:6px 0}
.k{display:inline-block;width:15px;height:6px;border-radius:2px;vertical-align:middle;margin:0 6px 0 14px}
.mapbox{position:relative;width:__W__px;height:__H__px;border:1px solid #30363d;border-radius:10px;
overflow:hidden;background:#20262e;transform-origin:top left}
.mapbox img{position:absolute;display:block}
.mapbox svg{position:absolute;left:0;top:0;width:__W__px;height:__H__px;display:block}
</style></head><body>
<h1>拉斯维加斯 · 官方行车线 + 你的速度</h1>
<div class="sub">灰线 = Racenet 官方行车线（454 个 gate）｜彩色 = 你的第 9 圈（__N__ 帧）｜底图 z17（约 1.9 m/像素）</div>
<div class="lg"><span class="k" style="background:#30d158"></span>&gt;260<span class="k" style="background:#ffd60a"></span>200–260<span class="k" style="background:#ff9500"></span>120–200<span class="k" style="background:#ff3b30"></span>&lt;120 km/h</div>
<div class="mapbox" id="mb">__IMGS__
__SVG__
</div>
<script>
(function(){var mb=document.getElementById('mb'),w=__W__,h=__H__;
function fit(){var s=Math.min((window.innerWidth-40)/w, (window.innerHeight-120)/h, 1.8);
mb.style.transform='scale('+s+')';document.body.style.height=(h*s+140)+'px';}
fit();window.addEventListener('resize',fit);})();
</script></body></html>"""
    html = (html.replace("__W__", str(W)).replace("__H__", str(H)).replace("__N__", str(len(lap)))
            .replace("__IMGS__", "\n".join(imgs)).replace("__SVG__", "\n".join(svg)))
    out = os.path.join(HERE, "map", "lv_gates.html")
    open(out, "w", encoding="utf-8").write(html)
    print("写出", out, "%.0f KB" % (os.path.getsize(out) / 1024))


if __name__ == "__main__":
    main()
