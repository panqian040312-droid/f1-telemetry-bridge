#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""麦克风识别检查器 —— 用比赛时一模一样的采集方式，测识别准不准。

和 asr_test.py 的区别：
    asr_test.py  浏览器录音（getUserMedia），自带自动增益和降噪，测的不是真实链路
    这个         和 bridge/listen 一样用 soundcard 直接开 WASAPI，是比赛时真正用的采集方式

怎么用：
    点一下按钮 → 开始说话 → 说完停 1 秒自动结束 → 出识别结果
    连续测几句，历史列表里能一眼看出准确率

不做回声消除。实测游戏声根本没进麦克风（纯零电平），AEC 反而会引入失真。

用法：
    python mic_check.py            # 自动开浏览器
    python mic_check.py --port 8768
"""

import argparse
import json
import os
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote_plus

import numpy as np

import aec_probe as ap

HERE = os.path.dirname(os.path.abspath(__file__))
OUTDIR = ap.OUTDIR
CAP_SR = ap.CAP_SR
SR = ap.SR

CHUNK = int(0.1 * CAP_SR)     # 每块 0.1 秒
WAIT_MAX = 6.0                # 等开口最多 6 秒
TALK_MAX = 12.0               # 一句话最多 12 秒
QUIET_STOP = 1.0              # 静音 1 秒判定说完
FLOOR_PAD = 12.0              # 门限 = 底噪 + 12 dB
FLOOR_MIN = -45.0             # 门限绝对值下限

if sys.stdout is None or sys.stderr is None:
    os.makedirs(OUTDIR, exist_ok=True)
    _log = open(os.path.join(OUTDIR, "mic_check.log"), "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = _log
    if sys.stderr is None:
        sys.stderr = _log

LOCK = threading.Lock()
STATE = {
    "phase": "idle",     # idle / wait / talk / asr / done / error
    "mode": "",          # asr = 说话识别；level = 环境电平测量
    "talk": 0.0,
    "level": -90.0,
    "level_ref": -90.0,
    "floor": -45.0,
    "msg": "",
    "result": None,
    "ask_ai": False,     # 识别完要不要顺手问 AI（验证提示词第 0 条的容错）
    "devices": {"out": "", "in": ""},
}
HISTORY = []
LEVEL_LOG = []      # 环境电平测量记录：对比不同音源漏进麦克风多少


def snap():
    with LOCK:
        d = dict(STATE)
        d["history"] = list(HISTORY)
        d["levels"] = list(LEVEL_LOG)
        return json.loads(json.dumps(d))


def set_state(**kw):
    with LOCK:
        STATE.update(kw)


# ---------------------------------------------------------------- 录音

def record_vad():
    """自适应门限：先听底噪，再等开口，说完静音 1 秒就停。"""
    try:
        lb, mic, spk, mic_name = ap.pick_devices()
        set_state(devices={"out": spk, "in": mic_name}, mode="asr")

        chunks = []
        with mic.recorder(samplerate=CAP_SR, channels=1) as rec:
            # 1. 底噪（3 块 = 0.3 秒）
            noise = []
            for _ in range(3):
                c = np.asarray(rec.record(CHUNK), dtype=np.float64).reshape(-1)
                noise.append(ap.rms_db(c))
            floor = max(float(np.median(noise)) + FLOOR_PAD, FLOOR_MIN)
            set_state(floor=round(floor, 1), phase="wait", talk=0.0)

            # 2. 等开口
            t0 = time.time()
            started = False
            quiet = 0
            while time.time() - t0 < WAIT_MAX:
                c = np.asarray(rec.record(CHUNK), dtype=np.float64).reshape(-1)
                lv = ap.rms_db(c)
                set_state(level=round(lv, 1))
                if lv > floor:
                    started = True
                    chunks.append(c)
                    break

            if not started:
                set_state(phase="error", msg="没听到你说话（门限 %.0f dBFS）。凑近点，或者声音大一点。" % floor)
                return

            # 3. 说话中，静音 1 秒结束
            set_state(phase="talk")
            t1 = time.time()
            while time.time() - t1 < TALK_MAX:
                c = np.asarray(rec.record(CHUNK), dtype=np.float64).reshape(-1)
                lv = ap.rms_db(c)
                chunks.append(c)
                set_state(level=round(lv, 1), talk=round(time.time() - t1, 1))
                if lv > floor:
                    quiet = 0
                else:
                    quiet += 1
                    if quiet >= int(QUIET_STOP / 0.1):
                        break

        if not chunks:
            set_state(phase="error", msg="没采到音频")
            return

        audio = np.concatenate(chunks)
        set_state(phase="asr", msg="正在识别…", talk=round(len(audio) / CAP_SR, 1))
        do_asr(audio)
    except Exception as exc:
        set_state(phase="error", msg="%s: %s" % (type(exc).__name__, exc))


# ---------------------------------------------------------------- 环境电平

def measure_level(secs=10.0, name=""):
    """同时录「系统在放什么」和「麦克风收到什么」，给出隔离度。

    ⚠️ 只测麦克风绝对值没用：音量一变数字就变。2026-10-28 实测同一个场景
    测两次差了 7–15 dB，完全没法比。真正的指标是**隔离度 = 回环 − 麦克风**，
    它跟音量无关，只反映「声音从音箱绕回麦克风被衰减了多少」。
    数值越大越干净（50 dB 以上基本听不见，20 dB 就漏得很明显）。
    """
    try:
        lb, mic, spk, mic_name = ap.pick_devices()
        set_state(devices={"out": spk, "in": mic_name}, mode="level",
                  phase="talk", talk=0.0, msg="", level=-90.0, level_ref=-90.0)

        stop_at = time.time() + secs
        t_start = time.time()
        buf = {}

        def grab(dev, key):
            parts, levels = [], []
            try:
                with dev.recorder(samplerate=CAP_SR, channels=1) as rec:
                    while time.time() < stop_at:
                        c = np.asarray(rec.record(CHUNK), dtype=np.float64).reshape(-1)
                        parts.append(c)
                        levels.append(ap.rms_db(c))
                        with LOCK:
                            STATE["level" if key == "mic" else "level_ref"] = round(levels[-1], 1)
                            STATE["talk"] = round(time.time() - t_start, 1)
            except Exception as exc:
                with LOCK:
                    STATE["msg"] = "%s 采集失败：%s" % (key, exc)
                    # 之前只写 msg，前端不显示，用户看到的就是"电平条卡住不动"
                    STATE["phase"] = "error"
            buf[key] = np.concatenate(parts) if parts else np.zeros(1)

        t1 = threading.Thread(target=grab, args=(mic, "mic"), daemon=True)
        t2 = threading.Thread(target=grab, args=(lb, "ref"), daemon=True)
        t1.start()
        t2.start()
        t1.join(timeout=secs + 5)
        t2.join(timeout=secs + 5)

        a_mic = buf.get("mic", np.zeros(1))
        a_ref = buf.get("ref", np.zeros(1))
        if len(a_mic) < CAP_SR or len(a_ref) < CAP_SR:
            set_state(phase="error", msg="采到的数据太短，可能有一路失败了")
            return

        lv_mic = ap.rms_db(a_mic)
        lv_ref = ap.rms_db(a_ref)

        # 回环太低 = 系统根本没在放声音。这时候算出来的隔离度是负数、毫无意义，
        # 直接拒绝这次测量，免得一堆废数据混进对比表（2026-10-28 就发生过）。
        if lv_ref < -60.0:
            set_state(phase="error",
                      msg="系统没在放声音（回环 %.0f dBFS），这次测不出隔离度。"
                          "确认视频在播、音量没被静音，再测一次。" % lv_ref)
            return

        iso = lv_ref - lv_mic        # 隔离度，越大越干净

        n = len(a_mic) // CHUNK
        peak = max(ap.rms_db(a_mic[i * CHUNK:(i + 1) * CHUNK]) for i in range(n)) if n else -240.0

        # 把漏进麦克风的声音直接送识别 —— 这才是最终要回答的问题：
        # 音箱在放工程师说话，麦克风收进来的那点声音，会不会被识别成文字。
        heard = ""
        try:
            m16 = ap.resample(a_mic, CAP_SR, SR)
            r16 = ap.resample(a_ref, CAP_SR, SR)
            ap.save_wav(os.path.join(OUTDIR, "level_mic.wav"), ap.to_i16(m16))
            ap.save_wav(os.path.join(OUTDIR, "level_ref.wav"), ap.to_i16(r16))
            set_state(phase="asr", msg="正在识别漏进来的声音…")
            kind, eng = get_engine()
            heard = (eng.transcribe(np.asarray(m16, dtype=np.float32)) or "").strip()
        except Exception as exc:
            heard = "（识别失败：%s）" % str(exc)[:60]

        item = {"name": (name or "").strip() or ("场景 %d" % (len(LEVEL_LOG) + 1)),
                "ref": round(lv_ref, 1), "mic": round(lv_mic, 1),
                "iso": round(iso, 1), "peak": round(peak, 1),
                "heard": heard,
                "secs": round(len(a_mic) / float(CAP_SR), 1),
                "at": time.strftime("%H:%M:%S")}
        with LOCK:
            LEVEL_LOG.insert(0, item)
            del LEVEL_LOG[8:]
        set_state(phase="done", talk=0.0, msg="")
    except Exception as exc:
        set_state(phase="error", msg="%s: %s" % (type(exc).__name__, exc))


# ---------------------------------------------------------------- 识别

_ENG = None


def get_engine():
    global _ENG
    if _ENG is None:
        import listen
        kind = listen.pick_engine("auto")
        _ENG = (kind, listen.Engine(kind))
    return _ENG


def do_asr(audio_48k):
    try:
        kind, eng = get_engine()
    except Exception as exc:
        set_state(phase="error", msg="识别引擎启动失败：%s" % exc)
        return

    audio = ap.resample(audio_48k, CAP_SR, SR)
    ap.save_wav(os.path.join(OUTDIR, "last_speech.wav"), ap.to_i16(audio))

    t0 = time.time()
    try:
        raw = (eng.transcribe(np.asarray(audio, dtype=np.float32)) or "").strip()
    except Exception as exc:
        set_state(phase="error", msg="识别失败：%s" % str(exc)[:140])
        return
    ms = int((time.time() - t0) * 1000)

    # 必须和真实链路（listen.py）一样过一遍纠错表，否则这里测的是「未纠错」的结果，
    # 和比赛时实际拿到的文本不一致 —— 那测试就白做了。
    try:
        import listen
        text, changed = listen.fix_asr(raw)
    except Exception:
        text, changed = raw, False

    item = {"text": text, "raw": raw if changed else "", "fixed": bool(changed),
            "ms": ms, "engine": kind, "dur": round(len(audio) / SR, 1),
            "at": time.strftime("%H:%M:%S")}

    # 可选：把识别结果直接交给 AI，验证它会不会自己把错字纠过来
    #（就是验证 listen.AI_PROMPT 第 0 条到底管不管用）
    with LOCK:
        want_ai = STATE.get("ask_ai")
    if want_ai:
        set_state(phase="asr", msg="正在问 AI…")
        try:
            import listen as _l
            # 密码取自 chat.py 的 PASSWORD_DEFAULT，网关是 start-serve-f1.cmd 起的 8098
            ans = _l.ask_gateway(
                _l.GATEWAY_DEFAULT, "f1voice-2026", text,
                conv_id="mic-check", timeout=45,
                ctx="（这是语音识别测试，没有遥测数据。重点看你能不能听懂我这句话）")
            item["answer"] = (ans or "").strip() or "（没拿到回答，网关可能在报错）"
        except Exception as exc:
            item["answer"] = "AI 调用失败：%s" % str(exc)[:120]

    with LOCK:
        HISTORY.insert(0, item)
        del HISTORY[12:]
    set_state(phase="done", msg="", result=item)


# ---------------------------------------------------------------- 页面

HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>麦克风识别检查</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
     background:#f7f7f5;color:#2c2c2a;padding:28px;line-height:1.6}
.wrap{max-width:680px;margin:0 auto}
h1{font-size:19px;font-weight:500;margin-bottom:4px}
.sub{font-size:13px;color:#5f5e5a;margin-bottom:20px}
.card{background:#fff;border:1px solid rgba(0,0,0,.12);border-radius:12px;
      padding:20px;margin-bottom:14px}
.dev{font-size:12px;color:#5f5e5a;margin-bottom:14px;line-height:1.9}
.dev b{color:#2c2c2a;font-weight:500}
button{font:inherit;font-size:15px;font-weight:500;color:#fff;background:#185FA5;
       border:0;border-radius:8px;padding:13px 28px;cursor:pointer;width:100%}
button:hover{background:#0C447C}
button:disabled{background:#b4b2a9;cursor:default}
.ghost{background:#fff;color:#5f5e5a;border:1px solid rgba(0,0,0,.12);
       font-size:13px;padding:8px 16px;width:auto;margin-top:14px}
.ghost:hover{background:#f1efe8;color:#2c2c2a}
.stage{font-size:15px;color:#5f5e5a;margin-top:16px;min-height:24px}
.bar{height:8px;background:#eeede8;border-radius:4px;overflow:hidden;margin-top:10px}
.fill{height:100%;width:0;background:#1D9E75;transition:width .1s linear}
.big{font-size:22px;font-weight:500;color:#2c2c2a;margin-top:6px;line-height:1.5;
     min-height:52px;word-break:break-all}
.meta{font-size:12px;color:#888780;margin-top:6px}
.fx{font-size:10px;color:#633806;background:#FAEEDA;padding:1px 4px;
    border-radius:3px;margin-left:3px;white-space:nowrap}
.chk{display:flex;align-items:center;gap:7px;font-size:13px;color:#5f5e5a;
     margin-top:14px;cursor:pointer;user-select:none}
.chk input{width:15px;height:15px;cursor:pointer}
.ansbox{margin-top:14px;padding:12px 14px;background:#E6F1FB;border-radius:8px}
.anslbl{font-size:12px;color:#185FA5;margin-bottom:6px}
.anstxt{font-size:15px;color:#0C447C;line-height:1.6;word-break:break-all}
input[type=text]{width:100%;font:inherit;font-size:13px;padding:9px 11px;
  border:1px solid rgba(0,0,0,.15);border-radius:8px;background:#fff;color:#2c2c2a}
input[type=text]:focus{outline:none;border-color:#185FA5}
.ltbl{width:100%;font-size:13px;border-collapse:collapse;margin-top:12px}
.ltbl th{text-align:left;font-weight:400;font-size:11px;color:#888780;
  padding:6px 4px;border-bottom:1px solid rgba(0,0,0,.1)}
.ltbl td{padding:7px 4px;border-bottom:1px solid rgba(0,0,0,.06);
  font-variant-numeric:tabular-nums}
.ltbl td.n{font-variant-numeric:normal;max-width:220px}
.heard{font-size:11px;color:#5f5e5a;margin-top:3px;line-height:1.4;
       white-space:normal;word-break:break-all}
.heard b{font-weight:500;color:#854F0B}
.err{background:#FCEBEB;color:#7A1F1F;font-size:13px;padding:12px 14px;
     border-radius:8px;margin-top:12px}
.hist{font-size:13px}
.hrow{display:flex;gap:10px;padding:8px 0;border-bottom:1px solid rgba(0,0,0,.06)}
.hrow:last-child{border:0}
.hrow .t{flex:0 0 52px;color:#888780;font-size:12px;font-variant-numeric:tabular-nums}
.hrow .x{flex:1;word-break:break-all}
.hrow .m{flex:0 0 58px;text-align:right;color:#888780;font-size:11px;
         font-variant-numeric:tabular-nums}
.sec{font-size:13px;color:#5f5e5a;margin-bottom:10px;display:flex;
     justify-content:space-between;align-items:baseline}
.hide{display:none}
</style>
</head>
<body>
<div class="wrap">
  <h1>麦克风识别检查</h1>
  <div class="sub">点一下，然后说话。说完停一下会自动结束。</div>

  <div class="card">
    <div class="dev" id="dev">设备读取中…</div>
    <button id="go">开始说话</button>
    <label class="chk"><input type="checkbox" id="ai"> 顺便问 AI（验证它能不能自己纠正错字）</label>
    <div class="stage" id="stage"></div>
    <div class="bar"><div class="fill" id="lvl"></div></div>
    <div class="big" id="text"></div>
    <div class="meta" id="meta"></div>
    <div class="ansbox hide" id="ansbox">
      <div class="anslbl">工程师回答</div>
      <div class="anstxt" id="ans"></div>
    </div>
    <div class="err hide" id="err"></div>
  </div>

  <div class="card">
    <div class="sec"><span>环境电平测量（10 秒，这 10 秒里不要说话）</span></div>
    <input type="text" id="lname" placeholder="这次放的是什么？例：LoL 带解说">
    <button class="ghost" id="lvlgo" style="width:100%;margin-top:10px">开始测 10 秒</button>
    <div class="stage" id="lstage"></div>
    <div class="prog hide" id="lprogbox"><div id="lprog"></div></div>
    <div class="meter hide" id="lmeters">
      <div class="lbl"><span>系统在放什么</span><span id="llref">-90 dBFS</span></div>
      <div class="bar"><div class="fill ref" id="lbref"></div></div>
      <div class="lbl" style="margin-top:8px"><span>麦克风收到什么</span><span id="llmic">-90 dBFS</span></div>
      <div class="bar"><div class="fill" id="lbmic"></div></div>
    </div>
    <div id="lvltbl"></div>
  </div>

  <div class="card">
    <div class="sec"><span>最近 12 句</span><button class="ghost" id="clr">清空</button></div>
    <div class="hist" id="hist"><span style="color:#888780">还没有记录</span></div>
  </div>
</div>
<script>
const $=id=>document.getElementById(id);
let timer=null, running=false;

function pct(db){
  const lo=-70, hi=-6;
  return Math.max(0, Math.min(100, (db-lo)/(hi-lo)*100));
}

async function poll(){
  try{
    const r=await fetch('/api/state',{cache:'no-store'});
    const s=await r.json();
    $('dev').innerHTML='<b>输出</b> '+s.devices.out+'<br><b>输入</b> '+s.devices.in;
    $('lvl').style.width=pct(s.level)+'%';

    if(s.phase==='wait'){
      $('stage').textContent='在等——现在说话就行（门限 '+s.floor+' dBFS）';
    }else if(s.phase==='talk'){
      $('stage').textContent='正在录 '+s.talk+' 秒，说完停一下';
    }else if(s.phase==='asr'){
      $('stage').textContent='正在识别…';
    }else if(s.phase==='error'){
      $('stage').textContent='';
      $('err').classList.remove('hide');
      $('err').textContent=s.msg||'出错了';
      reset();
    }else if(s.phase==='done'){
      $('stage').textContent='';
      showResult(s.result);
      reset();
    }
    if(s.mode==='level'){
      if(s.phase==='talk'){
        $('lstage').textContent='正在录 '+(s.talk||0)+' / 10 秒 —— 别说话';
        $('lprogbox').classList.remove('hide');
        $('lmeters').classList.remove('hide');
        $('lprog').style.width=Math.min(100,(s.talk||0)/10*100)+'%';
        const r=s.level_ref||-90, m=s.level||-90;
        $('llref').textContent=r.toFixed(1)+' dBFS';
        $('llmic').textContent=m.toFixed(1)+' dBFS';
        $('lbref').style.width=pct(r)+'%';
        $('lbmic').style.width=pct(m)+'%';
      }else if(s.phase==='done'){
        $('lstage').textContent='测完了';
        $('lvlgo').disabled=false;
        $('lvlgo').textContent='开始测 10 秒';
      }else if(s.phase==='error'){
        $('lstage').textContent=s.msg||'出错了';
        $('lvlgo').disabled=false;
        $('lvlgo').textContent='开始测 10 秒';
      }else{
        $('lstage').textContent='';
      }
    }else{
      $('lstage').textContent='';
    }
    renderLevels(s.levels||[]);
    renderHist(s.history||[]);
  }catch(e){}
}

function showResult(r){
  if(!r) return;
  $('text').textContent=r.text||'（没听出内容）';
  let m=r.engine+' · '+r.ms+' ms · 音频 '+r.dur+' 秒';
  if(r.fixed) m='原始「'+r.raw+'」已纠错 · '+m;
  $('meta').textContent=m;
  if(r.answer){
    $('ansbox').classList.remove('hide');
    $('ans').textContent=r.answer;
  }else{
    $('ansbox').classList.add('hide');
    $('ans').textContent='';
  }
}

function renderLevels(L){
  const box=$('lvltbl');
  if(!L.length){ box.innerHTML=''; return; }
  let h='<table class="ltbl"><tr><th>场景</th><th>回环</th><th>麦克风</th><th>隔离度</th><th>峰值</th></tr>';
  for(const x of L){
    const iso=x.iso||0;
    const c = iso>=45 ? '#27500A' : (iso>=30 ? '#633806' : '#7A1F1F');
    const heard = x.heard ? '<div class="heard">识别到：<b>'+x.heard+'</b></div>' : '';
    h+='<tr><td class="n">'+x.name+heard+'</td>'+
       '<td>'+(x.ref||0).toFixed(1)+'</td>'+
       '<td>'+(x.mic||0).toFixed(1)+'</td>'+
       '<td style="color:'+c+';font-weight:500">'+iso.toFixed(1)+'</td>'+
       '<td>'+(x.peak||0).toFixed(1)+'</td></tr>';
  }
  h+='</table>';
  box.innerHTML=h;
}

function renderHist(h){
  const box=$('hist');
  if(!h.length){ box.innerHTML='<span style="color:#888780">还没有记录</span>'; return; }
  box.innerHTML=h.map(x=>
    '<div class="hrow"><span class="t">'+x.at+'</span>'+
    '<span class="x">'+(x.text||'（空）')+(x.fixed?'<span class="fx">纠</span>':'')+'</span>'+
    '<span class="m">'+x.ms+'ms</span></div>').join('');
}

function reset(){
  running=false;
  $('go').disabled=false;
  $('go').textContent='再说一句';
  // 🔴 这里绝对不能 clearInterval。
  // 以前就是这么写的，导致测完第一次定时器被清掉，页面从此不再刷新；
  // 第二次点按钮虽然服务端在跑，但界面一动不动，看起来就是"整个卡死"。
  // 现在改成一个常驻定时器，永不清除。
}

$('go').onclick=async()=>{
  if(running) return;
  running=true;
  $('go').disabled=true;
  $('go').textContent='听着…';
  $('err').classList.add('hide');
  $('text').textContent='';
  $('meta').textContent='';
  try{
    const r=await fetch('/api/start?ai='+($('ai').checked?1:0),{method:'POST'});
    const j=await r.json();
    if(!j.ok) throw new Error(j.msg||'启动失败');
    poll();
  }catch(e){
    $('err').classList.remove('hide');
    $('err').textContent=e.message;
    reset();
  }
};

$('lvlgo').onclick=async()=>{
  const n=encodeURIComponent($('lname').value||'');
  $('lvlgo').disabled=true;
  $('lvlgo').textContent='录制中…';
  try{
    const r=await fetch('/api/level?name='+n,{method:'POST'});
    const j=await r.json();
    if(!j.ok) throw new Error(j.msg||'启动失败');
    $('lstage').textContent='准备中…';
    poll();
  }catch(e){
    $('lstage').textContent=e.message;
    $('lvlgo').disabled=false;
    $('lvlgo').textContent='开始测 10 秒';
  }
};

$('clr').onclick=async()=>{
  await fetch('/api/clear',{method:'POST'});
  renderHist([]);
};

// 常驻轮询，永不清除。之前是"点按钮才启动定时器"，测完一次 reset() 把它清掉，
// 页面从此不再刷新 —— 这就是"第二次点整个卡死"的真正原因。
setInterval(poll, 200);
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
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif p == "/api/state":
            self._json(snap())
        elif p == "/audio/last.wav":
            path = os.path.join(OUTDIR, "last_speech.wav")
            if not os.path.exists(path):
                self.send_error(404)
                return
            with open(path, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def do_POST(self):
        p = self.path.split("?")[0]
        if p == "/api/start":
            with LOCK:
                st = STATE["phase"]
                tk = float(STATE.get("talk") or 0.0)
                # 上一轮卡死时强制放行，否则按钮会永远被"忙"挡住
                stuck = (st == "talk" and tk >= 14.0)
            if stuck:
                set_state(phase="idle", talk=0.0, msg="")
                st = "idle"
            if st in ("wait", "talk", "asr"):
                self._json({"ok": False, "msg": "还在处理上一句，等它结束"})
                return
            # URL 里带 ?ai=1 才问 AI，默认只识别
            set_state(phase="wait", talk=0.0, level=-90.0, msg="", result=None,
                      ask_ai=("ai=1" in self.path))
            threading.Thread(target=record_vad, daemon=True).start()
            self._json({"ok": True})
        elif p == "/api/level":
            name = ""
            if "?" in self.path:
                for kv in self.path.split("?", 1)[1].split("&"):
                    if kv.startswith("name="):
                        name = unquote_plus(kv[5:])
            with LOCK:
                st = STATE["phase"]
                tk = float(STATE.get("talk") or 0.0)
                # 上一轮如果卡死（phase 停在 talk 但计时早超过 10 秒），强制放行
                stuck = (st == "talk" and tk >= 14.0)
            if stuck:
                set_state(phase="idle", talk=0.0, msg="")
                st = "idle"
            if st in ("wait", "talk", "asr"):
                self._json({"ok": False, "msg": "还在录音中，等这一轮结束"})
                return
            threading.Thread(target=measure_level, args=(10.0, name), daemon=True).start()
            self._json({"ok": True})
        elif p == "/api/clear":
            with LOCK:
                del HISTORY[:]
            self._json({"ok": True})
        else:
            self.send_error(404)


def main():
    apd = argparse.ArgumentParser()
    apd.add_argument("--port", type=int, default=8768)
    apd.add_argument("--no-browser", action="store_true")
    args = apd.parse_args()

    os.makedirs(OUTDIR, exist_ok=True)
    try:
        _, _, spk, mic = ap.pick_devices()
        set_state(devices={"out": spk, "in": mic})
    except Exception as exc:
        set_state(msg="设备读取失败：%s" % exc)

    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = "http://127.0.0.1:%d/" % args.port
    print("识别检查器：%s" % url)
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    sys.exit(main())
