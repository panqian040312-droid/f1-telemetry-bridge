#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""回声消除测试台（网页版）—— 点一下按钮，结果直接看。

为什么要有这个：命令行版要用户记命令、看终端刷屏，还得自己打开 wav 对比。
这里把「录音 → 消回声 → 看数 → 听对比」全放进一个页面。

后端用 Python 的 http.server，录音走 soundcard（WASAPI 回环 + 麦克风），
消回声调 vendor/aec3/aec3.exe（WebRTC AEC3）。

用法：
    python aec_test.py            # 自动开浏览器
    python aec_test.py --port 8767

复用 aec_probe.py 里的设备选择、重采样、AEC3 调用，不重复实现。
"""

import argparse
import json
import os
import sys
import threading
import time
import webbrowser
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

import aec_probe as ap

HERE = os.path.dirname(os.path.abspath(__file__))
OUTDIR = ap.OUTDIR
CAP_SR = ap.CAP_SR
SR = ap.SR

# pythonw.exe 下 sys.stdout / sys.stderr 是 None，任何 print 都会抛 AttributeError。
# 用 .vbs 无窗口启动时正是这种情况，所以统一重定向到日志文件。
if sys.stdout is None or sys.stderr is None:
    os.makedirs(OUTDIR, exist_ok=True)
    _log = open(os.path.join(OUTDIR, "aec_test.log"), "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = _log
    if sys.stderr is None:
        sys.stderr = _log

SEC = 15.0        # 总录制时长
ECHO_SEC = 5.0    # 开头「只放声音、不说话」的时长
LEAD_SEC = 3      # 倒计时

LOCK = threading.Lock()
STATE = {
    "phase": "idle",      # idle / countdown / record / process / done / error
    "countdown": 0,
    "elapsed": 0.0,
    "total": SEC,
    "echo_sec": ECHO_SEC,
    "level_ref": -90.0,
    "level_mic": -90.0,
    "msg": "",
    "result": None,
    "devices": {"out": "", "in": ""},
}
BUFFERS = {}


def snap():
    with LOCK:
        d = dict(STATE)
        return json.loads(json.dumps(d))


def set_state(**kw):
    with LOCK:
        STATE.update(kw)


# ---------------------------------------------------------------- 录音

def _grab(dev, key, stop_at):
    """分块录，边录边算电平，供前端实时显示。"""
    chunks = []
    n_chunk = int(0.1 * CAP_SR)
    try:
        with dev.recorder(samplerate=CAP_SR, channels=1) as rec:
            while time.time() < stop_at:
                c = rec.record(numframes=n_chunk)
                if c is None or len(c) == 0:
                    break
                c = np.asarray(c, dtype=np.float64).reshape(-1)
                chunks.append(c)
                with LOCK:
                    STATE["level_" + key] = round(ap.rms_db(c), 1)
    except Exception as exc:
        with LOCK:
            STATE["msg"] = "%s 采集失败：%s" % (key, exc)
    BUFFERS[key] = np.concatenate(chunks) if chunks else np.zeros(0, np.float64)


def record_worker():
    try:
        lb, mic, spk, mic_name = ap.pick_devices()
        set_state(devices={"out": spk, "in": mic_name})

        for i in range(LEAD_SEC, 0, -1):
            set_state(phase="countdown", countdown=i)
            time.sleep(1.0)

        t0 = time.time()
        stop_at = t0 + SEC
        set_state(phase="record", countdown=0, elapsed=0.0,
                  level_ref=-90.0, level_mic=-90.0)

        t1 = threading.Thread(target=_grab, args=(lb, "ref", stop_at), daemon=True)
        t2 = threading.Thread(target=_grab, args=(mic, "mic", stop_at), daemon=True)
        t1.start()
        t2.start()
        while time.time() < stop_at:
            set_state(elapsed=round(time.time() - t0, 1))
            time.sleep(0.1)
        t1.join(timeout=5)
        t2.join(timeout=5)

        set_state(phase="process", elapsed=SEC, msg="正在消回声…")
        process()
    except Exception as exc:
        set_state(phase="error", msg="%s: %s" % (type(exc).__name__, exc))


# ---------------------------------------------------------------- 识别

_ENG = None


def get_engine():
    """延迟加载识别引擎，只建一次。云端模式秒开；本地模式要加载模型，所以复用。"""
    global _ENG
    if _ENG is None:
        import listen
        kind = listen.pick_engine("auto")
        _ENG = (kind, listen.Engine(kind))
    return _ENG


def asr_both(a_raw, a_aec):
    """对「原始」和「消回声后」各识别一遍，用来对比 AEC 到底帮了还是拖了。"""
    try:
        import listen  # noqa: F401  只为确认能导入
    except Exception as exc:
        return {"error": "识别模块加载失败：%s" % exc}
    try:
        kind, eng = get_engine()
    except Exception as exc:
        return {"error": "识别引擎初始化失败：%s" % exc}

    out = {"engine": kind}
    for key, arr in (("raw", a_raw), ("aec", a_aec)):
        t0 = time.time()
        try:
            # 腾讯云和 SenseVoice 都吃 float32 单声道；统一转一下最省心
            txt = eng.transcribe(np.asarray(arr, dtype=np.float32))
        except Exception as exc:
            txt = ""
            out[key + "_err"] = str(exc)[:140]
        out[key] = (txt or "").strip()
        out["ms_" + key] = int((time.time() - t0) * 1000)
        time.sleep(0.3)      # 两次连着打云端，隔一下避免限流
    return out


# ---------------------------------------------------------------- 处理

def process():
    ref_f = BUFFERS.get("ref")
    rec_f = BUFFERS.get("mic")
    if ref_f is None or len(ref_f) == 0:
        set_state(phase="error", msg="回环没采到数据")
        return
    if rec_f is None or len(rec_f) == 0:
        set_state(phase="error", msg="麦克风没采到数据")
        return

    rec = ap.resample(rec_f, CAP_SR, SR)
    ref = ap.resample(ref_f, CAP_SR, SR)
    n = min(len(rec), len(ref))
    rec, ref = rec[:n], ref[:n]

    ap.save_wav(os.path.join(OUTDIR, "ref.wav"), ap.to_i16(ref))
    ap.save_wav(os.path.join(OUTDIR, "mic_raw.wav"), ap.to_i16(rec))

    lv_ref = ap.rms_db(ref)
    lv_mic = ap.rms_db(rec)
    if lv_ref < -55.0:
        set_state(phase="error",
                  msg="回环几乎没有声音（%.0f dBFS）——系统没在放东西，或者游戏走的不是这个输出设备" % lv_ref)
        return
    if lv_mic < -55.0:
        set_state(phase="error",
                  msg="麦克风几乎没有声音（%.0f dBFS）——检查是不是被别的程序独占了" % lv_mic)
        return

    head = min(int(ECHO_SEC * SR), n)
    d0, z = ap.est_delay(rec[:head], ref[:head], SR)

    rec_i = ap.to_i16(rec)
    ref_i = ap.to_i16(ref)
    out_i = ap.run_aec3(rec_i, ref_i)

    m = min(len(out_i), head)
    score = ap.erle(rec_i[:m], out_i[:m])

    n2 = min(len(rec_i), len(out_i))
    rec_i, out_i = rec_i[:n2], out_i[:n2]
    talk = slice(min(int(ECHO_SEC * SR), n2 // 2), n2)
    e_before = float(np.mean(rec_i[talk].astype(np.float64) ** 2)) + 1e-9
    e_after = float(np.mean(out_i[talk].astype(np.float64) ** 2)) + 1e-9
    keep = 10.0 * np.log10(e_after / e_before)

    ap.save_wav(os.path.join(OUTDIR, "mic_aec.wav"), out_i)

    if z < 8.0:
        verdict = ("互相关没有明显峰值（z=%.1f），麦克风里几乎收不到系统声音。"
                   "这其实是好事——说明没有回声要消。" % z)
        grade = "none"
    elif score >= 20.0:
        verdict = "游戏声基本被压没了，这个效果够用，不用再上别的方案。"
        grade = "good"
    elif score >= 10.0:
        verdict = "能压，但还漏一点。先把麦克风靠近嘴、让它背对音箱，再测一次。"
        grade = "ok"
    else:
        verdict = ("压不下去。先确认 mic_raw 里游戏声是不是真的很大；"
                   "如果确实大，说明软件 AEC 顶不住，要考虑硬件波束麦。")
        grade = "bad"

    # 只把「说话段」送去识别：前 5 秒是纯回声，送进去只会干扰
    set_state(phase="process", msg="正在识别…")
    tail = min(int(ECHO_SEC * SR), n2 // 2)
    asr = asr_both(rec[tail:n2], out_i[tail:].astype(np.float64) / 32768.0)

    set_state(phase="done", msg="", result={
        "erle": round(score, 1),
        "delay_ms": round(d0 * 1000.0 / SR, 1),
        "z": round(z, 1),
        "level_ref": round(lv_ref, 1),
        "level_mic": round(lv_mic, 1),
        "keep_db": round(keep, 1),
        "grade": grade,
        "verdict": verdict,
        "asr": asr,
        "t": time.time(),
    })


# ---------------------------------------------------------------- 页面

HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>回声消除测试台</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
     background:#f7f7f5;color:#2c2c2a;padding:28px;line-height:1.6}
.wrap{max-width:720px;margin:0 auto}
h1{font-size:19px;font-weight:500;margin-bottom:4px}
.sub{font-size:13px;color:#5f5e5a;margin-bottom:20px}
.card{background:#fff;border:1px solid rgba(0,0,0,.12);border-radius:12px;
      padding:20px;margin-bottom:14px}
.dev{font-size:12px;color:#5f5e5a;margin-bottom:14px;line-height:1.9}
.dev b{color:#2c2c2a;font-weight:500}
button{font:inherit;font-size:15px;font-weight:500;color:#fff;background:#185FA5;
       border:0;border-radius:8px;padding:12px 28px;cursor:pointer;width:100%}
button:hover{background:#0C447C}
button:disabled{background:#b4b2a9;cursor:default}
.big{font-size:44px;font-weight:500;color:#185FA5;line-height:1.1}
.unit{font-size:15px;color:#5f5e5a;font-weight:400;margin-left:4px}
.row{display:flex;justify-content:space-between;font-size:13px;padding:5px 0;
     border-bottom:1px solid rgba(0,0,0,.06)}
.row:last-child{border:0}
.row span:first-child{color:#5f5e5a}
.row span:last-child{font-variant-numeric:tabular-nums}
.meter{margin-top:10px}
.meter .lbl{font-size:12px;color:#5f5e5a;display:flex;justify-content:space-between}
.bar{height:8px;background:#eeede8;border-radius:4px;overflow:hidden;margin-top:3px}
.fill{height:100%;width:0;background:#1D9E75;transition:width .1s linear}
.fill.ref{background:#378ADD}
.prog{height:6px;background:#eeede8;border-radius:3px;overflow:hidden;margin:16px 0 6px}
.prog div{height:100%;width:0;background:#185FA5;transition:width .1s linear}
.hint{font-size:13px;color:#5f5e5a}
.verdict{font-size:14px;padding:12px 14px;border-radius:8px;margin-top:14px}
.asr{margin-top:14px;padding:12px 14px;background:#f7f7f5;border-radius:8px}
.asrh{font-size:12px;color:#5f5e5a;margin-bottom:8px}
.asrr{display:flex;gap:10px;align-items:baseline;font-size:14px;padding:5px 0;
      border-bottom:1px solid rgba(0,0,0,.05)}
.asrr:last-child{border:0}
.asrr .tag{flex:0 0 70px;font-size:12px;color:#5f5e5a}
.asrr .txt{flex:1;word-break:break-all}
.asrr .ms{margin-left:auto;font-size:11px;color:#888780;font-variant-numeric:tabular-nums}
.diff{font-size:12px;color:#854F0B;margin-top:6px}
.same{font-size:12px;color:#27500A;margin-top:6px}
.good{background:#EAF3DE;color:#27500A}
.ok{background:#FAEEDA;color:#633806}
.bad{background:#FCEBEB;color:#7A1F1F}
.none{background:#E6F1FB;color:#0C447C}
audio{width:100%;margin-top:8px}
.audiolbl{font-size:12px;color:#5f5e5a;margin-top:12px}
.hide{display:none}
.err{background:#FCEBEB;color:#7A1F1F;font-size:13px;padding:12px 14px;
     border-radius:8px;margin-top:12px}
</style>
</head>
<body>
<div class="wrap">
  <h1>回声消除测试台</h1>
  <div class="sub">放点声音，前 5 秒别说话，之后正常说。全程 15 秒。</div>

  <div class="card">
    <div class="dev" id="dev">设备读取中…</div>
    <button id="go">开始测试</button>
    <div class="prog hide" id="progbox"><div id="prog"></div></div>
    <div class="hint hide" id="hint"></div>
    <div class="meter hide" id="meters">
      <div class="lbl"><span>系统正在放什么</span><span id="lref">-90 dBFS</span></div>
      <div class="bar"><div class="fill ref" id="bref"></div></div>
      <div class="lbl" style="margin-top:8px"><span>麦克风收到什么</span><span id="lmic">-90 dBFS</span></div>
      <div class="bar"><div class="fill" id="bmic"></div></div>
    </div>
    <div class="err hide" id="err"></div>
  </div>

  <div class="card hide" id="rescard">
    <div id="bigrow"></div>
    <div style="margin-top:16px">
      <div class="row"><span>延迟估计</span><span id="r_delay"></span></div>
      <div class="row"><span>相关性可信度 z</span><span id="r_z"></span></div>
      <div class="row"><span>回环电平</span><span id="r_lref"></span></div>
      <div class="row"><span>麦克风电平</span><span id="r_lmic"></span></div>
      <div class="row"><span>说话段能量变化</span><span id="r_keep"></span></div>
    </div>
    <div class="verdict" id="verdict"></div>
    <div class="asr" id="asrbox">
      <div class="asrh">语音识别 · <span id="eng">—</span></div>
      <div class="asrr"><span class="tag">麦克风原始</span><span class="txt" id="a_raw">—</span><span class="ms" id="m_raw"></span></div>
      <div class="asrr"><span class="tag">消回声之后</span><span class="txt" id="a_aec">—</span><span class="ms" id="m_aec"></span></div>
      <div id="cmp"></div>
    </div>
    <div class="audiolbl">系统正在放什么（参考）</div>
    <audio id="a1" controls></audio>
    <div class="audiolbl">麦克风原始（混着回声）</div>
    <audio id="a2" controls></audio>
    <div class="audiolbl">消完之后</div>
    <audio id="a3" controls></audio>
  </div>
</div>
<script>
const $=id=>document.getElementById(id);
let timer=null, running=false;

function dbToPct(db){
  const lo=-70, hi=-6;
  return Math.max(0, Math.min(100, (db-lo)/(hi-lo)*100));
}
function fmt(n){return (n>=0?'+':'')+n.toFixed(1);}

async function poll(){
  try{
    const r=await fetch('/api/state',{cache:'no-store'});
    const s=await r.json();
    $('dev').innerHTML='<b>输出</b> '+s.devices.out+'<br><b>输入</b> '+s.devices.in;
    $('lref').textContent=s.level_ref.toFixed(1)+' dBFS';
    $('lmic').textContent=s.level_mic.toFixed(1)+' dBFS';
    $('bref').style.width=dbToPct(s.level_ref)+'%';
    $('bmic').style.width=dbToPct(s.level_mic)+'%';

    if(s.phase==='countdown'){
      $('hint').textContent='准备… '+s.countdown;
      $('prog').style.width='0%';
    }else if(s.phase==='record'){
      $('meters').classList.remove('hide');
      const el=s.elapsed;
      $('prog').style.width=(el/s.total*100)+'%';
      if(el < s.echo_sec){
        $('hint').textContent='只放声音，别说话 —— 还剩 '+Math.ceil(s.echo_sec-el)+' 秒';
      }else{
        $('hint').textContent='现在开始正常说话 —— 还剩 '+Math.ceil(s.total-el)+' 秒';
      }
    }else if(s.phase==='process'){
      $('prog').style.width='100%';
      $('hint').textContent='正在消回声…';
    }else if(s.phase==='error'){
      $('err').classList.remove('hide');
      $('err').textContent=s.msg||'出错了';
      stopPoll();
    }else if(s.phase==='done'){
      stopPoll();
      showResult(s.result);
    }
  }catch(e){}
}

function showResult(r){
  if(!r) return;
  $('hint').classList.add('hide');
  $('rescard').classList.remove('hide');
  $('bigrow').innerHTML='<div class="big">'+fmt(r.erle)+'<span class="unit">dB 回声抑制量</span></div>';
  $('r_delay').textContent=fmt(r.delay_ms)+' ms';
  $('r_z').textContent=r.z.toFixed(1);
  $('r_lref').textContent=r.level_ref.toFixed(1)+' dBFS';
  $('r_lmic').textContent=r.level_mic.toFixed(1)+' dBFS';
  $('r_keep').textContent=fmt(r.keep_db)+' dB';
  const v=$('verdict');
  v.className='verdict '+r.grade;
  v.textContent=r.verdict;

  const a=r.asr||{};
  if(a.error){
    $('eng').textContent='不可用';
    $('a_raw').textContent=a.error;
    $('a_aec').textContent='—';
    $('m_raw').textContent=''; $('m_aec').textContent='';
    $('cmp').className='diff'; $('cmp').textContent='';
  }else{
    $('eng').textContent=a.engine||'—';
    $('a_raw').textContent=a.raw||'（没听出内容）';
    $('a_aec').textContent=a.aec||'（没听出内容）';
    $('m_raw').textContent=(a.ms_raw||0)+' ms';
    $('m_aec').textContent=(a.ms_aec||0)+' ms';
    const c=$('cmp');
    if(a.raw===a.aec){
      c.className='same'; c.textContent='两边一致';
    }else{
      c.className='diff'; c.textContent='两边不同 —— 消回声改变了识别结果';
    }
  }

  const t=Date.now();
  $('a1').src='/audio/ref.wav?t='+t;
  $('a2').src='/audio/mic_raw.wav?t='+t;
  $('a3').src='/audio/mic_aec.wav?t='+t;
  $('go').textContent='再测一次';
  $('go').disabled=false;
  running=false;
}

function stopPoll(){ if(timer){clearInterval(timer); timer=null;} }

$('go').onclick=async()=>{
  if(running) return;
  running=true;
  $('go').disabled=true;
  $('go').textContent='测试中…';
  $('err').classList.add('hide');
  $('rescard').classList.add('hide');
  $('hint').classList.remove('hide');
  $('hint').textContent='准备…';
  $('meters').classList.remove('hide');
  $('progbox').classList.remove('hide');
  try{
    const r=await fetch('/api/start',{method:'POST'});
    const j=await r.json();
    if(!j.ok){ throw new Error(j.msg||'启动失败'); }
    stopPoll();
    timer=setInterval(poll,150);
    poll();
  }catch(e){
    $('err').classList.remove('hide');
    $('err').textContent=e.message;
    $('go').disabled=false;
    $('go').textContent='开始测试';
    running=false;
  }
};

// 打开页面先拉一次设备信息
poll();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- 服务

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path, ctype):
        if not os.path.exists(path):
            self.send_error(404)
            return
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/":
            body = HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            # 不加这句的话，改了页面浏览器还拿缓存里的旧版，得手动 Ctrl+F5
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif p == "/api/state":
            self._json(snap())
        elif p.startswith("/audio/"):
            name = os.path.basename(p)
            if name not in ("ref.wav", "mic_raw.wav", "mic_aec.wav"):
                self.send_error(404)
                return
            self._file(os.path.join(OUTDIR, name), "audio/wav")
        else:
            self.send_error(404)

    def do_POST(self):
        p = self.path.split("?")[0]
        if p == "/api/start":
            with LOCK:
                busy = STATE["phase"] in ("countdown", "record", "process")
            if busy:
                self._json({"ok": False, "msg": "正在测试中"})
                return
            set_state(phase="countdown", countdown=LEAD_SEC, elapsed=0.0,
                      msg="", result=None, level_ref=-90.0, level_mic=-90.0)
            threading.Thread(target=record_worker, daemon=True).start()
            self._json({"ok": True})
        else:
            self.send_error(404)


def main():
    apd = argparse.ArgumentParser()
    apd.add_argument("--port", type=int, default=8767)
    apd.add_argument("--no-browser", action="store_true")
    args = apd.parse_args()

    os.makedirs(OUTDIR, exist_ok=True)

    # 先把设备名读出来，页面一打开就能看到
    try:
        _, _, spk, mic = ap.pick_devices()
        set_state(devices={"out": spk, "in": mic})
    except Exception as exc:
        set_state(msg="设备读取失败：%s" % exc)

    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = "http://127.0.0.1:%d/" % args.port
    print("测试台已启动：%s" % url)
    print("关掉这个窗口就停止。")
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    sys.exit(main())
