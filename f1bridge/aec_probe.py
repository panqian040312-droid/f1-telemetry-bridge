#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""回声消除可行性探针 —— 先量数据，再决定要不要工程化。

做三件事：
  1. 同时录「系统在放什么」（WASAPI 回环）和「麦克风收到什么」
  2. 用互相关算出两路之间差多少毫秒
  3. 对齐后跑 pyaec（内核是 SpeexDSP），报 ERLE

为什么要先测延迟：回声消除的算法再强，参考信号对不齐也是白搭。
SpeexDSP 官方文档原话是「music.wav 和 rec.wav 应该是对齐的」，
而我们抓的是两条独立的流，中间差着驱动缓冲 + 空气传播。

用法：
    python aec_probe.py            # 正式测，默认用 AEC3
    python aec_probe.py --speex    # 改用 SpeexDSP（pyaec）做对比
    python aec_probe.py --check    # 只列设备，不录音
    python aec_probe.py --sec 15   # 改录制时长

操作节奏（脚本会倒计时）：
    0-3 秒   准备，游戏声保持开着
    3-8 秒   只放游戏声，你闭嘴         ← 这段用来算 ERLE
    8-15 秒  边放游戏声边说话           ← 这段看人声有没有被削

输出：
    run/aec/ref.wav        系统在放什么
    run/aec/mic_raw.wav    麦克风原始
    run/aec/mic_aec.wav    消完之后
"""

import os
import sys
import time
import wave
import threading

import numpy as np

# soundcard 在 WASAPI 回环的缓冲边界上会刷这个警告，一录就是几十条。
# 它本身值得留意（真丢数据会让 wav 有咔哒声），但刷屏会把结果表冲掉，
# 所以这里只压掉提示，丢没丢数据靠最后听 wav 判断。
import warnings
warnings.filterwarnings("ignore", message=".*data discontinuity.*")

HERE = os.path.dirname(os.path.abspath(__file__))
OUTDIR = os.path.join(HERE, "run", "aec")

# AEC3（WebRTC）可执行文件。用 MinGW 从源码编的，见 vendor/aec3/BUILD.md。
# 找不到就退回 SpeexDSP（pyaec），--speex 可以强制用它做对比。
AEC3_EXE = os.path.join(HERE, "vendor", "aec3", "aec3.exe")

SR = 16000          # AEC 与存盘统一用 16 kHz
CAP_SR = 48000      # 抓取时请求的采样率
SEC = 15.0          # 总录制秒数
ECHO_SEC = 5.0      # 开头「只有回声、没人说话」的秒数
LEAD_SEC = 3.0      # 倒计时
FRAME = 256         # pyaec 每次处理的样本数
FILTER = 4096       # 自适应滤波器长度（16 kHz 下 = 256 ms，够盖住回声尾巴）
SCAN_MS = 25        # 延迟细扫的步长（毫秒）


# ---------------------------------------------------------------- 设备

def pick_devices():
    """返回 (loopback 采集对象, 麦克风对象)。找不到就抛异常说清楚。"""
    import soundcard as sc

    spk = sc.default_speaker()
    # 回环设备的名字和扬声器一致，靠 include_loopback=True 才看得见
    lb = sc.get_microphone(id=str(spk.name), include_loopback=True)

    mic = None
    try:
        mic = sc.default_microphone()
    except Exception:
        # 老版本 soundcard 没有 default_microphone，退回按名字猜
        for m in sc.all_microphones():
            mic = m
            break
    if mic is None:
        raise RuntimeError("找不到可用的麦克风")
    return lb, mic, spk.name, mic.name


def list_devices():
    import soundcard as sc
    print("默认输出：", sc.default_speaker().name)
    print()
    print("可录音的设备：")
    for m in sc.all_microphones(include_loopback=True):
        print("   ", m.name)


# ---------------------------------------------------------------- 采集

def capture(secs):
    """两个线程同时录，各自阻塞 secs 秒后返回。"""
    lb, mic, spk_name, mic_name = pick_devices()
    buf = {}

    def grab(dev, key):
        try:
            with dev.recorder(samplerate=CAP_SR, channels=1) as rec:
                buf[key] = rec.record(numframes=int(secs * CAP_SR))
        except Exception as exc:            # 单路失败要说清楚是哪一路
            buf[key] = exc

    t1 = threading.Thread(target=grab, args=(lb, "ref"), daemon=True)
    t2 = threading.Thread(target=grab, args=(mic, "mic"), daemon=True)

    for i in range(int(LEAD_SEC), 0, -1):
        print("  %d ..." % i, end="", flush=True)
        time.sleep(1.0)
    print("\n  >> 开始录：先只放游戏声（%d 秒），然后开始说话" % int(min(ECHO_SEC, secs)))

    t1.start()
    t2.start()
    t1.join(timeout=secs + 10)
    t2.join(timeout=secs + 10)
    print("  >> 录完")

    for key, label in (("ref", "系统回环"), ("mic", "麦克风")):
        if isinstance(buf.get(key), Exception):
            raise RuntimeError("%s 采集失败：%s" % (label, buf[key]))
        if buf.get(key) is None:
            raise RuntimeError("%s 没有返回数据" % label)

    ref = np.squeeze(np.asarray(buf["ref"], dtype=np.float64))
    rec = np.squeeze(np.asarray(buf["mic"], dtype=np.float64))
    return rec, ref, spk_name, mic_name


# ---------------------------------------------------------------- 信号

def resample(x, sr_in, sr_out):
    """线性插值降采样。48k→16k 是整数倍，先做 3 点平均压一下混叠。"""
    if sr_in == sr_out:
        return x
    if sr_in == 3 * sr_out:
        m = (len(x) // 3) * 3
        return x[:m].reshape(-1, 3).mean(axis=1)
    n_out = int(round(len(x) * sr_out / float(sr_in)))
    xi = np.linspace(0.0, len(x) - 1.0, n_out)
    return np.interp(xi, np.arange(len(x), dtype=np.float64), x)


def to_i16(x):
    y = np.clip(x, -1.0, 1.0) * 32767.0
    return y.astype(np.int16)


def rms_db(x):
    """信号电平，dBFS。满幅正弦约 -3 dBFS。"""
    r = float(np.sqrt(np.mean(np.asarray(x, dtype=np.float64) ** 2))) + 1e-12
    return 20.0 * np.log10(r)


def est_delay(rec, ref, sr, max_ms=400):
    """互相关估延迟。返回 (延迟样本, 可信度 z)。

    正数表示 rec 比 ref 晚（正常情况：回声总是晚于播放）。

    z = 峰值相对整条互相关曲线的标准分。两路没相关（静音、回声太弱）时
    z 很小，这时返回的延迟纯属噪声 —— 2026-10-28 空跑实测就是
    顶到 -600 ms 上界、ERLE 假报 27 dB，所以必须卡这个。
    """
    n = int(max_ms * sr / 1000.0)
    a = rec - rec.mean()
    b = ref - ref.mean()
    size = 1
    while size < len(a) + len(b):
        size <<= 1
    fa = np.fft.rfft(a, size)
    fb = np.fft.rfft(b, size)
    cc = np.fft.irfft(fa * np.conj(fb), size)
    seg = np.concatenate([cc[-n:], cc[: n + 1]])
    s = np.abs(seg)
    k = int(np.argmax(s))
    lags = np.arange(-n, n + 1)
    z = (s[k] - s.mean()) / (s.std() + 1e-12)
    return int(lags[k]), float(z)


def shift_ref(ref, d):
    """把参考信号平移 d 个样本，正数表示往后推。"""
    if d == 0:
        return ref
    if d > 0:
        return np.concatenate([np.zeros(d, dtype=ref.dtype), ref[:-d]])
    return np.concatenate([ref[-d:], np.zeros(-d, dtype=ref.dtype)])


def run_aec(rec_i16, ref_i16):
    """分帧喂 pyaec。返回消完的 int16。"""
    from pyaec import Aec

    n = (len(rec_i16) // FRAME) * FRAME
    out = np.zeros(n, dtype=np.int16)
    aec = Aec(frame_size=FRAME, filter_length=FILTER, sample_rate=SR)
    for i in range(0, n, FRAME):
        near = rec_i16[i:i + FRAME].tolist()
        far = ref_i16[i:i + FRAME].tolist()
        out[i:i + FRAME] = aec.cancel_echo(near, far)
    return out


def run_aec3(rec_i16, ref_i16):
    """调 AEC3 可执行文件，返回消完的 int16。

    它是离线处理 wav 的（命令行接口就是 ref / rec / out 三个文件），
    所以这里落临时文件再读回来。注意它会往 stderr 刷几百帧进度条，
    不屏蔽的话控制台会被冲掉。
    """
    import subprocess

    if not os.path.exists(AEC3_EXE):
        raise RuntimeError("找不到 %s，见 vendor/aec3/BUILD.md" % AEC3_EXE)

    tmp = os.path.join(OUTDIR, "_tmp")
    os.makedirs(tmp, exist_ok=True)
    p_ref = os.path.join(tmp, "ref.wav")
    p_rec = os.path.join(tmp, "rec.wav")
    p_out = os.path.join(tmp, "out.wav")
    save_wav(p_ref, ref_i16)
    save_wav(p_rec, rec_i16)
    if os.path.exists(p_out):          # 免得读到上一次的旧结果
        os.remove(p_out)

    r = subprocess.run([AEC3_EXE, p_ref, p_rec, p_out],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if r.returncode != 0 or not os.path.exists(p_out):
        raise RuntimeError("AEC3 处理失败，返回码 %d" % r.returncode)

    with wave.open(p_out, "rb") as w:
        out = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    if len(out) < len(rec_i16):
        out = np.concatenate([out, np.zeros(len(rec_i16) - len(out), dtype=np.int16)])
    return out[:len(rec_i16)].copy()


def erle(before, after):
    """回声抑制量（dB）。只在「纯回声段」算才有意义。"""
    e0 = float(np.mean(before.astype(np.float64) ** 2)) + 1e-9
    e1 = float(np.mean(after.astype(np.float64) ** 2)) + 1e-9
    return 10.0 * np.log10(e0 / e1)


# ---------------------------------------------------------------- 存盘

def save_wav(path, x_i16, sr=SR):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(x_i16.tobytes())


# ---------------------------------------------------------------- 主流程

def main():
    if "--check" in sys.argv:
        list_devices()
        return 0

    secs = SEC
    if "--sec" in sys.argv:
        try:
            secs = float(sys.argv[sys.argv.index("--sec") + 1])
        except (IndexError, ValueError):
            print("--sec 后面要跟一个数字")
            return 2

    print("=== 回声消除可行性探针 ===")
    rec_f, ref_f, spk, mic = capture(secs)
    print("  输出：%s" % spk)
    print("  输入：%s" % mic)
    print("  抓取 %d 采样，%.1f 秒" % (len(rec_f), len(rec_f) / CAP_SR))

    rec = resample(rec_f, CAP_SR, SR)
    ref = resample(ref_f, CAP_SR, SR)
    n = min(len(rec), len(ref))
    rec, ref = rec[:n], ref[:n]

    # 原始两路先存盘 —— 后面不管哪一步失败，都能回头亲耳听
    save_wav(os.path.join(OUTDIR, "ref.wav"), to_i16(ref))
    save_wav(os.path.join(OUTDIR, "mic_raw.wav"), to_i16(rec))

    print("\n  电平：回环 %.1f dBFS，麦克风 %.1f dBFS" % (rms_db(ref), rms_db(rec)))
    if rms_db(ref) < -55.0:
        print("  [停] 回环几乎没有声音 —— 系统没在放东西，或者游戏走的不是这个输出设备")
        return 1
    if rms_db(rec) < -55.0:
        print("  [停] 麦克风几乎没有声音 —— 检查麦克风有没有被别的程序独占")
        return 1

    # 只看开头「纯回声」那一段估延迟，避免他的人声干扰
    head = min(int(ECHO_SEC * SR), n)
    d0, z = est_delay(rec[:head], ref[:head], SR)
    print("  互相关估的延迟：%+d 样本 = %+.1f ms（可信度 z=%.1f）" % (d0, d0 * 1000.0 / SR, z))
    if z < 8.0:
        print("  [停] 互相关没有明显峰值（z=%.1f < 8）。" % z)
        print("       麦克风里几乎收不到回环那一路 —— 这就是「没有回声可消」。")
        print("       先听 run/aec/mic_raw.wav：如果听不见游戏声，问题不在算法。")
        return 1

    engine = "speex" if "--speex" in sys.argv else "aec3"
    rec_i = to_i16(rec)

    if engine == "aec3":
        # AEC3 自带延迟估计（MatchedFilter + RenderDelayController），
        # 不需要我们预先平移，直接喂原始两路。
        print("\n  引擎：AEC3（WebRTC），自带延迟估计，喂原始两路")
        out_i = run_aec3(rec_i, to_i16(ref))
        m = min(len(out_i), head)
        score = erle(rec_i[:m], out_i[:m])
        d = 0
        print("  ERLE %.1f dB" % score)
    else:
        print("\n  引擎：SpeexDSP（pyaec），按互相关延迟对齐")
        best = None
        step = int(SCAN_MS * SR / 1000.0)
        for dd in (d0 - step, d0, d0 + step):
            ref_i = to_i16(shift_ref(ref, dd))
            cand = run_aec(rec_i[:len(ref_i)], ref_i)
            m = min(len(cand), head)
            sc = erle(rec_i[:m], cand[:m])
            print("    延迟 %+6.1f ms -> ERLE %5.1f dB" % (dd * 1000.0 / SR, sc))
            if best is None or sc > best[0]:
                best = (sc, dd, cand)
        score, d, out_i = best
        print("  选中的延迟：%+.1f ms，ERLE %.1f dB" % (d * 1000.0 / SR, score))

    # 两个引擎可能返回略短一点的结果，统一截到同长再算能量
    n2 = min(len(rec_i), len(out_i))
    rec_i, out_i = rec_i[:n2], out_i[:n2]

    # 人声有没有被削：比较「说话段」的能量变化
    talk = slice(min(int(ECHO_SEC * SR), len(rec_i) // 2), len(rec_i))
    e_before = float(np.mean(rec_i[talk].astype(np.float64) ** 2)) + 1e-9
    e_after = float(np.mean(out_i[talk].astype(np.float64) ** 2)) + 1e-9
    keep = 10.0 * np.log10(e_after / e_before)
    print("  说话段能量变化：%+.1f dB（负得太多说明人声被削了）" % keep)

    save_wav(os.path.join(OUTDIR, "mic_aec.wav"), out_i)

    print("\n  三个 wav 存到：%s" % OUTDIR)
    print("  拿播放器对比 mic_raw.wav 和 mic_aec.wav，亲耳听一遍最直观。")

    if score < 3.0:
        print("\n  结论：ERLE 太低。可能原因（按可能性排）：")
        print("    1. 前 %d 秒里你说话了，延迟估歪了" % int(ECHO_SEC))
        print("    2. 音箱音量太小，回声本来就比底噪低")
        print("    3. 麦克风根本收不到音箱（指向性/距离/降噪在起作用）")
        print("  先确认第 3 条：如果 mic_raw.wav 里几乎听不见游戏声，那就没回声可消。")
    elif score < 10.0:
        print("\n  结论：能消，但压得不多。多半是音箱音量小、或者麦克风本来就收不到多少回声。")
    else:
        print("\n  结论：消得不错。先看人声有没有被削，没被削就可以考虑工程化。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n中断")
        sys.exit(130)
    except Exception as exc:
        print("\n[失败] %s: %s" % (type(exc).__name__, exc))
        sys.exit(1)
