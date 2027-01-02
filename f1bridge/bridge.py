#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
F1 25 遥测桥
    F1 25 ──UDP──> 桥 ──原样转发一份──> MOZA Pit House（本机实测 22027）
                     └──解析 + 累积圈次 + 算策略──> 本机 HTTP 接口

只用 Python 标准库，不需要装任何依赖。

常规用法（在本文件夹下执行）：
    python bridge.py                    听 20777，转发给 MOZA，HTTP 开在 8765
    python bridge.py --voice            额外开启语音播报（用 Windows 自带语音，需实测）
    python bridge.py --dump             只统计收到的包类型和长度
    python bridge.py --no-forward       不转发给 MOZA

读数据：
    http://127.0.0.1:8765/radio     一段话讲清现在的局面（推荐先看这个）
    http://127.0.0.1:8765/strategy  策略结论（JSON）
    http://127.0.0.1:8765/laps      已跑完的圈次记录（JSON）
    http://127.0.0.1:8765/state     全部实时数据（JSON）
    http://127.0.0.1:8765/raw       每种包的原始前 64 字节（核对字段用）
    http://127.0.0.1:8765/          实时面板
"""

import argparse
import collections
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import webbrowser
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 让 packets.py / analysis.py 能被找到，不受"从哪个目录启动"影响
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import atomicio
import coach
import driving
import lapctx
import rivals
import mode
import packets as pk
import race_ops
import race_plan
import radio
import speech
import ttslock
from analysis import LapLog

# ---------------------------------------------------------------- 共享状态

LOCK = threading.RLock()
# 必须是可重入锁：warn() 自己会拿这把锁，而它有时候是在持锁的代码里被调用的
# （比如包长度不符那条告警）。用普通 Lock 会当场死锁，桥看起来还在、其实不干活了。

LIVE = {
    "session": None, "lapData": None, "carTelemetry": None,
    "carStatus": None, "carDamage": None, "sessionHistory": None,
    "motionEx": None,
    "gridLap": None,          # 22 台车的圈数据（找前车、看他进没进站）
    "gridStatus": None,       # 22 台车的轮胎配方/胎龄
    "gridDamage": None,       # 22 台车的轮胎磨损（用来预测别人的进站）
    "playerCarIndex": None,
}

# 2026-12-29 时序一致性（见 docs/reviews/2026-12-29-realtime-state-strategy-refactor-plan.md）：
# 快照带版本号、回退代数、每个 LIVE 字段最后一次写入时间。
# · _REWIND_EPOCH：每次回退 +1；旧 epoch 的待播建议和旧快照全部作废。
# · _SNAP_SEQ：每次生成可分析快照 +1，/briefing_snapshot 的 state 与 strategy 共用同一个。
# · _LIVE_AT：UDP 包异步到达，没有"同一帧"，所以只如实记录每个字段的年龄。
_REWIND_EPOCH = [0]
_SNAP_SEQ = [0]
_LIVE_AT = {}             # LIVE key -> time.time()


def _mark_live(*keys, now=None):
    """记下这些 LIVE 字段的更新时间（调用方持 LOCK）。"""
    now = time.time() if now is None else now
    for k in keys:
        _LIVE_AT[k] = now


def _store_tables(parsed):
    """把"整张表"类的数据塞进 LIVE：对手的胎、每圈名次、赛车手名、调校、成绩单。

    单独拆出来是为了别把 on_packet 撑爆（那里已经是收包主循环）。
    """
    touched = []
    for key, dst in (("gridStatus", "gridStatus"), ("gridDamage", "gridDamage"),
                     ("lapPositions", "lapPositions"), ("tyreSets", "tyreSets"),
                     ("carSetups", "carSetups"),
                     ("finalClassification", "finalClassification")):
        if parsed.get(key):
            LIVE[dst] = parsed[key]
            touched.append(dst)
    if parsed.get("participants"):
        LIVE["participants"] = parsed["participants"]["drivers"]
        touched.append("participants")
    if touched:
        _mark_live(*touched)

# 最近十几秒内的"异常动作"（锁死 / 出弯打滑 / 压出赛道）。
# 语音里问"我锁死了怎么办"要答得具体，就必须有这个东西。
INCIDENTS = []
# 每台车的历史包（stint 数 = 已经停过几次）和磨损轨迹（算别人的退化率）
HISTORY = {}          # carIdx -> sessionHistory dict
WEAR_HIST = {}        # carIdx -> [(lap, wear%)]

# ---- 进站口在赛道上的位置（米）
# 游戏没告诉我们进站口在哪，但**我们自己进站的那一刻**的 lapDistanceM 就是它。
# 第一次进站学一次，按赛道存下来，之后每个赛季都能用。
PITS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pits.json")
# 车手说"别烦我"之后，这里会出现一个文件，所有自动播报静默；删掉就恢复。
PEN_QUIET_S = 8           # 线上：等这么久再说策略，避开游戏自己念罚时
PEN_CONFIRM_S = 15        # 离线单人：罚时连续这么久还没回退掉，才算真的
                          # （回退能退到 10 秒前，所以他一般 10 秒内就决定了）
FLBK_PENDING = [False]    # 刚发生过回退，罚时状态要作废
# PENA 事件的类型名（官方附录 Penalty types）。**必须定义在这** ——
# 2026-10-25 发现它和 PEN_LAST 一起丢了，_on_penalty 里引用未定义变量，
# 桥一旦收到罚单事件就 NameError，收包线程直接死。
PENALTY_TYPES = {0: "通过维修区", 1: "停走罚", 2: "发车位罚", 3: "罚时提醒",
                 4: "时间罚", 5: "警告", 6: "取消资格"}
PEN_LAST = [None]     # 上一条罚单的指纹，去重用（游戏同一罚单会发两次）
TRACE = driving.LapTrace()   # 本圈的操作账本（油/刹车/转向/交通）
CUR_SID = [None]        # 当前赛段类型 id（fire 判断"排位赛默认静音"要用）
try:
    with open(PITS_FILE, encoding="utf-8") as _f:
        PIT_ENTRY = json.load(_f)
except Exception:
    PIT_ENTRY = {}


def save_pits():
    """原子写：走 atomicio（临时名带 pid/线程，被占用会自动重试）。

    以前这里自己抄了一份「写 .tmp → fsync → os.replace」，和 pitentry.py、
    racenet.py 各一份（改进表 P2-10）。三份逻辑一样、都没重试，
    而 Windows 上杀软/索引器占用目标文件是常态（WinError 32）。
    现在只留 atomicio 一处。
    """
    try:
        atomicio.write_json_atomic(PITS_FILE, PIT_ENTRY, indent=1)
    except OSError:
        pass          # 学习结果丢了不致命，下一圈还会再写


def pit_approach(st):
    """离进站口还有多少米。不知道进站口在哪就返回 None（当成"还远"）。

    pits.json 里可能有两种写法：
        16                     老格式，只有一个数（pitStatus 翻转点，偏晚）
        {"entry": 3920, "gate": 4268}
                                entry = 真正脱离赛车线的那一米（用 pitentry.py 算的），
                                gate  = 游戏把状态翻成"进站中"的地方。优先用 entry。
    """
    lap = st.get("lapData") or {}
    sess = st.get("session") or {}
    tid = sess.get("trackId")
    raw = PIT_ENTRY.get(str(tid)) if tid is not None else None
    if isinstance(raw, dict):
        raw = raw.get("entry") if raw.get("entry") is not None else raw.get("gate")
    entry = raw
    d = lap.get("lapDistanceM")
    length = sess.get("trackLengthM") or 0
    if entry is None or d is None or not length:
        return None
    return (entry - d) % length
_INCIDENT_KEEP_SEC = 15.0
WHEELS_CN = ["左后", "右后", "左前", "右前"]
OFFROAD_TYPES = (4, 5, 6, 7, 8)


def _add_incident(kind, wheel, dist, value, now):
    for e in reversed(INCIDENTS):
        if e["kind"] == kind and e["wheel"] == wheel and now - e["t"] < 1.2:
            return                      # 同一次动作不重复记
    INCIDENTS.append({"t": now, "kind": kind, "wheel": wheel,
                      "dist": dist, "value": round(value, 3)})
    if len(INCIDENTS) > 40:
        del INCIDENTS[:-40]


def _track_incidents():
    """按 60Hz 的车遥测包算一次：这一帧有没有锁死 / 打滑 / 压草"""
    tel = LIVE.get("carTelemetry") or {}
    mx = LIVE.get("motionEx") or {}
    lap = LIVE.get("lapData") or {}
    spd = tel.get("speedKph")
    ws = mx.get("wheelSpeedMs")
    if spd is None or not ws or spd < 20:
        return
    v = spd / 3.6
    now = time.time()
    dist = lap.get("lapDistance")
    brk = tel.get("brake") or 0.0

    if brk > 0.4:                        # 刹车中：轮速明显低于车速 = 锁死
        for i, w in enumerate(ws):
            if w > 0 and w / v < 0.78:
                _add_incident("lock", WHEELS_CN[i], dist, w / v, now)
                break
    elif brk < 0.25:                     # 没刹车：后轮空转 = 出弯打滑
        for i in (0, 1):
            if ws[i] > 0 and ws[i] / v > 1.15:
                _add_incident("spin", WHEELS_CN[i], dist, ws[i] / v, now)
                break

    surf = tel.get("surfaceType") or []
    for i, s in enumerate(surf):
        if s in OFFROAD_TYPES:
            _add_incident("off", WHEELS_CN[i], dist, s, now)
            break


def recent_incidents():
    now = time.time()
    return [e for e in INCIDENTS if now - e["t"] <= _INCIDENT_KEEP_SEC]

STATE = {
    "startedAt": time.time(),
    "listen": None,
    "forwardTargets": [],
    "voiceEnabled": False,
    "scope": {},            # packetId -> 最近一次解析结果
    "raw": {},              # packetId -> {bytes, hex}
    "counters": {},         # packetId -> 收包数
    "sizeMismatch": {},     # packetId -> 与官方声明大小不符的次数
    "badPackets": 0,        # 长度不符 + 不认识的包，合计（这些一律不进当前状态）
    "unknownPackets": 0,    # 其中"包 ID 不认识 / 包头读不出"的那部分
    "lostFrames": {},       # packetId -> 按帧号算出来的丢包数（见 _track_lost）
    "lostFramesTotal": 0,
    "totalPackets": 0,
    "totalBytes": 0,        # 累计收到的字节数，用来算"全存原始包要多大"
    "forwarded": 0,
    "lastPacketAt": None,
    # 最近一次"驾驶遥测"（包 0/2/6/7/10/13）到达时间。冲线后游戏还会继续发
    # SessionHistory / FinalClassification 包，lastPacketAt 一直被刷新，但
    # LapData/CarStatus 已经冻结在终点那一帧——广播线程必须看这个，不能看 lastPacketAt。
    "lastLiveAt": None,
    "warnings": [],
    "spoken": [],
    # 2027-01-02：Q3 后写入的赛前策略（run/race_plan.json）；桥只读不现场生成
    "racePlan": None,
    "racePlanLive": None,
    "racePlanError": "",
    # 亮灯前自动兜底（用户忘说“更新策略”时，后台线程汇总练习 raw 生成一次）
    "racePlanAuto": None,
}

LOG = LapLog()


_WARN_FH = [None]     # 告警流水文件句柄（懒开）
_WARN_SEEN = set()    # 已落盘的告警，去重用


def _warn_file(msg):
    """把告警追加进 logs/warnings.log，同时打到标准输出。

    🔴 2026-11-05 补的。原来 warn() 只往 STATE["warnings"] 塞一句话就完了：
      不打印、不落盘，托盘只显示「告警 N 条」，你永远不知道是哪几条；
      进程一退内存就空，事后查不到。
      而「包格式变了」这类事故，恰恰只能靠这条流水留证据 —— 见 P0-1。
    """
    try:
        if _WARN_FH[0] is None:
            d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
            os.makedirs(d, exist_ok=True)
            _WARN_FH[0] = open(os.path.join(d, "warnings.log"), "a",
                               encoding="utf-8", buffering=1)
        _WARN_FH[0].write("%s\t%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass                              # 日志写不出来也不能影响收包
    try:
        print("[警告] %s" % msg, flush=True)
    except Exception:
        pass


def warn(msg):
    with LOCK:
        fresh = msg not in STATE["warnings"]
        if fresh and len(STATE["warnings"]) < 30:
            STATE["warnings"].append(msg)     # 面板那张表，去重且最多 30 条
    # 落盘只对「从没见过的消息」做一次：收包 237 次/秒，不去重会把磁盘写爆。
    # _WARN_SEEN 不设上限 —— 上面那个 30 是面板的显示上限，不该限制留证据。
    if fresh and msg not in _WARN_SEEN:
        _WARN_SEEN.add(msg)
        _warn_file(msg)


# ---------------------------------------------------------------- 播报留痕
#
# 一句话从"算出来"到"念出来"中间隔着电台队列：普通消息最多等 10 秒，
# 两句之间还要空 6 秒，排队上限 6 条 —— 排到队尾的圈速点评可能半分钟后才出声。
# 那时候车已经跑出小半圈，"你在 T14 前该进站"这种话就变成废话了。
#
# 原来 STATE["spoken"] 只记 t 和 text，两个问题都答不了：
#   ① 这句话是在第几圈、哪个位置算出来的？（不知道位置就没法判断过没过期）
#   ② 它到底出声了没有？（标签只有一个 muted，念没念出来看不出）
#
# 现在每句都落一行到 logs/broadcast.jsonl，和 run/spoken.txt 对账，
# 对账逻辑在 broadcast_audit.py。落盘用行缓冲 —— Windows 上 taskkill /F
# 收不到任何信号，攒着写就会整场丢光。
_BROADCAST_FH = [None]


def _broadcast_file(rec):
    """一句话一行 JSON 追加到 logs/broadcast.jsonl。写不出去就吞掉。"""
    try:
        if _BROADCAST_FH[0] is None:
            d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
            os.makedirs(d, exist_ok=True)
            _BROADCAST_FH[0] = open(os.path.join(d, "broadcast.jsonl"), "a",
                                    encoding="utf-8", buffering=1)
        _BROADCAST_FH[0].write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass                              # 记账失败绝不能影响播报本身


# ---------------------------------------------------------------- 语音播报

class Voice:
    """用 Windows 自带的 System.Speech 说话，不依赖第三方库。"""

    # 两个坑都踩过：
    #   1) 管道进来的是 UTF-8，PowerShell 默认按控制台代码页（中文系统 GBK）解码 →
    #      中文变成乱码字符，念出来是怪音。InputEncoding 必须显式设 UTF-8。
    #   2) 系统默认声音可能是英文（David/Zira），用英文声音念中文同样是怪音。
    PS = ("[Console]::InputEncoding=[System.Text.Encoding]::UTF8;"
          "Add-Type -AssemblyName System.Speech;"
          "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
          "$zh = $s.GetInstalledVoices()|Where-Object{$_.VoiceInfo.Culture.Name -like 'zh*'}"
          "|Select-Object -First 1;"
          "if($zh){$s.SelectVoice($zh.VoiceInfo.Name)};"
          "$s.Rate = 1; $s.Speak([Console]::In.ReadToEnd())")

    def __init__(self, enabled):
        self.enabled = enabled
        self.broken = None
        self.q = queue.Queue()
        if enabled:
            threading.Thread(target=self._worker, daemon=True).start()

    def say(self, text):
        if not self.enabled or self.broken:
            return
        self.q.put(text)

    def _worker(self):
        while True:
            text = self.q.get()
            try:
                # 语音助手那边也在说话（它是另一个进程），抢同一个喇叭要排队，
                # 否则两句话叠在一起谁都听不清。
                # 走 speech.say_text：**先等神经语音**（稳态 0.6–1.1 秒，最多等 3 秒），
                # 只有合成不出来才退本机 SAPI。以前是"缓存没有就先用系统语音"，
                # 结果带数字的句子几乎从不重复、缓存永远命不中，他听到的全是
                # Microsoft Huihui —— 机械、闷、还小声。
                with ttslock.speak_lock():
                    rc, out, err = speech.say_text(text, timeout=30)
                if rc is not None and rc < 0:
                    continue                      # 被掐断，正常，不算故障
                if rc != 0:
                    self.broken = (err or "未知错误").strip()[:200]
                    warn("语音播报失败，已关闭：%s" % self.broken)
            except Exception as e:
                self.broken = str(e)[:200]
                warn("语音播报失败，已关闭：%s" % self.broken)


VOICE = Voice(False)

# 电台调度：不是想说就说，等到直道再说。真实播报都走它。
# 由 main() 在 --voice 打开时创建并启动。
RADIO = None


def _radio_log(msg):
    print(msg)


_PLAN_FILE = {"mtime": None, "plan": None, "error": ""}
_PLAN_FILE = {"mtime": None, "plan": None, "error": ""}
_AUTO_FB = {"tried": set()}


def _race_not_started(lap):
    """亮灯前：圈计时还没走（currentLapTimeMs 为 0/缺失），且没完赛。"""
    lap = lap or {}
    if (lap.get("resultStatus") or "") in ("完赛", "退赛", "已退赛"):
        return False
    t = lap.get("currentLapTimeMs")
    return t in (0, None)


def _auto_fallback_worker(key, track, total, grid):
    """后台汇总本周末练习 raw → auto_fallback 策略文件（不阻塞收包）。"""
    info = {"status": "running", "startedAt": round(time.time(), 1)}
    with LOCK:
        STATE["racePlanAuto"] = info
    try:
        import weekend_prep
        ev = weekend_prep.collect_evidence(track=track, total_laps=total, grid=grid,
                                          since_hours=72.0)
        plan = race_plan.build_plan(ev, source="auto_fallback")
        ln = (LIVE.get("lapData") or {}).get("currentLapTimeMs")
        if ln not in (0, None):
            info = {"status": "too_late", "at": round(time.time(), 1),
                    "note": "兜底算完时已经起跑，不写入（起跑后不改基础策略）"}
        else:
            race_plan.save(plan)
            _PLAN_FILE["mtime"] = None          # 强制下一拍重读
            info = {"status": "written", "at": round(time.time(), 1),
                    "summary": race_plan.summary_line(plan),
                    "confidence": plan.get("confidence"),
                    "missing": plan.get("missing")}
            print("[策略] 自动兜底已写入：%s" % info["summary"])
    except Exception as e:
        info = {"status": "failed", "at": round(time.time(), 1), "error": str(e)[:200]}
        print("[策略] 自动兜底失败：%s" % str(e)[:160])
    with LOCK:
        STATE["racePlanAuto"] = info


def _maybe_auto_fallback(st, lap=None):
    """没有有效赛前策略 + 正赛场次 + 亮灯前 → 触发一次自动兜底（每场一次）。"""
    sess = (st or {}).get("session") or {}
    if sess.get("sessionTypeId") not in coach.RACE_SESSIONS:
        return False
    if not _race_not_started(lap):
        return False
    uid = sess.get("sessionUID") or st.get("sessionUID") or "default"
    key = (uid, sess.get("sessionTypeId"))
    if key in _AUTO_FB["tried"]:
        return False
    _AUTO_FB["tried"].add(key)
    grid = (lap or {}).get("gridPosition")
    if grid in (0, 255):
        grid = None
    threading.Thread(target=_auto_fallback_worker,
                     args=(key, sess.get("trackId"), sess.get("totalLaps"), grid),
                     daemon=True, name="auto-fallback").start()
    return True



def _sync_race_plan(st):
    """正赛场次只读 run/race_plan.json（不现场生成）。返回有效 plan 或 None。

    只有 mtime 变了才重新读盘；校验 trackId / 圈数 / 正赛场次，不匹配就不用，
    并记 STATE["racePlanError"] 供面板/AI 解释“为什么没有赛前策略”。
    """
    sess = (st or {}).get("session") or {}
    sid = sess.get("sessionTypeId")
    if sid not in coach.RACE_SESSIONS:
        if STATE.get("racePlan") is not None or STATE.get("racePlanLive") is not None:
            with LOCK:
                STATE["racePlan"] = None
                STATE["racePlanLive"] = None
        return None
    path = race_plan.PLAN_PATH
    try:
        mt = os.path.getmtime(path)
    except OSError:
        mt = None
    if mt != _PLAN_FILE["mtime"]:
        plan, err = race_plan.load(path)
        _PLAN_FILE.update({"mtime": mt, "plan": plan,
                           "error": err if not plan else ""})
        if plan:
            print("[策略] 读到赛前策略：%s（source=%s）"
                  % (race_plan.summary_line(plan), plan.get("source")))
        else:
            print("[策略] 未启用赛前策略：%s" % err)
    plan = _PLAN_FILE["plan"]
    err = ""
    if plan:
        track = sess.get("trackId")
        total = sess.get("totalLaps")
        if (plan.get("trackId") is not None and track is not None
                and int(plan["trackId"]) != int(track)):
            err = "策略文件赛道 %s ≠ 当前赛道 %s" % (plan["trackId"], track)
        elif plan.get("totalLaps") and total and int(plan["totalLaps"]) != int(total):
            err = "策略文件圈数 %s ≠ 当前圈数 %s" % (plan["totalLaps"], total)
        elif plan.get("sessionTypeId") not in (None, *coach.RACE_SESSIONS):
            err = "策略文件场次类型 %s 不是正赛" % plan.get("sessionTypeId")
    else:
        err = _PLAN_FILE["error"] or "没有有效策略文件"
    active = plan if (plan and not err) else None
    with LOCK:
        STATE["racePlan"] = active
        STATE["racePlanError"] = "" if active else err
    return active


def voice_loop():
    """规则播报：只在事件发生时报，不刷屏。"""
    cool = {}
    band = [0]
    pos = [None]
    lap_count = [0]
    sc_last = [0]
    wx_last = [None]        # 上一次"确认过"的雨况
    wx_seen = [None, 0.0]   # (候选值, 第一次见到它的时刻)，用来做稳定窗口
    pit_prev = [None]      # 上一帧的 pitStatus，用来学进站口位置
    cliff_done = [False]      # "胎撑不到终点"只提醒一次，换胎后重新允许
    health_done = [False]     # "胎体要炸"整套胎只说一次
    age_last = [None]
    red_last = [None]         # 上一帧的红旗场次数，涨了就是刚出红旗
    gaps = []                 # 每圈线时的前车差距（秒），用来算追击趋势
    # 2027-01-02：计划对照用状态
    pit_stops_last = [None]   # 上一次看到的 numPitStops（识别新增进站）
    pit_pending = [None]      # 刚发生、等出站后再播的进站偏差
    sc_action_last = [None]   # 上一次 SC 决策（SC 持续期间动作变了才重播）
    # 罚时要**连续存在 60 秒**才算数：车手会回退，回退后罚时会消失，
    # 早报就是虚惊一场。sec=当前罚时秒数，since=从什么时候开始一直是这个值。
    pen_state = {"sec": None, "since": 0.0, "ok": False, "told": False}

    # 剩不到 3 圈就别再喊"进站/换胎"了 —— 换完也追不回来，只会烦人。
    # 2026-10-25 用户："最后那几圈一直在吵我，一直让我进。"
    PIT_KEYS = {"tyre_health", "tyre_cliff", "pit_call", "grip_loss",
                "rain_on", "rain_off", "wear"}

    # /state 里播报记录留多少条。原来是只 append 不删，一场正赛下来
    # 内存里能攒上千条（/state 出口只取末 10 条，剩下全是白占）。
    SPOKEN_MAX = 500

    def _rec(text, muted=False, why=None, prio=0, key=None, urgent=False):
        """拼一条播报留痕。字段见上面 logs/broadcast.jsonl 那段说明。

        urgent 要单独记：电台对紧急消息只等 4 秒、对普通消息等 10 秒，
        两种的"晚了"标准差着三倍，审计时不分开就是一笔糊涂账。
        spd 记车速，是为了把滞后秒数换算成"车又跑了多少米"——
        8 秒在 300 kph 下是 660 米，一句弯前提示已经彻底作废。
        """
        lapd = LIVE.get("lapData") or {}
        tel = LIVE.get("carTelemetry") or {}
        # sid 记的是"有效赛段"（自动优先，读不到时用手动兜底），
        # sid_src 记这个值是自动读到的还是手动指定的 —— 审计时要能分清。
        sid, sid_src = mode.effective(CUR_SID[0])
        r = {"t": round(time.time(), 2), "text": text,
             "lap": lapd.get("currentLapNum"),
             "dist": round(lapd.get("lapDistanceM") or 0.0, 1),
             "spd": round(tel.get("speedKph") or 0.0, 1),
             "sid": sid, "sid_src": sid_src, "prio": prio, "key": key,
             "urgent": True if urgent else False,
             # 2026-12-29：每条播报都能对回生成它的快照版本/回退代数（可诊断）
             "snap": _SNAP_SEQ[0], "rewindEpoch": _REWIND_EPOCH[0]}
        if muted:
            r["muted"] = True
        if why:
            r["why"] = why
        return r

    def _keep(rec):
        """收进 /state（环形，留末 SPOKEN_MAX 条）并落盘。"""
        with LOCK:
            STATE["spoken"].append(rec)
            if len(STATE["spoken"]) > SPOKEN_MAX:
                del STATE["spoken"][:len(STATE["spoken"]) - SPOKEN_MAX]
        _broadcast_file(rec)          # 写盘放在锁外，别占着锁等磁盘

    def fire(key, cooldown, text, urgent=False, cut=False, prio=0, advice=None):
        now = time.time()
        if key in PIT_KEYS:
            _sess = LIVE.get("session") or {}
            _tot = _sess.get("totalLaps")
            _cur = (LIVE.get("lapData") or {}).get("currentLapNum") or 0
            if _tot and _cur and (_tot - _cur) <= 3:
                return
        # 正赛前 3 圈一条都不说。发车那几圈本来就乱，冷胎、冷刹车是必然的
        # （用户 2026-10-21："刚发车就说我的刹车冷，我没开暖胎圈可不是冷吗"）。
        # 拦在最前面，连冷却都不消耗。
        #
        # 用 effective() 而不是直接看 CUR_SID[0]：刚进赛道还没收到 Session 包那几秒
        # CUR_SID[0] 是 None，`None in mode.RACE` 为假，这道闸门就静默失效了。
        # 控制台可以手动指定赛段，把这段空白补上。
        _ln = (LIVE.get("lapData") or {}).get("currentLapNum") or 0
        # 2027-01-02 C-01 用户裁决：前 3 圈 P2 紧急事态（安全车/红旗/雨/故障）照常播，
        # 只静音 P0/P1；非正赛仍由 mode.threshold() 一刀切静音。
        if mode.early_lap_muted(_ln, prio, CUR_SID[0]):
            # 只是不说，算出来的东西照样留痕：/state 里能看到"这条算到过但没说"。
            # 用户 2026-10-21："不播的东西也要算，计算不能停止。"
            _keep(_rec(text, muted=True, why="发车前 3 圈（仅非关键静音）",
                       prio=prio, key=key, urgent=urgent))
            return
        if now - cool.get(key, 0) < cooldown:
            return
        cool[key] = now
        # 该不该说：按优先级放行。P2 关键（安全车/红旗/天气）永远说，
        # P1 战术（进站/轮胎/油）静音也说，P0 闲聊静音就闭嘴。
        if not mode.allows(prio, CUR_SID[0]):
            _keep(_rec(text, muted=True, prio=prio, key=key, urgent=urgent))
            return
        _keep(_rec(text, prio=prio, key=key, urgent=urgent))
        if RADIO is not None:
            # 排队等直道。urgent 的（安全车/雨/进站）只要没在重刹就说。
            # cut：不等当前那句说完（只有"安全车＋快到进站口"会用到）
            RADIO.put(text, urgent=urgent, cut=cut, advice=advice)
        else:
            VOICE.say(text)

    while True:
        time.sleep(1.0)
        if VOICE.broken:
            return
        # 游戏没在发数据（菜单 / 车库 / 结算 / 已经退出）就别说话。
        # 以前这里照样拿冻结的遥测继续算，能对着同一份旧数据反复播报天气预报 ——
        # 车手听到的就是"它又莫名其妙说了一句"。
        # 2026-12-28 修：原来判断的是 lastPacketAt，冲线后游戏还在发 SessionHistory/
        # FinalClassification（lastPacketAt 一直新），但 LapData/CarStatus 早就冻在终点
        # 那一帧（lap=29, dist=3.1, fuel=0.97），于是"燃油不够还差0.8kg"每 5 分钟重播一次
        # 到 23:50 还在念。改成看驾驶遥测时间，并跳过已经完赛的状态。
        last = STATE.get("lastLiveAt") or STATE.get("lastPacketAt")
        if not last or time.time() - last > 10:
            continue
        try:
            st = current_for_analysis()
            lap = st.get("lapData")
            if not lap or not lap.get("currentLapNum"):
                continue
            if lap.get("resultStatus") == "完赛":
                continue                      # 冲线后不再播任何策略/提醒
            # 每秒算一次策略，后面安全车/下雨/轮胎临界都要用它
            s = LOG.strategy(st)
            CUR_SID[0] = (st.get("session") or {}).get("sessionTypeId")
            # 赛前策略文件只读加载；有 plan 才用计划对照，没 plan 一切走旧规则
            plan = _sync_race_plan(st)
            if plan is None:
                _maybe_auto_fallback(st, lap)
            live = race_ops.replan_remaining(st, s, plan) if plan else None
            # 2027-01-02 P0 审计 C-02/C-04：同一时刻只允许一个“进不进站”的权威来源
            # （红旗 > 安全车 > 红旗后会话内计划 > 正常判据）；只做仲裁，不改各判据算法。
            coach_plan_on = coach.active_plan(st) is not None
            red_now = _FLAG.get("red_lap") is not None
            auth = race_ops.authority(st, plan, coach_plan=coach_plan_on, red_flag=red_now)
            live = race_ops.annotate_plan_state(live, red_now, coach_plan_on)
            with LOCK:
                STATE["racePlanLive"] = live

            # 进站偏差：numPitStops 增加 = 多了一次进站；先记下，等出站后再播
            now_stops = (lap.get("numPitStops") or 0)
            if pit_stops_last[0] is None:
                pit_stops_last[0] = now_stops
            elif now_stops > pit_stops_last[0]:
                if plan:
                    dev = race_ops.pit_deviation(st, s, plan,
                                                 pit_stops_last[0], now_stops)
                    if dev and dev.get("text"):
                        pit_pending[0] = dev
                pit_stops_last[0] = now_stops
            if (pit_pending[0] and (lap.get("pitStatusId") or 0) == 0):
                _dev = pit_pending[0]
                pit_pending[0] = None
                with LOCK:
                    STATE["lastPitDeviation"] = _dev
                fire("pit_deviation", 60, _dev["text"], prio=1,
                     advice=_advice_guard(
                         lambda cur, _n=now_stops: (
                             ((cur.get("lapData") or {}).get("numPitStops") or 0) == _n,
                             "进站次数又变了"),
                         ttl=20))
            # 故障（DRS/ERS/爆缸）优先于其它播报：它改变整场的打法
            call = coach.fault_call(st, s)
            if call:
                fire("fault", 300, call, urgent=True, prio=2)

            # 1) 新圈完成
            done = len(LOG.laps)
            if done > lap_count[0]:
                lap_count[0] = done
                rec = LOG.laps[-1]
                # 圈速不再每圈都报（游戏里自己看得见）。只在"不对劲"时说：
                # 被取消 / 明显掉速 / 刷出个人最快。
                if rec.get("lapTime"):
                    prev = [x for x in LOG.laps[:-1]
                            if x.get("lapTimeMs") and not x.get("invalid")]
                    best = min((x["lapTimeMs"] for x in prev), default=None)
                    recent = prev[-5:]
                    avg = (sum(x["lapTimeMs"] for x in recent) / float(len(recent))
                           if len(recent) >= 3 else None)
                    kind, note = coach.lap_note(rec, None, avg)
                    if kind == "slow":
                        # 慢了就归因：交通 / 胎耗 / 操作 / 天气，带数字
                        prev_wear = None
                        if len(LOG.laps) >= 2:
                            pw = LOG.laps[-2].get("tyresWearPercent")
                            prev_wear = max(pw) if pw else None
                        note = coach.lap_diag(rec, TRACE.summary(), st, s,
                                              avg, prev_wear) or note
                    if note:
                        # 分开冷却：取消和掉速是两件事，不该互相顶掉
                        fire("lap_" + kind, 20, note, prio=0)
                    TRACE.reset()          # 新的一圈重新算
                # 每圈线记一次前车差距：同一个位置采样，比随机时刻准
                g = lap.get("deltaToCarInFrontMs")
                if g:
                    gaps.append(g / 1000.0)
                    del gaps[:-4]
                # 每圈评估一次 undercut / overcut（安全车/红旗期间让位给唯一权威）
                call = (coach.pit_call(st, s)
                        if "pit_call" not in auth["suppress"] else None)
                if call:
                    _cl0 = lap.get("currentLapNum")
                    fire("pit_call", 60, call, urgent=True, prio=1,
                         advice=_advice_guard(
                             lambda cur, _l=_cl0: (
                                 ((cur.get("lapData") or {}).get("currentLapNum") == _l
                                  and ((cur.get("lapData") or {}).get("pitStatusId") or 0) == 0),
                                 "已经过了这一圈或已进站"),
                             ttl=45))

                # 每圈给所有车记一次磨损：算别人的退化率，才能预测他停几站
                now_lap = lap.get("currentLapNum")
                for d in (st.get("gridDamage") or []):
                    ci, w = d.get("carIdx"), d.get("wearMax")
                    if ci is not None and w is not None and now_lap:
                        WEAR_HIST.setdefault(ci, []).append((now_lap, w))
                        del WEAR_HIST[ci][:-5]

                # 前车还要不要停（"我认为他会停两站"）
                call = coach.rival_strategy(st, s, HISTORY, WEAR_HIST)
                if call:
                    fire("rival_plan", 240, call, prio=0)
                else:
                    # 算不出来就直说，别沉默；用单独的冷却，免得占掉真预测的说话机会
                    call = coach.data_gap_note(st, s, HISTORY, WEAR_HIST)
                    if call:
                        fire("data_gap", 300, call, prio=0)

            # 2) 安全车 —— 这是全场最值钱的决策点，不能只说"注意消耗"
            sc = (st.get("session") or {}).get("safetyCarStatusId") or 0
            sc_guard = _advice_guard(
                lambda cur: (
                    (((cur.get("session") or {}).get("safetyCarStatusId") or 0) in (1, 2)
                     and ((cur.get("lapData") or {}).get("pitStatusId") or 0) == 0),
                    "安全车已结束或已经进站"),
                max_age=5, ttl=20)
            out = None
            if sc in (1, 2):
                # 唯一出口：红旗中被压掉；有赛前计划走 race_ops；其余退回 coach.safety_car
                out = race_ops.safety_car_output(
                    st, s, plan, coach_plan=coach_plan_on, red_flag=red_now,
                    coach_call=lambda _st, _s: coach.safety_car(_st, _s, vsc=(sc == 2)))
            dec = out.get("dec") if out else None
            call = out.get("text") if out else None
            if sc in (1, 2) and sc_last[0] == 0:
                if call:
                    # 离进站口多近？近了就必须立刻说，不能等上一句念完。
                    # 远了、或者刚过进站口这圈已经进不去 → 正常排队，别打断。
                    gap_m = pit_approach(st)
                    hurry = gap_m is not None and 150 <= gap_m <= 1000
                    if hurry:
                        print("[播报] 安全车，距进站口约 %d 米 → 掐断当前播报" % gap_m)
                    fire("sc", 30, call, urgent=True, cut=hurry, prio=2,
                         advice=sc_guard)
                if GARAGE:  GARAGE.add_event("vsc" if sc == 2 else "safety_car", {},
                            lap=(st.get("lapData") or {}).get("currentLapNum"))
                if dec:
                    sc_action_last[0] = dec.get("action")
                # call 为 None：**不出声**。游戏工程师会第一时间报安全车；
                # 我们值钱的是"进不进站"那个判断，算不出来或红旗另有权威就闭嘴。
            elif sc in (1, 2) and dec and dec.get("action") != sc_action_last[0]:
                # SC 持续中（例如进站窗口到了 / 轮胎状态跨阈值）决策翻转 → 说一次新的
                sc_action_last[0] = dec.get("action")
                if dec.get("text"):
                    fire("sc", 30, dec["text"], urgent=True, prio=2,
                         advice=sc_guard)
            if sc not in (1, 2):
                sc_action_last[0] = None
            sc_last[0] = sc

            # 学进站口位置：我们自己 pitStatus 0→1 的那一刻，lapDistanceM 就是进站口
            pit_now = lap.get("pitStatusId")
            if (pit_prev[0] == 0 and pit_now == 1
                    and lap.get("lapDistanceM") is not None
                    and (st.get("session") or {}).get("trackId") is not None):
                tid = str((st.get("session") or {})["trackId"])
                old = PIT_ENTRY.get(tid)
                d = lap["lapDistanceM"]
                # 这里学的只是"游戏翻状态"的那一刻，比真正脱离赛车线晚几秒。
                # 如果 pits.json 里已经有 pitentry.py 算好的 entry，就别把它冲掉，
                # 只更新 gate（两者取平均，越跑越准）。
                # 2026-10-19 实测：排位赛回车库、进站后倒车这些动作也会让 pitStatus
                # 0→1，于是学到 55 米、2153 米这种假值，再和 4268 平均成 2046，
                # 整条数据就废了。所以：只认正赛、明显偏离的采样不学。
                in_race = CUR_SID[0] in mode.RACE
                ok_val = d > 1000
                if isinstance(old, dict):
                    g = old.get("gate")
                    if in_race and ok_val and (g is None or abs(d - g) < 800):
                        old["gate"] = round(d if g is None else (g + d) / 2.0)
                elif old is None:
                    if ok_val:
                        PIT_ENTRY[tid] = {"entry": None, "gate": round(d)}
                else:
                    # 旧格式（纯数字）：直接升级成新结构，不再和它平均
                    PIT_ENTRY[tid] = {"entry": None, "gate": round(d) if ok_val else old}
                save_pits()
                print("[学习] 记下赛道 %s 的进站口位置：%s"
                      % (tid, PIT_ENTRY[tid]))
            pit_prev[0] = pit_now

            # 3) 轮胎：分档播磨损；撑不到终点时单独给一次"该进来了"
            wear = (st.get("carDamage") or {}).get("tyresWearPercent")
            if wear:
                w = max(wear)
                b = int(w // 10) * 10
                # 只在 80% 报一次。以前每跨一个 10% 档（40/50/60/70/80）就说一遍
                # "轮胎磨损 45%，已用 12 圈"——磨损条和胎龄 HUD 上都有，
                # 一套胎念 5 次，一场三套胎就是 15 次。2026-10-20 用户：别念屏。
                if b > band[0] and b >= 80:
                    left = (s.get("tyres") or {}).get("lapsLeftAtCurrentRate")
                    extra = ("，按这个速度还够 %.0f 圈" % left) if left is not None else ""
                    fire("wear", 300,
                         "轮胎磨损到 %d%%%s" % (b, extra),
                         prio=1)
                band[0] = b
            # 爆胎前兆：胎体损伤 / 起泡（磨损到 80% 只是慢，这两个会直接炸）
            # 每套胎只喊一次。2026-10-25 实测：胎体从 40% 一路爬到 51%，
            # 90 秒冷却等于整场念了 12 遍"要炸，换"—— 而他在赛道上什么都做不了，
            # 纯噪音。真到该换的时候由 tyre_cliff（第几圈进）说。
            _h = coach.tyre_integrity(st, s)
            if _h and not health_done[0]:
                fire("tyre_health", 90, _h, urgent=True, prio=1)
                health_done[0] = True
            if not cliff_done[0] and "tyre_critical" not in auth["suppress"]:
                call = coach.tyre_critical(st, s)
                if call:
                    _ta0 = (st.get("carStatus") or {}).get("tyresAgeLaps") or 0
                    fire("tyre_cliff", 180, call, urgent=True, prio=1,
                         advice=_advice_guard(
                             lambda cur, _a=_ta0: (
                                 (((cur.get("carStatus") or {}).get("tyresAgeLaps") or 0) >= _a
                                  and ((cur.get("lapData") or {}).get("pitStatusId") or 0) == 0),
                                 "已经换胎或已经进站"),
                             ttl=60))
                    cliff_done[0] = True
            # 换了新胎（胎龄变小）→ 允许下一次再提醒
            age_now = (st.get("carStatus") or {}).get("tyresAgeLaps")
            if age_now is not None and age_last[0] is not None and age_now < age_last[0]:
                cliff_done[0] = False
                health_done[0] = False
                band[0] = 0
            age_last[0] = age_now

            # 罚时：**不播报**。游戏自带的工程师会念"5 秒罚时"，我们再念就是叠音。
            # 我们只做两件事：
            #   ① 确认它是不是被回退掉了（离线等 15 秒；线上没回退，等 8 秒避开游戏播报）
            #   ② 确认之后把它算进策略，并提醒"策略要怎么改"
            if FLBK_PENDING[0]:
                FLBK_PENDING[0] = False
                pen_state.update(sec=None, since=0.0, ok=False, told=False)

            pen = lap.get("penaltiesSec") or 0
            online = bool((st.get("session") or {}).get("networkGame"))
            need = PEN_QUIET_S if online else PEN_CONFIRM_S
            if pen <= 0:
                pen_state.update(sec=None, since=0.0, ok=False, told=False)
            elif pen != pen_state["sec"]:
                # 新罚单或秒数变了：重新计时，也允许重新提醒一次
                pen_state.update(sec=pen, since=time.time(), ok=False, told=False)
            elif not pen_state["ok"] and time.time() - pen_state["since"] >= need:
                pen_state["ok"] = True
            if pen_state["ok"] and not pen_state["told"]:
                pen_state["told"] = True
                call = coach.penalty_plan(st, s, pen)
                if call:
                    fire("penalty_plan", 60, call, prio=1,
                         advice=_advice_guard(
                             lambda cur, _p=pen,
                                    _s=((st.get("lapData") or {}).get("numPitStops") or 0): (
                                 (((cur.get("lapData") or {}).get("penaltiesSec") or 0) == _p
                                  and ((cur.get("lapData") or {}).get("numPitStops") or 0) == _s),
                                 "罚时或进站状态变了"),
                             max_age=10, ttl=30))

            # 4) 位置变化
            p = lap.get("position")
            if p and p != pos[0]:
                # 第一次读到也报一次（桥中途启动、或者刚回退过都得知道自己在第几），
                # 只有起跑瞬间（第 1 圈）不报——那时候报"第 1 位"是废话。
                if pos[0] is not None or (lap.get("currentLapNum") or 0) >= 2:
                    # 冷却 45 秒：名次在 1↔2 之间来回抖的时候，8 秒一次会念到人烦
                    fire("pos", 45, "现在是第 %d 位" % p, prio=0)
            pos[0] = p

            # 5) 燃油 / 进站（strategy 已经在上面算过）
            for v in s.get("verdict", []):
                if "燃油不够" in v:
                    # 说具体差额，别只说"需要省油"——那句话游戏自己会弹，
                    # 值钱的是"还差 1.8 kg、每圈得省 0.15 kg"这个数字。
                    fire("fuel", 300, v, urgent=True, prio=1)
                # verdict 里的"这套胎还够约 22 圈，建议第 26 圈左右进站"是**长期计划**，
                # 不是"现在要做什么"。第 4 圈就把这份计划念出来没有行动价值
                # （重放实测：第 4 圈就播了"建议第 26 圈进站"）。
                # 真要进站由 tyre_critical（撑不到终点）和 pit_call（undercut）说。

            # 6) 天气 —— 晴雨混合时这条最关键，要直接给"换什么胎"
            sess = st.get("session") or {}
            wid = sess.get("weatherId")
            if wid is not None:
                # 雨刚起的时候 weatherId 会在「阴(2)」和「小雨(3)」之间来回抖，
                # 抖一次就触发一次 rain_on/rain_off —— 2026-10-19 排位赛实测
                # 三句"Stay out"在一分钟内连着念。所以要求新状态**连续 6 秒**才认。
                now = time.time()
                if wx_seen[0] != wid:
                    wx_seen[0], wx_seen[1] = wid, now
                stable = (now - wx_seen[1]) >= 6.0
                if stable and wid != wx_last[0]:
                    if (wid >= 3 and wx_last[0] is not None and wx_last[0] < 3
                            and CUR_SID[0] in mode.RACE):
                        call = coach.rain_start(st, s) or "雨来了。"
                        fire("rain_on", 300, call, urgent=True, prio=2)
                    elif (wid < 3 and wx_last[0] is not None and wx_last[0] >= 3
                          and CUR_SID[0] in mode.RACE):
                        call = coach.rain_stop(st, s) or "雨停了。"
                        fire("rain_off", 300, call, urgent=True, prio=2)
                    wx_last[0] = wid
                # 赛道在变湿但游戏还没改口（weatherId 仍然 <3）——
                # 2026-10-25 实测这套信号的窗口是 4–5 圈，值这个钱。
                if CUR_SID[0] in mode.RACE:
                    _gr = coach.grip_warning(st, s)
                    if _gr:
                        fire("grip_loss", 240, _gr, urgent=True, prio=2)
                fc = sess.get("weatherForecast") or []
                wet = [x for x in fc if x.get("rainPercent", 0) >= 40]
                # 只挑"快要下"的那一档。以前预报写"20 分钟后小雨"，
                # 这条每 120 秒念一次、还标 urgent 直接插话 —— 排位里纯粹是噪音。
                # 现在：只在正赛说、冷却 10 分钟、不抢直道。
                if wet and wet[0].get("inMin", 0) > 0 and CUR_SID[0] in mode.RACE:
                    eta = int(wet[0]["inMin"] // 5 * 5)
                    call = coach.rain_eta(st, s, eta, wet[0].get("weather")) \
                        or "%d 分钟后有雨，%s" % (eta, wet[0].get("weather"))
                    fire("rain_eta_%d" % eta, 600, call, urgent=False, prio=2)

            # 7) 红旗 —— 比赛暂停，这是唯一能"重做策略"的时刻。
            #    场次包尾部有 m_numRedFlagPeriods（本场红旗次数），
            #    它一涨就说明刚出红旗，比看旗标更可靠。
            reds = sess.get("numRedFlagPeriods")
            if reds is not None:
                if red_last[0] is not None and reds > red_last[0]:
                    call = coach.red_flag(st, s)
                    if call:
                        fire("red_flag", 30, call, urgent=True, prio=2)
                red_last[0] = reds

            # 7.5) 黄旗 —— **不播报**。游戏自己会提示，HUD 上也有旗标，
            # 我们再念一遍就是叠音（跟罚时一个道理）。
            # 这里只记状态：每圈落库时带上"这圈有没有黄旗"，赛后归因要用。
            # 来源有两处：场次包 21 个赛段的旗标 + 车况包 m_vehicleFiaFlags。
            yz = sess.get("yellowZones") or []
            local_y = (st.get("carStatus") or {}).get("fiaFlags") == 3
            STATE["yellowNow"] = bool(yz) or local_y
            if STATE["yellowNow"]:
                STATE["yellowZonesSeen"] = yz

            # 车停在 P 房（pitStatus=2）时，刹车/轮胎本来就是凉的、电量也是满的，
            # 这时候报"太冷了""电量不够"全是废话。所以这三条只在赛道上说。
            in_garage = (pit_now == 2)

            # 8) 温度 —— 安全车下、或者刚换胎那两圈，最容易掉到工作温度以下
            sc_now = sc in (1, 2)
            age = (st.get("carStatus") or {}).get("tyresAgeLaps")
            # 只在安全车下说温度。平时换胎后那两圈本来就知道胎是凉的，
            # 每换一次胎念一遍纯属噪音（2026-10-20 用户反馈）。
            if not in_garage and sc_now:
                call = coach.cold_warning(st, sc=sc_now)
                if call:
                    fire("cold", 300, call, urgent=sc_now, prio=0)

            # 9) ERS —— 放得比收得多、或者见底
            if not in_garage:
                call = coach.ers_warning(st, s, LOG.laps)
                if call:
                    fire("ers", 240, call, prio=0)

            # 10) 追击 —— 用每圈线的前车差距趋势判断，不猜驾驶意图
            if not in_garage and len(gaps) >= 3:
                trend = (gaps[0] - gaps[-1]) / (len(gaps) - 1)
                call = coach.chase_warning(st, s, trend)
                if call:
                    fire("chase", 60, call, prio=0)
        except Exception as e:
            # 2026-12-29 到 2027-01-02 这个错只记了 str(e)，找了一周才回放出源头；
            # 把最后 3 行堆栈压成一行一起记，下次直接知道是哪一行。
            _tb = [x.strip() for x in traceback.format_exc().strip().splitlines()[-3:]]
            warn("播报线程出错：%s ｜ %s" % (str(e)[:120], " <- ".join(_tb))[:400])


# ---------------------------------------------------------------- 收包

def rivals_snapshot():
    """全场每台车现在的胎：配方 + 这套跑了多少圈。

    **来源是 SessionHistory（包 11），不是 CarStatus。** 游戏给 AI 车的
    CarStatus 基本是 0，但每台车的历史包都会老实带上"每一段用什么胎、第几圈结束"。
    用最后一段的配方 + 前一段的结束圈，就能推出现在这套胎的起点和年龄。

    这台数据本来就在收（每车每秒一个包），以前只是没人把它读出来。
    """
    with LOCK:
        hist = dict(HISTORY)
        gl = {x.get("carIdx"): x for x in (LIVE.get("gridLap") or [])}
        names = {d.get("carIdx"): d.get("name")
                 for d in (LIVE.get("participants") or [])}
    out = []
    for idx, sh in hist.items():
        stints = sh.get("tyreStints") or []
        if not stints:
            continue
        cur = stints[-1]
        prev_end = stints[-2].get("endLap") if len(stints) > 1 else 0
        start = (prev_end or 0) + 1
        g = gl.get(idx) or {}
        lap_now = g.get("lap") or sh.get("numLaps") or 0
        out.append({
            "carIdx": idx,
            "name": names.get(idx) or ("车%d" % idx),
            "position": g.get("position"),
            "compound": cur.get("compound"),
            "compoundId": cur.get("compoundId"),
            "stintStartLap": start,
            "ageLaps": (lap_now - start + 1) if (lap_now and start) else None,
            "stops": max(len(stints) - 1, 0),
            "lastLapMs": g.get("lastLapMs"),
        })
    out.sort(key=lambda x: (x.get("position") or 99))
    return out


def _build_analysis_locked():
    """持锁调用：复制 LIVE，并打上这一次捕获的快照版本/回退代数/字段年龄。"""
    _SNAP_SEQ[0] += 1
    now = time.time()
    out = {}
    for k, v in LIVE.items():
        out[k] = v
    out["sessionUID"] = STATE.get("sessionUID")
    out["snapshot"] = {
        "id": _SNAP_SEQ[0],
        "rewindEpoch": _REWIND_EPOCH[0],
        "capturedAt": round(now, 3),
        "lastLiveAt": STATE.get("lastLiveAt"),
        "fieldAgeSec": {k: round(max(0.0, now - t), 3) for k, t in _LIVE_AT.items()},
    }
    out["incidents"] = recent_incidents()      # 最近 15 秒的锁死/打滑/压草
    out["rivals"] = rivals_snapshot()          # 全场每台车的胎（配方 + 年龄）
    return out


def current_for_analysis():
    with LOCK:
        return _build_analysis_locked()


def _advice_guard(pred=None, max_age=8.0, ttl=30.0):
    """给会改变行动的播报做有效期/前提门禁（2026-12-29）。

    返回给 Radio.put(advice=...) 的 dict：真正开口前校验
      ① 回退代数没变；② 没换场；③ 驾驶遥测没超过 max_age 秒；
      ④ 可选的前提谓词 pred(cur_state) 仍成立。
    失败就丢弃、不念（宁可闭嘴，不念过期的 Box / 追罚时）。
    """
    epoch = _REWIND_EPOCH[0]
    uid = STATE.get("sessionUID")

    def check():
        if _REWIND_EPOCH[0] != epoch:
            return False, "已回退"
        cur = current_for_analysis()
        if uid is not None and cur.get("sessionUID") != uid:
            return False, "换场了"
        live = STATE.get("lastLiveAt") or 0
        if max_age and (not live or time.time() - live > max_age):
            return False, "遥测已过期"
        if pred is not None:
            r = pred(cur)
            if isinstance(r, tuple):
                return r
            return bool(r), ("" if r else "前提已变")
        return True, ""
    return {"ttl": ttl, "check": check}


_LAPLOG_LAST = [0]


def lap_log(lapd, parsed):
    """每次玩家过线，往 logs/laps.txt 追一行（圈速 + 分段 + 电量 + 场次）。

    为什么单独写一份：raw 是按批落盘的，过线后要等几秒才进文件；
    之前还有个坑——游戏停在车库/菜单时 sessionTime 不走，肉眼看就像"没数据"。
    有这份日志，过线那一刻就有痕迹，不用回头扫几百兆。
    写失败一律吞掉，绝不拖累收包。
    """
    try:
        last = int(lapd.get("lastLapTimeMs") or 0)
        if not last or last == _LAPLOG_LAST[0]:
            return
        _LAPLOG_LAST[0] = last
        sess = LIVE.get("session") or {}
        st = LIVE.get("carStatus") or {}
        m, sec = divmod(last / 1000.0, 60)
        s1 = lapd.get("sector1") or 0
        s2 = lapd.get("sector2") or 0
        line = "%s  %-4s 第%-2s圈  %d:%06.3f  S1=%6.3f S2=%6.3f  电池=%s%%  %s\n" % (
            time.strftime("%m-%d %H:%M:%S"), sess.get("sessionType") or "?",
            lapd.get("currentLapNum") or "?",
            int(m), sec, (s1 / 1000.0) if s1 else 0, (s2 / 1000.0) if s2 else 0,
            st.get("ersStorePercent"), "无效" if lapd.get("currentLapInvalid") else "有效")
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "laps.txt")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception:
        pass


class Recorder:
    """逐帧录制。

    桥只把每圈汇总记下来，看不到"哪个弯锁死""哪里出的白线"。
    这个类把 60Hz 的关键量写成 JSONL：车速、油门、刹车、四轮轮速/滑移率/
    滑移角、四轮地面类型、刹车温度、胎面温度，外加赛道位置（lapDistance）。
    有了 lapDistance，后面就能把每一次锁死定位到具体的弯。
    """

    def __init__(self, path):
        self.path = path
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.f = open(path, "a", encoding="utf-8")
        self.wheels = None      # (轮速, 滑移率, 滑移角)，来自包 13
        self.lap = None         # 最新 LapData
        self.status = None      # 最新 CarStatus（燃油 / 电量）
        self.motion = None      # 最新 Motion（横向 g / 姿态），包 0
        self.mx = None          # 最新 MotionEx（悬挂 / 离地 / 局部速度），包 13
        self.buf = []
        self.frames = 0
        self.write_errors = 0    # 写盘失败次数（改进表 P0-2：以前失败了没人知道）
        self.lost_frames = 0     # 因为写盘失败而丢掉的帧数
        self.last_flush = time.time()

    def _mu(self):
        """本帧摩擦利用率：全车最大 / 前轴 / 后轴。

        轮序是官方规格里的 **[左后, 右后, 左前, 右前]**，所以前轴 = 下标 2、3。
        前轴 μ 先到顶 = 推头；后轴先到顶 = 甩尾。这是"力反馈读不到"之后
        唯一能给出前后平衡的客观量。
        低于 15 km/h 或载荷太小的帧返回 (None, None, None) —— 跟 analysis 同口径。
        """
        mx = self.mx or {}
        lf = mx.get("wheelLatForce")
        vf = mx.get("wheelVertForce")
        if not lf or not vf or max(vf) < 1500:
            return None, None, None

        def axle(idx):
            r = [abs(lf[i]) / vf[i] for i in idx if vf[i] and vf[i] > 500]
            return round(max(r), 3) if r else None

        front, rear = axle((2, 3)), axle((0, 1))
        allv = [x for x in (front, rear) if x is not None]
        return (max(allv) if allv else None), front, rear

    def mark(self, kind, **extra):
        """写一条事件标记（不是遥测帧，没有 dist/spd，分析端会自动跳过）。

        为什么必须有：倒带之后同一圈里会出现"倒带前一段 + 重跑一段"，
        逐帧文件里两段都在（时间戳还会往回跳）。没有标记，分析脚本会把
        两段拼成一圈，圈速和刹车点全算错。
        """
        row = {"t": round(time.time(), 3), "mark": kind}
        row.update(extra)
        self.buf.append(json.dumps(row))

    def feed(self, parsed):
        pid = parsed.get("packetId")
        if pid == 13:
            ws = parsed.get("wheelSpeedMs")
            if ws:
                self.wheels = (ws, parsed.get("wheelSlipRatio"), parsed.get("wheelSlipAngle"))
            self.mx = parsed        # 悬挂行程 / 离地高度 / 局部速度，整包留着
            return
        if pid == 2:
            lapd = parsed.get("lapData")
            if lapd:
                lap_log(lapd, parsed)
            self.lap = lapd
            return
        if pid == 7:
            self.status = parsed.get("carStatus")
            return
        if pid == 0:
            m = parsed.get("motion")
            if m:
                self.motion = m
            return
        if pid != 6:
            return
        tel = parsed.get("carTelemetry")
        if not tel or not self.lap:
            return
        ws, sr, sa = self.wheels or ([0.0] * 4, [0.0] * 4, [0.0] * 4)
        st = self.status or {}
        mo = self.motion or {}
        mu_all, mu_f, mu_r = self._mu()      # 全车 / 前轴 / 后轴
        self.buf.append(json.dumps({
            "t": round(parsed.get("sessionTime") or 0, 3),
            "lap": self.lap.get("currentLapNum"),
            "dist": self.lap.get("lapDistanceM"),
            "sec": self.lap.get("sector"),
            # 名次 / 油 / 电：以前没录，赛后只能看到"开得怎么样"，看不到"当时什么处境"
            "p": self.lap.get("position"),
            "f": round(st.get("fuelInTankKg") or 0.0, 2),
            "e": st.get("ersStorePercent"),
            # 轮胎配方与 ERS：复盘页要回答"这套胎第几圈开始掉""哪一段电放光了"，
            # 光有圈速和油门刹车看不出来。配方只用颜色说（用户明确要求，不报 C 编号）。
            "cp": st.get("visualTyreCompoundId"),
            "age": st.get("tyresAgeLaps"),
            "em": st.get("ersDeployMode"),
            "mk": round(st.get("enginePowerMgukW") or 0.0, 0),
            # 横向 g 与偏航角：判断推头/甩尾比滑移角更直接（包 0，以前整包丢掉）
            "lat": mo.get("gLateral"),
            "yaw": mo.get("yaw"),
            # 世界坐标：重建走线全靠这两个数（包 0 一直在解，以前只是没往盘上写，
            # 等于每圈的真实走线都被丢掉了）
            # x/z 是水平面，y 是海拔（实测英特拉格斯 y=20~64，跟赛道高度对得上）。
            # 只存 x/y 等于只存了"横向位置 + 海拔"，画不出二维走线，所以 z 必须一起存。
            "x": mo.get("worldX"),
            "y": mo.get("worldY"),
            "z": mo.get("worldZ"),
            "spd": tel.get("speedKph"),
            "thr": round(tel.get("throttle") or 0.0, 3),
            "brk": round(tel.get("brake") or 0.0, 3),
            "gear": tel.get("gear"),
            "rpm": tel.get("rpm"),
            "steer": round(tel.get("steer") or 0.0, 3),
            "ws": ws, "sr": sr, "sa": sa,
            # 悬挂行程（压没压路肩的客观依据）和重心离地高度（托底/飞起）：
            # 包 13 一共 61 个 float，以前只解了前 24 个，这两个字段白丢了。
            "susp": (self.mx or {}).get("suspensionPosition"),
            "cog": (self.mx or {}).get("heightOfCogM"),
            # 每帧的摩擦利用率（四轮里最大的那个）。存下来是为了**按弯**分析 ——
            # 一圈的最高 μ 往往出现在最快那个弯，摩纳哥大酒店弯（45 km/h）根本排不上，
            # 但它恰恰是最需要看抓地力的地方。有逐帧 μ 才能单独扒出来看。
            "mu": mu_all, "muF": mu_f, "muR": mu_r,
            "drs": 1 if tel.get("drs") else 0,
            "surf": tel.get("surfaceType"),
            "bt": tel.get("brakesTempC"),
            "tt": tel.get("tyresSurfaceTempC"),
        }, separators=(",", ":")))
        # frames 的账全在 flush 里结：只有真正写到盘上的行才计入。
        # 缓冲里还没 flush 的最多 119 行暂时不算——最多 2 秒的延迟，
        # 但绝不会出现"计数器说录了、文件里没有"。
        if len(self.buf) >= 120 or (time.time() - self.last_flush) > 1.0:
            self.flush()

    def flush(self):
        """把缓冲写盘。返回写出去的行数；失败返回 0，并且不咽掉异常。

        🔴 2026-11-06（改进表 P0-2）：原来这里是 `except Exception: pass`，
           而 `frames += 1` 写在 feed() 里、flush 之前 —— 一次写盘失败（磁盘满、
           文件被杀软占用）就吞掉整批 ≤120 帧，计数器还显示"已录"，两边永久对不上。
           现在：写成功才把行数加进 frames；失败记进 write_errors / lost_frames 并喊一声。
        """
        # 先换走缓冲再写：写盘期间 feed() 还会往里加，先换走才不会把新帧一起清掉
        buf, self.buf = self.buf, []
        self.last_flush = time.time()
        if not buf:
            return 0
        try:
            self.f.write("\n".join(buf) + "\n")
            self.f.flush()
        except Exception as exc:
            self.write_errors += 1
            self.lost_frames += len(buf)
            try:
                print("[逐帧录制] 写盘失败，丢了 %d 帧：%s"
                      % (len(buf), str(exc)[:120]), flush=True)
            except Exception:
                pass
            return 0
        self.frames += len(buf)
        return len(buf)

    def close(self):
        self.flush()
        try:
            self.f.close()
        except Exception:
            pass


RECORDER = None
SESSION_REPORTED = False
GARAGE = None
RAW = None          # 原始包存档（开发期用，见 rawdump.py）

# ---------------------------------------------------------------- 原始档写队列
#
# 🔴 2026-11-06（改进表 P1-4）：原来收包、转发、解析、写 raw、写 trace、SQLite commit
#    全在一条线程上串行，一个写盘抖动就把 recvfrom 堵住，内核缓冲（Windows 默认 64 KB，
#    260 KB/s 下只够 250 ms）一溢出就丢包 —— 实测 S28 那场丢了 0.36%（1800 / 501103），
#    5 个每帧包同步丢，正是缓冲溢出的特征。
#    raw 是这里最大的一笔 IO（260 KB/s，占三路写盘的九成以上），所以先把它挪出收包线程。
#    trace 只有 18 KB/s 且自身有 1 MB 缓冲、每秒才 flush 一次，留在原处 ——
#    为了 18 KB/s 再引一层队列，只会多一条可能出错的路径。
_RAW_Q = queue.Queue(maxsize=5000)   # 5000 包 ≈ 5.5 MB ≈ 21 秒的积压
_RAW_DROPS = [0]                     # 队列满时丢掉的包数（丢包也要能看见）
_RAW_THREAD = [None]


def _raw_put(data):
    """原始包入队。收包线程只做这一件事，真正的写盘在 _raw_writer 里。

    ⚠️ 时间戳必须在**收包这一侧**取。RawDump.put() 的 t 默认是 time.time()，
       要是留给写线程去取，记下来的就是"写盘时刻"——队列一积压，raw 里所有包的
       时间戳会整体滞后，rawread / 时序分析全跟着错。所以这里把 t 一起入队。
    """
    if RAW is None:
        return
    try:
        _RAW_Q.put_nowait((time.time(), data))
    except queue.Full:
        # 队列满说明写盘跟不上。丢这一包，但记账 —— 不能让"原始档缺数据"变成无声的
        _RAW_DROPS[0] += 1

# 圈上下文 / 字段台账 / 圈事件状态机（P0-1）。旧的 LOG（analysis.LapLog）继续跑，
# 作为"对照模型"——两者都写事件流，赛后可以逐圈对账，看新链路和旧口径差在哪。
LAPCTX = lapctx.LapTracker()
RIVALS = rivals.RivalTracker()      # 对手逐车跟踪（配方读不到，用圈速+进站反推）
# 圈落库走哪条链路（P0-2）：
#   event  = 新链路（lapctx 事件 → garage.add_lap），默认
#   legacy = 旧的 _garage_sync（依赖 LOG.laps 长度），留作对照
#   both   = 两条都写（会互相覆盖成不同 revision，只用于对比实验）
LAP_PERSIST = (os.getenv("F1_LAP_PERSIST") or "event").strip().lower()

# 解析延迟：收包入队 → 解析完成的时间差（毫秒）。只留最近 600 个样本（约 10 秒 @60Hz），
# 供 /state 报 P50/P95/P99。用 deque + 小锁，不进热路径的分配。
_PARSE_Q = [None]          # main() 里造的解析队列，给 /state 的 pipeline 用
_LAT = collections.deque(maxlen=600)
_LAT_LOCK = threading.Lock()


def _record_latency(ms):
    with _LAT_LOCK:
        _LAT.append(ms)


def _latency_stats():
    with _LAT_LOCK:
        xs = sorted(_LAT)
    if not xs:
        return {"n": 0, "p50": None, "p95": None, "p99": None}
    def pct(q):
        i = min(len(xs) - 1, int(round(q * (len(xs) - 1))))
        return round(xs[i], 1)
    return {"n": len(xs), "p50": pct(0.50), "p95": pct(0.95), "p99": pct(0.99)}
_LAPEV_FH = [None]          # logs/lap_events_*.jsonl，行缓冲（强杀只丢最后一行）
_LAPEV_N = [0]

_GARAGE_N = 0
_GARAGE_LAST = [None]   # 最后写进库的那条圈 (圈号, recordedAt)，用来发现"被就地改写"
HTTP_PORT = [8765]      # 只为了让"非 main 的函数"也能拼出面板地址（原来直接用了 args）


def _garage_sync(parsed):
    """把新完成的圈写进车库数据库（旧链路，默认已被事件链路取代）。"""
    global _GARAGE_N
    if GARAGE is None or LAP_PERSIST == "event":
        return
    try:
        if parsed.get("packetId") == 1:
            GARAGE.note_session(parsed)
        laps = LOG.laps
        # Flashback 会把 LOG.laps 截短，而 _GARAGE_N 停在旧长度上 —— 回退后重跑的圈
        # 永远等不到 len(laps) 增长，整段不落库（2026-12-11 审查指出）。
        if len(laps) < _GARAGE_N:
            _GARAGE_N = len(laps)
            _GARAGE_LAST[0] = None
        if len(laps) > _GARAGE_N:
            meta = {"sessionUID": parsed.get("sessionUID")}
            for l in laps[_GARAGE_N:]:
                GARAGE.add_lap(l, meta)
            _GARAGE_N = len(laps)
        # 最后一条可能被"回退重跑"就地改写（长度不变），上面那段看不到。
        # 单独比对一次 recordedAt，变了就补写。
        if laps:
            last = laps[-1]
            key = (last.get("lap"), last.get("recordedAt"))
            if _GARAGE_LAST[0] != key:
                GARAGE.add_lap(last, {"sessionUID": parsed.get("sessionUID")})
                _GARAGE_LAST[0] = key
    except Exception as e:
        warn("写车库出错：%s" % str(e)[:120])


_RIVALS_ON = True


def rivals_estimate():
    """对手推算：全场每车"跑了几圈、停了几次、像什么胎、还要不要再停"。

    配方游戏不给（AI 车 m_actualTyreCompound = 0、SessionHistory 胎段也是 0），
    所以这里全部是**推算**，字段带 confidence。不要当读数用。
    """
    if not _RIVALS_ON:
        return []
    lap = (STATE.get("scope") or {}).get("2", {}).get("lapData") or {}
    cur = lap.get("currentLapNum") or 0
    sess = (STATE.get("scope") or {}).get("1", {}).get("session") or {}
    total = sess.get("totalLaps") or 0
    try:
        return RIVALS.estimate_all(cur, total, STATE.get("sessionUID"))
    except Exception:
        return []


def _lap_event_fh():
    """实验材料：每个圈事件写一行 JSON。行缓冲，taskkill /F 也只丢最后一行。"""
    if _LAPEV_FH[0] is None:
        d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
        try:
            os.makedirs(d, exist_ok=True)
            _LAPEV_FH[0] = open(os.path.join(d, "lap_events_%s.jsonl"
                                             % time.strftime("%Y%m%d")),
                                "a", encoding="utf-8", buffering=1)
        except OSError:
            _LAPEV_FH[0] = False
    return _LAPEV_FH[0] or None




# ---------------------------------------------------------------- 旗况 / 重大事件
#
# 用户赛后要看的不是"圈速表"，是"这比赛发生了什么"：红旗、黄旗、安全车、罚时。
# 以前只有安全车和罚单进库；红旗完全没记 —— 而它恰恰是改策略的那一下。
#
# 红旗不在 MarshalZone 里（官方枚举只有 -1/0/1/2/3 = 未知/无/绿/蓝/黄），
# 它走 Event 包的 `RDFL`。黄旗在 Session 包的 marshalZones 里（flag==3）。
_FLAG = {"uid": None, "yellow": set(), "red_lap": None, "red_at": None,
         "last": {}}          # (kind, zone) -> 上次记录时间，3 秒内不重复


def _track_flags(parsed, pid):
    """把旗况变化写进车库 events 表 + /state。"""
    uid = STATE.get("sessionUID")
    if _FLAG["uid"] != uid:
        _FLAG.update({"uid": uid, "yellow": set(), "red_lap": None, "red_at": None})

    lap = ((STATE.get("scope") or {}).get("2", {}).get("lapData") or {}).get("currentLapNum") or 0

    if pid == 3 and str(parsed.get("code") or "").strip() == "RDFL":
        if _FLAG["red_lap"] is None:
            _FLAG["red_lap"] = lap
            # 时长用墙上时钟算：实测红旗期间游戏的 sessionTime 不可靠
            # （今天正赛：第 7 圈 590 s → 下一帧圈号变化时 2462 s，差 31 分钟，
            #  实际只暂停了约 4 分钟）。sessionTime 仍然记下来做参考。
            _FLAG["red_at"] = time.time()
            _FLAG["red_st"] = parsed.get("sessionTime")
            if GARAGE is not None:
                GARAGE.add_event("red_flag", {"state": "start", "sessionTime": parsed.get("sessionTime")}, lap=lap)
            warn("红旗：第 %d 圈，比赛暂停" % lap)

    elif pid == 1:
        zones = set(parsed.get("yellowZones") or [])
        old = _FLAG["yellow"]
        if zones != old:
            added = sorted(zones - old)
            gone = sorted(old - zones)
            now = time.time()
            added = [z for z in added if now - (_FLAG["last"].get(("y", z)) or 0) > 3]
            gone = [z for z in gone if now - (_FLAG["last"].get(("e", z)) or 0) > 3]
            for z in added:
                _FLAG["last"][("y", z)] = now
            for z in gone:
                _FLAG["last"][("e", z)] = now
            if added and GARAGE is not None:
                GARAGE.add_event("yellow_flag", {"state": "start", "zones": added}, lap=lap)
            if gone and GARAGE is not None:
                GARAGE.add_event("yellow_flag", {"state": "end", "zones": gone}, lap=lap)
            _FLAG["yellow"] = zones

    elif pid == 2 and _FLAG["red_lap"] is not None and lap > _FLAG["red_lap"]:
        # 圈号重新往前走 = 红旗结束、比赛重启
        if GARAGE is not None:
            GARAGE.add_event("red_flag",
                             {"state": "end",
                              "durationSec": round(time.time() - (_FLAG.get("red_at") or time.time())),
                              "sessionTimeStart": _FLAG.get("red_st"),
                              "sessionTimeEnd": parsed.get("sessionTime")},
                             lap=_FLAG["red_lap"])
        warn("红旗结束：比赛在第 %d 圈重启" % lap)
        _FLAG["red_lap"] = None


def _feed_side_channels(parsed, pid):
    """侧信道：历史包补对手圈速、参与者包挂名字。

    抽成函数是因为 on_packet 已经顶到 120 行上限（lint 会拦）。
    """
    if pid in (1, 2, 3):
        try:
            _track_flags(parsed, pid)
        except Exception:
            pass
    if pid == 11:                      # 历史包：每车完整圈速（桥中途起来也能补齐）
        try:
            RIVALS.ingest_history(parsed.get("sessionHistory") or {},
                                  parsed.get("playerCarIndex"))
        except Exception:
            pass
    elif pid == 12:                    # 胎套包：对手装配配方 + 磨损 + 剩余寿命
        ts = parsed.get("tyreSets") or {}
        lap = ((STATE.get("scope") or {}).get("2", {}).get("lapData") or {}).get("currentLapNum") or 0
        try:
            RIVALS.ingest_tyresets(ts, lap, parsed.get("playerCarIndex"))
        except Exception:
            pass
        # 玩家自己那一份也存下来：游戏估的"还剩几圈"比拟合的准
        if ts.get("carIdx") == parsed.get("playerCarIndex"):
            for x in ts.get("sets") or []:
                if x.get("fitted"):
                    LIVE["ourTyres"] = {"compound": x.get("actual"),
                                        "wear": x.get("wear"),
                                        "lifeSpan": x.get("lifeSpanLaps"),
                                        "usableLife": x.get("usableLifeLaps")}
                    break
    elif pid == 4:                     # 参与者：把名字挂到对手跟踪上（AI 要念人名）
        try:
            for d in ((parsed.get("participants") or {}).get("drivers") or []):
                RIVALS.set_name(d.get("carIdx"), d.get("name"))
        except Exception:
            pass


def _feed_lapctx(parsed):
    """P0-1：把这一包喂给字段台账 + 圈事件机。任何异常都不许影响收包与解析。"""
    err = 0
    try:
        for ev in LAPCTX.on_packet(parsed):
            _on_lap_event(ev)
    except Exception as e:
        with LOCK:
            STATE["lapctxErrors"] = STATE.get("lapctxErrors", 0) + 1
            err = STATE["lapctxErrors"]
        if err <= 3:
            warn("圈上下文出错（已跳过，继续解析）：%s" % str(e)[:120])


def _persist_lap_event(ev):
    """P0-2：圈事件 → SQLite。失败必须可见，不许静默丢圈。"""
    if GARAGE is None or LAP_PERSIST not in ("event", "both"):
        return
    kind = ev.get("type")
    if kind not in ("LapClosed", "LapFinished", "LapInvalidated", "LapPlaceholder"):
        return
    # uid 以 lapctx 为准：它会把 0 看成"本帧没有场次 id"。
    # 用 STATE 的话，菜单阶段的 0 会把整场圈记到一个 uid=0 的假场次里
    # （2026-12-11 实测：回放时 23 圈全写进了 uid=0 那一场）。
    _u = LAPCTX.uid or STATE.get("sessionUID")
    meta = {"sessionUID": _u}
    # 圈事件本身不带赛道信息，从最近的场次包里补 —— 否则 sessions.track_id 为空，
    # stint_fit --track 31 这类按赛道筛的分析就没法用（2026-12-11 正赛就是这样）。
    try:
        with LOCK:
            _sess = dict((STATE.get("scope") or {}).get("1") or {})
        for k in ("trackId", "sessionType", "sessionLength", "weather",
                  "trackTemperatureC", "airTemperatureC"):
            if _sess.get(k) is not None:
                meta[k] = _sess.get(k)
    except Exception:
        pass
    if kind == "LapInvalidated":
        res = GARAGE.invalidate_lap(ev.get("lap"), reason=ev.get("reason") or "flashback")
    else:
        rec = dict(ev.get("record") or {})
        rec["recordedAt"] = ev.get("at") or time.time()
        res = GARAGE.add_lap(rec, meta)
    with LOCK:
        g = STATE.get("garage")
        if not isinstance(g, dict):
            g = {"success": 0, "failed": 0, "idempotent": 0, "invalidated": 0,
                 "lastCommitAt": None, "lastError": None, "lastLap": None}
            STATE["garage"] = g
        if res.get("success"):
            g["success"] += 1
            g["lastCommitAt"] = time.time()
            g["lastLap"] = {"lap": res.get("lap"), "revision": res.get("revision"),
                            "idempotent": bool(res.get("idempotent"))}
            if kind == "LapInvalidated":
                g["invalidated"] += 1
            if res.get("idempotent"):
                g["idempotent"] += 1
        else:
            g["failed"] += 1
            g["lastError"] = {"lap": res.get("lap"), "error": res.get("error"),
                              "at": time.time()}
    if not res.get("success"):
        warn("圈落库失败（第 %s 圈）：%s" % (res.get("lap"), res.get("error")))


def _on_lap_event(ev):
    """圈事件：落盘 + 写数据库 + 更新 /state 计数。"""
    kind = ev.get("type") or "?"
    if kind == "LapRewoundInLap":
        # 同圈回退，或 FLBK 阶段1 之后的确认回声（带 rewindSeq/st）
        _on_rewind("lapctx", lap_now=ev.get("lap"), uid=LAPCTX.uid,
                   rewind_seq=ev.get("rewindSeq"), event_st=ev.get("st"),
                   event_fid=ev.get("fid"))
    elif kind == "LapInvalidated" and ev.get("reason") == "flashback":
        _on_rewind("lapctx", lap_now=ev.get("to") or ev.get("lap"), uid=LAPCTX.uid,
                   rewind_seq=ev.get("rewindSeq"), event_st=ev.get("st"),
                   event_fid=ev.get("fid"))
    elif kind == "FlashbackAnomaly":
        # 2026-12-16 审计 P1-A：跨两类以上回退走这里（以前完全没接，RIVALS 永不裁）
        _on_rewind("lapctx", lap_now=ev.get("to"), uid=LAPCTX.uid,
                   rewind_seq=ev.get("rewindSeq"), event_st=ev.get("st"),
                   event_fid=ev.get("fid"))
    _persist_lap_event(ev)
    fh = _lap_event_fh()
    if fh is not None:
        try:
            line = dict(ev)
            rec = line.pop("record", None)
            if rec is not None:
                line["record"] = rec
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
            _LAPEV_N[0] += 1
        except Exception:
            pass
    with LOCK:
        lc = STATE.get("lapctx")
        if not isinstance(lc, dict):
            lc = {}
            STATE["lapctx"] = lc
        cnt = lc.get("counts")
        if not isinstance(cnt, dict):
            cnt = {"closed": 0, "finished": 0, "invalidated": 0, "sessions": 0, "anomalies": 0}
            lc["counts"] = cnt
        key = {"LapClosed": "closed", "LapFinished": "finished",
               "LapInvalidated": "invalidated", "SessionChanged": "sessions",
               "FlashbackAnomaly": "anomalies"}.get(kind)
        if key:
            cnt[key] = cnt.get(key, 0) + 1
        lc["lastEvent"] = {"type": kind, "lap": ev.get("lap"),
                           "at": ev.get("at"), "stale": ev.get("stale")}
        if kind in ("FlashbackAnomaly", "LapGap", "LapContextMismatch"):
            lc["lastProblem"] = {"type": kind, "detail": {k: v for k, v in ev.items()
                                                          if k not in ("record", "at")},
                                 "at": ev.get("at")}
        lc["eventsWritten"] = _LAPEV_N[0]
        lc["anomaly"] = LAPCTX.anomaly


def _on_penalty(parsed):
    """罚单落库。**全场都记**，不靠 parsed["player"] 过滤 ——
    那个字段来自包头的 playerCarIndex，实测早期帧可能给 0（玩家其实是 4 号车），
    一旦判错整场罚单全丢。detail 里带 vehicleIdx 和 player 标记，一看就知道是谁的。
    """
    _sec = parsed.get("penaltySec")
    _lap = parsed.get("lapNum")
    _veh = parsed.get("vehicleIdx")
    print("[事件] 罚单：车%d %s %s（第 %s 圈）" % (
        _veh if _veh is not None else -1,
        PENALTY_TYPES.get(parsed.get("penaltyType"), "其他"),
        ("%d 秒" % _sec) if _sec else "不按秒计", _lap))
    _fp = (_lap, parsed.get("penaltyType"), _sec, _veh)
    if GARAGE and _fp != PEN_LAST[0]:
        PEN_LAST[0] = _fp
        GARAGE.add_event("penalty", {
            "type": parsed.get("penaltyType"), "sec": _sec,
            "vehicleIdx": _veh, "player": bool(parsed.get("player")),
        }, lap=_lap, meta=parsed)


def _reject_packet(pid, parsed, data, key):
    """一包不该进当前状态时的统一出口：只计数、只告警，一个字段都不写。

    🔴 P0-1：长度对不上说明解析位置已经错了，按旧步长读出来的"像真数据"的假值
       绝不能冒充当前状态。所以必须连 LIVE、圈速、判罚、能量账一起跳过 ——
       只挡 scope/raw 是不够的，它们读的是同一份错位的 parsed。
    🔴 这不是丢包：调用方在进来之前已经把字节写进原始档了，一条不少。
    三种情况分开报，因为处理方向完全不同：
       pid is None      → 连包头都读不出来，格式可能整体变了
       expectedBytes 空 → 包 ID 不认识，是游戏发了本代码没有的包
       其余             → 认得的包但字节数变了，多半是规格微调
    调用时必须持有 LOCK（warn 内部会重入，安全）。
    """
    if pid is not None and parsed.get("sizeOk", True) and parsed.get("formatOk", True):
        return False
    STATE["badPackets"] = STATE.get("badPackets", 0) + 1
    if pid is not None and not parsed.get("formatOk", True):
        # 格式不认识先于长度判断（2025/2026 都认；再遇到别的格式说明游戏又变了）。
        # 不认识的格式有 4 个包长度与 2025 相同，只看长度会放行那 4 个。
        STATE["formatMismatch"] = STATE.get("formatMismatch", 0) + 1
        if not STATE.get("formatWarned"):
            STATE["formatWarned"] = True
            warn("游戏 UDP 格式是 %s，本代码只认 2025 / 2026 —— 数据已拒绝并保留原始包；"
                 "请把游戏设置里的 UDP Format 设为 2025 或 2026"
                 % parsed.get("packetFormat"))
    elif pid is None:
        STATE["unknownPackets"] = STATE.get("unknownPackets", 0) + 1
        warn("收到连包头都读不出来的数据（%d 字节）——格式可能整体变了；"
             "原始字节已进档，只差解析" % len(data))
    elif parsed.get("expectedBytes") is None:
        # 包 ID 本身不认识。和"长度变了"是两回事，混报会把人往错方向引
        STATE["unknownPackets"] = STATE.get("unknownPackets", 0) + 1
        warn("收到不认识的数据包 ID %s，%d 字节 —— 不是长度问题，"
             "是游戏发了本代码没有的包；原始字节已在档" % (key, len(data)))
    else:
        STATE["sizeMismatch"][key] = STATE["sizeMismatch"].get(key, 0) + 1
        warn("包 %s 长度 %d 与官方声明的 %s 不一致，解析位置可能不对"
             "（已拒绝写入当前状态，原始字节仍在档）"
             % (parsed.get("packetName"), len(data), parsed.get("expectedBytes")))
    return True


def _update_live(parsed):
    """把这一包的实时字段并进 LIVE —— 策略判据读的就是它。"""
    now = time.time()
    LIVE["playerCarIndex"] = parsed.get("playerCarIndex")
    _mark_live("playerCarIndex", now=now)
    _uid = parsed.get("sessionUID")
    if _uid:                                   # 0 不算场次 id，别拿它覆盖真 uid
        STATE["sessionUID"] = _uid
    # 只接受 dict：场次包里也有同名的规则字段，别把真实数据覆盖掉
    for k in ("lapData", "carTelemetry", "carStatus", "carDamage",
              "sessionHistory", "motionEx"):
        if isinstance(parsed.get(k), dict):
            LIVE[k] = parsed[k]
            _mark_live(k, now=now)
    # 整张表（22 台车）：undercut/overcut 要用，别当垃圾扔了
    if parsed.get("gridLap"):
        LIVE["gridLap"] = parsed["gridLap"]
        _mark_live("gridLap", now=now)
        # 改进表 P2-2：以前少了几台没人报。现在 parse_grid_lap 会给出实际台数
        _got = parsed.get("gridCount")
        _want = parsed.get("gridExpected")
        if _got is not None and _want and _got < _want:
            warn("全场圈数据只解析出 %d 台（应为 %d 台）—— 要么包短了，"
                 "要么这场的车本来就少于 %d 台" % (_got, _want, _want))


# ---------------------------------------------------------------- 丢帧计数
#
# 🔴 2026-11-05（改进表 P1-2）：frameIdentifier 解出来以前全仓没人用，
#    等于没有"应到未到"的计数 —— 实测同一份文件 pid6 33,554 条、pid2 33,556 条，
#    真丢过 2 条却查不出来。
#
# ⚠️ 改进表原来的方案是「新帧 − 旧帧 > 1 就累加」，不能直接用。
#    实测各包的发送步长根本不是 1（raw_20261025_151531_00.bin 前 4 万条）：
#      Motion/LapData/CarTelemetry/CarStatus/MotionEx  步长 1   （每帧发）
#      SessionHistory/TyreSets                          步长 3
#      CarDamage                                        步长 6
#      Session/CarSetups                                步长 30  （每 0.5 秒）
#      LapPositions                                     步长 60  （每 1 秒）
#       Event                                            步长 0   （同一帧可能连发几条，是正常）
#    按 1 判的话，场次包每 30 帧就报 29 个假丢帧，一天几十万条噪声。
#    所以改成：**按 pid 自动学步长**（最近差值的众数），只算超出步长的部分。
_LOSS = {}             # pid -> {"last": 帧号, "hist": [近 40 个差值], "step": 步长}
_LOSS_UID = [None]     # 上面这份统计属于哪个 sessionUID


def _reset_lost():
    """场次变了 / 倒带之后重新学步长。倒带会让帧号倒退，旧基准必须作废。"""
    _LOSS.clear()


_REWIND_PENDING = []     # 挂起队列：FLBK(阶段1)已到、尚未被 lapctx 确认的回退目标（可多个并发）
_REWIND_PENDING_MAX = 16
_REWIND_PENDING_TTL = 10.0
_REWIND_SUMMARY = []     # 过期/被驱逐 FLBK 的有界身份摘要：只用于识别晚到确认，不再参与 ambiguous 关联
_REWIND_SUMMARY_MAX = 32
_REWIND_SUMMARY_TTL = 600.0
_REWIND_LAST = {}        # 已处理的 lapctx 回退事件键 {uid, seq} —— 身份去重，不看墙钟


def _bump(key, n=1):
    """STATE 计数器 +n（调用方持有 LOCK）。"""
    STATE[key] = STATE.get(key, 0) + n


def _rewind_clear_caches():
    """回退当下就能做的清理（不依赖目标圈号）。"""
    FLBK_PENDING[0] = True        # 让播报线程把手里的罚时状态清掉
    with LOCK:
        _REWIND_EPOCH[0] += 1     # 2026-12-29：旧 epoch 的待播建议/快照全部作废
        _bump("rewindEpochBumps")
    # 回退后队列里还憋着的 Box / 进站建议立刻作废，别等它出队
    if RADIO is not None:
        try:
            n = RADIO.purge_advice()
            if n:
                print("[电台] 回退：清掉 %d 条未播建议" % n)
        except Exception:
            pass
    _reset_lost()                 # 帧号会倒退，丢帧统计的基准要作废
    TRACE.reset()
    LOG.reset_lap_cache()         # 分段缓存：否则重跑那圈拼上一遍的 S1/S2
    if RECORDER is not None:
        RECORDER.mark("flashback")


def _rewind_prune_rivals(lap_now):
    """阶段2：拿**已确认的回退目标圈号**裁对手历史。"""
    if lap_now is None:
        return False
    try:
        RIVALS.on_rewind(lap_now)
        return True
    except Exception:          # noqa: BLE001  对手表坏了不许影响收包
        return False


def _archive_pending(pend, why):
    """把过期/被驱逐的挂起项压进有界摘要环（调用方持 LOCK）。

    摘要不参与"歧义候选"匹配，只用于识别**同一次回退的晚到确认**：
    暂停超过 TTL、确认包延迟或被队列驱逐后，确认回来时仍按已确认处理
    （只裁 RIVALS，不重复计数/清场）。最老的在超出容量时丢掉。
    """
    ent = dict(pend)
    ent["archivedAt"] = time.time()
    ent["why"] = why
    _REWIND_SUMMARY.append(ent)
    if len(_REWIND_SUMMARY) > _REWIND_SUMMARY_MAX:
        del _REWIND_SUMMARY[:len(_REWIND_SUMMARY) - _REWIND_SUMMARY_MAX]


def _prune_pending(now):
    """TTL 过期项移入摘要（调用方持 LOCK）。每次丢弃都留计数，不静默。"""
    keep = []
    for p in _REWIND_PENDING:
        if now - (p.get("at") or 0.0) > _REWIND_PENDING_TTL:
            _archive_pending(p, "expired")
            _bump("pendingExpired")
        else:
            keep.append(p)
    _REWIND_PENDING[:] = keep


def _trim_summary(now):
    """摘要环按 TTL 清理（调用方持 LOCK）。"""
    _REWIND_SUMMARY[:] = [p for p in _REWIND_SUMMARY
                          if now - (p.get("archivedAt") or 0.0) <= _REWIND_SUMMARY_TTL]


def _pending_eval(pend, cur_uid, event_st, event_fid, now):
    """评估一条挂起候选。返回 ("confirmed"|"ambiguous", score) 或 None。"""
    p_uid = pend.get("uid")
    if p_uid is not None and cur_uid is not None and p_uid != cur_uid:
        return None
    age = now - (pend.get("at") or 0.0)
    if age > _REWIND_PENDING_TTL:
        return None
    pst, pfid = pend.get("st"), pend.get("fid")
    dd = None
    if pst is not None and event_st is not None:
        dd = event_st - pst
        if not (-0.5 <= dd <= 5.0):     # 实测恢复 st − 目标 ∈ [-0.002, +2.46] s
            return None
    elif age > 2.0:
        return None
    score_base = (abs(dd) if dd is not None else 999.0,
                  -float(pend.get("at") or 0.0))
    if pfid is not None and event_fid is not None:
        df = event_fid - pfid
        if not (0 <= df <= 600):
            # 双方都有帧号但明确矛盾：不消费、不当作 confirmed（挂起保留到超时/被正确确认）
            return ("ambiguous", (1,) + score_base)
        return ("confirmed", (0,) + score_base)   # 帧号吻合（不要求精确相等）
    # 缺任一帧号：按既定降级策略，可靠时间轴匹配即可（rank 1）
    return ("confirmed", (1,) + score_base)


def _scan_pending(cur_uid, event_st, event_fid, now):
    """返回 (最佳 confirmed 下标或 None, 矛盾候选数)。调用方持 LOCK。"""
    best_i, best_sc, amb = None, None, 0
    for i, p in enumerate(_REWIND_PENDING):
        got = _pending_eval(p, cur_uid, event_st, event_fid, now)
        if got is None:
            continue
        kind, sc = got
        if kind == "confirmed":
            if best_sc is None or sc < best_sc:
                best_i, best_sc = i, sc
        else:
            amb += 1
    return best_i, amb


def _summary_eval(pend, cur_uid, event_st, event_fid, now):
    """摘要项是否能识别这次晚到确认（只返回 confirmed 分数或 None）。"""
    p_uid = pend.get("uid")
    if p_uid is not None and cur_uid is not None and p_uid != cur_uid:
        return None
    if now - (pend.get("archivedAt") or 0.0) > _REWIND_SUMMARY_TTL:
        return None
    pst, pfid = pend.get("st"), pend.get("fid")
    dd = None
    if pst is not None and event_st is not None:
        dd = event_st - pst
        if not (-0.5 <= dd <= 5.0):
            return None
    elif pst is None and pfid is None:
        return None
    rank = 1
    if pfid is not None and event_fid is not None:
        df = event_fid - pfid
        if not (0 <= df <= 600):
            return None
        rank = 0
    elif pst is None or event_st is None:
        return None
    return (rank, abs(dd) if dd is not None else 999.0,
            -float(pend.get("archivedAt") or 0.0))


def _take_summary(cur_uid, event_st, event_fid, now):
    """从摘要里取最匹配的晚到确认（消费后移除）。调用方持 LOCK。"""
    best_i, best_sc = None, None
    for i, p in enumerate(_REWIND_SUMMARY):
        sc = _summary_eval(p, cur_uid, event_st, event_fid, now)
        if sc is not None and (best_sc is None or sc < best_sc):
            best_i, best_sc = i, sc
    if best_i is None:
        return None
    return _REWIND_SUMMARY.pop(best_i)


def _on_rewind(source="FLBK", target_fid=None, target_st=None, lap_now=None,
               uid=None, rewind_seq=None, event_st=None, event_fid=None):
    """回退统一入口（两阶段）。2026-12-16 审计 P1-A / P1-B + 复核 P1-C / P1-D / P2-D。

    阶段1（source="FLBK"）：这批包到达时 `_feed_lapctx` 只置了 `_pending_rewind`，
    `LAPCTX.lap` 还是**回退前的旧圈号**（如 12→10 时仍是 12）。立刻清缓存没问题，
    但那时裁 RIVALS 会裁太少（12→10 只删 >12 的，11/12 的旧圈速留着）。
    所以这里只清缓存 + 把目标追加进挂起队列（队列上限 16；满时最早的压进摘要并
    计 `pendingEvicted`），不碰 RIVALS。

    阶段2（source="lapctx"）：下一帧 LapData 经 lapctx 判出的回退事件带**已确认的
    目标圈号**、场次 uid、sessionTime、恢复帧号 fid 和回退唯一序号 rewindSeq。
      1. 先按 TTL 把过期挂起移入摘要（计 `pendingExpired`）；
      2. 在挂起队列里找 **confirmed** 候选（uid/时间轴相符；双方都有帧号时还需要
         恢复帧 ∈ [目标帧, 目标帧+600] 才 confirmed；缺帧号则按时间降级匹配）；
         取 score 最小的一条消费 → 只裁 RIVALS、补记目标，不重复计数/清场；
      3. 挂起里没有 confirmed 时查摘要：晚到确认（暂停/TTL 过期/被驱逐）仍按确认
         处理（不重复计数），计 `rewindLateConfirmed`；
      4. 仍无 → 如果有**帧号明确矛盾**的候选，只计 `pendingAmbiguous` 并记
         `lastRewindAmbiguous`（挂起项保留，不消费），本次确认仍按独立回退处理
         （该事件本身是真的回退：必须清场 + 裁 RIVALS）；
      5. 没有候选 → FLBK 丢包时靠 fid/st/lapDistance 兜出的独立回退。
    去重：按 (uid, rewindSeq) 识别同一条 lapctx 通知是否已处理，不用墙钟去重。
    返回 True = 本次有执行（阶段1 清场 / 阶段2 确认 / 独立回退），False = 重复通知跳过。
    """
    now = time.time()

    if source == "FLBK":
        cur_uid = uid or (LAPCTX.uid or STATE.get("sessionUID"))
        with LOCK:
            _bump("rewinds")
            STATE["lastRewindAt"] = round(now, 1)
            _bump("flashbacks")
            STATE["lastFlashbackAt"] = round(now, 1)
            STATE["lastRewindTarget"] = {"fid": target_fid, "st": target_st,
                                         "source": "FLBK", "uid": cur_uid}
            _REWIND_PENDING.append({"uid": cur_uid, "fid": target_fid,
                                    "st": target_st, "at": now})
            if len(_REWIND_PENDING) > _REWIND_PENDING_MAX:
                ev = len(_REWIND_PENDING) - _REWIND_PENDING_MAX
                for p in _REWIND_PENDING[:ev]:
                    _archive_pending(p, "evicted")
                del _REWIND_PENDING[:ev]
                _bump("pendingEvicted", ev)
        _rewind_clear_caches()
        return True

    # ---- 阶段2 / 独立回退（lapctx 判定）----
    cur_uid = uid or (LAPCTX.uid or STATE.get("sessionUID"))
    with LOCK:
        last = _REWIND_LAST.get("key")
        if rewind_seq is not None and last == (cur_uid, rewind_seq):
            return False            # 同一条回退通知重复到达：不重复清场/计数
        _prune_pending(now)
        _trim_summary(now)
        best_i, amb = _scan_pending(cur_uid, event_st, event_fid, now)
        picked = _REWIND_PENDING.pop(best_i) if best_i is not None else None
        late = False
        if picked is None:
            picked = _take_summary(cur_uid, event_st, event_fid, now)
            if picked is not None:
                late = True
                _bump("rewindLateConfirmed")
        if picked is None and amb:
            _bump("pendingAmbiguous", amb)
            STATE["lastRewindAmbiguous"] = {"at": round(now, 1),
                                            "eventFid": event_fid,
                                            "eventSt": event_st,
                                            "candidates": amb}
        if rewind_seq is not None:
            _REWIND_LAST["key"] = (cur_uid, rewind_seq)
        if picked is not None:
            tgt = dict(STATE.get("lastRewindTarget") or {})
            tgt.update({"fid": picked.get("fid"), "st": picked.get("st"),
                        "source": "FLBK", "uid": cur_uid, "lap": lap_now,
                        "confirmedBy": "lapctx", "confirmedAt": round(now, 1),
                        "recoveredFid": event_fid})
            if late:
                tgt["matchedFrom"] = "summary"
            STATE["lastRewindTarget"] = tgt
            _rewind_prune_rivals(lap_now)
            return True
        # 独立回退（FLBK 丢包 / 确认帧号矛盾）：清场 + 计数 + 裁 RIVALS
        _bump("rewinds")
        STATE["lastRewindAt"] = round(now, 1)
        STATE["lastRewindTarget"] = {"fid": target_fid, "st": target_st,
                                     "source": source, "uid": cur_uid,
                                     "lap": lap_now}
    _rewind_clear_caches()
    _rewind_prune_rivals(lap_now)
    return True


def _track_lost(pid, fid, uid):
    """按帧号差判断这一包之前丢了几条。返回新丢的条数，0 = 没丢。

    调用时必须持有 LOCK（会改 _LOSS）。

    ⚠️ 只统计**每帧都发**的包（实测 0 / 2 / 6 / 7 / 13）。
       慢速包没法用这个方法：Session 步长 30、CarDamage 6、LapPositions 60、
       Event 同一帧连发好几条（步长 0）。对它们来说"差大于步长"既可能是丢包，
       也可能是游戏压根没发（暂停、菜单、加载），分不出来 —— 算进去只有噪声。
       所以一旦发现某个 pid 的步长不是 1，就永久跳过它。
    """
    if fid is None:
        return 0
    if _LOSS_UID[0] != uid:
        _LOSS.clear()
        _LOSS_UID[0] = uid
    st = _LOSS.get(pid)
    if st is None:
        _LOSS[pid] = {"last": fid, "hist": []}
        return 0
    d = fid - st["last"]
    st["last"] = fid
    if d < 0:
        # 帧号倒退 = 倒带（flashback）。这不是丢帧，把基准作废重来
        st["hist"].clear()
        return 0
    if d == 0:
        return 0                       # 同一帧里的多条（事件包常见），正常
    h = st["hist"]
    h.append(d)
    if len(h) > 40:
        del h[0]
    if st.get("skip"):
        return 0
    if len(h) < 20:
        return 0                       # 样本不够，先别判，免得开局就误报
    tally = {}
    for x in h:
        tally[x] = tally.get(x, 0) + 1
    step, cnt = max(tally.items(), key=lambda kv: (kv[1], -kv[0]))
    if step != 1 or cnt < len(h) * 0.8:
        st["skip"] = True              # 不是每帧发的包，这个方法对它无效
        return 0
    if d <= 1:
        return 0
    return d - 1



def _record_event_history(parsed):
    """把一条事件包并入 STATE["events"]（最近 50 条）。调用方需持有 LOCK。

    2026-12-16 审计 P2-A：`d` 的白名单原来没有 FLBK 的目标字段，
    parse_event 解出来了但事件历史里查不到。现在带上 flashbackFrameId /
    flashbackSessionTime；连续多次回退各自有记录。抽成函数是为了能单测。
    """
    ev = STATE.setdefault("events", [])
    ev.append({"t": round(parsed.get("sessionTime") or 0, 2),
               "code": parsed["code"],
               "raw": parsed.get("rawData"),
               "d": {k: parsed[k] for k in (
                   "vehicleIdx", "speedKph", "overallFastest",
                   "driverFastest", "fastestVehicleIdx", "fastestSpeedKph",
                   "retireReason", "newTyres", "newVisual", "undecoded",
                   "penaltyType", "infringementType", "penaltySec",
                   "lapNum", "player",
                   "flashbackFrameId", "flashbackSessionTime") if k in parsed}})
    del ev[:-50]
    return ev[-1]


def on_packet(data):
    pid, parsed = pk.parse_packet(data)
    # 🔴 底账优先（P1-1）：认不出来的包更要留档。
    #    以前 `if pid is None: return` 卡在计数和 RAW.put 之前，结果是"越畸形越不留"——
    #    解析失败的包既不计入任何计数器、也不进原始档，出事后连现场都没了。
    #    P1-4 之后这里只是入队，写盘在单独的线程里，收包线程不再等磁盘。
    _raw_put(data)
    key = str(pid) if pid is not None else ""
    with LOCK:
        STATE["totalPackets"] += 1
        STATE["totalBytes"] = STATE.get("totalBytes", 0) + len(data)
        STATE["lastPacketAt"] = time.time()
        if pid in (0, 2, 6, 7, 10, 13):
            STATE["lastLiveAt"] = STATE["lastPacketAt"]
        if key:
            STATE["counters"][key] = STATE["counters"].get(key, 0) + 1
        if _reject_packet(pid, parsed, data, key):
            return                            # 坏包到此为止，下面一行都不执行
        STATE["scope"][key] = parsed
        STATE["raw"][key] = {"bytes": len(data), "hex": data[:64].hex()}
        _update_live(parsed)
        if pid == 2:
            try:
                RIVALS.ingest(parsed.get("gridLap"), parsed.get("playerCarIndex"))
            except Exception:
                pass
        _nl = _track_lost(pid, parsed.get("frameIdentifier"), parsed.get("sessionUID"))
        _feed_side_channels(parsed, pid)
        _feed_lapctx(parsed)
        if _nl:
            STATE["lostFrames"][key] = STATE["lostFrames"].get(key, 0) + _nl
            STATE["lostFramesTotal"] = STATE.get("lostFramesTotal", 0) + _nl
        _store_tables(parsed)
        # 历史包是"每台车一个包"，按 carIdx 累积，不能互相覆盖
        sh = parsed.get("sessionHistory")
        if isinstance(sh, dict) and sh.get("carIdx") is not None:
            HISTORY[sh["carIdx"]] = sh
        if pid == 1:
            LIVE["session"] = parsed
            _mark_live("session")
        if pid == 3 and parsed.get("code"):
            # 留最近 50 条事件：已解出来的带上明文字段（d），
            # 解不了的码（比如 FTUP 这种规格没写结构的）保留原始 12 字节（raw）。
            with LOCK:
                _record_event_history(parsed)
            # 回退：罚时、圈速、本圈操作记录全作废，立刻清空。
            # 这比"等 15 秒看他退没退"靠谱得多。
            if parsed["code"] == "FLBK":
                _on_rewind("FLBK", parsed.get("flashbackFrameId"),
                           parsed.get("flashbackSessionTime"),
                           uid=parsed.get("sessionUID"))
            elif parsed["code"] == "PENA":
                _on_penalty(parsed)
        if pid == 6:
            # 每帧攒驾驶操作，跨线时用来解释"这圈为什么慢"
            try:
                if isinstance(parsed.get("carTelemetry"), dict):
                    _lap = LIVE.get("lapData") or {}
                    if _lap.get("pitStatusId") == 0:
                        TRACE.add(parsed["carTelemetry"], _lap)
            except Exception:
                pass
            try:
                _track_incidents()
            except Exception:
                pass
    try:
        LOG.update(current_for_analysis())
    except Exception as e:
        # 带上出错的文件行号，不然只知道消息、不知道位置
        tb = traceback.extract_tb(e.__traceback__)
        where = ("  @%s:%d" % (os.path.basename(tb[-1].filename), tb[-1].lineno)) if tb else ""
        warn("圈次记录出错：%s%s" % (str(e)[:100], where))

    if RECORDER is not None:
        try:
            RECORDER.feed(parsed)
        except Exception as e:
            warn("逐帧录制出错：%s" % str(e)[:120])

    _garage_sync(parsed)

    # 第一次收到场次包时，把规则设置打出来（进度条以外的信息，对策略有用）
    global SESSION_REPORTED
    if pid == 1 and not SESSION_REPORTED:
        SESSION_REPORTED = True
        if parsed.get("sessionTailOk"):
            print("\n[规则] 比赛长度 %s ｜ 建议进站 第%s圈（最晚第%s圈）｜ 倒带 %s（上限%s）"
                  " ｜ 车损 %s ｜ 刹车辅助 %s ｜ 挡位 %s"
                  % (parsed.get("sessionLength", "?"),
                     parsed.get("pitStopWindowIdealLap", "?"),
                     parsed.get("pitStopWindowLatestLap", "?"),
                     parsed.get("recoveryMode", "?"), parsed.get("flashbackLimit", "?"),
                     parsed.get("carDamageLevel", "?"), parsed.get("brakingAssist", "?"),
                     parsed.get("gearboxAssist", "?")))
            fc = parsed.get("weatherForecast") or []
            wet = [x for x in fc if x.get("rainPercent", 0) >= 30]
            if wet:
                print("[天气] 预报有雨：%s 分钟后开始（%s，降雨 %.0f%%），再往后 %s"
                      % (wet[0]["inMin"], wet[0]["weather"], wet[0]["rainPercent"],
                         ("%s，%.0f%%" % (wet[-1]["weather"], wet[-1]["rainPercent"]))))
                print("       完整预报看 http://127.0.0.1:%d/weather" % HTTP_PORT[0])
            else:
                print("[天气] 预报里暂时没有雨（最高降雨概率 %.0f%%）"
                      % max([x.get("rainPercent", 0) for x in fc] or [0]))
        else:
            print("\n[规则] 场次包尾部解析校验没过（字段值超出合理范围），先不显示")


# ---------------------------------------------------------------- HTTP

def garage_status():
    """落库对账：本场应该有几圈 / 库里有几圈 / 缺哪几圈。

    只认"当前有效版本"（valid=1）。被 Flashback 撤销但还没重跑完的圈会出现在
    missing 里 —— 那是正常状态，不是丢数据。
    """
    if GARAGE is None:
        return {"available": False}
    uid = STATE.get("sessionUID")
    st = dict(STATE.get("garage") or {})
    try:
        rows = GARAGE.laps_for_uid(uid, include_invalid=True)
    except Exception as e:
        rows = []
        st["lastError"] = {"error": str(e)[:120]}
    have = {r["lap"] for r in rows if r.get("valid")}
    closed = LAPCTX.closed_laps(uid)
    out = {
        "available": True,
        "sessionUID": uid,
        "expected": len(closed),
        "persisted": len(have),
        "missing": [l for l in closed if l not in have],
        "validLaps": len(have),
        "mode": LAP_PERSIST,
        "failed": st.get("failed", 0),
        "success": st.get("success", 0),
        "idempotent": st.get("idempotent", 0),
        "flashbacks": st.get("invalidated", 0),
        "lastCommitAt": st.get("lastCommitAt"),
        "lastError": st.get("lastError"),
    }
    return out


def pipeline_status():
    q = _PARSE_Q[0]
    lat = _latency_stats()
    return {
        "parseQueued": (q.qsize() if q is not None else None),
        "rawQueued": _RAW_Q.qsize(),
        "parseQueuedMax": (q.maxsize if q is not None else None),
        "rawQueuedMax": _RAW_Q.maxsize,
        "parseDropped": STATE.get("parseDropped", 0),
        "rawDropped": _RAW_DROPS[0],
        "packetErrors": STATE.get("packetErrors", 0),
        "analysisErrors": STATE.get("lapctxErrors", 0),
        "persistenceErrors": (STATE.get("garage") or {}).get("failed", 0),
        "parseLatencyMs": lat,
        "parseLatencyP95Ms": lat.get("p95"),
    }


def _copy_state_locked():
    """持锁调用：复制 STATE 到可序列化的 dict（含当前快照版本/回退代数）。"""
    s = dict(STATE)
    s["scope"] = dict(STATE["scope"])
    s["raw"] = dict(STATE["raw"])
    s["counters"] = dict(STATE["counters"])
    s["sizeMismatch"] = dict(STATE["sizeMismatch"])
    s["lostFrames"] = dict(STATE["lostFrames"])   # 不浅拷贝会和收包线程抢同一个 dict
    s["rawDropped"] = _RAW_DROPS[0]               # 原始档丢包（P1-4 队列满时）
    s["rawQueued"] = _RAW_Q.qsize()               # 还积压多少包没写盘
    s["warnings"] = list(STATE["warnings"])
    s["spoken"] = list(STATE["spoken"])[-10:]
    s["voiceBroken"] = VOICE.broken
    s["snapshotId"] = _SNAP_SEQ[0]
    s["rewindEpoch"] = _REWIND_EPOCH[0]
    return s


def _finish_snapshot(s):
    """LOCK 之外的派生信息（对手、落库状态、电台队列等）。"""
    s["uptimeSec"] = round(time.time() - s["startedAt"], 1)
    # 全场每台车的胎（配方+年龄）：从包 11 推出来的，放这里 AI 情报和诊断窗口都能看
    s["rivals"] = rivals_snapshot()
    s["silentForSec"] = (round(time.time() - s["lastPacketAt"], 1)
                         if s["lastPacketAt"] else None)
    s["lapsRecorded"] = len(LOG.laps)
    # P0-1：新链路（字段台账 + 圈事件）的可观测面。旧 LOG 仍在跑，作为对照。
    s["lapctx"] = dict(STATE.get("lapctx") or {})
    s["lapctx"]["closedLaps"] = LAPCTX.closed_laps()
    s["lapctx"]["staleRecent"] = list(LAPCTX.stale_report)[-5:]
    s["lapctx"]["errors"] = STATE.get("lapctxErrors", 0)
    s["rivalsEst"] = rivals_estimate()
    s["ourTyres"] = dict(LIVE.get("ourTyres") or {})
    s["flags"] = {"yellowZones": sorted(_FLAG["yellow"]),
                  "redFlag": _FLAG["red_lap"] is not None,
                  "redAtLap": _FLAG["red_lap"]}
    # P0-3：落库对账（预期圈 vs 库内有效圈）+ 管线状态（队列/丢包/解析延迟）
    s["garage"] = garage_status()
    s["pipeline"] = pipeline_status()
    # 每场一个 UID：AI 会话 id 靠它区分场次，换场自动开新会话
    s["sessionUID"] = STATE.get("sessionUID")
    s["incidents"] = recent_incidents()
    # 电台队列里还憋着几句话（在等直道）。调试"为什么它不说话"看这个。
    try:
        s["radioPending"] = RADIO.pending() if RADIO is not None else 0
        s["radioAdviceDropped"] = RADIO.dropped_advice if RADIO is not None else 0
        s["rawDump"] = RAW.stats() if RAW is not None else {"enabled": False}
    except Exception:
        s["radioPending"] = 0
    return s


def snapshot():
    with LOCK:
        s = _copy_state_locked()
    return _finish_snapshot(s)


def briefing_snapshot():
    """同一次捕获里的 state + strategy（2026-12-29 修 A-01）。

    旧路径 /state 与 /strategy 各读一次 STATE/LIVE，AI 情报可能拼到两个时刻。
    这里在同一把 LOCK 下复制 LIVE 与 STATE，再基于同一份 LIVE 算策略，
    state、strategy 和返回的 snapshot 元数据共用同一个 snapshotId。
    """
    with LOCK:
        st = _build_analysis_locked()
        s = _copy_state_locked()
        s["snapshotId"] = st["snapshot"]["id"]
        s["rewindEpoch"] = st["snapshot"]["rewindEpoch"]
        s["snapshot"] = st["snapshot"]
    s = _finish_snapshot(s)
    strat = LOG.strategy(st)
    strat["snapshot"] = st["snapshot"]
    return {"snapshot": st["snapshot"], "state": s, "strategy": strat}


DASHBOARD = """<!DOCTYPE html>
<html lang="zh-CN"><meta charset="utf-8"><title>F1 25 遥测桥</title>
<style>
body{font:14px/1.65 system-ui,"Segoe UI",sans-serif;background:#F1EFE8;color:#2C2C2A;margin:0;padding:24px}
h1{font-size:15px;font-weight:500;margin:0 0 4px}
h2{font-size:13px;font-weight:500;color:#5F5E5A;margin:20px 0 6px}
.muted{color:#5F5E5A;font-size:12px}
pre{background:#fff;border:1px solid #D3D1C7;border-radius:8px;padding:12px;max-width:760px;
    white-space:pre-wrap;font:13px/1.7 ui-monospace,Consolas,monospace;margin:0}
table{border-collapse:collapse;width:100%;max-width:760px;background:#fff;border-radius:8px;overflow:hidden}
td,th{border-bottom:1px solid #D3D1C7;padding:6px 10px;text-align:left;font-size:13px}
th{background:#F1EFE8;font-weight:500;color:#5F5E5A}
.bad{color:#A32D2D}
</style>
<h1>F1 25 遥测桥</h1>
<div class="muted" id="meta">连接中…</div>
<h2>当前局面</h2>
<pre id="radio">-</pre>
<h2>收包统计</h2>
<table id="cnt"><tr><th>包</th><th>次数</th></tr></table>
<h2>提示 / 告警</h2>
<pre id="warn">-</pre>
<script>
async function tick(){
  try{
    const m = await (await fetch('/state',{cache:'no-store'})).json();
    document.getElementById('meta').textContent =
      '监听 ' + m.listen + ' → 转发 ' + (m.forwardTargets.join(', ')||'（无）') +
      '｜总包 ' + m.totalPackets + '｜已转发 ' + m.forwarded +
      '｜已记录 ' + m.lapsRecorded + ' 圈' +
      '｜最后收包 ' + (m.silentForSec===null?'从未':m.silentForSec+' 秒前') +
      '｜语音 ' + (m.voiceEnabled ? '开' : '关');
    document.getElementById('radio').textContent =
      await (await fetch('/radio',{cache:'no-store'})).text();
    const rows = Object.keys(m.counters).sort((a,b)=>a-b).map(k=>{
      const sc = m.scope[k]||{}, bad = m.sizeMismatch[k];
      // sc 可能是空的：坏包一律不写 scope（P0-1），所以这个包从没成功解析过时
      // packetName 就不存在，不能直接拼出 "6 undefined"
      return '<tr><td>'+k+' '+(sc.packetName||'未解析')+'</td><td'+(bad?' class="bad"':'')+'>'
        + m.counters[k] + ' 次' + (sc.expectedBytes? '（应为 '+sc.expectedBytes+' 字节）':'')
        + (bad? ' 长度不符 '+bad+' 次':'') + '</td></tr>';
    }).join('');
    document.getElementById('cnt').innerHTML =
      '<tr><th>包</th><th>次数</th></tr>' + (rows||'<tr><td>-</td><td>0</td></tr>');
    document.getElementById('warn').textContent = m.warnings.length ? m.warnings.join('\\n') : '无';
  }catch(e){
    document.getElementById('meta').textContent = '连不上本机 8765 端口的桥接服务';
  }
}
tick(); setInterval(tick, 1000);
</script>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body, ctype):
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        p = self.path.split("?")[0]
        js = "application/json; charset=utf-8"
        try:
            if p == "/":
                return self._send(DASHBOARD, "text/html; charset=utf-8")
            if p == "/state":
                return self._send(json.dumps(snapshot(), ensure_ascii=False, indent=2), js)
            if p == "/briefing_snapshot":
                return self._send(json.dumps(briefing_snapshot(), ensure_ascii=False, indent=2), js)
            if p == "/raw":
                with LOCK:
                    raw = dict(STATE["raw"])
                return self._send(json.dumps(raw, ensure_ascii=False, indent=2), js)
            if p == "/laps":
                uid = STATE.get("sessionUID")
                rows = []
                if GARAGE is not None and uid is not None:
                    try:
                        rows = GARAGE.laps_for_uid(uid)
                    except Exception:
                        rows = []
                if rows:
                    return self._send(json.dumps(rows, ensure_ascii=False, indent=2), js)
                # 库不可用/本场还没落盘 → 退回内存，但标明数据不完整
                mem = []
                for l in LOG.laps:
                    d = dict(l)
                    d["source"] = "memory"
                    d["incomplete"] = True
                    mem.append(d)
                return self._send(json.dumps(mem, ensure_ascii=False, indent=2), js)
            if p.startswith("/laps/revisions"):
                uid = STATE.get("sessionUID")
                want = None
                if "lap=" in p:
                    try:
                        want = int(p.split("lap=")[1].split("&")[0])
                    except ValueError:
                        want = None
                rows = []
                if GARAGE is not None and uid is not None:
                    try:
                        rows = GARAGE.revisions_for_uid(uid, want)
                    except Exception:
                        rows = []
                return self._send(json.dumps(rows, ensure_ascii=False, indent=2), js)
            if p == "/strategy":
                d = LOG.strategy(current_for_analysis())
                with LOCK:
                    d["racePlan"] = STATE.get("racePlan")
                    d["racePlanLive"] = STATE.get("racePlanLive")
                    d["racePlanError"] = STATE.get("racePlanError") or ""
                return self._send(json.dumps(d, ensure_ascii=False, indent=2), js)
            if p == "/weather":
                with LOCK:
                    fc = (STATE["scope"].get("1") or {}).get("weatherForecast") or []
                if not fc:
                    return self._send("还没有天气预报数据（要收到场次包才有）", "text/plain; charset=utf-8")
                lines = ["未来天气（相对现在，逐条是游戏给的预报）", ""]
                for x in fc:
                    if x["inMin"] > 120:
                        break
                    mark = "  ← 有雨" if x["rainPercent"] >= 30 else ""
                    lines.append("  +%3d 分钟   %-4s   降雨 %3.0f%%   赛道 %s°C%s"
                                 % (x["inMin"], x["weather"], x["rainPercent"],
                                    x["trackTempC"], mark))
                return self._send("\n".join(lines), "text/plain; charset=utf-8")
            if p == "/radio":
                return self._send(LOG.radio(current_for_analysis()),
                                  "text/plain; charset=utf-8")
        except Exception as e:
            return self._send(json.dumps({"error": str(e)}, ensure_ascii=False), js)
        self.send_response(404)
        self.end_headers()


def run_http(port):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    srv.serve_forever()


# ---------------------------------------------------------------- dump 模式

def dump_loop(sock):
    seen = {}
    print("dump 模式：只统计，不转发、不开网页。进游戏并把车开出去…（Ctrl+C 结束）\n")
    last = 0.0
    while True:
        try:
            data, _ = sock.recvfrom(4096)
        except OSError as e:
            print("收包出错:", e)
            continue
        # 包 ID 在偏移 6：偏移 5 是 m_packetVersion（永远是 1）。
        # 2026-11-05 之前这里写成 data[5]，--dump 收 10 个包全显示成 Session，
        # 和 rawread.py 里 50 万条全算成 Session 是同一个错（改进表 P1-5）。
        pid = data[6] if len(data) > 6 else None
        seen[(pid, len(data))] = seen.get((pid, len(data)), 0) + 1
        if time.time() - last > 2.0:
            last = time.time()
            print("--- 见到的包（包ID, 实测字节, 官方字节, 次数）---")
            for (p, n), c in sorted(seen.items(),
                                    key=lambda kv: (kv[0][0] if kv[0][0] is not None else 99)):
                name = pk.PACKET_NAMES.get(p, "Unknown") if p is not None else "?"
                _fmt = (data[0] | (data[1] << 8)) if len(data) >= 2 else 2025
                exp = pk.KNOWN_SIZES_BY_FORMAT.get(_fmt, {}).get(p, "?")
                flag = "" if exp == n else "   <-- 与官方不符！"
                print("  id=%-2s len=%-5d exp=%-5s n=%-6d %s%s" % (p, n, exp, c, name, flag))


# ---------------------------------------------------------------- 主程序

def game_udp_settings():
    """读游戏自己的配置文件，看它现在把遥测发到哪个端口。

    游戏退出时会重写这个文件，所以以文件内容为准；如果游戏正开着，
    这个值可能是上次退出时留下的，最终要以游戏内设置为准。
    """
    import glob
    import re
    cands = []
    for base in (os.path.expanduser("~/Documents"),
                 os.path.expanduser("~/OneDrive/Documents"),
                 os.path.expanduser("~/OneDrive/文档")):
        cands += glob.glob(os.path.join(base, "My Games", "F1 25",
                                        "hardwaresettings", "hardware_settings_config.xml"))
    for p in sorted(set(cands)):
        try:
            txt = open(p, encoding="utf-8", errors="replace").read()
        except Exception:
            continue
        m = re.search(r"<udp[^>]*>", txt)
        if not m:
            continue
        tag = m.group(0)

        def g(k):
            mm = re.search(k + r'="([^"]*)"', tag)
            return mm.group(1) if mm else "?"

        return {"path": p, "enabled": g("enabled"), "ip": g("ip"),
                "port": g("port"), "rate": g("sendRate"), "format": g("format")}
    return None


def game_running():
    """F1 25 是不是开着。游戏退出时才把配置写盘，所以开着的时候文件里的值可能是旧的。"""
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq F1_25.exe", "/NH"],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=8,
                             creationflags=0x08000000 if os.name == "nt" else 0).stdout
        return "F1_25" in out
    except Exception:
        return False


def _msgbox(text, title="F1 遥测桥", flags=0x40):
    """后台模式没有控制台，出致命错误时弹个框，不然用户什么都看不到。"""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, flags)
    except Exception:
        pass


def run_tray(args):
    """把桥挂到系统托盘。阻塞在托盘的消息循环里，直到用户选「退出」。"""
    import tray as tray_mod

    icon = args.tray_icon or tray_mod.find_game_icon()
    t = tray_mod.TrayIcon("F1 遥测桥", icon, "F1 遥测桥 启动中…")
    t.menu = [(1, "打开遥测面板"), (2, "显示状态"), None, (9, "退出")]

    def status_loop():
        while True:
            time.sleep(2.0)
            try:
                with LOCK:
                    n = STATE["totalPackets"]
                    f = STATE["forwarded"]
                    laps = STATE["lapsRecorded"]
                t.set_tooltip("F1 遥测桥 ｜ 收包 %d ｜ 转发 %d ｜ 圈数 %d" % (n, f, laps))
            except Exception:
                pass

    threading.Thread(target=status_loop, daemon=True).start()

    def on_cmd(cmd):
        if cmd == 1:
            webbrowser.open("http://127.0.0.1:%d/" % args.http)
        elif cmd == 2:
            with LOCK:
                n, f = STATE["totalPackets"], STATE["forwarded"]
                laps = STATE["lapsRecorded"]
                nw = len(STATE.get("warnings") or [])
            t.notify("F1 遥测桥",
                     "收包 %d\n已转发 %d\n记录圈数 %d\n告警 %d" % (n, f, laps, nw))
        elif cmd == 9:
            t.quit()

    print("已缩到托盘，右键图标有菜单（打开面板 / 显示状态 / 退出）。")
    t.run(on_cmd, default_cmd=1)


def main():
    ap = argparse.ArgumentParser(description="F1 25 遥测桥：收包 → 转发给 MOZA → 解析/记录/算策略")
    ap.add_argument("--listen-ip", default="127.0.0.1")
    ap.add_argument("--listen", type=int, default=20777, help="监听端口（游戏要往这里发）")
    ap.add_argument("--forward", action="append", default=None,
                    help="转发目标 ip:port，可重复。默认 127.0.0.1:22027（本机 MOZA Pit House 的 F1 25 端口）")
    ap.add_argument("--no-forward", action="store_true")
    ap.add_argument("--broadcast", action="store_true",
                    help="广播模式：游戏 broadcast=true 时用。开 SO_REUSEADDR 让多个程序"
                         "（桥 + MOZA）共享同一端口各自收包，不再串联转发")
    ap.add_argument("--http", type=int, default=8765)
    ap.add_argument("--voice", action="store_true", help="开启语音播报（Windows 自带语音）")
    ap.add_argument("--no-radio-gate", action="store_true",
                    help="播报不挑时机（默认只在直道说，刹车区和弯里憋着）")
    ap.add_argument("--record", nargs="?", const="auto", default=None,
                    help="逐帧录制（默认存到 trace/ 下自动命名）。"
                         "录了才能分析锁死、出线、逐弯对比")
    ap.add_argument("--tray", action="store_true",
                    help="缩到系统托盘后台运行（没有黑窗口），右键有菜单")
    ap.add_argument("--tray-icon", default="", help="托盘图标用的 exe（默认自动找 F1 25）")
    ap.add_argument("--dump", action="store_true")
    ap.add_argument("--raw", default="raw",
                    help="把收到的原始 UDP 包全量存到这个目录（默认 raw/，约 1.2 GB/小时）")
    ap.add_argument("--no-raw", action="store_true",
                    help="不存原始包。正式比赛前用这个关掉，开发期保持默认开启")
    args = ap.parse_args()
    HTTP_PORT[0] = args.http

    if args.tray:
        # 后台模式没有控制台，把输出写进日志，出问题还能回看
        logdir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
        os.makedirs(logdir, exist_ok=True)
        logpath = os.path.join(logdir, "bridge_%s.log" % time.strftime("%Y%m%d_%H%M%S"))
        sys.stdout = sys.stderr = open(logpath, "w", encoding="utf-8", buffering=1)

    global RECORDER, GARAGE
    if args.record:
        rp = args.record
        if rp == "auto":
            rp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "trace",
                              "trace_%s.jsonl" % time.strftime("%Y%m%d_%H%M%S"))
        RECORDER = Recorder(rp)

        def _flush_loop():
            # 没包进来的时候也要定时落盘，否则最后几秒的数据会丢在缓冲里
            while True:
                time.sleep(1.0)
                try:
                    RECORDER.flush()
                except Exception:
                    pass

        threading.Thread(target=_flush_loop, daemon=True).start()

    # 允许被"安全车＋快到进站口"掐断，并清掉上次残留的掐断信号
    speech.clear_flag()
    speech.watch()
    speech.prewarm()      # 预热神经语音：不然一场的第一句话会退成机械音

    # 原始包存档（开发期默认开）。用户 2026-10-21："下一场正赛务必保存全部原始数据，
    # 直到开发完成。"—— 逐帧 trace 只存挑过的字段，包 10 的车损、包 3 的罚时
    # 收完就丢，之前想补记发现历史里一个字都没有。全量约 1.2 GB/小时。
    global RAW
    if not getattr(args, "no_raw", False):
        try:
            import rawdump
            _rawdir = getattr(args, "raw", "raw")
            if not os.path.isabs(_rawdir):
                _rawdir = os.path.join(os.path.dirname(os.path.abspath(__file__)), _rawdir)
            RAW = rawdump.RawDump(_rawdir)
            print("  原始包存档      %s（约 1.2 GB/小时，--no-raw 可关）" % _rawdir)

            # 原始档写盘线程（改进表 P1-4）：收包线程只入队，这里慢慢写。
            # 队列满了会丢包并记进 _RAW_DROPS —— 宁可少存几个包，
            # 也不能让磁盘速度反过来卡住收包。
            def _raw_writer():
                while True:
                    try:
                        item = _RAW_Q.get(timeout=0.5)
                    except queue.Empty:
                        if stop.is_set():
                            break          # 收尾：队列已经空了才退
                        continue
                    if item is None:
                        break
                    # 时间戳用入队时取的那个，别在这里重新取（会滞后）
                    _ts, _data = item
                    RAW.put(_data, _ts)     # put() 自己转 broken，不会抛

            _RAW_THREAD[0] = threading.Thread(target=_raw_writer, daemon=True,
                                              name="raw-writer")
            _RAW_THREAD[0].start()
        except Exception as e:
            RAW = None
            print("  ⚠ 原始包存档起不来：%s" % str(e)[:100])

    # 车库：每圈自动入库，按赛道归档，跨赛季可对比
    try:
        import garage as garage_mod
        GARAGE = garage_mod.Garage(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "garage.db"))
    except Exception as e:
        GARAGE = None
        print("  ⚠ 车库打不开，本次不保存历史：%s" % str(e)[:100])

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    # 故意不设 SO_REUSEADDR：端口被占用时直接报错，而不是悄悄抢别人的数据。
    # 🔴 2026-12-10（broadcast-mode 分支）：例外是「游戏 UDP 广播」模式 ——
    #    MOZA 和桥要同时绑 20777 各自收包，Windows 下必须先开 SO_REUSEADDR，
    #    否则第二个绑定直接失败。广播包分发给所有绑定者，两边都能收到；
    #    单播模式下共享会抢包，所以只由 --broadcast 显式打开。
    if getattr(args, "broadcast", False):
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            print("  广播模式        SO_REUSEADDR 已开（与 MOZA 共享监听端口）")
        except OSError as e:
            warn("设 SO_REUSEADDR 失败：%s" % e)
        # 🔴 2026-12-10：只开 SO_REUSEADDR 是不够的 —— 广播包（255.255.255.255）
        #    只会投递给绑在 0.0.0.0 的套接字，绑 127.0.0.1 的收不到任何一条。
        #    原来这里沿用 --listen-ip 默认值 127.0.0.1，等于白开。
        if args.listen_ip in ("127.0.0.1", "localhost"):
            args.listen_ip = "0.0.0.0"
            print("  广播模式        监听地址改成 0.0.0.0（否则收不到广播包）")
    # 🔴 2026-11-06（改进表 P1-4）：接收缓冲。Windows 默认约 64 KB，全包 260 KB/s
    #    只够 250 ms —— 主线程一卡（写盘、SQLite commit）内核就溢出丢包。
    #    实测 S28 那场丢了 0.36%（1800 / 501103 条），5 个每帧包同步丢，
    #    正是缓冲溢出的特征。4 MB ≈ 15 秒，够扛住任何一次磁盘抖动。
    #    Windows 会把值钳到实际可用上限，所以要读回来确认到底拿到了多少。
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        STATE["rcvbufBytes"] = sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
        print("  接收缓冲        %d KB（内核给的实际值）" % (STATE["rcvbufBytes"] // 1024))
    except OSError as e:
        STATE["rcvbufBytes"] = 0
        warn("设置接收缓冲失败（不影响收包，但更容易丢）：%s" % e)
    try:
        sock.bind((args.listen_ip, args.listen))
    except OSError as e:
        print("绑定 %s:%d 失败：%s" % (args.listen_ip, args.listen, e))
        print("这个端口已经有程序在听了。把游戏里的 UDP 端口改成别的，或先关掉占用它的软件。")
        if args.tray:
            _msgbox("端口 %d 已被占用，桥起不来。\n\n"
                    "很可能是桥已经开着了 —— 先看右下角有没有那个赛车图标。\n"
                    "已经开着就不用再双击了；要重开的话，先右键托盘图标选「退出」。\n\n"
                    "错误信息：%s" % (args.listen, e), flags=0x30)
        return 1

    if args.dump:
        try:
            dump_loop(sock)
        except KeyboardInterrupt:
            print("\n已停止。")
        return 0

    if args.no_forward:
        targets = []
    else:
        raw = args.forward if args.forward else ["127.0.0.1:22027"]
        targets = []
        for t in raw:
            ip, _, port = t.rpartition(":")
            targets.append((ip or "127.0.0.1", int(port)))

    global VOICE, RADIO
    VOICE = Voice(args.voice)
    if args.voice and not args.no_radio_gate:
        RADIO = radio.Radio(lambda t: VOICE.say(t), on_log=_radio_log)
        RADIO.start()

    STATE["listen"] = "%s:%d" % (args.listen_ip, args.listen)
    STATE["forwardTargets"] = ["%s:%d" % t for t in targets]
    STATE["voiceEnabled"] = bool(args.voice) and not VOICE.broken

    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    threading.Thread(target=run_http, args=(args.http,), daemon=True).start()
    if args.voice:
        threading.Thread(target=voice_loop, daemon=True).start()

    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    print("F1 25 遥测桥已启动")
    print("  监听游戏遥测    %s:%d" % (args.listen_ip, args.listen))
    print("  转发一份到      %s" % (", ".join(STATE["forwardTargets"]) or "（无）"))
    print("  当前局面        http://127.0.0.1:%d/radio" % args.http)
    print("  实时面板        http://127.0.0.1:%d/" % args.http)
    print("  语音播报        %s" % ("开" if args.voice else "关（加 --voice 开启）"))
    if args.voice:
        print("  播报时机        %s" % ("不挑（--no-radio-gate）" if args.no_radio_gate
                                        else "只在直道（刹车/弯里先憋着）"))
    print("  逐帧录制        %s" % (RECORDER.path if RECORDER else "关（加 --record 开启）"))
    print("  车库            %s" % (GARAGE.path if GARAGE else "关（打不开，见上面的告警）"))

    gs = game_udp_settings()
    print()
    if gs is None:
        print("  游戏配置        没找到 F1 25 的 hardware_settings_config.xml")
    elif gs["port"] == str(args.listen):
        print("  游戏配置        ✓ 已指向本桥（端口 %s，格式 %s，频率 %s）"
              % (gs["port"], gs["format"], gs["rate"]))
    elif gs["port"] == "22028":
        # 🔴 2026-12-10：MOZA 前置是当前接法。游戏发 22028 给 MOZA，MOZA 再转发到本桥的
        #    20777 —— 这时候"端口不一样"是正常的，别报成错误，否则每次启动都像坏了。
        print("  游戏配置        ✓ MOZA 前置：游戏 → 22028(MOZA) → 转发 %s → 本桥"
              % args.listen)
        print("                  前提：Pit House 里「UDP 转发端口」= %s（本桥监听口）" % args.listen)
    elif game_running():
        print("  游戏配置        ⚠ 文件里写着端口 %s，本桥在听 %s" % (gs["port"], args.listen))
        print("                  但游戏正开着 —— 这份文件是上次退出时写的，可能还没更新。")
        print("                  以游戏内「遥测设置 → UDP 端口」为准，进赛道后看下面的收包数。")
    else:
        print("  游戏配置        ✗ 游戏现在发往端口 %s，本桥在听 %s —— 会收不到数据"
              % (gs["port"], args.listen))
        print("                  去游戏里改：设置 → 遥测设置 → UDP 端口改成 %d" % args.listen)

    print("\n游戏里：遥测设置 → UDP 遥测开、IP 127.0.0.1、端口改成 %d、频率 60Hz、格式 2025" % args.listen)
    print("按 Ctrl+C 结束。\n")

    stop = threading.Event()

    # 解析队列（2026-12-10）：收包线程只做"转发 + 入队"，解析交给独立线程。
    # 用户要求："解析可以慢，关键先保证数据链路畅通无阻。"
    # 队列满时丢解析（记数），转发一条不丢 —— 以前解析和转发同线程，
    # 解析慢会拖住下一轮 recvfrom，60 Hz 下积压成丢包。
    PARSE_Q = queue.Queue(maxsize=20000)
    _PARSE_Q[0] = PARSE_Q   # 20000 包 ≈ 22 MB，约 60 秒积压

    def parse_loop():
        while not stop.is_set():
            try:
                item = PARSE_Q.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                break
            t_enq, data = item
            try:
                on_packet(data)
            except Exception as e:
                with LOCK:
                    STATE["packetErrors"] = STATE.get("packetErrors", 0) + 1
                    nerr = STATE["packetErrors"]
                if nerr <= 5:
                    warn("处理包出错（已跳过，继续收）：%s" % str(e)[:120])
            _record_latency((time.time() - t_enq) * 1000.0)
            # 🔴 2026-12-10：主动让出 GIL。解析线程和收包线程共享同一把 GIL，
            #    连续解析会让收包线程拿不到 CPU，实测造成 184 次 0.05–1.2 秒的断流
            #    （广播模式下收到 60 Hz，但平均只有 15.5 Hz）。每次让 0.5 ms，
            #    对解析毫无影响（它本来就"可以慢"），但收包能立刻回来。
            time.sleep(0.0005)

    def recv_loop():
        while not stop.is_set():
            try:
                data, _ = sock.recvfrom(4096)
            except OSError:
                break
            for t in targets:
                try:
                    tx.sendto(data, t)
                    with LOCK:
                        STATE["forwarded"] += 1
                except OSError as e:
                    warn("转发到 %s:%d 失败: %s" % (t[0], t[1], e))
            # 解析入队即返回，不阻塞下一轮收包；队列满了丢解析保转发
            try:
                PARSE_Q.put_nowait((time.time(), data))
            except queue.Full:
                with LOCK:
                    STATE["parseDropped"] = STATE.get("parseDropped", 0) + 1

    def cleanup():
        stop.set()
        try:
            sock.close()
        except Exception:
            pass
        if RECORDER:
            RECORDER.close()
        # 等原始档写线程把队列里剩下的包写完再关文件（P1-4）。
        # 队列上限 5000 包 ≈ 5.5 MB，写盘几百毫秒就清完，3 秒是保险值。
        if _RAW_THREAD[0] is not None:
            try:
                _RAW_THREAD[0].join(timeout=3.0)
            except Exception:
                pass
        # 🔴 2026-11-05（改进表 P0-3 / P0-4）：这两个以前都没关。
        #    RAW 有 1 MB 缓冲，不关就丢最后约 4 秒的原始包（237 包/秒 × 1.1 KB，日志无提示）；
        #    GARAGE 不关则 WAL 永不 checkpoint，那时备份那个 .db 等于拿到一份缺最近数据的库。
        #    注意这只有在 Ctrl+C / 托盘退出时才跑得到；taskkill /F 走不到这里，
        #    强杀那条路靠 garage 里的 wal_autocheckpoint=64 兜底。
        if RAW:
            try:
                RAW.close()
            except Exception:
                pass
        if GARAGE:
            try:
                GARAGE.close()
            except Exception:
                pass
        try:
            tx.close()
        except Exception:
            pass

    if args.tray:
        threading.Thread(target=parse_loop, daemon=True).start()
        threading.Thread(target=recv_loop, daemon=True).start()
        try:
            run_tray(args)
        except Exception:
            traceback.print_exc()
            _msgbox("桥在后台启动失败。\n\n详细原因写在：\n%s\n\n"
                    "（logs 文件夹里最新的那个 bridge_*.log）"
                    % os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs"),
                    flags=0x10)
            return 1
        finally:
            cleanup()
            print("\n已从托盘退出。")
        return 0

    try:
        threading.Thread(target=parse_loop, daemon=True).start()
        recv_loop()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        cleanup()
    return 0


def _hold_window():
    """双击启动时，出错或正常结束都把窗口留住，别一闪就没了。
    从 .cmd 启动器进来时会设 F1_LAUNCHED，那种情况下由启动器自己 pause，这里就不重复问。"""
    if os.environ.get("F1_LAUNCHED"):
        return
    try:
        if sys.stdin and sys.stdin.isatty() and sys.stdout and sys.stdout.isatty():
            input("\n按回车关闭窗口…")
    except Exception:
        pass


def _run():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", line_buffering=True)
        except Exception:
            pass
    try:
        code = main()
    except KeyboardInterrupt:
        print("\n已中断。")
        code = 0
    except Exception:
        print("\n[出错] 程序异常退出，下面是具体原因：\n")
        traceback.print_exc()
        code = 1
    _hold_window()
    return code


if __name__ == "__main__":
    sys.exit(_run())
