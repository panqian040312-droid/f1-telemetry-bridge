# -*- coding: utf-8 -*-
"""把干地/雨天的刹车点投到卫星图上，生成 map/复盘/brake-map.html。

投影链路（别自己重算偏移，会错位好几公里）：
    赛道距离 d  →  环点索引 i = ((d + OFFSET) % L) // step
                →  经纬度  →  Web Mercator z16  →  减瓦片原点  →  乘放大倍数

OFFSET = 3995 是用五个 OSM 地名反推验证过的（325m→S do Senna 差 2m、
2345m→Esse 差 0m、2450m→Pinherinho 差 2m、3300m→Junção 差 1m）。
aligned.json 里的 off=799 是给 speed 数组做相关的，**不是距离映射**，别用。

配色固定（用户 2026-10-20 明确要求）：
    雨天 = 蓝（水）  干地 = 橙（暖、干）
"""
import json
import math
import os

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "map")
Z, SC, MARGIN = 16, 2, 90
OFFSET = 3995.0

C_DRY = "#f0a04b"      # 干地：橙
C_WET = "#38bdf8"      # 雨天：蓝（水）
C_BG = "#0d1117"

# 刹点 = brk 首次 > 0.05 的距离；dV/wV = **踩下刹车前一帧**的速度。
# 别拿"刹车进行中某一帧"的速度当进弯速度，差 40 km/h 的假差距就是这么来的。
ZONES = [
    {"n": 1, "dry": 222,  "wet": 210,  "dV": 337, "wV": 315},
    {"n": 2, "dry": 1297, "wet": 1287, "dV": 336, "wV": 308},
    {"n": 3, "dry": 1983, "wet": 1945, "dV": 298, "wV": 279},
    {"n": 4, "dry": 2274, "wet": 2266, "dV": 215, "wV": 193},
    {"n": 5, "dry": 2682, "wet": 2682, "dV": 220, "wV": 192},
    {"n": 6, "dry": 3168, "wet": 3164, "dV": 264, "wV": 240},
]


def load():
    a = json.load(open(os.path.join(HERE, "aligned.json"), encoding="utf-8"))
    b = json.load(open(os.path.join(HERE, "layout.json"), encoding="utf-8"))
    return a, b


def merc(lat, lon, x0, y0):
    n = 256 * (2 ** Z)
    x = (lon + 180) / 360 * n
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return (x - x0 * 256) * SC, (y - y0 * 256) * SC


FIT_SCRIPT = """<script>
(function(){
  var BW=%(BW)d, BH=%(BH)d;
  var wrap=document.querySelector('.wrap'), box=document.getElementById('mapbox'),
      sc=document.getElementById('scaler'), side=document.querySelector('.side'),
      html=document.documentElement;
  var btn=document.createElement('button');
  btn.id='fitpage-btn'; btn.type='button'; btn.textContent='实际大小';
  document.body.appendChild(btn);
  var mode='fit';
  function fit(){
    if(mode==='fit'){
      var pad=32, gap=20;
      var availH=wrap.clientHeight-pad;
      var availW=wrap.clientWidth-pad-gap-side.getBoundingClientRect().width;
      var k=Math.min(availW/BW, availH/BH, 1);
      if(!isFinite(k)||k<=0){k=1;}
      sc.style.transform='scale('+k+')';
      box.style.width=(BW*k)+'px'; box.style.height=(BH*k)+'px';
      html.classList.add('fitting'); btn.textContent='实际大小';
    }else{
      sc.style.transform='none'; box.style.width=BW+'px'; box.style.height=BH+'px';
      html.classList.remove('fitting'); btn.textContent='适应屏幕';
    }
  }
  btn.addEventListener('click', function(){ mode=(mode==='fit'?'actual':'fit'); fit(); });
  window.addEventListener('resize', function(){ if(mode==='fit'){fit();} });
  window.addEventListener('load', fit);
  if(document.readyState!=='loading'){fit();}else{document.addEventListener('DOMContentLoaded',fit);}
  setTimeout(fit,60);
})();
</script>"""


def build(a, b):
    eq, step, length = a["eq"], a["step"], a["L"]
    x0, y0 = b["x0"], b["y0"]
    pts = [merc(la, lo, x0, y0) for la, lo in eq]
    bx0 = min(p[0] for p in pts) - MARGIN
    by0 = min(p[1] for p in pts) - MARGIN
    bw = (max(p[0] for p in pts) - bx0) + MARGIN
    bh = (max(p[1] for p in pts) - by0) + MARGIN

    def at(dist):
        i = int(((dist + OFFSET) % length) // step)
        return merc(*eq[max(0, min(len(eq) - 1, i))], x0, y0)

    # 干地点大、雨点小，重叠时能看见两层
    marks = []
    for z in ZONES:
        dx, dy = at(z["dry"])
        wx, wy = at(z["wet"])
        marks.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                     'stroke-width="3" opacity="0.9"/>' % (dx, dy, wx, wy, C_WET))
        marks.append('<circle cx="%.1f" cy="%.1f" r="9" fill="%s" stroke="%s" '
                     'stroke-width="2"/>' % (dx, dy, C_DRY, C_BG))
        marks.append('<circle cx="%.1f" cy="%.1f" r="6" fill="%s" stroke="%s" '
                     'stroke-width="2"/>' % (wx, wy, C_WET, C_BG))
        marks.append('<text x="%.1f" y="%.1f" fill="#e6edf3" font-size="18" '
                     'font-weight="700" stroke="%s" stroke-width="4" '
                     'paint-order="stroke">%d</text>'
                     % (max(dx, wx) + 13, min(dy, wy) - 11, C_BG, z["n"]))

    tiles = "\n".join(
        '<img src="tiles/%s" style="left:%.0fpx;top:%.0fpx;width:512px;height:512px">'
        % (t["f"], (t["x"] - x0) * 256 * SC - bx0, (t["y"] - y0) * 256 * SC - by0)
        for t in b["tiles"])

    rows = []
    for z in ZONES:
        sh = z["wet"] - z["dry"]
        arrow = "同一位置" if abs(sh) <= 2 else ("晚 %d 米" % sh if sh > 0 else "早 %d 米" % -sh)
        rows.append(
            '<tr><td class="n">%d</td><td>%d m</td>'
            '<td>%d m<br><span class="mut">%s</span></td>'
            '<td><b>%d</b> → %d<br><span class="mut">−%d km/h</span></td></tr>'
            % (z["n"], z["dry"], z["wet"], arrow, z["dV"], z["wV"], z["dV"] - z["wV"]))

    data = {
        "BG": C_BG, "BW": int(bw), "BH": int(bh), "BX0": bx0, "BY0": by0,
        "DRY": C_DRY, "WET": C_WET,
        "tiles": tiles, "marks": "\n".join(marks), "rows": "\n".join(rows),
        "path": " L ".join("%.1f %.1f" % q for q in pts),
    }
    html = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>英特拉格斯 · 干湿刹车点</title><style>
body{margin:0;background:%(BG)s;color:#e6edf3;font-family:"Segoe UI","Microsoft YaHei",sans-serif}
html,body{height:100%%}
html.fitting,html.fitting body{overflow:hidden!important}
.wrap{display:flex;gap:20px;padding:16px;align-items:flex-start;flex-wrap:nowrap;
 height:100vh;box-sizing:border-box}
html.fitting .wrap{overflow:hidden}
html:not(.fitting) .wrap{height:auto;flex-wrap:wrap}
#fitpage-btn{position:fixed;right:14px;bottom:14px;z-index:99999;font:12px/1.6 "Microsoft YaHei",sans-serif;color:#e6edf3;background:#21262d;border:1px solid #30363d;border-radius:16px;padding:6px 12px;cursor:pointer;opacity:.85}
.mapbox{position:relative;flex:0 0 auto;border:1px solid #30363d;border-radius:10px;
 overflow:hidden;background:#20262e}
.scaler{position:absolute;left:0;top:0;width:%(BW)dpx;height:%(BH)dpx;transform-origin:top left}
.mapbox img{position:absolute;display:block}
.mapbox svg{position:absolute;left:0;top:0;width:%(BW)dpx;height:%(BH)dpx}
.side{flex:1 1 auto;min-width:320px;max-width:460px;
 max-height:calc(100vh - 32px);overflow-y:auto;padding-right:4px}
h1{font-size:20px;margin:0 0 6px}
.sub{color:#8b949e;font-size:13px;margin-bottom:14px;line-height:1.7}
.lg{font-size:13px;color:#8b949e;margin-bottom:14px}
.k{display:inline-block;width:11px;height:11px;border-radius:50%%;vertical-align:middle;margin:0 6px 0 14px}
table{border-collapse:collapse;width:100%%;font-size:13px}
th{color:#8b949e;font-weight:500;text-align:left;padding:6px 8px;border-bottom:1px solid #30363d}
td{padding:9px 8px;border-bottom:1px solid #21262d;vertical-align:top;line-height:1.5}
td.n{width:22px;color:#8b949e}
.mut{color:#8b949e;font-size:11.5px}
.note{margin-top:16px;padding:12px;background:#161b22;border:1px solid #21262d;
 border-radius:8px;font-size:12.5px;line-height:1.75;color:#c9d1d9}
.note b{color:%(WET)s}
</style></head><body><div class="wrap">
<div class="mapbox" id="mapbox"><div class="scaler" id="scaler">%(tiles)s
<svg viewBox="%(BX0).1f %(BY0).1f %(BW)d %(BH)d">
 <path d="M %(path)s Z" fill="none" stroke="#ffffff" stroke-width="3.5" opacity="0.55"/>
 %(marks)s
</svg></div></div>
<div class="side">
<h1>英特拉格斯 · 干湿刹车点</h1>
<div class="sub">干地 1:10.147（C4 · 37℃）　雨天 1:21.032（半雨 · 25℃）<br>
橙＝干地刹车起点　蓝＝雨天刹车起点　连线＝两者相距</div>
<div class="lg"><span class="k" style="background:%(DRY)s"></span>干地
<span class="k" style="background:%(WET)s"></span>雨天</div>
<table><tr><th></th><th>干地刹点</th><th>雨天刹点</th><th>踩刹前一瞬 km/h</th></tr>%(rows)s</table>
<div class="note">
<b>刹车点几乎没动</b>：六处里最多差 38 米（第 3 处，雨天是提前轻点），
五处差不到 12 米。<br>
<b>刹车前一刻的速度</b>则处处都低：<b>−19 到 −28 km/h，一圈六个弯无一例外</b>。
不是"某一段收油了"，是每次出弯带出来的速度都比干地低一截。<br><br>
<b>时间也不丢在直道上。</b>1700 m 之后两圈都是全油门（thr 1.00）到刹点，
直道段每 200 米只慢 0.13–0.18 秒——全油门时空气阻力说了算，抓地力帮不上也拖不了。<br><br>
<b>时间丢在弯里和出弯给油那一段</b>：1400–1600 m 一段就 +1.40 秒（整圈损失最大的一段）。
雨天弯心 110 vs 干地 163（−53），而且到全油门的位置晚了约 150 米（1550 m → 1700 m），
这 150 米油门只给 0.65–0.93。全油门之后两边加速度其实一样（4.5 m/s² 上下）。
</div>
</div></div>
%(FIT)s
</body></html>""" % {**data, "FIT": FIT_SCRIPT % data}
    out = os.path.join(HERE, "复盘", "brake-map.html")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    open(out, "w", encoding="utf-8").write(html)
    return out


def main():
    a, b = load()
    p = build(a, b)
    print("已生成 %s" % p)
    print("雨天=%s  干地=%s" % (C_WET, C_DRY))


if __name__ == "__main__":
    main()
