# -*- coding: utf-8 -*-
"""telemetry_view —— 生成「单圈逐帧分析」网页（仿 Racenet Detailed Analysis）。

数据来源：`trace/trace_*.jsonl` 的逐帧记录（t/lap/dist/sec/spd/thr/brk/gear/rpm/steer）
赛道底图：`map/ring.json`（中心线）+ `map/segments.json`（弯角）

产出：`map/复盘/analysis.html`，左右两栏：
    左 = 赛道俯视 + 车点（跟着播放头跑）
    右 = 速度 / 油门 / 刹车 三条曲线，带 S1/S2/S3 分段与同步播放头
    下 = 播放 / 暂停 / 拖动 / 倍速

用法：
    python telemetry_view.py                 # 自动取最近一个非空 trace，挑圈数最完整的一圈
    python telemetry_view.py --lap 3         # 指定第 3 圈
    python telemetry_view.py --trace trace/trace_xxx.jsonl --lap 2
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAP = HERE / "map"
OUT = MAP / "复盘" / "analysis.html"
MAX_PTS = 1300          # 下采样上限：再多曲线也看不出来，只会拖慢浏览器


def pick_trace(path: str | None) -> Path:
    if path:
        return Path(path)
    cands = [p for p in sorted((HERE / "trace").glob("trace_*.jsonl")) if p.stat().st_size > 100_000]
    if not cands:
        raise SystemExit("trace/ 里没有可用的逐帧记录（需要 >100KB 的 trace_*.jsonl）")
    return cands[-1]


def load_lap(trace: Path, want_lap: int | None) -> tuple[int, list[dict]]:
    laps: dict[int, list[dict]] = {}
    with trace.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            if d.get("spd") is None or d.get("dist") is None:
                continue
            laps.setdefault(d.get("lap") or 0, []).append(d)
    if not laps:
        raise SystemExit("这条 trace 里没有有效帧")
    lap_no = want_lap if want_lap in laps else max(laps, key=lambda k: len(laps[k]))
    frames = sorted(laps[lap_no], key=lambda d: d.get("t") or 0)
    return lap_no, frames


def downsample(frames: list[dict]) -> list[dict]:
    if len(frames) <= MAX_PTS:
        return frames
    step = len(frames) / MAX_PTS
    return [frames[int(i * step)] for i in range(MAX_PTS)]


def track_path() -> tuple[str, float, float, float, list[float]]:
    """返回 (path d, viewW, viewH, 每米对应的展示比例, [dist→index 用的累计里程])。"""
    ring = json.loads((MAP / "ring.json").read_text(encoding="utf-8"))["ring"]
    lats = [p[0] for p in ring]
    lons = [p[1] for p in ring]
    lat0 = sum(lats) / len(lats)
    import math
    kx = math.cos(math.radians(lat0))
    xs = [(lo - min(lons)) * kx for lo in lons]
    ys = [(la - min(lats)) for la in lats]
    spanx, spany = max(xs) or 1, max(ys) or 1
    W, H = 1000.0, 620.0
    pad = 40.0
    scale = min((W - 2 * pad) / spanx, (H - 2 * pad) / spany)
    px = [pad + x * scale for x in xs]
    py = [H - pad - y * scale for y in ys]          # y 翻转，北在上
    d = "M " + " L ".join(f"{x:.1f},{y:.1f}" for x, y in zip(px, py)) + " Z"
    # 按环上点位等距近似累计里程，用于 dist → 索引
    cum = [0.0]
    for i in range(1, len(px)):
        cum.append(cum[-1] + ((px[i] - px[i - 1]) ** 2 + (py[i] - py[i - 1]) ** 2) ** 0.5)
    total = cum[-1] + ((px[0] - px[-1]) ** 2 + (py[0] - py[-1]) ** 2) ** 0.5
    return d, W, H, total, cum, px, py


CSS = """
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:#0d1117;color:#e6edf3;
 font-family:"Segoe UI","Microsoft YaHei",sans-serif;overflow:hidden}
.app{display:grid;grid-template-columns:minmax(320px,38%) 1fr;grid-template-rows:44px 1fr 62px;
 height:100vh;gap:10px;padding:10px}
header{grid-column:1/3;display:flex;align-items:center;gap:14px}
h1{font-size:15px;font-weight:500;margin:0}
.sub{font-size:12px;color:#8b949e}
.panel{background:#161b22;border:1px solid #21262d;border-radius:10px;position:relative;overflow:hidden}
#track{display:flex;align-items:center;justify-content:center;padding:6px}
#track svg{width:100%;height:100%}
.charts{display:grid;grid-template-rows:1fr 1fr 1fr;gap:8px}
.chart{background:#161b22;border:1px solid #21262d;border-radius:10px;padding:6px 8px 2px;
 display:flex;flex-direction:column;min-height:0}
.ct{font-size:11.5px;color:#8b949e;margin-bottom:2px}
.chart svg{width:100%;flex:1;min-height:0}
footer{grid-column:1/3;display:flex;align-items:center;gap:12px;background:#161b22;
 border:1px solid #21262d;border-radius:10px;padding:0 14px}
button{background:#21262d;color:#e6edf3;border:1px solid #30363d;border-radius:8px;
 padding:6px 14px;font-size:13px;cursor:pointer}
button:hover{border-color:#8b949e}
input[type=range]{flex:1;accent-color:#38bdf8}
.read{font-size:12px;color:#c9d1d9;font-variant-numeric:tabular-nums;min-width:290px}
b{color:#38bdf8;font-weight:500}
"""


def build_html(lap_no: int, frames: list[dict], trace_name: str) -> str:
    d, TW, TH, total_len, cum, px, py = track_path()
    pts = downsample(frames)
    n = len(pts)
    data = [[round(f.get("dist") or 0, 1), round(f.get("spd") or 0, 1),
             round((f.get("thr") or 0) * 100, 1), round((f.get("brk") or 0) * 100, 1),
             int(f.get("gear") or 0), int(f.get("sec") or 1)] for f in pts]
    lap_len = max(p[0] for p in data) or 1
    # 环上点位按里程映射：把每帧 dist 映射成环上的坐标
    ring_map = {}
    for i, c in enumerate(cum):
        ring_map[round(c / total_len, 4)] = i
    keys = sorted(ring_map)
    import bisect

    def pos_of(dist: float) -> tuple[float, float]:
        frac = max(0.0, min(1.0, dist / lap_len))
        j = min(range(len(keys)), key=lambda k: abs(keys[k] - frac))
        return px[ring_map[keys[j]]], py[ring_map[keys[j]]]

    pos = [pos_of(p[0]) for p in data]
    max_spd = max(p[1] for p in data) or 1
    W, H = 1000.0, 300.0
    pad_l, pad_r, pad_t, pad_b = 52.0, 12.0, 14.0, 26.0

    def curve(idx: int, vmax: float) -> str:
        pts_s = []
        for i, p in enumerate(data):
            x = pad_l + (W - pad_l - pad_r) * i / max(1, n - 1)
            y = H - pad_b - (H - pad_t - pad_b) * (p[idx] / vmax if vmax else 0)
            pts_s.append(f"{x:.1f},{y:.1f}")
        return "M " + " L ".join(pts_s)

    charts = [
        ("Speed km/h", "spd", max_spd, "#38bdf8", curve(1, max_spd)),
        ("Throttle %", "thr", 100.0, "#4ade80", curve(2, 100.0)),
        ("Brake %", "brk", 100.0, "#f87171", curve(3, 100.0)),
    ]
    chart_html = ""
    for title, key, vmax, color, path in charts:
        grid = "".join(
            f'<line x1="{pad_l}" y1="{H - pad_b - (H - pad_t - pad_b) * f:.1f}" x2="{W - pad_r}" '
            f'y2="{H - pad_b - (H - pad_t - pad_b) * f:.1f}" stroke="#21262d" stroke-width="1"/>'
            f'<text x="{pad_l - 8}" y="{H - pad_b - (H - pad_t - pad_b) * f + 4:.1f}" '
            f'text-anchor="end" font-size="11" fill="#8b949e">{int(vmax * f)}</text>'
            for f in (0, 0.5, 1))
        chart_html += (
            f'<div class="chart"><div class="ct">{title}</div>'
            f'<svg viewBox="0 0 {W:.0f} {H:.0f}" preserveAspectRatio="none">'
            f'{grid}<path d="{path}" fill="none" stroke="{color}" stroke-width="1.6"/>'
            f'<line class="ph" x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{H - pad_b}" '
            f'stroke="#e6edf3" stroke-width="1" opacity=".75"/></svg></div>')

    centerline = "M " + " L ".join(f"{x:.1f},{y:.1f}" for x, y in zip(px, py)) + " Z"
    dots = "".join(
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2" fill="#2c3440"/>' for x, y in pos[::max(1, n // 260)])

    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>逐帧分析 · 第 {lap_no} 圈</title><style>
{CSS}
</style></head><body><div class="app">
<header><h1>逐帧分析 · 第 {lap_no} 圈</h1>
<span class="sub">{trace_name} · {n} 个采样 · 圈长 {lap_len:.0f} m</span></header>
<div class="panel" id="track"><svg viewBox="0 0 {TW:.0f} {TH:.0f}">
<path d="{centerline}" fill="none" stroke="#2c3440" stroke-width="16" stroke-linejoin="round"/>
<path d="{centerline}" fill="none" stroke="#4b5563" stroke-width="1"/>
{dots}
<circle id="car" cx="{pos[0][0]:.1f}" cy="{pos[0][1]:.1f}" r="7" fill="#38bdf8"
 stroke="#0d1117" stroke-width="2"/>
</svg></div>
<div class="charts">{chart_html}</div>
<footer>
<button id="play">播放</button>
<span class="read" id="read"></span>
<input id="seek" type="range" min="0" max="{n - 1}" value="0">
<select id="rate" style="background:#21262d;color:#e6edf3;border:1px solid #30363d;
 border-radius:8px;padding:6px 8px">
<option value="1">1x</option><option value="2" selected>2x</option><option value="4">4x</option></select>
</footer>
</div>
<script>
const D={json.dumps(data, separators=(",", ":"))};
const P={json.dumps([[round(x, 1), round(y, 1)] for x, y in pos], separators=(",", ":"))};
const N=D.length, car=document.getElementById('car'), seek=document.getElementById('seek'),
      read=document.getElementById('read'), btn=document.getElementById('play'),
      rate=document.getElementById('rate'), phs=[...document.querySelectorAll('.ph')];
let i=0, timer=null;
function fmt(s){{const m=Math.floor(s/60);return m+':'+(s%60).toFixed(2).padStart(5,'0');}}
function render(){{
  const d=D[i]; car.setAttribute('cx',P[i][0]); car.setAttribute('cy',P[i][1]);
  const x=52+(1000-52-12)*i/Math.max(1,N-1);
  phs.forEach(l=>{{l.setAttribute('x1',x);l.setAttribute('x2',x);}});
  seek.value=i;
  read.innerHTML='速度 <b>'+d[1]+'</b> km/h · 油门 <b>'+d[2]+'</b>% · 刹车 <b>'+d[3]+
    '</b>% · 档位 <b>'+d[4]+'</b> · S'+d[5]+' · '+fmt(d[0]/62.5*0+ (i/N)*92);
}}
seek.addEventListener('input',()=>{{i=+seek.value;render();}});
btn.addEventListener('click',()=>{{
  if(timer){{clearInterval(timer);timer=null;btn.textContent='播放';return;}}
  btn.textContent='暂停';
  timer=setInterval(()=>{{i=(i+Math.round(+rate.value))%N;render();}},16);
}});
render();
</script></body></html>
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="生成单圈逐帧分析页")
    ap.add_argument("--trace")
    ap.add_argument("--lap", type=int)
    a = ap.parse_args(argv)
    trace = pick_trace(a.trace)
    lap_no, frames = load_lap(trace, a.lap)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(build_html(lap_no, frames, trace.name), encoding="utf-8")
    print(f"已生成 {OUT}（第 {lap_no} 圈，{len(frames)} 帧 → 采样 {min(len(frames), MAX_PTS)}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
