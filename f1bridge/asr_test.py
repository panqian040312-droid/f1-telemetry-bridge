# -*- coding: utf-8 -*-
"""语音测试台（网页版）：按住空格说话，立刻看到它听成了什么。

为什么是网页而不是窗口：
    `.venv` 的底座是 workbuddy 托管的那份 Python 3.13，**里面没有 tkinter**，
    做不了 Tk 窗口；换底座要重装 sherpa-onnx 几十 MB，不值。
    浏览器有麦克风权限管理、能选输入设备、界面也好写，本地起一个小服务就行。

用法：
    python asr_test.py                       # 自动开浏览器，默认 8766 端口
    python asr_test.py --engine sensevoice   # 强制本地，用来跟云端对比
    python asr_test.py --port 8800
    python asr_test.py --selftest            # 不开界面，录 1.5 秒测一次链路

浏览器里：
    **按住空格**说话，松开就识别。显示四样：原声识别 / 纠错之后 / 引擎 / 耗时。
    Enter = 把这句话交给真实的问答链（`voice.py --ask`，只打印不发声）。

为什么"原声"和"纠错后"分两栏：
    听错了到底是引擎的锅还是纠错表的锅，得能分开看。2026-10-25 那场 10 个问题里
    7 条听错，就是因为分不清这两件事才一直没修。
"""

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

import numpy as np

import listen                    # 复用真实工程里的引擎与纠错表

HERE = os.path.dirname(os.path.abspath(__file__))
TARGET_SR = listen.SAMPLE_RATE   # 16000
LOG_PATH = os.path.join(HERE, "run", "asr_test.jsonl")
MAX_BYTES = 20 * 1024 * 1024     # 单次上传上限，防止误传大文件把内存吃满

PAGE = """<!doctype html><html lang="zh"><meta charset="utf-8">
<title>语音测试台</title>
<style>
 body{font-family:"Microsoft YaHei UI",system-ui,sans-serif;background:#f4f5f7;margin:0;padding:24px;color:#222}
 h2{margin:0 0 4px;font-size:18px}
 .sub{color:#888;font-size:13px;margin-bottom:18px}
 #pad{background:#fff;border:2px dashed #ccd;border-radius:14px;padding:26px;text-align:center;
      user-select:none;transition:.15s}
 #pad.on{border-color:#e33;background:#fff5f5}
 #pad b{font-size:20px}
 #lv{height:10px;background:#eee;border-radius:6px;margin-top:14px;overflow:hidden}
 #lv i{display:block;height:100%;width:0;background:#3a7;transition:width .06s}
 .card{background:#fff;border-radius:12px;padding:16px;margin-top:16px;box-shadow:0 1px 3px #0001}
 .k{color:#888;font-size:13px}
 .v{font-size:16px;margin:2px 0 10px;word-break:break-all}
 .row{display:flex;gap:14px}
 .row>div{flex:1}
 button{border:0;background:#2f6fed;color:#fff;border-radius:8px;padding:9px 16px;
        font-size:14px;cursor:pointer}
 button:disabled{background:#bbb;cursor:default}
 #hist{margin-top:16px;font-size:13px;color:#555;white-space:pre-wrap}
 .err{color:#c00}
</style>
<h2>语音测试台</h2>
<div class="sub">按住空格说话，松开自动识别 ｜ Enter = 把这句话交给问答链</div>
<div class="sub"><label><input type="checkbox" id="aec"> 浏览器回声消除（不戴耳机时对比用）</label>
　<span id="aecst" style="color:#888"></span></div>

<div id="pad"><b>按住 [空格] 说话</b><div id="lv"><i></i></div></div>

<div class="card">
  <div class="row">
    <div><div class="k">原声识别（引擎原样输出）</div><div class="v" id="raw">—</div></div>
    <div><div class="k">纠错之后（真正往下走的那句）</div><div class="v" id="fixed">—</div></div>
  </div>
  <div class="k">引擎 / 耗时</div><div class="v" id="meta">—</div>
  <button id="ask" disabled>问一句（Enter）</button>
</div>

<div id="hist"></div>

<script>
let ctx, node, rec=false, buf=[], sr=48000, lastText="";
const pad=document.getElementById('pad'), lv=document.querySelector('#lv i');
const raw=document.getElementById('raw'), fixed=document.getElementById('fixed'),
      meta=document.getElementById('meta'), askBtn=document.getElementById('ask'),
      hist=document.getElementById('hist');

const aecBox=document.getElementById('aec'), aecSt=document.getElementById('aecst');
async function init(){
  if(node){ try{node.disconnect();}catch(e){} }
  if(ctx){ try{await ctx.close();}catch(e){} }
  const on = aecBox.checked;
  const stream = await navigator.mediaDevices.getUserMedia({audio:{
      channelCount:1, echoCancellation:on, noiseSuppression:on, autoGainControl:on}});
  ctx = new AudioContext();
  sr = ctx.sampleRate;
  const src = ctx.createMediaStreamSource(stream);
  node = ctx.createScriptProcessor(4096,1,1);
  node.onaudioprocess = e => {
    const d = e.inputBuffer.getChannelData(0);
    let s=0; for(let i=0;i<d.length;i++) s+=d[i]*d[i];
    lv.style.width = Math.min(100, Math.sqrt(s/d.length)*600) + '%';
    if(rec) buf.push(new Float32Array(d));
  };
  src.connect(node); node.connect(ctx.destination);
  meta.textContent = '麦克风就绪（'+sr+' Hz）｜回声消除 ' + (on?'开':'关');
  aecSt.textContent = on ? '（系统会拿播放的声音做参考把它减掉）' : '（原始收音，跟游戏里一样）';
}
aecBox.onchange = ()=>init().catch(e=>{ meta.innerHTML='<span class="err">切换失败：'+e.message+'</span>'; });
init().catch(e=>{ meta.innerHTML='<span class="err">麦克风打不开：'+e.message+'</span>'; });

addEventListener('keydown', async e=>{
  if(e.code!=='Space') return;
  e.preventDefault();
  if(rec) return;
  if(ctx && ctx.state==='suspended') await ctx.resume();
  rec=true; buf=[]; pad.classList.add('on');
});
addEventListener('keyup', async e=>{
  if(e.code!=='Space') return;
  e.preventDefault();
  if(!rec) return;
  rec=false; pad.classList.remove('on');
  let n=0; for(const c of buf) n+=c.length;
  if(n < sr*0.25){ meta.textContent='太短了（'+(n/sr).toFixed(2)+' 秒），当误触'; return; }
  const all = new Float32Array(n); let o=0;
  for(const c of buf){ all.set(c,o); o+=c.length; }
  meta.textContent='识别中…';
  try{
    const r = await fetch('/recognize?sr='+sr, {method:'POST', body:all.buffer});
    const j = await r.json();
    raw.textContent = j.raw || '（空）';
    fixed.textContent = j.fixed || '（无改动）';
    meta.textContent = j.engine+' ｜ '+(j.ms/1000).toFixed(2)+' 秒'+(j.note?(' ｜ '+j.note):'');
    lastText = (j.fixed||j.raw||'').trim();
    askBtn.disabled = !lastText;
    hist.textContent = (new Date().toLocaleTimeString()+'  '+lastText+'\\n') + hist.textContent;
  }catch(err){ meta.innerHTML='<span class="err">出错：'+err.message+'</span>'; }
});
addEventListener('keydown', e=>{ if(e.key==='Enter'){ e.preventDefault(); ask(); } });
askBtn.onclick = ask;
async function ask(){
  if(!lastText) return;
  meta.textContent='问 AI 中（可能要几秒）…';
  try{
    const r = await fetch('/ask?q='+encodeURIComponent(lastText));
    const j = await r.json();
    meta.textContent = j.answer || '（没答上来）';
    hist.textContent = '  ↳ '+ (j.answer||'') +'\\n' + hist.textContent;
  }catch(err){ meta.innerHTML='<span class="err">出错：'+err.message+'</span>'; }
}
</script></html>"""


def log_result(rec):
    """每次识别写一行 JSON。浏览器关掉历史就没了，落到盘上才能事后核对。"""
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass
    print("[识别] %-9s %5dms %5.1fs  %s%s" % (
        rec.get("engine"), rec.get("ms", 0), rec.get("audioSec", 0),
        rec.get("raw") or "（空）",
        ("  → " + rec["fixed"]) if rec.get("fixed") else ""))


def trim_speech(x, sr=TARGET_SR, frame=0.02, pad=0.15, rel=3.0):
    """只留"有人在说话"的那一段，头尾的静音/音乐砍掉。

    为什么需要：按着按键说话时，前面往往有 0.3–1 秒的纯背景声（音乐、引擎、别人的解说），
    云端会把它也转成字（2026-10-28 实测：`Okay, so remember when you get within a.`）。
    砍掉头尾之后，这类"整句都是环境音"的情况会少很多。

    做法：20 ms 一帧算 RMS，用第 10 百分位当本底，超过本底 3 倍才算有声。
    只裁头尾，不在中间挖洞 —— 中间挖洞会把字切断，反而更糟。
    """
    hop = max(1, int(sr * frame))
    n = len(x) // hop
    if n < 5:
        return x
    e = np.array([float(np.sqrt(np.mean(x[i * hop:(i + 1) * hop] ** 2))) for i in range(n)])
    floor = float(np.percentile(e, 10))
    thr = max(floor * rel, float(e.max()) * 0.06)
    idx = np.where(e > thr)[0]
    if len(idx) == 0:
        return x
    a = max(0, idx[0] - int(pad / frame))
    b = min(n, idx[-1] + 1 + int(pad / frame))
    return x[a * hop:b * hop]


def _resample(x, src_sr, dst_sr=TARGET_SR):
    """线性插值重采样。够用：只是把 48k 降到 16k 喂识别，不追求采样级精度。"""
    if src_sr == dst_sr or len(x) == 0:
        return x.astype("float32")
    n = int(len(x) * dst_sr / float(src_sr))
    return np.interp(np.linspace(0, len(x) - 1, n),
                     np.arange(len(x)), x).astype("float32")


def fix_audio(x):
    """去直流偏置 + 按峰值拉到 -3 dBFS。

    浏览器录音常带直流偏移，不处理会让引擎把底噪当人声。
    """
    x = np.asarray(x, dtype="float32")
    if len(x) == 0:
        return x
    x = x - float(x.mean())
    peak = float(np.abs(x).max())
    return x * (0.7 / peak) if peak > 0.001 else x


class Handler(BaseHTTPRequestHandler):
    engine = None
    do_ask = True

    def log_message(self, *a):        # 不刷屏
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if self.path.startswith("/ask"):
            q = self.path.split("q=", 1)[1] if "q=" in self.path else ""
            return self._send(200, json.dumps({"answer": self._ask(unquote(q))},
                                              ensure_ascii=False))
        return self._send(404, "not found", "text/plain")

    def do_POST(self):
        if not self.path.startswith("/recognize"):
            return self._send(404, "not found", "text/plain")
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._send(400, json.dumps({"error": "bad length"}))
        if n <= 0 or n > MAX_BYTES:
            return self._send(413, json.dumps({"error": "音频太大或为空"}))
        body = self.rfile.read(n)
        sr = 48000
        if "sr=" in self.path:
            try:
                sr = int(self.path.split("sr=", 1)[1].split("&")[0])
            except ValueError:
                pass
        x = fix_audio(_resample(np.frombuffer(body, dtype="<f4"), sr))
        x = trim_speech(x)          # 砍掉头尾的纯背景声，别让它被转成字
        t0 = time.time()
        try:
            raw = self.engine.transcribe(x)
        except Exception as e:
            return self._send(200, json.dumps(
                {"raw": "", "fixed": "", "engine": self.engine.kind, "ms": 0,
                 "note": "识别失败：" + str(e)[:90]}, ensure_ascii=False))
        fixed, changed = listen.fix_asr(raw)
        rec = {"t": round(time.time(), 1), "engine": self.engine.kind,
               "ms": int((time.time() - t0) * 1000),
               "audioSec": round(len(x) / float(TARGET_SR), 2),
               "raw": raw, "fixed": fixed if changed else ""}
        log_result(rec)
        return self._send(200, json.dumps({
            "raw": raw, "fixed": rec["fixed"], "engine": rec["engine"],
            "ms": rec["ms"], "note": "已纠错" if changed else "",
        }, ensure_ascii=False))

    @staticmethod
    def _ask(text):
        if not text:
            return "（没听到句子）"
        try:
            r = subprocess.run([sys.executable, os.path.join(HERE, "voice.py"),
                                "--ask", text, "--quiet"],
                               cwd=HERE, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=90)
            out = [l for l in (r.stdout or "").splitlines() if l.strip()]
            return out[-1].strip() if out else ("voice.py 报错：" + (r.stderr or "无输出")[-200:])
        except subprocess.TimeoutExpired:
            return "（AI 90 秒没回话）"
        except Exception as e:
            return "（调不起 voice.py：%s）" % str(e)[:120]


def selftest(kind):
    """不开界面：录 1.5 秒，跑一次「麦克风 → 引擎 → 纠错」。"""
    import sounddevice as sd
    print("请说话（录 1.5 秒）…")
    a = sd.rec(int(1.5 * TARGET_SR), samplerate=TARGET_SR, channels=1, dtype="float32")
    sd.wait()
    eng = listen.Engine(kind)
    t0 = time.time()
    raw = eng.transcribe(fix_audio(a[:, 0]))
    dt = time.time() - t0
    fixed, changed = listen.fix_asr(raw)
    print("引擎     %s" % kind)
    print("原声     %s" % (raw or "（空）"))
    print("纠错后   %s" % (fixed if changed else "（无改动）"))
    print("耗时     %.2f 秒" % dt)


def main():
    ap = argparse.ArgumentParser(description="语音测试台（网页版）")
    ap.add_argument("--engine", choices=["auto", "cloud", "sensevoice", "whisper"],
                    default="auto")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--no-browser", action="store_true", help="不自动开浏览器")
    ap.add_argument("--no-ask", action="store_true", help="不接问答链")
    ap.add_argument("--selftest", action="store_true", help="不开界面，测一次链路")
    args = ap.parse_args()

    kind = listen.pick_engine(args.engine)
    if args.selftest:
        selftest(kind)
        return 0

    print("加载识别引擎 %s …" % kind)
    Handler.engine = listen.Engine(kind)
    Handler.do_ask = not args.no_ask
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = "http://127.0.0.1:%d/" % args.port
    print("测试台已启动：%s" % url)
    print("按住空格说话；Ctrl+C 退出。")
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
