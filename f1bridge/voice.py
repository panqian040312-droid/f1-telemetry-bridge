#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
F1 25 语音助手 —— 比赛中说一句，它念出回答

唤醒方式三选一（方向盘玩家看后两种）：
    --ptt-key      键盘全局热键（默认 f13）。适合手离键盘的场景。
    --ptt-xinput   直读手柄/方向盘上的按键（零安装，但要求设备被 Windows 认成 XInput）
    --always-listen 完全不用手：一直听着，听到唤醒词就开始处理
                    （例如说"工程师，油够吗"）

原理：
    唤醒 -> 系统自带语音识别听你说一句话 -> 匹配问题类型
    -> 从遥测桥（127.0.0.1:8765）取实时数据 -> 组织成一句话 -> 系统自带语音念出来

不需要装任何第三方库：语音识别和语音合成都走 Windows 自带的 System.Speech。
（所以中文识别需要系统装了中文语音识别包；用 --check 看装了没有。）

常用命令：
    python voice.py --check              先跑这个，看语音组件齐不齐
    python voice.py --check-xinput       看 Windows 能不能读到你的方向盘按键
    python voice.py --list-xinput        按方向盘上的键，看它报出哪个按钮（用来挑空闲键）
    python voice.py                      按热键说话（默认 f13）
    python voice.py --always-listen      不用手，说唤醒词就行
    python voice.py --ptt-xinput LB      用手柄的 LB 键唤醒
    python voice.py --ask "油够吗"        不录音，直接用文字问一次（验证答法）
    python voice.py --say "测试说话"      只念一句，验证喇叭

和桥的分工：本文件不带遥测，全部数据从 bridge.py 的 HTTP 接口取。
"""

import argparse
import atomicio
import ctypes
import ctypes.wintypes
import json
import os
import subprocess
import sys
import time
import traceback
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import speech as speechmod                     # noqa: E402  可被掐断的喇叭出口
# 注意：main() 里有个局部变量也叫 speech（WindowsSpeech 实例），
# 所以这里用 speechmod，避免同名把模块遮住。

BRIDGE = "http://127.0.0.1:8765"
HERE = os.path.dirname(os.path.abspath(__file__))
Q_FILE = os.path.join(HERE, "AI_question.json")
A_FILE = os.path.join(HERE, "AI_answer.txt")

# 固定命令表 —— 照 CrewChief 的做法：不做自由听写，只认这张单子。
# 识别引擎只要从这几十句里挑，准确率比自由听写高一个量级。
VOICE_PHRASES = [
    "油够不够", "燃油够吗", "要不要省油", "还剩多少油",
    "轮胎还能跑几圈", "轮胎怎么样", "要不要保胎", "磨损多少", "胎温多少",
    "上一圈多少", "圈速多少", "最快圈是多少",
    "我现在第几名", "前面差多少", "离领跑多远",
    "还剩几圈", "ERS还有多少电", "赛道温度多少", "天气怎么样",
    "安全车出了吗", "要不要进站", "一停能行吗", "现在什么情况",
]

# ---------------------------------------------------------------- Windows 热键

MOD = {"alt": 0x0001, "ctrl": 0x0002, "control": 0x0002, "shift": 0x0004, "win": 0x0008}
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

VK = {}
for i in range(1, 25):
    VK["f%d" % i] = 0x6F + i          # F1=0x70 ... F24=0x87
for c in "abcdefghijklmnopqrstuvwxyz":
    VK[c] = ord(c.upper())
for d in "0123456789":
    VK[d] = ord(d)
VK.update({"space": 0x20, "insert": 0x2D, "delete": 0x2E, "home": 0x24,
           "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
           "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
           "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD,
           "\\": 0xDC, ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF})


def parse_hotkey(s):
    mods = 0
    base = None
    for part in s.lower().replace(" ", "").split("+"):
        if part in MOD:
            mods |= MOD[part]
        elif part in VK:
            base = VK[part]
        else:
            raise ValueError("认不出的键：%s（可用 F1-F24、字母、数字、方向键等）" % part)
    if base is None:
        raise ValueError("热键里必须有一个非修饰键，例如 ctrl+alt+j")
    return mods | MOD_NOREPEAT, base


def hotkey_loop(mods, vk, callback):
    """注册全局热键并等它被按下。游戏全屏时也能收到（不碰游戏进程，反作弊无关）。"""
    user32 = ctypes.windll.user32
    if not user32.RegisterHotKey(None, 1, mods, vk):
        print("热键注册失败：可能被别的软件占了。换一个 --ptt-key。")
        return False
    print("热键已就绪。按它开始说话（Ctrl+C 退出）。")
    msg = ctypes.wintypes.MSG()
    try:
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == WM_HOTKEY:
                callback()
    finally:
        user32.UnregisterHotKey(None, 1)
    return True


# ---------------------------------------------------------------- 手柄 / 方向盘按键

XINPUT_BUTTONS = {
    "up": 0x0001, "down": 0x0002, "left": 0x0004, "right": 0x0008,
    "start": 0x0010, "back": 0x0020, "lthumb": 0x0040, "rthumb": 0x0080,
    "lb": 0x0100, "rb": 0x0200,
    "a": 0x1000, "b": 0x2000, "x": 0x4000, "y": 0x8000,
}


class _XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [("wButtons", ctypes.c_ushort),
                ("bLeftTrigger", ctypes.c_ubyte),
                ("bRightTrigger", ctypes.c_ubyte),
                ("sThumbLX", ctypes.c_short), ("sThumbLY", ctypes.c_short),
                ("sThumbRX", ctypes.c_short), ("sThumbRY", ctypes.c_short)]


class _XINPUT_STATE(ctypes.Structure):
    _fields_ = [("dwPacketNumber", ctypes.c_ulong), ("Gamepad", _XINPUT_GAMEPAD)]


class XInput:
    """只读手柄/方向盘的按键状态。读的是系统 API，不碰游戏进程。"""

    def __init__(self):
        self.dll = None
        self.name = None
        for n in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
            try:
                self.dll = ctypes.windll.LoadLibrary(n)
                self.name = n
                break
            except OSError:
                continue

    def state(self, idx):
        if not self.dll:
            return None
        st = _XINPUT_STATE()
        try:
            if self.dll.XInputGetState(idx, ctypes.byref(st)) != 0:
                return None
        except Exception:
            return None
        return st

    def connected(self):
        return [i for i in range(4) if self.state(i) is not None]

    @staticmethod
    def parse_button(s):
        k = s.strip().lower()
        if k in XINPUT_BUTTONS:
            return XINPUT_BUTTONS[k]
        try:
            return int(k, 0)
        except ValueError:
            raise ValueError("认不出的手柄按键：%s（可用 %s，或十六进制如 0x1000）"
                             % (s, " / ".join(XINPUT_BUTTONS)))


def xinput_loop(xi, bit, idx, callback):
    """轮询：按钮从松到按的瞬间触发一次。"""
    print("正在监听手柄按键。按一下试试。Ctrl+C 退出。\n")
    was = False
    while True:
        st = xi.state(idx)
        now = bool(st and (st.Gamepad.wButtons & bit))
        if now and not was:
            callback()
        was = now
        time.sleep(0.03)


def list_xinput(xi, seconds=25):
    conn = xi.connected()
    if not conn:
        print("Windows 读不到任何 XInput 设备。\n")
        print("这通常说明你的方向盘在 PC 模式下被认成 DirectInput 设备")
        print("（F1 25 用的正是 PC 模式），所以 XInput 这条路走不通。")
        print("\n改用这两条之一：")
        print("  1) python voice.py --always-listen    完全不用手，说唤醒词")
        print("  2) 用 JoyToKey / Steam Input 把方向盘按钮转成键盘键，再用 --ptt-key")
        return 1
    print("XInput 库：%s" % xi.name)
    print("检测到设备索引：%s" % conn)
    print("\n现在按方向盘上的按键。把游戏里没用到的那个记下来。%d 秒后结束。\n" % seconds)
    base = {}
    t0 = time.time()
    while time.time() - t0 < seconds:
        for i in conn:
            st = xi.state(i)
            if not st:
                continue
            b = st.Gamepad.wButtons
            new = b & ~base.get(i, 0)
            base[i] = b
            if new:
                names = [k for k, v in XINPUT_BUTTONS.items() if v & new]
                print("  索引 %d：按下 %-10s (0x%04X)"
                      % (i, " / ".join(names) or "未知", new))
        time.sleep(0.02)
    print("\n挑一个游戏里没绑定的键，例如：python voice.py --ptt-xinput LB")
    return 0


# ---------------------------------------------------------------- 语音引擎

class WindowsSpeech:
    """全部走 Windows 自带 System.Speech，零安装。"""

    TTS_PS = (
        # 关键：管道里传进来的是 UTF-8，PowerShell 默认按控制台代码页（中文系统是 GBK）解码，
        # 中文会变成乱码字符，念出来就是一堆怪音。InputEncoding 必须显式设成 UTF-8。
        "[Console]::InputEncoding=[System.Text.Encoding]::UTF8;"
        "Add-Type -AssemblyName System.Speech;"
        "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        # 必须显式选中中文声音：系统默认可能是英文声音（David/Zira），
        # 用英文声音念中文会变成一堆乱码音节。
        "$zh=$s.GetInstalledVoices()|Where-Object{$_.VoiceInfo.Culture.Name -like 'zh*'}|Select-Object -First 1;"
        "if($zh){$s.SelectVoice($zh.VoiceInfo.Name)};"
        "$s.Rate=1;"
        "$s.Speak([Console]::In.ReadToEnd())"
    )

    STT_PS = (
        "$ErrorActionPreference='Stop';"
        "Add-Type -AssemblyName System.Speech;"
        "$rec=$null;"
        "try{$rec=New-Object System.Speech.Recognition.SpeechRecognitionEngine([System.Globalization.CultureInfo]'zh-CN')}"
        "catch{try{$rec=New-Object System.Speech.Recognition.SpeechRecognitionEngine}"
        "catch{Write-Output '!NOENGINE';exit 0}};"
        "$rec.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar));"
        "$rec.SetInputToDefaultAudioDevice();"
        "$rec.InitialSilenceTimeout=[TimeSpan]::FromSeconds(6);"
        "$rec.BabbleTimeout=[TimeSpan]::FromSeconds(4);"
        "$r=$rec.Recognize();"
        "if($r){Write-Output $r.Text}else{Write-Output '!EMPTY'}"
    )

    CHECK_PS = (
        "Add-Type -AssemblyName System.Speech;"
        "Write-Output '--- 语音合成(TTS) 可用声音 ---';"
        "$syn=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        "$syn.GetInstalledVoices()|Where-Object{$_.Enabled}|ForEach-Object{Write-Output ('  '+$_.VoiceInfo.Name+'  ['+$_.VoiceInfo.Culture.Name+']')};"
        "Write-Output '--- 语音识别(STT) 可用引擎 ---';"
        "$r=[System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers();"
        "if($r.Count -eq 0){Write-Output '  (一个都没有)'}else{$r|ForEach-Object{Write-Output ('  '+$_.Culture.Name+'  '+$_.Id)}}"
    )

    # 常听模式：一直识别，直到某一句话里出现唤醒词，才把这句吐回给 Python。
    # 唤醒词通过 stdin 传（脚本本身保持纯 ASCII，避免编码问题）。
    WAKE_PS = (
        "$ErrorActionPreference='Stop';"
        "Add-Type -AssemblyName System.Speech;"
        "$wake=@((([Console]::In.ReadToEnd()) -split '[,;/\\s]+')|Where-Object{$_ -ne ''});"
        "$rec=$null;"
        "try{$rec=New-Object System.Speech.Recognition.SpeechRecognitionEngine([System.Globalization.CultureInfo]'zh-CN')}"
        "catch{try{$rec=New-Object System.Speech.Recognition.SpeechRecognitionEngine}"
        "catch{Write-Output '!NOENGINE';exit 0}};"
        "$rec.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar));"
        "$rec.SetInputToDefaultAudioDevice();"
        "$rec.InitialSilenceTimeout=[TimeSpan]::FromSeconds(20);"
        "$hit=$false;"
        "while(-not $hit){"
        "$r=$rec.Recognize();"
        "if($r){$t=$r.Text;"
        "if($wake.Count -eq 0){Write-Output $t;$hit=$true}"
        "else{foreach($w in $wake){if($t -like ('*'+$w+'*')){Write-Output $t;$hit=$true;break}}}}}"
    )

    def __init__(self):
        self.ok = None
        self.last_error = None

    def _run(self, script, stdin_text=None, timeout=60):
        """注意：-Command 脚本本身全是 ASCII，中文通过 stdin 传，避免编码问题。"""
        return subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                               "-Command", script],
                              input=stdin_text, text=True, encoding="utf-8",
                              errors="replace", capture_output=True, timeout=timeout)

    # 回环自检：把一句话合成成 WAV，再让识别引擎读这个 WAV。
    # 这样不用麦克风也能验证"识别引擎装好了、能用"。
    LOOPBACK_PS = (
        "[Console]::InputEncoding=[System.Text.Encoding]::UTF8;"
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
        "$ErrorActionPreference='Stop';"
        "Add-Type -AssemblyName System.Speech;"
        "$text=[Console]::In.ReadToEnd();"
        "$syn=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        "$zh=$syn.GetInstalledVoices()|Where-Object{$_.VoiceInfo.Culture.Name -like 'zh*'}|Select-Object -First 1;"
        "if($zh){$syn.SelectVoice($zh.VoiceInfo.Name)};"
        "$fmt=New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000,"
        "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,"
        "[System.Speech.AudioFormat.AudioChannel]::Mono);"
        "$syn.SetOutputToWaveFile($env:F1_WAV,$fmt);"
        "$syn.Speak($text);"
        "$syn.Dispose();"
        "Write-Output 'WAV_OK';"
        "$culture=[System.Globalization.CultureInfo]$env:F1_LANG;"
        "$a=New-Object System.Speech.Recognition.SpeechRecognitionEngine($culture);"
        "$a.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar));"
        "$a.SetInputToWaveFile($env:F1_WAV);"
        "$ra=$a.Recognize();"
        "if($ra){Write-Output ('DICT:'+$ra.Text)}else{Write-Output 'DICT:!EMPTY'};"
        "$a.Dispose();"
        "if(Test-Path $env:F1_GRAMMAR){"
        "$ph=[string[]](Get-Content -Encoding UTF8 $env:F1_GRAMMAR | Where-Object {$_ -ne ''});"
        "$b=New-Object System.Speech.Recognition.SpeechRecognitionEngine($culture);"
        "$ch=New-Object System.Speech.Recognition.Choices -ArgumentList (,$ph);"
        "$gb=New-Object System.Speech.Recognition.GrammarBuilder;"
        "$gb.Append($ch);"
        "$b.LoadGrammar((New-Object System.Speech.Recognition.Grammar($gb)));"
        "Write-Output ('GRAMCOUNT:'+$b.Grammars.Count);"
        "Write-Output ('PHRASECOUNT:'+$ph.Count);"
        "$b.SetInputToWaveFile($env:F1_WAV);"
        "$rb=$b.Recognize();"
        "if($rb){Write-Output ('GRAM:'+$rb.Text)}else{Write-Output 'GRAM:!EMPTY'};"
        "$b.Dispose()}"
        "else{Write-Output 'GRAM:(no phrase list)'}"
    )

    def loopback(self, text, lang="zh-CN", phrases=None):
        """合成 -> 识别，返回 (wav是否生成, 自由听写结果, 固定命令表结果)

        固定命令表这个做法照抄 CrewChief：它不用自由听写，只用一张命令清单，
        所以 Windows 识别引擎够用。这里做 A/B 对照。
        """
        wav = os.path.join(HERE, "_loopback.wav")
        gram = os.path.join(HERE, "_phrases.json")
        env = dict(os.environ)
        env["F1_WAV"] = wav
        env["F1_LANG"] = lang
        env["F1_GRAMMAR"] = gram
        if phrases:
            with open(gram, "w", encoding="utf-8") as f:
                f.write("\n".join(phrases))
        elif os.path.exists(gram):
            os.remove(gram)
        script = self.LOOPBACK_PS
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                                "-Command", script],
                               input=text, text=True, encoding="utf-8", errors="replace",
                               capture_output=True, timeout=180, env=env)
        except Exception as e:
            return False, "调用失败：%s" % str(e)[:200], None
        out = r.stdout or ""
        ok = "WAV_OK" in out
        d = g = None
        for line in out.splitlines():
            if line.startswith("DICT:"):
                d = line[5:]
            elif line.startswith("GRAM:"):
                g = line[5:]
            elif line.startswith("GRAMCOUNT:"):
                print("  诊断：命令表已加载条数 = " + line[10:])
            elif line.startswith("PHRASECOUNT:"):
                print("  诊断：候选短语总数 = " + line[12:])
        if r.returncode != 0 and not ok:
            return False, "出错：%s" % (r.stderr or "")[:300], None
        d = None if d == "!EMPTY" else d
        g = None if (g in ("!EMPTY", "(no phrase list)")) else g
        return ok, d, g

    def check(self):
        try:
            r = self._run(self.CHECK_PS, timeout=60)
        except Exception as e:
            print("调用 Windows 语音组件失败：%s" % str(e)[:300])
            print("（如果这是在受限环境里跑，属于预期；在你自己的终端里跑应该正常）")
            return False
        print(r.stdout or "(没有输出)")
        if r.stderr.strip():
            print("stderr:", r.stderr.strip()[:400])
        return r.returncode == 0

    def say(self, text):
        try:
            # 桥那边是另一个进程，也在用这个喇叭。抢锁排队，别叠着说。
            # 走 speech.say_text：优先神经语音（缓存命中就零延迟），
            # 失败自动退回系统 SAPI —— 而且它能被"安全车来了"掐断。
            from ttslock import speak_lock
            with speak_lock():
                rc, out, err = speechmod.say_text(text, timeout=60,
                                                  wait_for_synth=True)
            if rc is not None and rc < 0:
                return True                    # 被掐断，不算失败
            if rc != 0:
                self.last_error = (err or "").strip()[:200]
                return False
            return True
        except Exception as e:
            self.last_error = str(e)[:200]
            return False

    def listen(self):
        """听一句，返回文本；听不到返回 None。"""
        try:
            r = self._run(self.STT_PS, timeout=90)
        except Exception as e:
            self.last_error = str(e)[:200]
            return None
        out = (r.stdout or "").strip()
        if out == "!NOENGINE":
            self.last_error = "系统没装语音识别引擎，跑 --check 看看"
            return None
        if out == "!EMPTY" or not out:
            return None
        return out

    def listen_wake(self, wake_words, timeout=3600):
        """一直听，直到某句话里出现唤醒词，返回那句话。"""
        try:
            r = self._run(self.WAKE_PS, stdin_text=",".join(wake_words), timeout=timeout)
        except subprocess.TimeoutExpired:
            return None
        except Exception as e:
            self.last_error = str(e)[:200]
            return None
        out = (r.stdout or "").strip()
        if out == "!NOENGINE":
            self.last_error = "系统没装语音识别引擎，跑 --check 看看"
            return None
        return out or None


def strip_wake(text, wake_words):
    """把唤醒词从句子里去掉，剩下的才是真正的问题。"""
    for w in wake_words:
        if w and w in text:
            tail = text.split(w, 1)[1].strip(" ，,。.、！!？?")
            return tail
    return text


# ---------------------------------------------------------------- 读遥测

def get_json(path):
    try:
        with urllib.request.urlopen(BRIDGE + path, timeout=3) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def get_text(path):
    try:
        with urllib.request.urlopen(BRIDGE + path, timeout=3) as r:
            return r.read().decode("utf-8")
    except Exception:
        return None


def sec(ms):
    return None if ms is None else round(ms / 1000.0, 3)


# ---------------------------------------------------------------- 答题

def is_check_phrase(q):
    """是不是"做一次联通检查"的口令。

    中英文都要认。实测这类口令被识别错的几种写法：
      video check → "Do check." / "video check" / "vidio check"
      无线电检查   → "无限电检查" / "无线电捡查"
    所以按"关键词都在"来判断，不要求整句一致。这几个词在赛道上不会出现在
    别的问题里，宁可认错也不放过。
    """
    s = "".join(ch for ch in (q or "").lower()
                if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
    # "video" 的前半段最容易被吞：实测被听成 "We the old check." / "Do check."。
    # 注意上面已经把所有空格和标点都去掉了，所以匹配词也必须写成不带空格的形式
    # （第一版写了 "old check"，永远匹配不到）。
    if any(w in s for w in ("video", "vidio", "vedio", "docheck",
                            "oldcheck", "wetheold")):
        return True
    if any(w in s for w in ("无线电", "无限电", "无线点", "无县电",
                            "無線電", "無限電")):
        return True
    # 唤醒词模式下「无线电检查」会被 listen.find_wake 拆成 唤醒词「无线电」+ 问题「检查」，
    # 传到这里的只剩「检查」两个字，上面那些整词都匹配不到（2026-12-11 的日志里
    # 就这么答成了"还没跑完一整圈…"；2026-12-27 用户又说"无线电检查"没反应）。整句只有
    # 「检查」时按自检口令处理；"检查轮胎"这类更长的问题不受影响。
    if s in ("检查", "捡查", "檢查", "检査"):
        return True
    return any(w in s for w in ("自检", "自檢", "联通检查", "检查联通", "连接检查",
                                "链路检查", "检查一下联通", "查一下联通",
                                "视频检查", "視頻檢查"))


def build_answer(q):
    """返回 (回答文本, 是否答得了)。答不了就交给 AI。"""
    # 自检口令必须放最前面：桥断了、AI 挂了的时候才是最需要它的时候，
    # 后面那句"读不到遥测数据"会把它挡住。
    if is_check_phrase(q):
        try:
            import healthcheck
            return (healthcheck.voice_report(), True)
        except Exception as e:
            return ("自检模块起不来：%s" % str(e)[:60], True)

    st = get_json("/strategy")
    if not st or st.get("currentLap") is None:
        # 桥暂时连不上：别用本地规则把问题截胡（以前 return ... , True），
        # 交给 AI 至少能结合上下文解释；桥断了 AI 的工具也会明确说没数据。
        return (None, False)
    full = get_json("/state") or {}
    # 2026-12-28 删掉"没跑完一整圈就直接本地回死话"的早退：桥在比赛中间重启过
    # （23:05 那场），lapsRecorded 归零，导致"现在什么情况/胎能跑完吗"被一句
    # "还没跑完一整圈"或"读不到遥测数据"挡掉，AI 一次都没被叫到。
    # 下面每个分支自己都对缺数据有兜底（油/胎/圈速都会说"数据还不够"）。
    scope = full.get("scope") or {}
    # 包 7 = 车辆状态（燃油/ERS/轮胎配方），字段嵌在 carStatus 里
    status = (scope.get("7") or {}).get("carStatus") or {}
    sess = scope.get("1") or {}            # 包 1 = 场次，字段已平铺

    fuel = st.get("fuel", {})
    tyres = st.get("tyres", {})
    pace = st.get("pace", {})
    lap = st.get("currentLap")
    total = st.get("totalLaps")
    pos = st.get("position")

    ql = q.lower()
    def has(*words):
        return any(w.lower() in ql for w in words)

    # 弯道 / 赛段定位：本地只有圈上距离，没有按弯切分，这类问题交给 AI
    if has("弯", "哪一段", "哪段", "哪个点", "哪一点"):
        return (None, False)

    # 燃油
    if has("油", "省油", "燃油", "加油", "有够", "油够", "够用吗"):
        d = fuel.get("deltaKg")
        if d is None:
            return ("油耗数据还不够，再跑一两圈干净圈我才能算。", True)
        if d < -0.3:
            return ("燃油不够，跑完全程还差 %.1f 公斤，接下来每圈至少省 %.2f 公斤。"
                    % (-d, (-d) / max(st.get("lapsRemaining") or 1, 0.1)), True)
        if d < 2.0:
            return ("燃油刚好，只多 %.1f 公斤，别再浪费了。" % d, True)
        return ("燃油够，还剩 %.1f 公斤余量。箱里 %.1f 公斤，平均每圈 %.2f 公斤。"
                % (d, fuel.get("inTankKg") or 0, fuel.get("avgPerLapKg") or 0), True)

    # 锁死 / 打滑 / 压出赛道 —— 用最近 15 秒的实测事件回答，不猜。
    # 必须放在轮胎之前：说"轮胎锁死了"里也有"轮胎"，否则会被下面抢走。
    if has("锁死", "抱死", "锁了", "打滑", "滑出", "压草", "出线", "冲出", "冲出赛道"):
        # 事件列表挂在 /state 顶层（/strategy 里没有），这里必须读 full
        evs = full.get("incidents") or []
        if not evs:
            return ("刚才十五秒没测到锁死或打滑，轮速都正常。", True)
        last = evs[-1]
        names = {"lock": "锁死", "spin": "出弯打滑", "off": "压出赛道"}
        kind = names.get(last.get("kind"), "异常")
        where = ("在赛道 %d 米处" % last["dist"]) if last.get("dist") is not None else "刚才"
        head = "你%s了，%s轮，%s。" % (kind, last.get("wheel") or "某个", where)
        if last.get("kind") == "lock":
            head += "轮速只有车速的 %.0f%%。" % ((last.get("value") or 0) * 100)
            tip = "往里收一点刹车、早一点放，别一脚到底。"
        elif last.get("kind") == "spin":
            head += "后轮转速到了车速的 %.0f%%。" % ((last.get("value") or 0) * 100)
            tip = "出弯油门晚半拍，等车头摆正再给油。"
        else:
            tip = "入弯速度收一点，别贴着边跑。"
        n_lock = sum(1 for e in evs if e.get("kind") == "lock")
        n_spin = sum(1 for e in evs if e.get("kind") == "spin")
        if n_lock + n_spin >= 2:
            head += "十五秒内锁死 %d 次、打滑 %d 次。" % (n_lock, n_spin)
        return (head + tip, True)

    # ERS / 电量 —— 车手问的是"怎么分"，不是"还剩多少"。
    # 必须排在"策略"之前：否则"ERS 分配策略"里有"策略"，会被丢给 AI。
    if has("ers", "电量", "电池", "放电", "怎么分电", "分电"):
        import coach as coach_mod
        stt = {"carStatus": status, "session": sess,
               "lapData": (scope.get("2") or {}).get("lapData") or {},
               "gridLap": full.get("gridLap") or []}
        plan = coach_mod.ers_plan(stt, st)
        if plan:
            return (plan, True)
        return ("这一场游戏没给电量数据（不是 0 就是没读出来），等我把数值读出来再给你分配。", True)

    # 进站交通 —— "进去会不会被堵 / 会不会掉位置"
    if has("会不会被堵", "进站会不会", "掉位置", "会不会掉", "出来在谁后面"):
        import coach as coach_mod
        stt = {"carStatus": status, "session": sess, "gridLap": full.get("gridLap") or [],
               "lapData": (scope.get("2") or {}).get("lapData") or {},
               "rivalsEst": full.get("rivalsEst") or []}
        ans = coach_mod.pit_traffic(stt, st)
        if ans:
            return (ans, True)

    # 进攻 / 防守 —— 用户明确说过：问攻防时才讲 ERS 怎么用
    if has("进攻", "攻击", "防守", "守住", "怎么防", "防他", "能不能超"):
        import coach as coach_mod
        stt = {"carStatus": status, "session": sess,
               "lapData": (scope.get("2") or {}).get("lapData") or {},
               "gridLap": full.get("gridLap") or []}
        mode = "attack" if has("进攻", "攻击", "能不能超") else "defend"
        ans = coach_mod.battle_plan(stt, st, mode)
        if ans:
            return (ans, True)

    # 开放型策略问题 —— 本地只答得出"油够不够、胎够不够"，
    # 答不出"怎么超车、用什么胎、接下来怎么打"这种要权衡的判断。
    # 故意返回未处理，让它落到 AI（AI 手上有前车差距、降雨预报、退化速度、进站窗口）。
    # 必须排在"轮胎"之前：否则"用什么胎"里有"胎"，会被磨损规则抢走，答非所问。
    if (has("策略", "超车", "超过前面", "追上", "追前车", "打法", "用什么胎", "换什么胎",
            "怎么打", "该怎么跑", "有没有机会")
            # "前面那台用什么胎"是在问对手，不是问自己该选什么胎，
            # 下面那条能本地答，别推给 AI 多等三秒。
            and not (has("胎", "轮") and has("前车", "前面", "后车", "后面", "对手"))):
        return (None, False)

    # 对手的胎（"前面那台什么胎"）—— 数据来自包 11，每车一份历史包
    if has("胎", "轮") and has("前车", "前面", "后车", "后面", "对手", "他"):
        rv = st.get("rivals") or []
        my_pos = st.get("position")
        if rv and my_pos:
            ahead = next((r for r in rv if r.get("position") == my_pos - 1), None)
            behind = next((r for r in rv if r.get("position") == my_pos + 1), None)
            bits = []
            for tag, r in (("前面", ahead), ("后面", behind)):
                if r and r.get("compound"):
                    bits.append("%s %s 用 %s，跑了 %s 圈，%d 次停站"
                                % (tag, r.get("name"), r.get("compound"),
                                   r.get("ageLaps"), r.get("stops") or 0))
            if bits:
                return ("；".join(bits) + "。", True)
        return ("还没读到对手的胎。历史包一般要跑一两圈才有数据。", True)

    # 轮胎
    if has("胎", "轮胎", "磨损", "保胎", "还能跑", "够跑", "撑多久", "顶得住", "胎够", "撑几圈"):
        w = tyres.get("wearNowPercent")
        if w is None:
            return ("还没读到轮胎磨损数据。", True)
        left = tyres.get("lapsLeftAtCurrentRate")
        base = ("%s 跑了 %s 圈，磨损 %.0f%%。" % (tyres.get("compound"),
                                               tyres.get("ageLaps"), w))
        if left is None:
            return (base + "磨损速度还在测，再跑两圈告诉你还能撑多久。", True)
        if st.get("lapsRemaining") and left >= st["lapsRemaining"]:
            return (base + "按这个速度还能跑 %.0f 圈，够到终点。" % left, True)
        return (base + "按这个速度还够 %.0f 圈，而还差 %s 圈，得开始保胎或者准备进站。"
                % (left, st.get("lapsRemaining")), True)

    # 还剩多少圈
    if has("还剩几圈", "还剩多少圈", "还有几圈", "还几圈", "剩几圈", "够几圈", "多少圈", "几圈结束", "还要跑多少", "跑完"):
        if st.get("lapsRemaining"):
            return ("还剩 %d 圈跑完，现在第 %s 圈。" % (st["lapsRemaining"], lap), True)
        return ("这不是按圈数跑的场次（练习或排位），或者还没读到圈数。", True)

    # 圈速
    if has("圈速", "时间", "最快", "上一圈", "上圈", "这圈", "本圈", "单圈", "多快"):
        p = []
        if pace.get("lastLap"):
            p.append("上一圈 %s" % pace["lastLap"])
        if pace.get("bestLap"):
            p.append("最佳 %s（第 %s 圈）" % (pace["bestLap"], pace.get("bestLapNum")))
        if pace.get("trend"):
            p.append(pace["trend"])
        return ("。".join(p) + "。" if p else "还没有完成的干净圈。", True)

    # 位置 / 差距
    if has("位置", "名次", "第几", "排名", "超前", "超了"):
        if pos:
            nxt = ""
            if st.get("gapToCarInFrontMs"):
                nxt = "，前面 %.1f 秒" % sec(st["gapToCarInFrontMs"])
            return ("现在第 %d 位%s，第 %s 圈。" % (pos, nxt, lap), True)
        return ("还没读到名次。", True)

    if has("差距", "领先", "落后", "前面", "后面", "距离", "gap"):
        g = []
        if st.get("gapToCarInFrontMs") is not None:
            g.append("离前车 %.1f 秒" % sec(st["gapToCarInFrontMs"]))
        if st.get("gapToLeaderMs") is not None:
            g.append("离领跑 %.1f 秒" % sec(st["gapToLeaderMs"]))
        return ("，".join(g) + "。" if g else "还没读到差距数据。", True)

    # ERS
    if has("电", "ers", "能量", "回收", "部署"):
        pct = status.get("ersStorePercent")
        if pct is None:
            return ("ERS 数据是空的。如果你在线上比赛，可能车的遥测被设成受限了。", True)
        return ("ERS 电量 %.0f%%，当前模式 %s。" % (pct, status.get("ersDeployMode")), True)

    # 温度 / 天气 —— 混合天气里，"雨什么时候来/停"比当前天气重要得多
    if has("温度", "天气", "下雨", "路面", "热", "雨停", "雨大", "会不会下雨"):
        head = ("赛道 %s 度，气温 %s 度，现在 %s。"
                % (sess.get("trackTemperatureC"), sess.get("airTemperatureC"),
                   sess.get("weather")))
        fc = sorted(sess.get("weatherForecast") or [], key=lambda x: x.get("inMin") or 0)
        if not fc:
            return (head + "降雨预报还没收到。", True)
        wet_now = (fc[0].get("rainPercent") or 0) >= 30
        # 找第一次"干湿状态改变"的时刻
        turn = None
        for x in fc:
            if x.get("inMin", 0) > 120:
                break
            if ((x.get("rainPercent") or 0) >= 30) != wet_now:
                turn = x
                break
        if turn is None:
            tail = "接下来两小时雨况没变化。"
        else:
            becoming_wet = (turn.get("rainPercent") or 0) >= 30
            tail = "%d 分钟后%s（降雨 %d%%），%s。" % (
                turn.get("inMin") or 0,
                "开始下雨" if becoming_wet else "雨停",
                turn.get("rainPercent") or 0,
                "准备上雨胎" if becoming_wet else "到时候可以换干胎")
        return (head + tail, True)

    # 安全车
    if has("安全车", "虚拟安全车", "sc", "vsc"):
        return ("安全车状态：%s。" % sess.get("safetyCarStatus"), True)

    # 进站 / 换胎（问的是事实：还要不要停、什么时候停）
    # 注意：开放型问题（怎么超车、用什么胎）已经在上面的策略分支交给 AI 了。
    if has("进站", "停站", "换胎", "计划", "pit", "一停", "两停", "几停", "停几次"):
        v = st.get("verdict") or []
        if v:
            return ("。".join(v) + "。", True)
        return ("数据还不够，先跑几圈。" , True)

    # 整体汇报
    if has("情况", "汇报", "报告", "怎么样", "说说", "总结", "状态"):
        return (get_text("/radio") or "读不到数据。", True)

    return (None, False)


def relay_to_ai(question, spoken=True):
    """本地答不了 -> 把问题和当前遥测快照存下来，等 AI 回答。"""
    snap = get_text("/radio") or "(读不到遥测)"
    payload = {
        "t": time.strftime("%Y-%m-%d %H:%M:%S"),
        "question": question,
        "telemetry": snap,
        "strategy": get_json("/strategy"),
    }
    try:
        atomicio.write_json_atomic(Q_FILE, payload)
    except Exception as e:
        return False, "写不下问题文件：%s" % e
    return True, ("这个问题本地的规则答不了。我已经连同当前遥测存进 AI_question.json，"
                  "你在对话里跟 AI 说一声就有人答了。")


# ---------------------------------------------------------------- 一轮问答

def one_turn(speech, question, mode, quiet=False):
    print("\n[听到] " + question)
    answer, handled = build_answer(question)
    if not handled:
        if mode == "ai":
            ok, msg = relay_to_ai(question)
            answer = msg
        else:
            ok, msg = relay_to_ai(question)
            answer = "这个我答不了，已经记下来等 AI 回话。"
    print("[回答] " + answer)
    if not quiet:
        speech.say(answer)
    return answer


def watch_ai_answer(speech, seen):
    """AI 把答案写进 AI_answer.txt，这里检测到变化就念出来。"""
    try:
        if not os.path.exists(A_FILE):
            return seen
        m = os.path.getmtime(A_FILE)
        if seen is not None and m != seen:
            with open(A_FILE, encoding="utf-8") as f:
                txt = f.read().strip()
            if txt:
                print("\n[AI 回答] " + txt)
                speech.say(txt)
        return m
    except Exception:
        return seen


# ---------------------------------------------------------------- 主程序

def main():
    global BRIDGE
    ap = argparse.ArgumentParser(description="F1 25 语音助手：说一句，听回答")
    ap.add_argument("--check", action="store_true", help="检查语音组件后退出")
    ap.add_argument("--selftest", action="store_true",
                    help="一键自检：列组件 + 念一句测试 + 看桥（给 .cmd 启动器用）")
    ap.add_argument("--loopback", metavar="句子",
                    help="不用麦克风验识别：把这句话合成成 WAV 再让识别引擎读回来")
    ap.add_argument("--loopback-lang", default="zh-CN",
                    help="回环测试用的语言，默认 zh-CN；可设 en-US 做对照")
    ap.add_argument("--check-xinput", action="store_true", help="检查能否读到方向盘/手柄按键")
    ap.add_argument("--list-xinput", action="store_true", help="按键探测：按方向盘上的键，看它报哪个")
    ap.add_argument("--ptt-key", default="f13", help="键盘唤醒热键，默认 f13")
    ap.add_argument("--ptt-xinput", help="用手柄/方向盘按键唤醒，如 LB / 0x1000")
    ap.add_argument("--xinput-index", type=int, default=0, help="手柄索引，默认 0")
    ap.add_argument("--always-listen", action="store_true",
                    help="不用手：一直听着，说到唤醒词就处理")
    ap.add_argument("--wake", default="工程师,无线电,助手", help="唤醒词，逗号分隔")
    ap.add_argument("--mode", choices=["local", "ai"], default="local",
                    help="local=本地规则答；ai=答不了就转给 AI")
    ap.add_argument("--ask", help="不录音，直接文字问一次")
    ap.add_argument("--say", help="只念一句，验证喇叭")
    ap.add_argument("--quiet", action="store_true", help="只打印不发声（测试用）")
    ap.add_argument("--bridge", default=BRIDGE, help="遥测桥地址")
    ap.add_argument("--no-listen-answer", action="store_true",
                    help="不再自动念 AI_answer.txt 的内容")
    args = ap.parse_args()

    BRIDGE = args.bridge.rstrip("/")
    speech = WindowsSpeech()
    speechmod.watch()          # 允许被桥"掐断"（安全车＋快到进站口）

    if args.check_xinput or args.list_xinput:
        xi = XInput()
        if not xi.dll:
            print("系统里找不到 xinput 库（很罕见）。")
            return 1
        if args.check_xinput:
            conn = xi.connected()
            if conn:
                print("能读到 XInput 设备（%s），索引 %s。可以试 --ptt-xinput LB。" % (xi.name, conn))
                return 0
            print("读不到 XInput 设备。你的方向盘多半是 DirectInput 设备（PC 模式）。")
            print("改用 --always-listen，或者用映射工具把按钮转成键盘键。")
            return 1
        return list_xinput(xi)

    if args.loopback:
        line = args.loopback
        print("识别回环对照（不碰麦克风）")
        print("  原文      : " + line)
        print("  合成 WAV 中…（16kHz 单声道）")
        ok, d, g = speech.loopback(line, args.loopback_lang, VOICE_PHRASES)
        print("  WAV 生成  : " + ("成功" if ok else "失败"))
        print("  自由听写  : " + (d if d else "(识别不出)"))
        print("  固定命令表: " + (g if g else "(识别不出)"))
        hit_d = bool(d) and (d == line or line in d or d in line)
        hit_g = bool(g) and (g == line or line in g or g in line)
        print("\n  逐字对上  自由听写=%s  固定命令表=%s" % ("是" if hit_d else "否",
                                                      "是" if hit_g else "否"))
        print("\n  ！这个回环用的是合成语音，实测结论：识别引擎对合成语音基本认不出。")
        print("    所以它只能验证机制通不通，不能用来判断真人说话的准确率。")
        print("    要判断准确率，只能用真麦克风加真人说话。")
        return 0

    if args.selftest:
        print("第 1 步：看系统装了哪些语音组件")
        print("-" * 58)
        speech.check()
        print("\n第 2 步：朗读测试（现在应该能听到声音）")
        print("-" * 58)
        line = "语音测试，如果你听到这句话，喇叭和语音合成都没问题"
        print("正在念：" + line)
        ok = speech.say(line)
        print("朗读结果：" + ("成功" if ok else "失败 —— %s" % speech.last_error))
        print("\n第 3 步：遥测桥")
        print("-" * 58)
        r = get_text("/radio")
        print("桥可达。" if r else "桥不可达（先双击 start-bridge.cmd）")
        if r:
            print(r)
        print("\n" + "=" * 58)
        if ok:
            print("三样都过了。接着双击 start-voice.cmd，说唤醒词就能用。")
            print("默认唤醒词：工程师 / 无线电 / 助手")
        else:
            print("朗读失败：上面第 2 步的原因就是答案。")
        return 0 if ok else 1

    if args.check:
        print("=== 系统语音组件自检 ===\n")
        speech.check()
        print("\n=== 遥测桥 ===")
        r = get_text("/radio")
        print("桥可达。" if r else "桥不可达（bridge.py 没开？）")
        if r:
            print(r)
        print("\n说明：识别引擎里要有 zh-CN，否则中文说话认不出来。")
        print("没有的话去 设置 → 时间和语言 → 语言和区域 → 中文(简体) → 语言选项 → 语音，下载语音包。")
        return 0

    if args.say:
        ok = speech.say(args.say)
        print("喇叭测试：%s" % ("成功" if ok else "失败 %s" % speech.last_error))
        return 0 if ok else 1

    if args.ask:
        one_turn(speech, args.ask, args.mode, quiet=args.quiet)
        return 0

    wake_words = [w.strip() for w in args.wake.replace(";", ",").split(",") if w.strip()]

    # 先定唤醒方式，报错就别启动
    mods = vk = None
    xi = bit = None
    if args.always_listen:
        pass
    elif args.ptt_xinput:
        xi = XInput()
        if not xi.dll:
            print("系统里找不到 xinput 库，用不了 --ptt-xinput。")
            return 1
        try:
            bit = XInput.parse_button(args.ptt_xinput)
        except ValueError as e:
            print(e)
            return 1
    else:
        try:
            mods, vk = parse_hotkey(args.ptt_key)
        except ValueError as e:
            print(e)
            return 1

    import threading

    seen = (os.path.getmtime(A_FILE)
            if (os.path.exists(A_FILE) and not args.no_listen_answer) else None)

    def do_turn(text):
        one_turn(speech, text, args.mode)

    def on_trigger():
        print("\n（听着…）")
        text = speech.listen()
        if not text:
            print("没听清。%s" % (speech.last_error or ""))
            speech.say("没听清，再说一次。")
            return
        do_turn(text)

    def poll_answers():
        nonlocal seen
        while True:
            if not args.no_listen_answer:
                seen = watch_ai_answer(speech, seen)
            time.sleep(1.5)

    if not args.no_listen_answer:
        threading.Thread(target=poll_answers, daemon=True).start()

    print("F1 25 语音助手")
    print("  遥测来源   %s" % BRIDGE)
    if args.always_listen:
        print("  唤醒方式   常听（不用手）")
        print("  唤醒词     %s" % " / ".join(wake_words))
    elif bit is not None:
        print("  唤醒方式   手柄/方向盘按键（索引 %d，位 0x%04X）" % (args.xinput_index, bit))
    else:
        print("  唤醒方式   键盘热键 %s" % args.ptt_key)
    print("  转接文件   AI_question.json / AI_answer.txt")
    print("\nCtrl+C 退出。\n")

    try:
        if args.always_listen:
            while True:
                print("（听着…）")
                said = speech.listen_wake(wake_words)
                if said is None:
                    if speech.last_error:
                        print("识别出错：%s" % speech.last_error)
                        return 1
                    continue
                print("\n[听到] " + said)
                q = strip_wake(said, wake_words)
                if not q:
                    speech.say("你说。")
                    continue
                do_turn(q)
        elif bit is not None:
            xinput_loop(xi, bit, args.xinput_index, on_trigger)
            ok = True
        else:
            ok = hotkey_loop(mods, vk, on_trigger)
            return 0 if ok else 1
    except KeyboardInterrupt:
        print("\n已退出。")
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
    # 输出改成 UTF-8 + 行缓冲，中文和报错都能立刻看见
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
