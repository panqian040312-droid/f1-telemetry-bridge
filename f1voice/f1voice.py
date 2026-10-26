# -*- coding: utf-8 -*-
"""
F1 语音工程师（按键说话 -> 大模型回答 -> 念出来）

本文件是在开源项目 PersonalAssistant 的基础上改的：
    https://github.com/vuguzum/PersonalAssistant  （作者 vuguzum，GPL 授权）
原项目的流程：空格键切换录音 -> VAD 自动断句 -> Whisper 转写 -> 发 OpenAI 兼容接口 -> gTTS 念出来
我们把它的骨架保留，改掉下面几处：

    1. 识别改中文：Whisper language 从写死的 "en" 改成可配（默认 zh），
       并改用 faster-whisper（不需要装 PyTorch，省 2GB 多）。
    2. 回答改用本机 codebuddy 命令行生成，模型写死 deepseek-v4.1-flash，
       不再需要另起一个本地模型服务。
    3. 每次提问自动附上 F1 25 实时遥测快照（从遥测桥 127.0.0.1:8765 取），
       所以它答的是"你现在这场比赛"的数据，不是泛泛而谈。
    4. 念话默认走 Windows 自带语音（离线），可选 edge-tts / gTTS。
    5. 触发键可配（默认 F13，方便把方向盘某个按键映射过来）。
       答完自动回到待机，麦克风不常开，不会被游戏声音和播报声自己触发。
    6. 全流程异常兜底：出错会打印原因，不会一闪就退出。

配置全部在 config.json 里，改配置不用动代码。
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")

# ----------------------------------------------------------------------------
# 默认配置（config.json 缺失或字段缺失时用这里的值）
# ----------------------------------------------------------------------------
DEFAULT_CONFIG = {
    "hotkey": "f13",
    "mode": "ptt",                  # ptt = 按一下开麦、再按一下关麦；always = 常听
    "auto_stop_after_answer": True,  # 答完回到待机（防止自己的播报声被收音）
    "silence_seconds": 1.5,          # 说完静音多久算这一句结束
    "min_speech_chunks": 8,          # 至少要有几段人声才当真的在说话（滤掉杂音）
    "max_record_seconds": 20,        # 单次录音上限，防止麦克风一直开着
    "sample_rate": 16000,

    "stt": {
        "model": "small",            # tiny / base / small / medium / large-v3
        "language": "zh",
        "device": "cpu",             # cpu 或 cuda
        "compute_type": "int8",      # cpu 建议 int8，cuda 建议 float16
        "initial_prompt": "以下是 F1 赛车工程师和车手之间的中文通话。常用词：轮胎、胎温、胎压、磨损、燃油、进站、圈速、分段、ERS、DRS、安全车、配方、第几圈、保胎。"
    },

    "llm": {
        "mode": "cli",               # cli = 调本机 codebuddy 命令行；openai = 调一个 OpenAI 兼容接口
        "model": "deepseek-v4.1-flash",   # 只允许这一个模型
        "effort": "low",             # minimal/low/medium/high/xhigh/max，调低 = 回答更快
        "node": "",                  # 留空则自动找
        "cli": "",                   # 留空则自动找 codebuddy
        "timeout_sec": 120,
        "system_prompt": (
            "你是我 F1 25 比赛里的赛车工程师，此刻车手正通过车载无线电跟你说话。\n"
            "回答要求：\n"
            "1. 只用中文，口语，像真的电台通话，不要书面语。\n"
            "2. 最多两句话，直接给结论，不要分点、不要客套、不要重复我的问题。\n"
            "3. 只用下面「实时遥测」里给出的数据。没给的数据就说不知道，绝对不要编。\n"
            "4. 不要解释你在做什么，不要说\"根据数据\"这类废话。\n"
        ),
        "openai": {
            "url": "http://127.0.0.1:1234/v1/chat/completions",
            "api_key": "",
            "model": ""
        }
    },

    "telemetry": {
        "enabled": True,
        "bridge": "http://127.0.0.1:8765",
        "timeout_sec": 3
    },

    "tts": {
        "engine": "sapi",            # sapi = Windows 自带（离线）；edge = 微软 edge-tts（需联网）；gtts = Google（需联网）
        "voice": "",                 # 留空自动挑中文声音；也可填关键词如 Huihui
        "rate": 1,                   # -10 ~ 10，越大越快
        "lang": "zh-CN"
    },

    "handoff": {
        "enabled": True,             # 模型没接通时，把问题存下来，方便转给 AI 处理
        "question_file": "AI_question.json",
        "answer_file": "AI_answer.txt"
    }
}


# ----------------------------------------------------------------------------
# 小工具
# ----------------------------------------------------------------------------
def deep_merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config():
    if not os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, ensure_ascii=False, indent=2)
        print("[配置] 没找到 config.json，已生成一份默认的。")
        return dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            user = json.load(f)
    except Exception as e:
        print("[配置] config.json 读不了（%s），改用默认值。" % e)
        return dict(DEFAULT_CONFIG)
    return deep_merge(DEFAULT_CONFIG, user)


ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")


def clean_output(s):
    s = ANSI_RE.sub("", s or "")
    s = s.replace("\r\n", "\n").strip()
    return s


def http_get_text(url, timeout=3):
    req = urllib.request.Request(url, headers={"User-Agent": "f1voice"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


# ----------------------------------------------------------------------------
# 语音识别（faster-whisper）
# ----------------------------------------------------------------------------
class Recognizer:
    def __init__(self, cfg):
        self.cfg = cfg
        self.model = None

    def load(self):
        from faster_whisper import WhisperModel
        c = self.cfg
        print("[识别] 正在加载语音模型 %s（首次运行会自动下载，之后离线可用）…" % c["model"])
        t0 = time.time()
        try:
            self.model = WhisperModel(c["model"], device=c["device"], compute_type=c["compute_type"])
        except Exception as e:
            if c["device"] != "cpu":
                print("[识别] 用 %s 加载失败（%s），退回 CPU。" % (c["device"], e))
                self.model = WhisperModel(c["model"], device="cpu", compute_type="int8")
            else:
                raise
        print("[识别] 模型就绪，用时 %.1f 秒。" % (time.time() - t0))

    def transcribe(self, audio_f32):
        if self.model is None:
            self.load()
        segments, _info = self.model.transcribe(
            audio_f32,
            language=self.cfg["language"],
            beam_size=5,
            vad_filter=False,
            initial_prompt=self.cfg.get("initial_prompt") or None,
            condition_on_previous_text=False,
        )
        return "".join(s.text for s in segments).strip()


# ----------------------------------------------------------------------------
# 大模型（只走 deepseek-v4.1-flash）
# ----------------------------------------------------------------------------
def find_cli():
    """找本机的 codebuddy 命令行。

    它可能装在任何一个盘（有人的机器上就在 E 盘），所以这里把每个盘符都翻一遍，
    另外也认 npm 装的 codebuddy / cbc。
    """
    w = shutil.which("codebuddy") or shutil.which("cbc")
    if w:
        return w

    rel = os.path.join("WorkBuddy", "resources", "app.asar.unpacked", "cli", "bin")
    tails = ["codebuddy", "codebuddy.cmd", "codebuddy.exe"]

    # 先试环境变量指的位置，再逐盘扫
    roots = []
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        v = os.environ.get(env)
        if v:
            roots.append(v)
    la = os.environ.get("LOCALAPPDATA")
    if la:
        roots.append(os.path.join(la, "Programs"))
    for d in "CDEFGHIJ":
        roots.append("%s:\\Program Files" % d)
        roots.append("%s:\\Program Files (x86)" % d)
        roots.append("%s:\\" % d)

    seen = set()
    for r in roots:
        if not r or r in seen:
            continue
        seen.add(r)
        base = os.path.join(r, rel)
        for t in tails:
            p = os.path.join(base, t)
            if os.path.exists(p):
                return p
    return ""


class Brain:
    """把一句话 + 遥测快照丢给模型，拿回一句回答。"""

    def __init__(self, cfg, handoff):
        self.cfg = cfg["llm"]
        self.tel = cfg["telemetry"]
        self.handoff = handoff
        self.node = cfg["llm"]["node"] or shutil.which("node") or ""
        self.cli = cfg["llm"]["cli"] or find_cli()
        self.last_error = ""

    # -- 把遥测快照拼成文本 -------------------------------------------------
    def telemetry_text(self):
        if not self.tel.get("enabled"):
            return ""
        try:
            return http_get_text(self.tel["bridge"].rstrip("/") + "/radio",
                                 self.tel.get("timeout_sec", 3)).strip()
        except Exception as e:
            return "（遥测桥没接通：%s）" % str(e)[:80]

    def build_prompt(self, question):
        tel = self.telemetry_text()
        parts = [self.cfg["system_prompt"]]
        parts.append("【实时遥测】\n" + (tel or "（无）"))
        parts.append("【车手问】" + question)
        return "\n\n".join(parts)

    # -- 真正的调用 ---------------------------------------------------------
    def ask(self, question):
        prompt = self.build_prompt(question)
        if self.cfg["mode"] == "openai":
            return self._ask_openai(question, prompt)
        return self._ask_cli(question, prompt)

    def _ask_cli(self, question, prompt):
        if not self.cli:
            self.last_error = "没找到 codebuddy 命令行（可在 config.json 的 llm.cli 里填全路径）"
            return None
        if not self.node:
            self.last_error = "没找到 node（可在 config.json 的 llm.node 里填全路径）"
            return None

        cmd = [self.node, self.cli, "-p",
               "--model", self.cfg["model"],
               "--output-format", "text",
               "--tools", ""]
        if self.cfg.get("effort"):
            cmd += ["--effort", self.cfg["effort"]]
        cmd.append(prompt)

        try:
            p = subprocess.run(cmd, capture_output=True, text=True,
                               encoding="utf-8", errors="replace",
                               timeout=self.cfg.get("timeout_sec", 120), cwd=HERE)
        except subprocess.TimeoutExpired:
            self.last_error = "模型超时（%.0f 秒没回）" % self.cfg.get("timeout_sec", 120)
            return None
        except Exception as e:
            self.last_error = "启动模型失败：%s" % str(e)[:120]
            return None

        out = clean_output(p.stdout)
        err = clean_output(p.stderr)
        if p.returncode != 0 and not out:
            self.last_error = ("模型返回错误码 %d：%s" % (p.returncode, (err or "无输出")[:160]))
            return None
        if "Authentication required" in out or "Authentication required" in err:
            self.last_error = "codebuddy 还没登录（先在终端跑一次 codebuddy 并输入 /login）"
            return None
        if not out:
            self.last_error = "模型没有输出内容"
            return None
        return out

    def _ask_openai(self, question, prompt):
        o = self.cfg["openai"]
        body = {"messages": [{"role": "user", "content": prompt}]}
        if o.get("model"):
            body["model"] = o["model"]
        req = urllib.request.Request(
            o["url"], data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     **({"Authorization": "Bearer " + o["api_key"]} if o.get("api_key") else {})})
        try:
            with urllib.request.urlopen(req, timeout=self.cfg.get("timeout_sec", 120)) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
            return d["choices"][0]["message"]["content"].strip()
        except Exception as e:
            self.last_error = "调用接口失败：%s" % str(e)[:120]
            return None


# ----------------------------------------------------------------------------
# 念话
# ----------------------------------------------------------------------------
class Speaker:
    def __init__(self, cfg):
        self.cfg = cfg
        self.engine = cfg["engine"]
        self._sapi = None
        self._lock = threading.Lock()

    # -- Windows 自带语音，离线 -------------------------------------------------
    def _sapi_speak(self, text):
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        try:
            sp = win32com.client.Dispatch("SAPI.SpVoice")
            voices = sp.GetVoices()
            want = (self.cfg.get("voice") or "").lower()
            picked = None
            for i in range(voices.Count):
                v = voices.Item(i)
                desc = v.GetDescription()
                low = desc.lower()
                if want and want in low:
                    picked = v
                    break
                if not want and any(k in low for k in ("chinese", "huihui", "kangkang", "yaoyao", "zh")):
                    picked = v
                    break
            if picked is not None:
                sp.Voice = picked
            sp.Rate = int(self.cfg.get("rate", 1))
            with self._lock:
                self._sapi = sp
            sp.Speak(text)                       # 阻塞，直到念完
        finally:
            with self._lock:
                self._sapi = None
            pythoncom.CoUninitialize()

    def _sapi_stop(self):
        with self._lock:
            sp = self._sapi
        if sp is None:
            return
        try:
            sp.Speak("", 3)                       # 3 = 异步 + 清空队列
        except Exception:
            pass

    # -- 另外两种需要联网的 ---------------
    def _edge_speak(self, text):
        import asyncio
        import edge_tts
        voice = self.cfg.get("voice") or "zh-CN-XiaoxiaoNeural"
        out = os.path.join(HERE, "_speak.mp3")
        asyncio.run(edge_tts.Communicate(text, voice).save(out))
        self._play(out)

    def _gtts_speak(self, text):
        from gtts import gTTS
        out = os.path.join(HERE, "_speak.mp3")
        gTTS(text=text, lang=self.cfg.get("lang", "zh-CN")).save(out)
        self._play(out)

    def _play(self, path):
        import pygame
        pygame.mixer.init()
        pygame.mixer.music.load(path)
        pygame.mixer.music.play()
        while pygame.mixer.music.get_busy():
            time.sleep(0.05)
        pygame.mixer.quit()

    # -- 对外 -----------------------------
    def speak(self, text):
        if not text:
            return False
        fn = {"sapi": self._sapi_speak, "edge": self._edge_speak, "gtts": self._gtts_speak}.get(self.engine)
        if fn is None:
            print("[播报] 不认识的引擎：%s" % self.engine)
            return False
        try:
            fn(text)
            return True
        except Exception as e:
            print("[播报] 失败（%s）：%s" % (self.engine, str(e)[:160]))
            if self.engine != "sapi":
                print("[播报] 换成 Windows 自带语音再试一次…")
                try:
                    self._sapi_speak(text)
                    return True
                except Exception as e2:
                    print("[播报] 还是不行：%s" % str(e2)[:160])
            return False

    def stop(self):
        if self.engine == "sapi":
            self._sapi_stop()


# ----------------------------------------------------------------------------
# 主程序
# ----------------------------------------------------------------------------
class VoiceEngineer:
    IDLE, LISTEN, THINK, SPEAK = "idle", "listen", "think", "speak"

    def __init__(self, cfg):
        self.cfg = cfg
        self.state = self.IDLE
        self.lock = threading.Lock()
        self.audio = bytearray()
        self.sr = cfg["sample_rate"]
        self.seg_bytes = int(self.sr * 0.02) * 2      # 20ms 的 int16 字节数
        self.buf_pos = 0
        self.speech_chunks = 0
        self.last_voice = 0.0
        self.rec_started = 0.0
        self.recog = Recognizer(cfg["stt"])
        self.brain = Brain(cfg, cfg["handoff"])
        self.spk = Speaker(cfg["tts"])
        self.stream = None
        self.seen_answer = None

    # -- 麦克风回调 --------------------------------------------------------
    def _callback(self, indata, frames, tinfo, status):
        if self.state == self.LISTEN:
            with self.lock:
                self.audio.extend(indata.tobytes())

    # -- 状态切换 ----------------------------------------------------------
    def start_listen(self):
        with self.lock:
            self.audio.clear()
        self.buf_pos = 0
        self.speech_chunks = 0
        self.last_voice = time.time()
        self.rec_started = time.time()
        self.state = self.LISTEN
        print("\n🎙  听着…（再按一次 %s 结束，或直接停下来说完）" % self.cfg["hotkey"].upper())

    def _stop_listen(self):
        self.state = self.THINK

    # -- 处理线程：切音、判静音、转写、问模型、念出来 ------------------------
    def worker(self):
        import numpy as np
        while True:
            try:
                if self.state != self.LISTEN:
                    time.sleep(0.05)
                    continue

                with self.lock:
                    usable = len(self.audio) - (len(self.audio) % self.seg_bytes)
                    if usable > self.buf_pos:
                        block = bytes(self.audio[self.buf_pos:usable])
                        self.buf_pos = usable
                    else:
                        block = b""

                for off in range(0, len(block), self.seg_bytes):
                    chunk = block[off:off + self.seg_bytes]
                    if self.state != self.LISTEN:
                        break
                    voiced = self._is_speech(chunk)
                    if voiced:
                        self.speech_chunks += 1
                        self.last_voice = time.time()
                    else:
                        quiet = time.time() - self.last_voice
                        long_enough = (self.speech_chunks >= self.cfg["min_speech_chunks"])
                        timeout_hit = (time.time() - self.rec_started) > self.cfg["max_record_seconds"]
                        if (quiet > self.cfg["silence_seconds"] and long_enough) or timeout_hit:
                            self._stop_listen()
                            break

                # 无论是我自己判静音结束，还是用户按了热键，都走到这里收尾
                if self.state != self.LISTEN:
                    self.answer()

                time.sleep(0.02)
            except Exception:
                traceback.print_exc()
                self.state = self.IDLE
                time.sleep(0.5)

    def _is_speech(self, chunk):
        try:
            import webrtcvad
            if not hasattr(self, "_vad"):
                self._vad = webrtcvad.Vad(3)
            return self._vad.is_speech(chunk, self.sr)
        except Exception:
            # 没有 webrtcvad 就退化成"有声音就算在说话"
            import numpy as np
            a = np.frombuffer(chunk, dtype=np.int16)
            return float(np.abs(a).mean()) > 300

    def answer(self):
        import numpy as np
        with self.lock:
            raw = bytes(self.audio)
        raw = raw[: (len(raw) // self.seg_bytes) * self.seg_bytes]
        if len(raw) < self.seg_bytes * 5:
            print("[听] 太短了，忽略。")
            self.state = self.IDLE
            return

        audio_f32 = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        print("⏳ 识别中…")
        try:
            question = self.recog.transcribe(audio_f32)
        except Exception as e:
            print("[识别] 出错：%s" % str(e)[:200])
            self.state = self.IDLE
            return

        if not question or len(question) < 2:
            print("[听] 没听清。")
            self.state = self.THINK
            self.spk.speak("没听清")
            self.state = self.IDLE
            return

        print("👤 你：%s" % question)
        self.state = self.THINK
        print("⏳ 问模型（%s）…" % self.brain.cfg["model"])
        t0 = time.time()
        reply = self.brain.ask(question)
        cost = time.time() - t0

        if not reply:
            print("⚠  模型没答上：%s" % self.brain.last_error)
            self._handoff(question)
            self.state = self.SPEAK
            self.spk.speak("模型没接通，我把问题记下来了。")
            self._after()
            return

        print("🤖 工程师（%.1f 秒）：%s" % (cost, reply))
        self.state = self.SPEAK
        self.spk.speak(reply)
        self._after()

    def _after(self):
        if self.cfg["mode"] == "always" and not self.cfg["auto_stop_after_answer"]:
            self.start_listen()
        else:
            self.state = self.IDLE
            print("—— 回到待机，按 %s 再说 ——" % self.cfg["hotkey"].upper())

    # -- 模型不通时留个文件，方便转给 AI 处理 -------------------------------
    def _handoff(self, question):
        h = self.cfg["handoff"]
        if not h.get("enabled"):
            return
        tel = self.brain.telemetry_text()
        try:
            with open(os.path.join(HERE, h["question_file"]), "w", encoding="utf-8") as f:
                json.dump({"question": question, "telemetry": tel,
                           "askedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
                           "error": self.brain.last_error}, f, ensure_ascii=False, indent=2)
            print("[转接] 已写入 %s" % h["question_file"])
        except Exception as e:
            print("[转接] 写文件失败：%s" % e)

    # -- 热键 --------------------------------------------------------------
    def on_hotkey(self):
        if self.state == self.IDLE:
            self.start_listen()
        elif self.state == self.LISTEN:
            print("⏹  结束收音，接着处理…")
            self._stop_listen()
        elif self.state == self.SPEAK:
            print("[播报] 打断。")
            self.spk.stop()

    # -- 念 AI 写回来的答案（配合 handoff）--------------------------------
    def watch_answer(self):
        f = os.path.join(HERE, self.cfg["handoff"]["answer_file"])
        while True:
            try:
                if os.path.exists(f):
                    m = os.path.getmtime(f)
                    if self.seen_answer is None:
                        self.seen_answer = m
                    elif m != self.seen_answer:
                        self.seen_answer = m
                        txt = open(f, encoding="utf-8").read().strip()
                        if txt:
                            print("🤖 新答案：%s" % txt)
                            self.spk.speak(txt)
            except Exception:
                pass
            time.sleep(1.5)

    # -- 启动 --------------------------------------------------------------
    def run(self):
        import sounddevice as sd
        sd.query_devices()          # 没有可用输入设备会在这里报错，早点暴露
        self.stream = sd.InputStream(samplerate=self.sr, channels=1, dtype="int16",
                                     callback=self._callback)
        self.stream.start()

        threading.Thread(target=self.worker, daemon=True).start()
        if self.cfg["handoff"].get("enabled"):
            threading.Thread(target=self.watch_answer, daemon=True).start()

        print("\n" + "=" * 58)
        print("  F1 语音工程师")
        print("  触发键      %s" % self.cfg["hotkey"].upper())
        print("  模式        %s" % ("按一下开麦、再按一下关麦" if self.cfg["mode"] == "ptt" else "常听"))
        print("  识别        %s / 语言 %s" % (self.cfg["stt"]["model"], self.cfg["stt"]["language"]))
        print("  模型        %s" % self.brain.cfg["model"])
        print("  播报        %s" % self.cfg["tts"]["engine"])
        print("  遥测        %s" % (self.cfg["telemetry"]["bridge"] if self.cfg["telemetry"]["enabled"] else "关"))
        print("=" * 58)
        print("Ctrl+C 退出。\n")

        if self.cfg["mode"] == "always":
            self.start_listen()
        else:
            print("按 %s 开始说话。" % self.cfg["hotkey"].upper())
            try:
                keyboard.add_hotkey(self.cfg["hotkey"], self.on_hotkey)
            except Exception as e:
                print("[热键] 注册 %s 失败：%s" % (self.cfg["hotkey"], e))
                return 1

        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            print("\n退出。")
        finally:
            try:
                self.stream.stop()
            except Exception:
                pass
        return 0


# ----------------------------------------------------------------------------
# 自检 / 单次问答
# ----------------------------------------------------------------------------
def selftest(cfg, try_llm=False):
    print("=" * 58)
    print("  自检")
    print("=" * 58)

    print("\n[1] Python 依赖")
    for mod, why in [("numpy", "音频处理"), ("sounddevice", "麦克风"),
                     ("keyboard", "全局热键"), ("faster_whisper", "中文识别"),
                     ("webrtcvad", "断句（可选）"), ("win32com", "Windows 语音（可选）")]:
        try:
            __import__(mod)
            print("    ✓ %-16s %s" % (mod, why))
        except Exception as e:
            print("    ✗ %-16s %s  →  %s" % (mod, why, str(e)[:60]))

    print("\n[2] 麦克风")
    try:
        import sounddevice as sd
        ins = [d for d in sd.query_devices() if d["max_input_channels"] > 0]
        print("    找到 %d 个输入设备" % len(ins))
        for d in ins[:5]:
            print("      - %s" % d["name"])
    except Exception as e:
        print("    ✗ %s" % str(e)[:160])

    print("\n[3] 遥测桥")
    try:
        t = http_get_text(cfg["telemetry"]["bridge"].rstrip("/") + "/radio", 3)
        print("    ✓ 通了，桥说：%s" % t.splitlines()[0] if t else "    ✓ 通了（内容为空）")
    except Exception as e:
        print("    ✗ 连不上 %s（桥没开？）  %s" % (cfg["telemetry"]["bridge"], str(e)[:80]))

    print("\n[4] 模型通路")
    node = cfg["llm"]["node"] or shutil.which("node")
    cli = cfg["llm"]["cli"] or find_cli()
    print("    node  %s" % (node or "✗ 没找到"))
    print("    cli   %s" % (cli or "✗ 没找到"))
    if cli and node:
        if try_llm:
            print("    正在试调一次（会消耗一次额度）…")
            b = Brain(cfg, cfg["handoff"])
            r = b.ask("只回答两个字：收到")
            print("    %s %s" % ("✓ 回答：" + (r or "") if r else "✗ " + b.last_error))
        else:
            print("    （要真试一次，加参数 --test-llm，会消耗一次额度）")

    print("\n[5] 播报")
    if try_llm:
        Speaker(cfg["tts"]).speak("语音测试，如果你听到这句话，播报没问题。")
    else:
        print("    （要试喇叭，加参数 --test-llm）")

    print("\n完成。")
    return 0


def one_shot(cfg, question):
    b = Brain(cfg, cfg["handoff"])
    print("遥测快照：")
    print(b.telemetry_text() or "（无）")
    print("\n问题：%s" % question)
    print("正在问 %s …" % b.cfg["model"])
    t0 = time.time()
    r = b.ask(question)
    if r:
        print("\n回答（%.1f 秒）：\n%s" % (time.time() - t0, r))
        return 0
    print("\n失败：%s" % b.last_error)
    return 1


# ----------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="F1 语音工程师：按键说话，模型回答，语音念出")
    ap.add_argument("--config", help="配置文件路径（默认用同目录的 config.json）")
    ap.add_argument("--selftest", action="store_true", help="检查依赖、麦克风、遥测、模型通路")
    ap.add_argument("--test-llm", action="store_true", help="自检时真的试调一次模型 + 试一次喇叭（会消耗额度）")
    ap.add_argument("--ask", metavar="问题", help="不说话，直接用文字问一次（验证整条链路）")
    ap.add_argument("--hotkey", help="临时改触发键，如 f13 / ctrl+alt+j")
    ap.add_argument("--mode", choices=["ptt", "always"], help="ptt=按键开关麦；always=常听")
    args = ap.parse_args()

    global CONFIG_PATH
    if args.config:
        CONFIG_PATH = os.path.abspath(args.config)
    cfg = load_config()
    if args.hotkey:
        cfg["hotkey"] = args.hotkey
    if args.mode:
        cfg["mode"] = args.mode

    if args.selftest:
        return selftest(cfg, try_llm=args.test_llm)
    if args.ask:
        return one_shot(cfg, args.ask)

    try:
        return VoiceEngineer(cfg).run()
    except Exception:
        traceback.print_exc()
        return 1


def _hold():
    try:
        if sys.stdin and sys.stdin.isatty() and sys.stdout and sys.stdout.isatty():
            input("\n按回车关闭窗口…")
    except Exception:
        pass


if __name__ == "__main__":
    try:
        code = main()
    except Exception:
        traceback.print_exc()
        code = 1
    if code:
        _hold()
    sys.exit(code)
