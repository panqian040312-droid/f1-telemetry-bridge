# -*- coding: utf-8 -*-
"""fitpage —— 给已生成好的 HTML 注入「适应屏幕 / 实际大小」两档。

背景：报告页按固定像素画（1920×1692 这种），1080p 会溢出。注入的脚本默认把它缩到一屏内；
但**缩小之后你按 Ctrl +/- 是没用的**——脚本每次 resize 都会重新把它压回一屏。
所以这里给一个右下角按钮，点一下切到「实际大小」，交还浏览器原生缩放与滚动条。

用法：
    python fitpage.py --design 1920x1692 map/复盘/brake.html
    python fitpage.py --check map/复盘
    python fitpage.py --strip map/复盘/brake.html
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

TEMPLATE = """<!--fitpage--><style>
html,body{margin:0!important;padding:0!important}
body{transform-origin:top left}
html.fitting,html.fitting body{overflow:hidden!important}
#fitpage-btn{position:fixed;right:14px;bottom:14px;z-index:99999;
 font:12px/1.6 "Microsoft YaHei",sans-serif;color:#e6edf3;background:#21262d;
 border:1px solid #30363d;border-radius:16px;padding:6px 12px;cursor:pointer;opacity:.85}
#fitpage-btn:hover{opacity:1}
</style>
<script>
(function(){
  var DW=%(w)d, DH=%(h)d, b=document.body, html=document.documentElement;
  if(!b){return;}
  var btn=document.createElement('button');
  btn.id='fitpage-btn'; btn.type='button'; btn.textContent='实际大小';
  b.appendChild(btn);
  var mode='fit';
  function apply(){
    if(mode==='fit'){
      var k=Math.min(1, window.innerWidth/DW, window.innerHeight/DH);
      b.style.transform='scale('+k+')'; b.style.width=DW+'px';
      html.classList.add('fitting'); btn.textContent='实际大小';
    }else{
      b.style.transform='none'; b.style.width='auto';
      html.classList.remove('fitting'); btn.textContent='适应屏幕';
    }
  }
  btn.addEventListener('click', function(){ mode=(mode==='fit'?'actual':'fit'); apply(); });
  window.addEventListener('resize', function(){
    var dpr=window.devicePixelRatio||1;
    if(Math.abs(dpr-(apply._dpr||1))>0.001){ mode='actual'; }   // Ctrl +/- 按下时交还原生缩放
    apply._dpr=dpr;
    if(mode==='fit'){ apply(); }
  });
  apply._dpr=window.devicePixelRatio||1;
  window.addEventListener('load', apply);
  if(document.readyState!=='loading'){apply();}else{document.addEventListener('DOMContentLoaded',apply);}
  setTimeout(apply,120);
})();
</script>
"""


def inject(html: str, w: int, h: int) -> str:
    if "<!--fitpage-->" in html:
        return html
    idx = html.rfind("</body>")
    if idx < 0:
        raise ValueError("没有 </body>")
    return html[:idx] + (TEMPLATE % {"w": w, "h": h}) + html[idx:]


def strip(html: str) -> str:
    a = html.find("<!--fitpage-->")
    if a < 0:
        return html
    b = html.find("</script>", a)
    if b < 0:
        return html
    b += len("</script>")
    return html[:a] + html[b:]


def parse_design(text: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d+)\s*[x×*]\s*(\d+)\s*", text)
    if not m:
        raise SystemExit("--design 要写成 宽x高，例如 1920x1692")
    return int(m.group(1)), int(m.group(2))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="注入适应屏幕/实际大小切换")
    ap.add_argument("files", nargs="*")
    ap.add_argument("--all", metavar="目录")
    ap.add_argument("--design", metavar="宽x高")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--strip", action="store_true")
    a = ap.parse_args(argv)

    targets: list[Path] = []
    for f in a.files:
        q = Path(f)
        targets += sorted(q.glob("*.html")) if q.is_dir() else [q]
    if a.all:
        targets += sorted(Path(a.all).glob("*.html"))
    if not targets:
        ap.print_help()
        return 2

    rc = 0
    for p in targets:
        if not p.exists():
            print(f"[X] 不存在：{p}")
            rc = 1
            continue
        html = p.read_text(encoding="utf-8")
        if a.check:
            print(("已适配" if "<!--fitpage-->" in html else "需适配") + f"  {p}")
            continue
        if a.strip:
            p.write_text(strip(html), encoding="utf-8")
            print(f"已撤销  {p}")
            continue
        if "<!--fitpage-->" in html:
            p.write_text(strip(html), encoding="utf-8")   # 旧版先撤再装新版
            html = p.read_text(encoding="utf-8")
        if not a.design:
            print(f"[X] 缺少 --design，跳过：{p}")
            rc = 1
            continue
        w, h = parse_design(a.design)
        p.write_text(inject(html, w, h), encoding="utf-8")
        print(f"已注入 {w}x{h}  {p}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
