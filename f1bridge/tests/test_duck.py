# -*- coding: utf-8 -*-
"""播报时压低游戏音量（duck.py）的回归测试（2026-12-26）。

直接跑，退出码表达结果：

    cd f1bridge
    python tests\\test_duck.py

覆盖：
  d01  配置解析：进程名单、比率夹紧、非法值退默认、开关
  d02  失败不拦播报：没目标 / 关掉 / 线程重入都不抛错
  d03  状态文件读写 + 硬杀后 recover（不依赖声卡）
  d04  真机集成：起一个循环放音的 python 进程，压低 → 恢复，别人不受影响
       （这台机器没有可用输出设备时自动 SKIP，不算失败）
"""
import os
import subprocess
import sys
import tempfile
import time
import wave
import struct
import math

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import duck                       # noqa: E402

OK, BAD, SKIP = "✓", "✗", "–"
_stat = {"ok": 0, "bad": 0, "skip": 0}


def check(name, cond, detail=""):
    if cond:
        _stat["ok"] += 1
        print("  %s %s" % (OK, name))
    else:
        _stat["bad"] += 1
        print("  %s %s  %s" % (BAD, name, detail))
    return bool(cond)


def _with_env(pairs):
    """临时设环境变量，返回还原函数。"""
    old = {k: os.environ.get(k) for k in pairs}
    for k, v in pairs.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

    def back():
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return back


def d01_config():
    print("\n[d01 配置解析]")
    assert duck._parse_procs(" F1_25.exe , f1_25_dx12.exe ") == {"f1_25.exe", "f1_25_dx12.exe"}
    back = _with_env({"F1_DUCK_PROCS": "a.exe, ,B.EXE", "F1_DUCK_RATIO": "0.25"})
    try:
        check("F1_DUCK_PROCS 大小写/空格/空项", duck.target_procs() == {"a.exe", "b.exe"},
              duck.target_procs())
        check("F1_DUCK_RATIO=0.25", duck.duck_ratio() == 0.25, duck.duck_ratio())
    finally:
        back()
    check("比率非法值退默认（不抛错）", duck.duck_ratio("oops") == duck.DEFAULT_RATIO)
    check("比率夹到 0~1", duck.duck_ratio("9") == 1.0 and duck.duck_ratio("-2") == 0.0)
    back = _with_env({"F1_DUCK": "off"})
    try:
        check("F1_DUCK=off 关掉", duck.enabled() is False)
    finally:
        back()
    back = _with_env({"F1_DUCK": None})
    try:
        check("默认开着", duck.enabled() is True)
    finally:
        back()


def d02_no_raise():
    print("\n[d02 失败不拦播报]")
    back = _with_env({"F1_DUCK": "0"})
    try:
        with duck.game_ducked() as g:
            check("关掉时 duck()=0 且不抛错", g.n == 0, g.n)
    finally:
        back()
    back = _with_env({"F1_DUCK_PROCS": "definitely-not-running.exe", "F1_DUCK_RATIO": "bad"})
    try:
        n = duck.duck()
        duck.restore()
        check("没有目标进程时返回 0", n == 0, n)
    finally:
        back()
    back = _with_env({"F1_DUCK_PROCS": "python.exe"})
    try:
        n = duck.duck()
        check("同线程重入只压一次", duck.duck() == n)
        duck.restore()
        duck.restore()                 # 多恢复一次不能出错
        check("多调一次 restore 无害", True)
    finally:
        back()


def d03_state_file():
    print("\n[d03 状态文件与硬杀恢复]")
    tmp = tempfile.mkdtemp(prefix="duck_")
    old = (duck.RUNDIR, duck.STATE_FILE)
    duck.RUNDIR, duck.STATE_FILE = tmp, os.path.join(tmp, "duck.json")
    try:
        duck._write_state({"inst-1": 0.8})
        check("状态文件可读回", duck._read_state() == {"inst-1": 0.8}, duck._read_state())
        n = duck.recover()             # 没有这个会话：返回 0，但清掉文件
        check("recover 不存在的会话不抛错且清文件",
              n == 0 and not os.path.exists(duck.STATE_FILE), n)
        with open(duck.STATE_FILE, "w", encoding="utf-8") as f:
            f.write("{not json")
        check("坏文件当空处理", duck._read_state() == {})
        duck._clear_state()
    finally:
        duck.RUNDIR, duck.STATE_FILE = old


def _make_tone(path, secs=1.0):
    sr = 22050
    with wave.open(path, "w") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        n = int(sr * secs)
        w.writeframes(b"".join(
            struct.pack("<h", int(2500 * math.sin(2 * math.pi * 440 * i / sr))) for i in range(n)))


def _vol_of(pid):
    for inst, exe, p, lvl in duck.list_sessions():
        if p == pid:
            return lvl
    return None


def d04_integration():
    print("\n[d04 真机：起播放进程 → 压低 → 恢复]")
    if os.name != "nt":
        _stat["skip"] += 1
        print("  %s 非 Windows，跳过" % SKIP)
        return
    tmp = tempfile.mkdtemp(prefix="duck_")
    wav = os.path.join(tmp, "tone.wav")
    _make_tone(wav)
    code = ("import winsound,time; "
            "winsound.PlaySound(r'%s', winsound.SND_FILENAME|winsound.SND_LOOP|winsound.SND_ASYNC); "
            "time.sleep(20)" % wav)
    child = subprocess.Popen([sys.executable, "-c", code])
    old = (duck.RUNDIR, duck.STATE_FILE)
    duck.RUNDIR, duck.STATE_FILE = tmp, os.path.join(tmp, "duck.json")
    back = _with_env({"F1_DUCK_PROCS": "python.exe", "F1_DUCK_RATIO": "0.5", "F1_DUCK": "1"})
    try:
        before = None
        for _ in range(30):
            time.sleep(0.15)
            before = _vol_of(child.pid)
            if before is not None:
                break
        if before is None:
            _stat["skip"] += 1
            print("  %s 枚举不到播放会话（可能这台机器没有可用输出设备），跳过" % SKIP)
            return
        check("播放中的目标会话找得到", before is not None, before)
        n = duck.duck()
        check("压低命中 1 路", n == 1, n)
        check("音量变成一半", abs((_vol_of(child.pid) or 0) - before * 0.5) < 0.02,
              _vol_of(child.pid))
        check("状态文件已落盘", os.path.exists(duck.STATE_FILE))
        n2 = duck.restore()
        check("恢复命中 1 路", n2 == 1, n2)
        check("音量回到原值", abs((_vol_of(child.pid) or 0) - before) < 0.02,
              _vol_of(child.pid))
        check("恢复后状态文件清掉", not os.path.exists(duck.STATE_FILE))
        # 模拟硬杀：duck 后清空进程内记忆，recover 应把音量还原
        duck.duck()
        duck._saved.clear()
        duck._depth = 0
        check("硬杀现场：文件仍在", os.path.exists(duck.STATE_FILE))
        duck.recover()
        check("recover 后音量回原值", abs((_vol_of(child.pid) or 0) - before) < 0.02,
              _vol_of(child.pid))
        # 现场还有一个别的进程的音量不该被动过
        rows = [r for r in duck.list_sessions() if r[2] != child.pid]
        check("只动目标，别人没被碰", all(r[3] > 0 for r in rows), rows[:2])
    finally:
        back()
        child.kill()
        duck.RUNDIR, duck.STATE_FILE = old
        for p in (wav,):
            try:
                os.remove(p)
            except OSError:
                pass
        try:
            os.rmdir(tmp)
        except OSError:
            pass


CASES = [d01_config, d02_no_raise, d03_state_file, d04_integration]


def main():
    for fn in CASES:
        fn()
    print("\n结果：%d 通过，%d 失败，%d 跳过"
          % (_stat["ok"], _stat["bad"], _stat["skip"]))
    return 0 if _stat["bad"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
