# -*- coding: utf-8 -*-
"""喇叭的唯一出口：所有 TTS 都从这里走，所以能被"掐断"。

为什么需要能掐断：
    安全车出来、而你还有几百米就到进站口 —— 这时候你需要的不是"等这句话说完"，
    而是立刻听到"进站"。所以必须能把正在念的那句打断。

怎么做到跨进程：
    桥和语音助手是两个进程，各自念各自的。要打断对方，靠一个文件信号：
        run/cut.flag 一出现 → 正在念的那个立刻杀掉自己的语音进程，并删掉信号文件。

    同一进程内直接 kill 子进程；跨进程靠这个 flag。两边都调 watch() 起监听线程。
"""

import os
import subprocess
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
RUNDIR = os.path.join(HERE, "run")
CUT_FLAG = os.path.join(RUNDIR, "cut.flag")

_current = None          # 正在念的 Popen
_native = [False]        # 本进程正在用 winsound 播 WAV
_lock = threading.Lock()
_watching = False
_last_flag_mtime = [None]

# 系统语音（SAPI5）的退路。以前 voice.py 和 bridge.py 各抄了一份，现在统一放这里。
#
# 为什么不直接 $s.Speak() 而是先写文件：
#   本机唯一的中文 SAPI 语音是 **Microsoft Huihui Desktop**，又闷又机械，
#   而且默认电平低、听不清。先 SetOutputToWaveFile 落成 WAV，再用
#   tts_edge.normalize_wav() 把响度提到车里能听见的水平，最后 winsound 播 ——
#   顺便还能被 cut() 立刻掐断（$s.Speak 是阻塞的，杀不掉半句）。
#
# 语速也从 Rate=1（快而机械）改成 0（正常），清晰度更好。
SAPI_PS = (
    "[Console]::InputEncoding=[System.Text.Encoding]::UTF8;"
    "Add-Type -AssemblyName System.Speech;"
    "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
    "$zh=$s.GetInstalledVoices()|Where-Object{$_.VoiceInfo.Culture.Name -like 'zh*'}|Select-Object -First 1;"
    "if($zh){$s.SelectVoice($zh.VoiceInfo.Name)};"
    "$s.Volume=100;"
    "$s.Rate=0;"
    "$s.SetOutputToWaveFile('%s');"
    "$s.Speak([Console]::In.ReadToEnd());"
    "$s.Dispose()"
)

# 🔴 必须无窗口启动：powershell 默认会开一个控制台窗口，
# 那个窗口一出来就抢焦点 —— 全屏独占的游戏会直接被弹回桌面。
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def speak(script, text, timeout=60):
    """跑一次系统语音，跑完返回 (returncode, stdout, stderr)。可以被 cut() 打断。"""
    global _current
    proc = subprocess.Popen(
        ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
         "-Command", script],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        creationflags=NO_WINDOW)
    with _lock:
        _current = proc
    try:
        try:
            out, err = proc.communicate(input=text, timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
        return proc.returncode, out, err
    finally:
        with _lock:
            if _current is proc:
                _current = None


def cut():
    """掐掉当前这句（本进程内）。返回是否真的掐了。"""
    stopped = False
    if _native[0]:
        try:
            import winsound
            winsound.PlaySound(None, 0)     # 让阻塞中的播放立刻返回
            stopped = True
        except Exception:
            pass
    with _lock:
        proc = _current
    if proc:
        try:
            proc.kill()
            stopped = True
        except Exception:
            pass
    return stopped


def play_wav(path):
    """用系统 API 直接播 WAV：不起进程、不占内存、可以被 cut() 打断。

    播之前把游戏那一路压到 4 成（duck.game_ducked），播完 / 被掐断 / 抛错都恢复。
    只在真出声这一刻压，合成等待、缓存未命中那些时间不压 —— 不然游戏白小声几秒。
    """
    import winsound
    import duck
    _native[0] = True
    try:
        with duck.game_ducked():
            winsound.PlaySound(path, winsound.SND_FILENAME)   # 同步，播完才返回
    finally:
        _native[0] = False


SPOKEN_LOG = os.path.join(RUNDIR, "spoken.txt")
# 最多等神经语音这么久。实测：预热后稳态 1–2.5 秒；冷启动 5 秒以上。
#   环境变量 F1_TTS_DEADLINE 可调。
SYNTH_DEADLINE = max(0.0, float(os.getenv("F1_TTS_DEADLINE", "8.0")))

# 合成不出来时要不要用本机的微软「慧慧」顶替？
#
# 用户 2026-10-28 先要求"只有一把嗓子"，随后改成：**兜底保留，但阈值放宽**
#   —— 因为完全不兜底的话，断一次网就整场哑掉，他宁可偶有一句声音不对，也不要听不到。
# 所以现在是：**等 8 秒**还合成不出来，才退系统语音。
#   稳态合成 1–2.5 秒，8 秒的余量足够扛住网络抖动/微软那边限流；
#   真到了要退的那一刻，说明确实合成不出来了 —— 那时"声音不一样"总比"没声音"好。
# 想彻底不要第二个声音：设 F1_TTS_FALLBACK=silent。
ALLOW_SAPI = os.getenv("F1_TTS_FALLBACK", "sapi").strip().lower() in (
    "sapi", "on", "1", "true", "yes")


def _log_spoken(text):
    """说过的话留一份文本。

    用户 2026-10-25："他到底说了啥呀？"—— 车里听不清、又分不清是播报还是回答，
    事后总要有个地方能核对。run/spoken.txt 每行一条，带时间。

    格式（2026-11-07 起改成三段）：
        <epoch 秒，两位小数>  <HH:MM:SS>  <文本>

    为什么要加 epoch：原来只有 HH:MM:SS，既没有日期也没有小数，
    而桥那边的播报留痕（logs/broadcast.jsonl）记的是 epoch 秒。
    两边对不上账，就永远算不出"这句话从算出来到念出来隔了几秒"。
    可这个滞后必须能算 —— 电台队列普通消息最多等 10 秒，两句之间还要空 6 秒，
    一条排在队尾的圈速点评可能半分钟后才出声，那时车已经跑出半圈了。
    配对逻辑在 broadcast_audit.py。

    兼容：旧行是两段，listen.py 的 is_self_echo() 两种都认（见那里的解析）。
    """
    try:
        os.makedirs(RUNDIR, exist_ok=True)
        with open(SPOKEN_LOG, "a", encoding="utf-8") as f:
            f.write("%.2f  %s  %s\n"
                    % (time.time(), time.strftime("%H:%M:%S"), text))
    except OSError:
        pass


def _synth_with_deadline(text, deadline=SYNTH_DEADLINE):
    """合成一句，最多等 deadline 秒。超时不杀线程 —— 它合成完会进缓存，下次白捡。"""
    try:
        import tts_edge
    except Exception:
        return None
    box = {}

    def work():
        try:
            box["wav"] = tts_edge.build(text)
        except Exception:
            box["wav"] = None

    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(deadline)
    return box.get("wav")


def sapi_say(text, timeout=30):
    """系统语音退路：先落 WAV，把响度提上来，再播（顺便可被 cut() 掐断）。"""
    tmp = os.path.join(RUNDIR, "sapi_%d.wav" % os.getpid())
    try:
        os.makedirs(RUNDIR, exist_ok=True)
    except OSError:
        pass
    script = SAPI_PS % tmp.replace("'", "''")
    rc, out, err = speak(script, text, timeout)
    if os.path.exists(tmp) and os.path.getsize(tmp) > 1024:
        try:
            import tts_edge
            tts_edge.normalize_wav(tmp)     # 和神经语音统一响度，不然一换声音就听不见
        except Exception:
            pass
        try:
            play_wav(tmp)
            rc = 0
        except Exception as e:
            err = str(e)
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    return rc, out, err


def say_text(text, timeout=30, wait_for_synth=True):
    """念一句话。返回跟 speak() 一样的 (returncode, out, err)。

    **默认一定先试神经语音。** 以前电台播报走的是"缓存没有就立刻用系统语音"，
    结果带数字的句子（"胎剩 14 圈，差 16 圈"）几乎从不重复，缓存永远命不中，
    他听到的 100% 是本机唯一的中文 SAPI —— Microsoft Huihui，机械、闷、还小声。
    2026-10-25 用户："很难听、没有感情、声音很小，我啥都听不见。"
    现在改成：先等合成（最多 3 秒，稳态 0.6–1.0 秒），合成不出来才退系统语音。
    """
    if not text:
        return 0, "", ""
    _log_spoken(text)
    try:
        import tts_edge
        hit = tts_edge.cached_wav(text)
        if hit:
            play_wav(hit)
            return 0, "", ""
    except Exception:
        pass
    if wait_for_synth:
        wav = _synth_with_deadline(text)
        if wav:
            play_wav(wav)
            return 0, "", ""
    if not ALLOW_SAPI:
        # 只有一把嗓子：合成不出来就不说，绝不换成「慧慧」把自己声音搞成两种。
        # 静音一句的代价，比"一会儿男声一会儿女声"小得多。
        print("[TTS] 等了 %.1f 秒没合成出来，按设置不顶替系统语音，跳过：%s"
              % (SYNTH_DEADLINE, text[:24]))
        return 0, "", "synth_failed_silent"
    return sapi_say(text, timeout)


def prewarm():
    """启动时预热一次神经语音。

    冷启动第一次合成要 4.8 秒（TLS 握手、证书、连接池全是从零开始），
    超过 SYNTH_DEADLINE 就会退成本机那个机械的 Huihui —— 而一场比赛的第一句
    恰恰是"发车"相关的那几句之一，不能踩这个坑。预热之后稳定在 0.6–1.1 秒。
    """
    def work():
        for t in ("准备。", "收到。"):
            try:
                import tts_edge
                tts_edge.build(t)
            except Exception:
                return
    threading.Thread(target=work, daemon=True).start()


def request_cut():
    """跨进程打断：本进程立刻停，同时写信号让对面也停。"""
    cut()
    try:
        os.makedirs(RUNDIR, exist_ok=True)
        with open(CUT_FLAG, "w", encoding="utf-8") as f:
            f.write("%.6f" % time.time())
    except OSError:
        pass


def watch(poll=0.12):
    """起后台线程盯 cut.flag。

    注意：**不删文件**。两个进程各自记"我看到的最新时间戳"，
    谁在说话谁掐自己——如果第一个看到的人把文件删了，另一个就永远不知道。
    """
    global _watching
    if _watching:
        return
    _watching = True
    try:
        # 上次进程被硬杀在"说话中"会把游戏留在压低状态，启动先还回去
        import duck
        duck.recover()
    except Exception:
        pass
    try:
        _last_flag_mtime[0] = os.path.getmtime(CUT_FLAG)
    except OSError:
        _last_flag_mtime[0] = None

    def loop():
        while True:
            time.sleep(poll)
            try:
                mt = os.path.getmtime(CUT_FLAG)
            except OSError:
                continue
            if mt != _last_flag_mtime[0]:
                _last_flag_mtime[0] = mt
                cut()

    threading.Thread(target=loop, daemon=True).start()


def clear_flag():
    """程序启动时清掉上次残留的信号，免得第一句话被误掐。"""
    try:
        os.remove(CUT_FLAG)
    except OSError:
        pass
