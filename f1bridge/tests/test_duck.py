# -*- coding: utf-8 -*-
"""播报时压低游戏音量（duck.py）的回归测试（2026-12-26；含代码审查 F1~F5 返工用例）。

直接跑，退出码表达结果：

    cd f1bridge
    python tests\\test_duck.py

覆盖：
  d01  配置解析：进程名单、比率夹紧、非法值退默认、开关
  d02  失败不拦播报：关掉 / 没目标 / 重入都不抛错
  d03  状态文件读写 + 坏文件 + 不存在的会话（不依赖声卡）
  d04  真机集成：起一个循环放音的 python 进程，压低 → 恢复，别人不受影响
       （这台机器没有可用输出设备时自动 SKIP，不算失败）
  d05  审查 F2：先落盘恢复依据再动音量；写盘失败时一次都不动音量
  d06  审查 F3：渐变中途失败要当失败（退回原值、不计数）；退不回则留记录
  d07  审查 F1：restore 部分/全部失败时保留未恢复记录，之后 recover / 下次 duck() 重试
  d08  审查 F1：会话消失（扫全且没再出现）记录作废；扫描不完整则保留
  d09  审查 F4：COM 初始化 HRESULT 判定（S_OK / S_FALSE / CHANGED_MODE / 失败）
  d10  审查 F5：_depth 只在真压住时 >0；关掉 / 无目标 / 嵌套语义
  d11  留痕：压/还成功进 logs/duck.log；失败/扫描不全/坏状态文件进 logs/warnings.log（exe/pid/步骤/HRESULT/当前音量/原值）；日志写不出去不抛错
"""
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave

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


def _sess(level=1.0, exe="f1_25.exe", fail=None):
    """一条假会话：fail=None / "always" / 函数(v)->bool（返回失败 HRESULT）。"""
    return {"exe": exe, "pid": 1234, "level": level, "fail": fail, "calls": []}


class FakeScan:
    """替换 duck._for_sessions：按给定会话回放，可让 set_level 返回失败 HRESULT。"""

    def __init__(self, sessions=None, complete=True):
        self.sessions = sessions if sessions is not None else {}
        self.complete = complete        # False = 模拟 COM 中途失败（扫描不完整）
        self.on_call = None             # fn(v, st)：每次 set_level 时回调（查顺序/现场）

    def __call__(self, fn):
        for inst, st in list(self.sessions.items()):
            fn(inst, st.get("exe", ""), st.get("pid", 0), st["level"], self._setter(st))
        return self.complete

    def _setter(self, st):
        def set_level(v):
            st["calls"].append(round(v, 4))
            if self.on_call:
                self.on_call(v, st)
            f = st.get("fail")
            bad = f == "always" or (callable(f) and f(v))
            if bad:
                return 1
            st["level"] = v
            return 0
        return set_level


def _isolate(scan=None, env=None):
    """把状态文件挪到临时目录、换 _for_sessions、设环境变量。返回 (还原函数, 临时目录)。"""
    tmp = tempfile.mkdtemp(prefix="duck_")
    old = (duck.RUNDIR, duck.STATE_FILE, duck._for_sessions)
    duck.RUNDIR, duck.STATE_FILE = tmp, os.path.join(tmp, "duck.json")
    if scan is not None:
        duck._for_sessions = scan
    envs = {"F1_DUCK": "1", "F1_DUCK_PROCS": "f1_25.exe,f1_25_dx12.exe",
            "F1_DUCK_RATIO": "0.5", "F1_DUCK_LOGDIR": os.path.join(tmp, "logs")}
    if env:
        envs.update(env)
    back_env = _with_env(envs)
    duck._saved.clear()
    duck._depth = 0

    def restore():
        back_env()
        duck.RUNDIR, duck.STATE_FILE, duck._for_sessions = old
        duck._saved.clear()
        duck._depth = 0
        shutil.rmtree(tmp, ignore_errors=True)
    return restore, tmp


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
    back, _tmp = _isolate(None, {"F1_DUCK": "0"})
    try:
        with duck.game_ducked() as g:
            check("关掉时 duck()=0 且不抛错", g.n == 0, g.n)
    finally:
        back()
    back, _tmp = _isolate(FakeScan({"i1": _sess(level=1.0)}),
                          {"F1_DUCK_PROCS": "definitely-not-running.exe", "F1_DUCK_RATIO": "bad"})
    try:
        n = duck.duck()
        duck.restore()
        check("没有目标进程时返回 0", n == 0, n)
    finally:
        back()
    back, _tmp = _isolate(FakeScan({"i1": _sess(level=1.0)}), {"F1_DUCK_PROCS": "f1_25.exe"})
    try:
        n = duck.duck()
        check("同线程重入只压一次", duck.duck() == n and n == 1, n)
        duck.restore()
        duck.restore()                 # 多恢复一次不能出错
        check("多调一次 restore 无害", True)
    finally:
        back()


def d03_state_file():
    print("\n[d03 状态文件与硬杀恢复]")
    back, _tmp = _isolate(FakeScan({}, complete=True), {"F1_DUCK": "0"})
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
        back()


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
    back = _with_env({"F1_DUCK_PROCS": "python.exe", "F1_DUCK_RATIO": "0.5", "F1_DUCK": "1",
                      "F1_DUCK_LOGDIR": os.path.join(tmp, "logs")})
    duck._saved.clear()
    duck._depth = 0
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
        duck._saved.clear()
        duck._depth = 0
        shutil.rmtree(tmp, ignore_errors=True)


def d05_save_before_change():
    print("\n[d05 审查 F2：先落盘再动音量]")
    st = _sess(level=1.0)
    fake = FakeScan({"i1": st})
    snaps = []
    fake.on_call = lambda v, s: snaps.append((round(v, 3), dict(duck._read_state())))
    back, _tmp = _isolate(fake)
    try:
        n = duck.duck()
        check("压住 1 路", n == 1, n)
        check("第一次动音量前状态文件里已有原值",
              bool(snaps) and snaps[0][1].get("i1") == 1.0, snaps[:1])
        check("渐变结束停在 0.5", abs(st["level"] - 0.5) < 1e-6, st["level"])
        duck.restore()
        # 写盘失败：一次都不能动音量
        st["calls"].clear()
        st["level"] = 1.0
        old_w = duck._write_state
        duck._write_state = lambda s: False
        try:
            n = duck.duck()
        finally:
            duck._write_state = old_w
        check("写盘失败返回 0", n == 0, n)
        check("写盘失败时一次音量都没动", st["calls"] == [], st["calls"])
        check("写盘失败不留 _depth / 记录", duck._depth == 0 and not duck._saved,
              (duck._depth, duck._saved))
    finally:
        back()


def d06_ramp_failure():
    print("\n[d06 审查 F3：渐变失败当失败]")
    st = _sess(level=1.0, fail=lambda v: abs(v - 0.75) < 1e-6)   # 第 2 步失败
    back, _tmp = _isolate(FakeScan({"i1": st}))
    try:
        n = duck.duck()
        check("中途失败不算压住（返回 0）", n == 0, n)
        check("失败后立刻退回原值、最终停在 1.0",
              abs(st["level"] - 1.0) < 1e-6 and st["calls"] and st["calls"][-1] == 1.0,
              (st["level"], st["calls"]))
        check("回滚成功后状态文件清掉",
              duck._read_state() == {} and not os.path.exists(duck.STATE_FILE))
        check("_depth 保持 0", duck._depth == 0, duck._depth)
        # 压也失败、退也失败：留记录，等 restore 重试
        st2 = _sess(level=1.0, fail="always")
        duck._for_sessions = FakeScan({"i2": st2})
        n = duck.duck()
        check("退不回原值时仍记账（返回 1）", n == 1, n)
        check("记录留在文件里", duck._read_state().get("i2") == 1.0, duck._read_state())
        st2["fail"] = None
        r = duck.restore()
        check("故障解除后 restore 能还原",
              r == 1 and abs(st2["level"] - 1.0) < 1e-6, (r, st2["level"]))
    finally:
        back()


def d07_restore_keeps_failed():
    print("\n[d07 审查 F1：恢复失败保留记录可重试]")
    st1, st2 = _sess(level=0.5), _sess(level=0.4)
    st2["fail"] = "always"
    back, _tmp = _isolate(FakeScan({"i1": st1, "i2": st2}))
    try:
        duck._saved.update({"i1": 1.0, "i2": 0.8})
        duck._depth = 1
        duck._write_state({"i1": 1.0, "i2": 0.8})
        n = duck.restore()
        check("部分成功：只还原成功 1 路", n == 1, n)
        check("i1 恢复原值", abs(st1["level"] - 1.0) < 1e-6, st1["level"])
        check("失败的 i2 留在内存记录", duck._saved == {"i2": 0.8}, duck._saved)
        check("状态文件只留失败的 i2", duck._read_state() == {"i2": 0.8}, duck._read_state())
        st2["fail"] = None
        n = duck.recover()
        check("recover 重试成功", n == 1 and abs(st2["level"] - 0.8) < 1e-6,
              (n, st2["level"]))
        check("恢复后文件/记录清掉", duck._read_state() == {} and not duck._saved,
              (duck._read_state(), duck._saved))
        # 全部失败 → 两条都保留；下次 duck()（即使功能关掉）先还清遗留
        st1["level"], st2["level"] = 0.5, 0.4
        st1["fail"] = st2["fail"] = "always"
        duck._saved.update({"i1": 1.0, "i2": 0.8})
        duck._depth = 1
        duck._write_state({"i1": 1.0, "i2": 0.8})
        n = duck.restore()
        check("全部失败返回 0 且两条都保留",
              n == 0 and duck._saved == {"i1": 1.0, "i2": 0.8}
              and duck._read_state() == {"i1": 1.0, "i2": 0.8},
              (n, duck._saved, duck._read_state()))
        st1["fail"] = st2["fail"] = None
        os.environ["F1_DUCK"] = "0"
        n = duck.duck()
        check("下次 duck() 先把遗留还清（F1_DUCK=0 也照做）",
              n == 0 and abs(st1["level"] - 1.0) < 1e-6 and abs(st2["level"] - 0.8) < 1e-6
              and duck._read_state() == {} and not duck._saved,
              (n, st1["level"], st2["level"], duck._read_state()))
    finally:
        back()


def d08_gone_vs_incomplete():
    print("\n[d08 审查 F1：会话消失 vs 扫描不完整]")
    fake = FakeScan({"i-other": _sess(level=1.0, exe="other.exe")}, complete=True)
    back, _tmp = _isolate(fake)
    try:
        duck._saved["gone"] = 0.7
        duck._depth = 1
        duck._write_state({"gone": 0.7})
        n = duck.restore()
        check("扫全了但没再出现 → 当会话已结束删记录",
              n == 0 and not duck._saved and duck._read_state() == {},
              (n, duck._saved, duck._read_state()))
        fake.complete = False
        fake.sessions = {}                  # 一个会话都没见到，但扫描不完整
        duck._saved["x"] = 0.7
        duck._depth = 1
        duck._write_state({"x": 0.7})
        n = duck.restore()
        check("扫描不完整 → 保留记录等下次",
              n == 0 and duck._saved == {"x": 0.7} and duck._read_state() == {"x": 0.7},
              (n, duck._saved, duck._read_state()))
    finally:
        back()


def d09_com_init():
    print("\n[d09 审查 F4：COM 初始化判定]")
    if os.name != "nt":
        _stat["skip"] += 1
        print("  %s 非 Windows，跳过" % SKIP)
        return
    real = duck._ole32
    try:
        for rc, want in ((0, True), (1, True),
                         (duck.RPC_E_CHANGED_MODE, True), (0x80004005, False)):
            calls = {"n": 0}

            class FakeOle:
                @staticmethod
                def CoInitializeEx(_p, _m):
                    calls["n"] += 1
                    return rc

            duck._ole32 = FakeOle
            box = {}

            def run():
                box["r1"] = duck._enter_com()
                box["r2"] = duck._enter_com()

            th = threading.Thread(target=run)
            th.start()
            th.join()
            check("CoInitializeEx=0x%08X → %s（每线程只调一次）" % (rc, want),
                  box.get("r1") is want and box.get("r2") is want and calls["n"] == 1,
                  (box, calls))
    finally:
        duck._ole32 = real


def d10_depth_semantics():
    print("\n[d10 审查 F5：重入计数只在真压住时算]")
    st = _sess(level=1.0)
    back, _tmp = _isolate(FakeScan({"i1": st}))
    try:
        os.environ["F1_DUCK"] = "0"
        n = duck.duck()
        check("F1_DUCK=0：返回 0、_depth 保持 0", n == 0 and duck._depth == 0,
              (n, duck._depth))
        check("关掉时 restore 无副作用", duck.restore() == 0)
        os.environ["F1_DUCK"] = "1"
        os.environ["F1_DUCK_PROCS"] = "nope.exe"
        n = duck.duck()
        check("没有目标：返回 0、_depth 保持 0、音量没动",
              n == 0 and duck._depth == 0 and st["calls"] == [],
              (n, duck._depth, st["calls"]))
        os.environ["F1_DUCK_PROCS"] = "f1_25.exe"
        n = duck.duck()
        check("压住后 _depth=1", n == 1 and duck._depth == 1, (n, duck._depth))
        n2 = duck.duck()
        check("嵌套只压一次（第二次返回现有路数）",
              n2 == 1 and duck._depth == 2 and abs(st["level"] - 0.5) < 1e-6,
              (n2, duck._depth, st["level"]))
        check("内层 restore 不提前恢复",
              duck.restore() == 0 and duck._depth == 1 and abs(st["level"] - 0.5) < 1e-6,
              (duck._depth, st["level"]))
        check("外层 restore 真恢复",
              duck.restore() == 1 and duck._depth == 0 and abs(st["level"] - 1.0) < 1e-6,
              (duck._depth, st["level"]))
        check("多调一次 restore 无害", duck.restore() == 0)
    finally:
        back()


def _read_txt(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def d11_diagnostics_log():
    print("\n[d11 留痕：失败/恢复写进 logs 能查到）]")
    # ① 压低中途失败且退不回：warnings.log 要有 exe/pid/第几步/HRESULT
    st = _sess(level=1.0, exe="f1_25.exe", fail="always")
    back, _tmp = _isolate(FakeScan({"i1": st}))
    try:
        duck.duck()
        w = _read_txt(os.path.join(os.environ["F1_DUCK_LOGDIR"], "warnings.log"))
        check("压低失败 → warnings.log 有 [音量] 行",
              "[音量]" in w, w[:200])
        check("日志含 exe / pid / 失败步骤与 HRESULT",
              "f1_25.exe" in w and "pid=1234" in w and "第 1/4 步" in w and "0x00000001" in w, w[:400])
        check("异常同时进 duck.log（WARN）",
              "WARN " in _read_txt(os.path.join(os.environ["F1_DUCK_LOGDIR"], "duck.log")))
    finally:
        back()

    # ② 正常压住/恢复：duck.log 有明细，warnings.log 不写
    st2 = _sess(level=1.0, exe="f1_25.exe")
    back, _tmp = _isolate(FakeScan({"i2": st2}))
    try:
        duck.duck()
        duck.restore()
        d = _read_txt(os.path.join(os.environ["F1_DUCK_LOGDIR"], "duck.log"))
        w = _read_txt(os.path.join(os.environ["F1_DUCK_LOGDIR"], "warnings.log"))
        check("正常压/还进 duck.log 且不含 WARN",
              "压低 f1_25.exe pid=1234 音量 1.000 → 0.500" in d
              and "恢复 f1_25.exe pid=1234 音量 0.500 → 1.000" in d and "WARN" not in d, d)
        check("正常流程不写 warnings.log", w == "", w)
    finally:
        back()

    # ③ 还原失败：warnings.log 要有 当前音量 / 原值 / 原因 + 保留记录说明
    st3 = _sess(level=0.5, exe="f1_25.exe", fail="always")
    back, _tmp = _isolate(FakeScan({"i3": st3}))
    try:
        duck._saved["i3"] = 1.0
        duck._depth = 1
        duck._write_state({"i3": 1.0})
        duck.restore()
        w = _read_txt(os.path.join(os.environ["F1_DUCK_LOGDIR"], "warnings.log"))
        check("还原失败 → warnings.log 有当前音量/原值/重试提示",
              "恢复 f1_25.exe pid=1234 失败" in w and "当前音量 0.500" in w
              and "原值应为 1.000" in w and "重试" in w and "HRESULT" in w, w)
    finally:
        back()

    # ④ 扫描不完整：记一条"没扫全、先保留"
    fake = FakeScan({}, complete=False)
    back, _tmp = _isolate(fake)
    try:
        duck._saved["i4"] = 0.8
        duck._depth = 1
        duck._write_state({"i4": 0.8})
        duck.restore()
        w = _read_txt(os.path.join(os.environ["F1_DUCK_LOGDIR"], "warnings.log"))
        check("扫描不完整 → 日志写明没扫全、保留几条",
              "没扫全" in w and "先保留 1 条" in w, w)
        # 完整且会话消失 → duck.log 记"已结束划掉"而非 warning
        fake.complete = True
        duck._saved["i5"] = 0.8
        duck._depth = 1
        duck._write_state({"i5": 0.8})
        duck.restore()
        d = _read_txt(os.path.join(os.environ["F1_DUCK_LOGDIR"], "duck.log"))
        check("会话已结束划掉记在 duck.log", "会话已结束" in d and "i5" in d, d[-200:])
    finally:
        back()

    # ⑤ 状态文件损坏：读不了要报（提醒手动调回），不能只当空
    back, tmp = _isolate(FakeScan({}, complete=True))
    try:
        with open(duck.STATE_FILE, "w", encoding="utf-8") as f:
            f.write("{bad")
        check("坏状态文件仍返回空", duck._read_state() == {})
        w = _read_txt(os.path.join(os.environ["F1_DUCK_LOGDIR"], "warnings.log"))
        check("坏状态文件 → warnings.log 有提醒", "读不了" in w and "手动调回" in w, w)
    finally:
        back()

    # ⑥ 日志目录不可写也不能抛错（不能因为日志拦住播报/恢复）
    back, tmp = _isolate(FakeScan({}, complete=True))
    try:
        blocker = os.path.join(tmp, "notadir")
        with open(blocker, "w", encoding="utf-8") as f:
            f.write("x")
        os.environ["F1_DUCK_LOGDIR"] = blocker     # 想把 blocker 当目录用 → makedirs 失败
        duck._warn("测试：写不出去也要吞掉")
        duck._log_detail("测试：同上")
        check("日志写不出去不抛错", True)
    finally:
        back()


CASES = [d01_config, d02_no_raise, d03_state_file, d04_integration,
         d05_save_before_change, d06_ramp_failure, d07_restore_keeps_failed,
         d08_gone_vs_incomplete, d09_com_init, d10_depth_semantics, d11_diagnostics_log]


def main():
    for fn in CASES:
        fn()
    print("\n结果：%d 通过，%d 失败，%d 跳过"
          % (_stat["ok"], _stat["bad"], _stat["skip"]))
    return 0 if _stat["bad"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
