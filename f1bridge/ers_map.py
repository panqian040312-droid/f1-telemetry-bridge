# -*- coding: utf-8 -*-
"""把拉斯维加斯一圈的遥测轨迹画成赛道图，标出 ERS 该放/该收的区段。

坐标直接用游戏给的 x/z（世界坐标，米），不需要卫星瓦片、也不需要 OFFSET 对齐
（brakemap.py 那个 OFFSET=3995 是巴西站的，套到拉斯维加斯会错位几公里）。

配色（沿用项目习惯，但这里表达的是 ERS 策略，不是干湿）：
    红 = 主力放电（收益最大）
    橙 = 可放半程
    蓝 = 刹车回收区，别放
    灰 = 无所谓
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
TRACE = os.path.join(HERE, "trace", "trace_20261209_222209.jsonl")
OUT = os.path.join(HERE, "map", "ers_las_vegas.svg")

C_MAIN, C_HALF, C_REC, C_IDLE = "#e8442a", "#f0a04b", "#38bdf8", "#3f4750"
BG, FG = "#0d1117", "#e6edf3"

# 来自遥测的电量曲线（每 400 米一格）推出来的策略区间
MAIN = [(2400, 2800), (3600, 4000)]
HALF = [(800, 1000), (5200, 5700)]
REC = [(1100, 1300), (1500, 1700), (1900, 2100), (4700, 4900)]


def pick_lap():
    rows = []
    with open(TRACE, encoding="utf-8") as f:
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
    best = None
    for seg in segs:
        for lap in sorted({r.get("lap") for r in seg if r.get("lap")}):
            pts = [r for r in seg if r.get("lap") == lap and r.get("x") is not None
                   and r.get("dist") is not None and 0 <= r["dist"] <= 6200]
            if len(pts) > 1000:
                span = max(p["dist"] for p in pts) - min(p["dist"] for p in pts)
                if best is None or span > best[0]:
                    best = (span, pts)
    return best[1]


def col_for(d):
    for a, b in REC:
        if a <= d <= b:
            return C_REC
    for a, b in MAIN:
        if a <= d <= b:
            return C_MAIN
    for a, b in HALF:
        if a <= d <= b:
            return C_HALF
    return C_IDLE


def build(pts):
    pts = sorted(pts, key=lambda r: r["dist"])
    W, H, PAD = 760, 900, 56
    xs = [p["x"] for p in pts]
    zs = [p["z"] for p in pts]
    x0, x1, z0, z1 = min(xs), max(xs), min(zs), max(zs)
    sx = (W - 2 * PAD) / (x1 - x0)
    sz = (H - 2 * PAD) / (z1 - z0)
    s = min(sx, sz)

    def tx(v):
        return PAD + (v - x0) * s

    def ty(v):
        return H - PAD - (v - z0) * s   # z 向上，SVG y 向下，翻一下

    # 抽稀：每 12 米一个点，够平滑又不至于几万个点
    keep = []
    last = None
    for p in pts:
        if last is None or p["dist"] - last >= 12:
            keep.append(p)
            last = p["dist"]
    if keep[-1] is not pts[-1] and pts[-1]["dist"] > keep[-1]["dist"]:
        keep.append(pts[-1])

    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d">' % (W, H, W, H),
           '<rect width="%d" height="%d" fill="%s"/>' % (W, H, BG)]
    # 底：整条赛道细灰线，保证连续
    poly = " ".join("%.1f,%.1f" % (tx(p["x"]), ty(p["z"])) for p in keep)
    out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="9" stroke-linejoin="round" stroke-linecap="round"/>' % (poly, "#22282f"))
    # 分段上色：按 dist 切成小段分别画
    seg_cur = []
    cur_col = None
    for p in keep:
        c = col_for(p["dist"])
        if c != cur_col:
            if len(seg_cur) >= 2:
                pl = " ".join("%.1f,%.1f" % (tx(q["x"]), ty(q["z"])) for q in seg_cur)
                out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="7" stroke-linejoin="round" stroke-linecap="round"/>' % (pl, cur_col))
            seg_cur = [p] if not seg_cur else [seg_cur[-1], p]
            cur_col = c
        else:
            seg_cur.append(p)
    if len(seg_cur) >= 2 and cur_col:
        pl = " ".join("%.1f,%.1f" % (tx(q["x"]), ty(q["z"])) for q in seg_cur)
        out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="7" stroke-linejoin="round" stroke-linecap="round"/>' % (pl, cur_col))

    # 起终点
    p0 = pts[0]
    out.append('<circle cx="%.1f" cy="%.1f" r="7" fill="%s" stroke="%s" stroke-width="2"/>' % (tx(p0["x"]), ty(p0["z"]), FG, BG))
    out.append('<text x="%.1f" y="%.1f" fill="%s" font-size="13" font-family="sans-serif">起终点</text>' % (tx(p0["x"]) + 12, ty(p0["z"]) + 4, FG))

    # 距离标注：每 1000 米
    for d in range(1000, 6200, 1000):
        near = min(keep, key=lambda p: abs(p["dist"] - d))
        out.append('<circle cx="%.1f" cy="%.1f" r="3" fill="%s"/>' % (tx(near["x"]), ty(near["z"]), "#8b949e"))
        out.append('<text x="%.1f" y="%.1f" fill="#8b949e" font-size="11" font-family="sans-serif">%dm</text>' % (tx(near["x"]) + 8, ty(near["z"]) - 6, d))

    # 标题与图例
    out.append('<text x="24" y="30" fill="%s" font-size="17" font-family="sans-serif" font-weight="bold">拉斯维加斯 · ERS 部署图</text>' % FG)
    out.append('<text x="24" y="50" fill="#8b949e" font-size="12" font-family="sans-serif">轨迹来自遥测 x/z 世界坐标，6200 m | 圈速 1:36.6</text>')
    ly = H - 84
    for i, (c, t) in enumerate([(C_MAIN, "主力放电（直道，收益最大）"),
                                (C_HALF, "可放半程"),
                                (C_REC, "刹车回收区 · 别放"),
                                (C_IDLE, "无所谓")]):
        yy = ly + i * 20
        out.append('<rect x="24" y="%d" width="18" height="6" rx="3" fill="%s"/>' % (yy - 5, c))
        out.append('<text x="50" y="%d" fill="%s" font-size="12" font-family="sans-serif">%s</text>' % (yy, FG, t))
    out.append("</svg>")
    return "\n".join(out)


if __name__ == "__main__":
    pts = pick_lap()
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    svg = build(pts)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(svg)
    print("已生成", OUT, "%.1f KB，点数 %d" % (len(svg) / 1024, len(pts)))
