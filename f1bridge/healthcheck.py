#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""启动自检：三条链到底通没通。

为什么要它：
    以前是"开到赛道上才发现麦克风没插""问一句没人应才知道 AI 网关挂了"。
    这个脚本在控制台每次打开（自动启动三个服务之后）跑一遍，把结果打进行日志。

检查的五项：
    1 遥测桥       端口 + /state 能否取到
    2 语音进程     run/voice.pid 里的进程还活着吗
    3 麦克风       .venv 里的 sounddevice 能不能列出输入设备
    4 识别引擎     合成一句话再用识别引擎读回来（只验"机制通"，不验真人对合成音的准确率）
    5 说话键       ptt.txt 有没有配 + 方向盘能不能读到
    6 AI 调用      真发一次最小请求，看多久回来

注意：4 和 3 必须用 .venv 的解释器（识别依赖装在那儿），所以这里是起子进程做的。
      真实按键只有你按下才验证得了，这项只能证明"设备读得到"。

单独跑：
    python healthcheck.py            # 全查
    python healthcheck.py --no-ai    # 不花 token（跳过第 6 项）
"""

import json
import os
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sup  # noqa: E402

VENV_PY = os.path.join(HERE, ".venv", "Scripts", "python.exe")
PTT = os.path.join(HERE, "ptt.txt")
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

MIC_CODE = (
    "import sounddevice as sd;"
    "d=sd.query_devices();"
    "ins=[(i,x['name']) for i,x in enumerate(d) if x['max_input_channels']>0];"
    "di=sd.default.device[0];"
    "nm=next((n for i,n in ins if i==di), ins[0][1] if ins else '');"
    "print(nm+'|'+str(len(ins)))"
)


def _get_json(url, timeout=4):
    try:
        with _OPENER.open(url, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def _run(cmd, timeout):
    """跑一个子进程，返回 (是否成功, 输出文字, 耗时)"""
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=HERE, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "%d 秒没反应" % timeout, time.time() - t0
    except Exception as e:
        return False, str(e)[:80], time.time() - t0
    out = (p.stdout or b"").decode("utf-8", "replace") + \
          (p.stderr or b"").decode("utf-8", "replace")
    return p.returncode == 0, out, time.time() - t0


# ---------------------------------------------------------------- 各项检查

def check_bridge():
    """三态：True 通 / False 坏了 / None 桥活着但游戏没在发数据。

    第三种不算故障 —— 程序刚启动、游戏还没开的时候就是这状态，
    报成"不通"会让人以为桥坏了。
    """
    if not sup.port_open(sup.BR_PORT):
        return False, "遥测桥没在跑（端口 %d）" % sup.BR_PORT
    st = _get_json("http://127.0.0.1:%d/state" % sup.BR_PORT)
    if not st:
        return False, "端口开着但 /state 没响应"
    total = st.get("totalPackets") or 0
    silent = st.get("silentForSec")
    if total == 0:
        return None, "桥在跑，还没收到任何包（游戏还没开？）"
    if silent is not None and silent > 60:
        return None, "桥在跑，但 %d 秒没收到数据（游戏关了或还在菜单）" % int(silent)
    return True, "在跑，已收 %s 个包，最后收包 %s 秒前" % (
        total, "?" if silent is None else silent)


def check_voice():
    try:
        pid = int(open(sup.VOICE_PID, encoding="utf-8").read().strip())
    except Exception:
        return False, "没有 run/voice.pid（语音没启动过）"
    if sup.pid_alive(pid):
        return True, "进程 PID %d 还活着" % pid
    return False, "进程 %d 已经不在了" % pid


def check_mic():
    if not os.path.exists(VENV_PY):
        return None, "没有 .venv，跳过（语音会用旧引擎）"
    ok, out, dt = _run([VENV_PY, "-c", MIC_CODE], 25)
    if not ok:
        tail = (out.strip().splitlines() or ["没有输出"])[-1][:70]
        return False, "读不到麦克风：%s" % tail
    line = ((out.strip().splitlines() or [""]))[-1]
    name = line.rpartition("|")[0].strip()
    if not name:
        return False, "系统里没有输入设备"
    return True, "默认输入「%s」" % name

def check_asr():
    if not os.path.exists(VENV_PY):
        return None, "没有 .venv，跳过"
    ok, out, dt = _run([VENV_PY, os.path.join(HERE, "voice.py"),
                        "--loopback", "自检语音识别", "--quiet"], 90)
    if not ok:
        return False, "回环跑不起来：%s" % out.strip().splitlines()[-1][:70]
    heard = ""
    for line in out.splitlines():
        if "自由听写" in line and ":" in line:
            heard = line.split(":", 1)[1].strip()
    if not heard:
        return False, "识别引擎没吐出结果"
    return True, "%.1f 秒，回环听成「%s」" % (dt, heard)


def check_button():
    try:
        n = int(open(PTT, encoding="utf-8").read().strip())
    except Exception:
        return None, "没配说话键（双击 pick-button.cmd 可以配）—— 不影响开赛，先用唤醒词"
    try:
        import wheel
        devs = wheel.devices()
    except Exception as e:
        return False, "读方向盘出错：%s" % str(e)[:60]
    if not devs:
        # 方向盘没连不是系统故障，是外部设备没开。按"跳过"处理，不算自检失败，
        # 否则每次没开 Pit House 都会报一项红的，反而让人以为整套东西坏了。
        return None, "配了 %d 号键，但方向盘没连（Pit House 没开）—— 不影响开赛，先用唤醒词" % n
    mask = wheel.buttons(0)
    if mask is None:
        return False, "方向盘在，但按键读不出来"
    return True, "%d 号键已配，设备「%s」（按一下才算真通）" % (n, devs[0])


def check_ai(timeout=45):
    if not sup.port_open(sup.GW_PORT):
        return False, "AI 网关没在跑（端口 %d）" % sup.GW_PORT
    hdr = {"X-CodeBuddy-Request": "1",
           "Authorization": "Bearer " + sup.GW_PASSWORD,
           "Content-Type": "application/json"}
    stamp = str(int(time.time() * 1000))
    body = {"id": "hc-" + stamp, "type": "message", "version": "1.0",
            "source": {"platform": "f1",
                       "sender": {"id": "driver", "name": "driver"},
                       "conversation": {"id": "hc-" + stamp, "type": "private"}},
            "payload": {"text": "只回两个字：收到"}}
    t0 = time.time()
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:%d/api/v1/runs" % sup.GW_PORT,
            data=json.dumps(body).encode("utf-8"), headers=hdr, method="POST")
        with _OPENER.open(req, timeout=timeout) as r:
            j = json.loads(r.read().decode("utf-8", "replace"))
        run_id = (j.get("data") or {}).get("runId")
        if not run_id:
            return False, "提交了但没拿到 runId"
        req2 = urllib.request.Request(
            "http://127.0.0.1:%d/api/v1/runs/%s/stream" % (sup.GW_PORT, run_id),
            headers={"X-CodeBuddy-Request": "1",
                     "Authorization": "Bearer " + sup.GW_PASSWORD})
        reply = ""
        with _OPENER.open(req2, timeout=timeout) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if not line.startswith("data:"):
                    continue
                try:
                    d = json.loads(line[5:].strip())
                except Exception:
                    continue
                c = d.get("content") or {}
                md = c.get("markdown") or c.get("text")
                if md:
                    reply = md
                if d.get("status") == "completed":
                    break
    except Exception as e:
        return False, "调用失败：%s" % str(e)[:80]
    dt = time.time() - t0
    if not reply.strip():
        return False, "%.1f 秒但没拿到回复内容" % dt
    return True, "%.1f 秒，回复「%s」" % (dt, reply.strip().replace("\n", " ")[:24])


# ---------------------------------------------------------------- 入口

ITEMS = [("遥测桥", check_bridge), ("语音进程", check_voice),
         ("麦克风", check_mic), ("识别引擎", check_asr),
         ("说话键", check_button), ("AI 调用", check_ai),
         ("数据落库", lambda: check_persistence())]


def check_persistence():
    """数据落库完整性：预期圈集合 vs 库内有效圈集合。

    为什么不能只看"库里有 0 行"：跑了 20 圈只写进去 3 圈，那种检查依然绿灯。
    所以这里做三件事：
      ① 拿 /state 的 garage 对账（expected / persisted / missing）；
      ② 看 persistenceErrors 与最后一笔 commit 时间；
      ③ 看管线积压和丢包（队列满会让圈事件丢掉）。
    """
    if not sup.port_open(sup.BR_PORT):
        return None, "桥没在跑，跳过"
    st = _get_json("http://127.0.0.1:%d/state" % sup.BR_PORT)
    if not st:
        return None, "/state 没响应，跳过"
    g = st.get("garage") or {}
    pl = st.get("pipeline") or {}
    if not g.get("available"):
        return None, "车库没打开（GARAGE 未初始化）"
    exp, per = g.get("expected") or 0, g.get("persisted") or 0
    missing = g.get("missing") or []
    failed = g.get("failed") or 0
    an = pl.get("analysisErrors") or 0
    drops = (pl.get("parseDropped") or 0) + (pl.get("rawDropped") or 0)
    q = pl.get("parseQueued")
    if exp == 0:
        if failed:
            return False, "还没跑完一圈，但已有 %d 次落库失败" % failed
        return None, "还没跑完一圈（等第一圈跨线）"
    if per < exp:
        return False, ("缺 %d 圈：应落 %d 圈、实落 %d 圈（缺 %s）"
                       % (exp - per, exp, per, missing[:8]))
    if failed:
        return False, "圈数对上了，但有 %d 次落库失败（看 /state.garage.lastError）" % failed
    extra = []
    if an:
        extra.append("解析异常 %d" % an)
    if drops:
        extra.append("丢包 %d" % drops)
    tail = ("｜" + "、".join(extra)) if extra else ""
    return True, "%d 圈全部落库（%d 有效）%s%s" % (
        per, g.get("validLaps") or per,
        "" if q is None else "｜队列 %d" % q, tail)


def voice_report(timeout=30):
    """语音口令触发的一次简报（会被念出来，所以必须短）。

    和完整自检的区别：**你已经说话、而且这句话被识别出来了**，麦克风和识别
    链路本身就是通了的证据，不用再跑 3 秒回环。所以只查四项：
    遥测桥 / 语音进程 / 说话键 / AI 调用。
    """
    items = [("游戏数据", check_bridge), ("语音", check_voice),
             ("说话键", check_button), ("AI", lambda: check_ai(timeout=timeout))]
    bad, good, wait, notes = [], [], [], {}
    for name, fn in items:
        try:
            ok, text = fn()
        except Exception as e:
            ok, text = False, "检查出错：%s" % str(e)[:60]
        notes[name] = text
        if ok is True:
            good.append(name)
        elif ok is False:
            bad.append(name)
        else:
            wait.append(name)      # 桥活着但游戏没开，不算故障
    if not bad and not wait:
        return "四项全通：游戏数据、语音、说话键、AI，都没问题。"
    parts = []
    if bad:
        parts.append("%s不通" % "、".join(bad))
    if wait:
        parts.append("%s还没上来" % "、".join(wait))
    if good:
        parts.append("%s正常" % "、".join(good))
    out = "，".join(parts) + "。"
    # 只给一条原因，念长了在车上听不完
    first = (bad + wait)[0]
    return out + "%s：%s。" % (first, notes[first])


def run(log=None, with_ai=True):
    """跑一遍自检。log 是回显函数（面板把它指向日志框）。返回 (通的项数, 总项数)。"""
    log = log or (lambda s: print(s))
    good = total = skipped = 0
    bad = []
    for name, fn in ITEMS:
        if name == "AI 调用" and not with_ai:
            log("[自检] %s · 已跳过（--no-ai）" % name)
            continue
        try:
            ok, text = fn()
        except Exception as e:
            ok, text = False, "检查本身出错：%s" % str(e)[:70]
        total += 1
        if ok:
            good += 1
            log("[自检] %s ✓ %s" % (name, text))
        elif ok is None:
            # 「跳过」不是失败：方向盘没连、游戏没开都属于外部条件没到位，
            # 把它们算进失败数会让"4/6"看起来像坏了，其实一条链都没断。
            skipped += 1
            log("[自检] %s · %s" % (name, text))
        else:
            bad.append(name)
            log("[自检] %s ✗ %s" % (name, text))
    skip_tail = "，%d 项跳过（外部条件没到位，不算失败）" % skipped if skipped else ""
    if bad:
        log("[自检] 完成 %d/%d 通；不通的：%s%s" % (good, total, "、".join(bad), skip_tail))
    else:
        log("[自检] 完成 %d/%d，三条链都通%s" % (good, total, skip_tail))
    return good, total


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    run(with_ai="--no-ai" not in sys.argv)
