#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""神经语音（edge-tts）+ 本地缓存。念一句话，尽量快、尽量像人。

为什么要有这个东西：
    原来全部走 Windows 自带的 SAPI5，中文只有 Huihui（2010 年那批），
    又闷又平；而且每念一句都要起一个 PowerShell（实测 1.17 秒、40–68 MB）。
    edge-tts 把语音放在微软服务器上合成，本地只收 MP3，质量是另一个档次。

两条设计原则：
    1. **必须能离线退化**。断网、超时、没装包 —— 任何一种失败都返回 False，
       让调用方退回 SAPI。比赛里宁可声音难听，也不能哑。
    2. **固定句走缓存**。同一句话第二次念直接读 WAV（+ winsound），
       零网络、零进程、零延迟。

单独跑：
    python tts_edge.py "无线电检查完成，四项全通"
    python tts_edge.py --list
"""

import asyncio
import hashlib
import os
import sys
import time
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, "run", "tts_cache")

VOICE = os.getenv("F1_TTS_VOICE", "zh-CN-YunjianNeural")
RATE = os.getenv("F1_TTS_RATE", "+12%")
CONNECT_TIMEOUT = 5
RECEIVE_TIMEOUT = 15

_offline_until = [0.0]     # 失败后的冷却截止时间（不是永久关闭）


def available():
    """依赖装没装（bridge 跑在系统 python 上，可能没有这两个包）。"""
    try:
        import edge_tts        # noqa: F401
        import soundfile       # noqa: F401
        return True
    except Exception:
        return False


def _key(text):
    # v2：键里带版本号。2026-10-25 把响度从"峰值归一"改成"RMS 归一"，
    # 老缓存全是小声的版本 —— 不换键的话会一直播旧文件，改了等于没改。
    h = hashlib.sha1(("%s|%s|v4-knee|%s" % (VOICE, RATE, text)).encode("utf-8"))
    return h.hexdigest()[:20]


def cached_wav(text):
    """这条已经有现成的 WAV 吗？"""
    p = os.path.join(CACHE_DIR, _key(text) + ".wav")
    return p if os.path.exists(p) else None


async def _synth(text, out_mp3):
    import edge_tts
    c = edge_tts.Communicate(text, VOICE, rate=RATE,
                             connect_timeout=CONNECT_TIMEOUT,
                             receive_timeout=RECEIVE_TIMEOUT)
    await asyncio.wait_for(c.save(out_mp3),
                           timeout=CONNECT_TIMEOUT + RECEIVE_TIMEOUT)


# 车里听不清的三个原因，逐个治：
#   1. 引擎声 90 dB 上下，人声要压得住 → 目标 RMS 0.16（约 -16 dBFS），
#      比微软原始输出（RMS 只有 7–8%，即 -23 dBFS）响一倍多。
#   2. 只按峰值归一化没用：峰值虽到 92%，平均能量还是低，听感就是"小声"。
#      所以按 **RMS** 归一，再保证峰值不过 0.95（纯缩放，不加削波失真）。
#   3. 短句（"进。"）能量更低，按 RMS 归一后所有句子响度基本一致。
# TTS（神经语音）本来他就听得清，只做轻微提升当余量，别调成炸耳朵。
# 真正听不清的是系统语音那条退路（见 speech.sapi_say 里用 0.18）。
TARGET_RMS = 0.10
PEAK_CEIL = 0.95


def loudness_norm(data, target=None):
    """float32 [-1,1] 的语音 → 按 RMS 提到目标响度，峰值用**软膝限幅**压住。

    为什么不能简单"乘增益再整体缩回峰值"：微软这段语音的波峰因数约 20 dB
    （峰值 92%、RMS 只有 7–8%），整体缩回去等于没做（实测 7% → 7.2%）。
    为什么也不能整段 tanh：小信号会被一起压，短句反而更轻。
    所以只在拐点以上做软限幅 —— 拐点以下的波形原样保留。
    """
    import numpy as np
    if not len(data):
        return data
    target = TARGET_RMS if target is None else target
    rms = float(np.sqrt(np.mean(np.square(data, dtype=np.float32))))
    if rms <= 1e-6:
        return data
    y = data * min(target / rms, 8.0)        # 最多 +18 dB
    knee = 0.55
    a = np.abs(y)
    lim = np.where(a <= knee, a,
                   knee + (1.0 - knee) * np.tanh((a - knee) / (1.0 - knee)))
    y = np.sign(y) * lim
    peak = float(np.max(np.abs(y)))
    if peak > PEAK_CEIL:
        y = y * (PEAK_CEIL / peak)
    return y


def normalize_wav(path, target_rms=0.18):
    """就地改一个 16bit 单声道 WAV 的音量。SAPI 退路也走这个，两套声音响度一致。"""
    import numpy as np
    import soundfile as sf
    try:
        data, sr = sf.read(path, dtype="float32")
        y = loudness_norm(data, target_rms)
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes(np.clip(y * 32767.0, -32768, 32767).astype(np.int16).tobytes())
        return True
    except Exception:
        return False


def _mp3_to_wav(mp3_path, wav_path):
    """MP3 → 24kHz/16bit/单声道 WAV（soundfile 自带解码器，实测 7 秒音频 7ms）。

    顺手把响度提到车里能听见的水平，见上面 TARGET_RMS 那段。
    """
    import numpy as np
    import soundfile as sf
    data, sr = sf.read(mp3_path, dtype="float32")
    data = loudness_norm(data)
    with wave.open(wav_path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(np.clip(data * 32767.0, -32768, 32767).astype(np.int16).tobytes())


def _prune(keep=200):
    """缓存只留最近 keep 条：AI 的回答几乎不重复，不清理会一直涨。"""
    try:
        files = [os.path.join(CACHE_DIR, f) for f in os.listdir(CACHE_DIR)
                 if f.endswith(".wav")]
        if len(files) <= keep:
            return 0
        files.sort(key=os.path.getmtime)
        for p in files[:len(files) - keep]:
            os.remove(p)
        return len(files) - keep
    except Exception:
        return 0


def build(text, timeout=25):
    """合成一条并落盘，返回 WAV 路径；失败返回 None。"""
    if not text or time.time() < _offline_until[0]:
        return None
    hit = cached_wav(text)
    if hit:
        return hit
    os.makedirs(CACHE_DIR, exist_ok=True)
    mp3 = os.path.join(CACHE_DIR, _key(text) + ".mp3")
    wav = os.path.join(CACHE_DIR, _key(text) + ".wav")
    t0 = time.time()
    last = None
    # 微软那边偶尔会甩一个 403（限流/握手抖动），隔一下重试一次就好，
    # 一次失败就彻底放弃太脆 —— 一场比赛好几十分钟，不能因为这一下哑掉。
    for attempt in (1, 2):
        try:
            asyncio.run(_synth(text, mp3))
            if not os.path.exists(mp3) or os.path.getsize(mp3) < 1024:
                raise RuntimeError("合成出来是空的")
            _mp3_to_wav(mp3, wav)
            os.remove(mp3)
            last = None
            break
        except Exception as e:
            last = e
            time.sleep(0.4 * attempt)
    if last is not None:
        _offline_until[0] = time.time() + 60      # 冷却 60 秒后再试
        print("[TTS] 神经语音暂时不可用（%s），先走系统语音，60 秒后再试" % str(last)[:80])
        for p in (mp3, wav):
            try:
                os.remove(p)
            except OSError:
                pass
        return None
    print("[TTS] 合成 %.1f 秒 / %d 字 → %s" %
          (time.time() - t0, len(text), os.path.basename(wav)))
    _prune()
    return wav


def prewarm(phrases, log=print):
    """赛前把常说的话先合成好。失败就算了，不阻塞。"""
    ok = bad = 0
    for p in phrases:
        if cached_wav(p):
            ok += 1
            continue
        if build(p):
            ok += 1
        else:
            bad += 1
            break           # 一条失败＝大概率断网，别继续耗
    log("[TTS] 预热 %d 条（成功 %d，失败 %d）" % (len(phrases), ok, bad))
    return ok, bad


def cache_stats():
    if not os.path.isdir(CACHE_DIR):
        return 0, 0
    files = [f for f in os.listdir(CACHE_DIR) if f.endswith(".wav")]
    size = sum(os.path.getsize(os.path.join(CACHE_DIR, f)) for f in files)
    return len(files), size


async def _voices():
    import edge_tts
    return await edge_tts.list_voices()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if not available():
        print("没装 edge-tts / soundfile，先跑：")
        print("  uv pip install --python .venv/Scripts/python.exe edge-tts soundfile")
        return 1
    if "--list" in sys.argv:
        for v in asyncio.run(_voices()):
            if v["ShortName"].startswith("zh-CN"):
                print("  %-24s %s" % (v["ShortName"], v["Gender"]))
        return 0
    text = " ".join(a for a in sys.argv[1:] if not a.startswith("-"))
    if not text:
        print("用法：python tts_edge.py \"要说的话\"   或   --list 看音色")
        return 1
    wav = build(text)
    if not wav:
        print("合成失败")
        return 1
    import winsound
    print("播放中：%s" % wav)
    winsound.PlaySound(wav, winsound.SND_FILENAME)
    return 0


if __name__ == "__main__":
    sys.exit(main())
