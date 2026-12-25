# -*- coding: utf-8 -*-
"""播报时压低游戏音量 —— 只动 Windows「音量合成器」里游戏那一路的滑块。

为什么这么干：
    车里引擎 + 轮胎风噪 + 电台，TTS 响度已经提到顶还是会被盖住一点。
    说话时把游戏那一路压到 40%，人声不用开很大就听清；说完立刻回原值。
    走的是 Windows Core Audio 的 ISimpleAudioVolume —— 等价于你在音量合成器里
    拖那个应用的滑块，不注入、不读游戏内存、不改文件，和遥测只读同一条红线。

怎么找游戏：
    枚举所有在用输出设备上的音频会话 → PID 查 exe 名 → 在名单里才动。
    默认名单 F1_25.exe / F1_25_DX12.exe，可用 F1_DUCK_PROCS 覆盖（逗号分隔，
    换个播放器也能拿来测这个功能）。

为什么手写 ctypes COM，不用 pycaw：
    桥跑的那份 Python 和治理脚本那份版本不同，pycaw 要各装一遍
    还拖 comtypes/psutil。这里只用 5 个接口、7 个虚表槽，纯标准库两个版本通吃。

恢复安全（2026-12-26 代码审查 F1~F5 返工）：
    · 先把原音量写进 run/duck.json 再动音量；写盘失败就不压（音量原样）。
    · 每步 SetMasterVolume 都查 HRESULT；压到一半失败立刻退回原值，退不回就留记录。
    · restore 只删"真正还原成功 / 确认会话已结束"的记录；失败或扫描没走全的都留着，
      下次 duck()/restore()/recover() 会先重试，不会把原音量的依据弄丢。
    · 重入计数只在真压住之后才算数；没目标 / 关掉 / 失败时 _depth 保持 0。

失败不拦播报：没声卡、COM 拒绝、权限不够 —— 一律当没压，照常说。
留痕（查"为什么没还回去/卡在哪"）：
    logs/warnings.log   异常事件（同一份告警流水，前缀 [音量]）：写盘失败没压、
                        压/还中途失败（第几步、HRESULT/异常）、退回失败、还原失败
                        （exe/pid/当前音量/原值）、扫描不全、记录文件损坏
    logs/duck.log       全部动作明细（含正常压/还成功、遗留记录重试、会话已结束划掉）
    写日志失败一律吞掉；日志目录可用 F1_DUCK_LOGDIR 覆盖（测试隔离用）
可调环境变量：
    F1_DUCK=0|off        关掉整个功能（默认开）
    F1_DUCK_RATIO=0.40   压到原音量的几成（0~1，默认 0.40）
    F1_DUCK_PROCS=...    要压的进程名单（默认 f1_25.exe,f1_25_dx12.exe）
"""

import ctypes
import json
import os
import sys
import threading
import time

if os.name == "nt":
    from ctypes import wintypes
else:                                   # 非 Windows：整个模块退化成一堆空操作
    wintypes = None

HERE = os.path.dirname(os.path.abspath(__file__))
RUNDIR = os.path.join(HERE, "run")
STATE_FILE = os.path.join(RUNDIR, "duck.json")
LOGDIR = os.path.join(HERE, "logs")
DUCK_LOG = os.path.join(LOGDIR, "duck.log")
WARN_LOG = os.path.join(LOGDIR, "warnings.log")
DEFAULT_PROCS = "f1_25.exe,f1_25_dx12.exe"
DEFAULT_RATIO = 0.40

_lock = threading.RLock()
_saved = {}             # 会话实例 id -> 压低前的原始音量（已压住 / 还没还原成功的都在这）
_depth = 0              # game_ducked 重入计数：只在"确实有压住的会话"时 >0


# ------------------------------------------------------------------ 配置（纯逻辑，可测）

def _parse_procs(raw):
    return {x.strip().lower() for x in (raw or "").split(",") if x.strip()}


def target_procs(raw=None):
    """要压的进程 exe 名集合（小写）。raw 给了就用 raw，否则读 F1_DUCK_PROCS。"""
    if raw is None:
        raw = os.getenv("F1_DUCK_PROCS", DEFAULT_PROCS)
    return _parse_procs(raw)


def duck_ratio(raw=None):
    """压到原音量的几成。非法值退回默认 —— 这里绝不抛错拦住播报。"""
    if raw is None:
        raw = os.getenv("F1_DUCK_RATIO", str(DEFAULT_RATIO))
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_RATIO
    return min(1.0, max(0.0, v))


def enabled():
    return os.getenv("F1_DUCK", "1").strip().lower() not in ("0", "off", "false", "no")


# ------------------------------------------------------------------ 留痕（写不出来也不能坏事）

def _log_path(which):
    """日志目录：默认 logs/，测试可用 F1_DUCK_LOGDIR 指到临时目录。"""
    base = os.getenv("F1_DUCK_LOGDIR") or LOGDIR
    return os.path.join(base, which)


def _append_line(path, line):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write("%s\t%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), line))
    except Exception:
        pass                              # 日志写不出来绝不能拦住播报或恢复


def _log_detail(msg):
    """动作明细 → logs/duck.log（压/还成功、重试、记录划掉）。"""
    _append_line(_log_path("duck.log"), msg)


def _warn(msg):
    """异常事件 → logs/duck.log + logs/warnings.log（和桥的告警流水放一起，前缀 [音量]）。"""
    _append_line(_log_path("duck.log"), "WARN " + msg)
    _append_line(_log_path("warnings.log"), "[音量] " + msg)


# ------------------------------------------------------------------ COM 底层

HRESULT = ctypes.c_long
c_float = ctypes.c_float
c_int = ctypes.c_int
PV = ctypes.POINTER(ctypes.c_void_p)

CLSCTX_ALL = 23
DEV_STATE_ACTIVE = 1
eRENDER = 0
COINIT_APARTMENTTHREADED = 2
RPC_E_CHANGED_MODE = 0x80010106


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


def _guid(text):
    import uuid
    return GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


CLSID_ENUM = _guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
IID_ENUM = _guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
IID_SMGR2 = _guid("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")
IID_CTRL2 = _guid("{bfb7ff88-7239-4fc9-8fa2-07c950be9c6d}")
IID_VOL = _guid("{87CE5498-68D6-44E5-9215-6DA47EF883D8}")

_ole32 = ctypes.windll.ole32 if os.name == "nt" else None
_kernel32 = ctypes.windll.kernel32 if os.name == "nt" else None
_tls = threading.local()

if os.name == "nt":
    _ole32.CoCreateInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.c_void_p, ctypes.c_void_p]
    _ole32.CoCreateInstance.restype = HRESULT
    _ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    _ole32.CoInitializeEx.restype = HRESULT
    _ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    _ole32.CoTaskMemFree.restype = None
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL


def _enter_com():
    """当前线程 CoInitializeEx 一次，返回这个线程能不能用 COM。

    S_OK / S_FALSE（早已初始化）= 可用；
    RPC_E_CHANGED_MODE（线程已被别人按别的套间模式初始化过）= COM 本来就能用，照样可用；
    其它失败 = 不可用，这个线程之后不再重试。
    """
    if os.name != "nt":
        return False
    state = getattr(_tls, "com", None)
    if state is not None:
        return state
    try:
        hr = _ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED) & 0xFFFFFFFF
    except Exception:
        _tls.com = False
        return False
    _tls.com = hr in (0, 1, RPC_E_CHANGED_MODE)
    return _tls.com


def _vcall(ptr, slot, restype, argtypes, *args):
    """调 COM 接口第 slot 个虚表槽。ptr 是接口指针整数值。"""
    vtbl = ctypes.c_void_p.from_address(ptr).value
    addr = ctypes.c_void_p.from_address(vtbl + slot * ctypes.sizeof(ctypes.c_void_p)).value
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(addr)(ptr, *args)


def _release(ptr):
    if ptr:
        try:
            _vcall(ptr, 2, ctypes.c_ulong, ())
        except Exception:
            pass


def _exe_name(pid):
    """PID → exe 小写文件名（如 f1_25.exe）。拿不到（系统会话 pid=0、权限）返回空串。"""
    if pid <= 0 or os.name != "nt":
        return ""
    h = _kernel32.OpenProcess(0x1000, False, pid)       # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if not _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return ""
        return os.path.basename(buf.value).lower()
    finally:
        _kernel32.CloseHandle(h)


def _visit_session(sess, fn):
    """看一个音频会话并调 fn(inst, exe, pid, level, set_level)。

    True = 读到了并回调过（系统声音会话 exe 为空串，也照样回调，让上层能记"见过这个 id"）；
    False = 这个会话没读成功 —— 上层把整次扫描记成"不完整"，
            免得没扫到的会话被误判成"已消失"而丢掉恢复记录。
    """
    s2 = ctypes.c_void_p()
    hr = _vcall(sess, 0, HRESULT, (ctypes.POINTER(GUID), PV),
                ctypes.byref(IID_CTRL2), ctypes.byref(s2))
    if hr != 0 or not s2.value:
        return False
    try:
        pid = wintypes.DWORD(0)
        if _vcall(s2.value, 14, HRESULT, (ctypes.POINTER(wintypes.DWORD),),
                  ctypes.byref(pid)) != 0:
            return False
        raw = ctypes.c_void_p()
        hr = _vcall(s2.value, 13, HRESULT, (PV,), ctypes.byref(raw))
        if hr != 0 or not raw.value:
            return False
        inst = ctypes.wstring_at(raw.value)
        _ole32.CoTaskMemFree(raw.value)
        exe = _exe_name(pid.value)
        vol = ctypes.c_void_p()
        hr = _vcall(s2.value, 0, HRESULT, (ctypes.POINTER(GUID), PV),
                    ctypes.byref(IID_VOL), ctypes.byref(vol))
        if hr != 0 or not vol.value:
            return False
        try:
            lvl = c_float(0.0)
            if _vcall(vol.value, 4, HRESULT, (ctypes.POINTER(c_float),), ctypes.byref(lvl)) != 0:
                return False

            def set_level(v):
                return _vcall(vol.value, 3, HRESULT, (c_float, ctypes.c_void_p),
                              c_float(v), None) & 0xFFFFFFFF

            fn(inst, exe, pid.value, lvl.value, set_level)
            return True
        finally:
            _release(vol.value)
    finally:
        _release(s2.value)


def _sessions_of_device(dev, fn):
    """一台输出设备上的全部会话。True = 完整走完；False = 中途 COM 失败。"""
    mgr = ctypes.c_void_p()
    hr = _vcall(dev, 3, HRESULT, (ctypes.POINTER(GUID), wintypes.DWORD, ctypes.c_void_p, PV),
                ctypes.byref(IID_SMGR2), CLSCTX_ALL, None, ctypes.byref(mgr))
    if hr != 0 or not mgr.value:
        return False
    try:
        senum = ctypes.c_void_p()
        if _vcall(mgr.value, 5, HRESULT, (PV,), ctypes.byref(senum)) != 0 or not senum.value:
            return False
        try:
            cnt = c_int(0)
            if _vcall(senum.value, 3, HRESULT, (ctypes.POINTER(c_int),), ctypes.byref(cnt)) != 0:
                return False
            ok = True
            for i in range(cnt.value):
                sess = ctypes.c_void_p()
                if _vcall(senum.value, 4, HRESULT, (c_int, PV), i, ctypes.byref(sess)) != 0:
                    ok = False
                    continue
                if sess.value:
                    try:
                        if not _visit_session(sess.value, fn):
                            ok = False
                    finally:
                        _release(sess.value)
            return ok
        finally:
            _release(senum.value)
    finally:
        _release(mgr.value)


def _for_sessions(fn):
    """枚举所有在用输出设备（不只默认设备——游戏可能挂在切走前的那台上）的会话。

    True = 完整扫完所有设备的所有会话；False = COM 中途失败 / 一台在用输出设备都没有。
    """
    if os.name != "nt" or not _enter_com():
        return False
    enum = ctypes.c_void_p()
    hr = _ole32.CoCreateInstance(ctypes.byref(CLSID_ENUM), None, CLSCTX_ALL,
                                 ctypes.byref(IID_ENUM), ctypes.byref(enum))
    if hr != 0 or not enum.value:
        return False
    ok = True
    try:
        coll = ctypes.c_void_p()
        hr = _vcall(enum.value, 3, HRESULT, (c_int, wintypes.DWORD, PV),
                    eRENDER, DEV_STATE_ACTIVE, ctypes.byref(coll))
        if hr != 0 or not coll.value:
            return False
        try:
            n = wintypes.UINT(0)
            if _vcall(coll.value, 3, HRESULT, (ctypes.POINTER(wintypes.UINT),),
                      ctypes.byref(n)) != 0:
                return False
            if n.value == 0:
                return False            # 一台输出设备都没有：不能断定会话"已消失"
            for i in range(n.value):
                dev = ctypes.c_void_p()
                if _vcall(coll.value, 4, HRESULT, (wintypes.UINT, PV),
                          i, ctypes.byref(dev)) != 0 or not dev.value:
                    ok = False
                    continue
                try:
                    if not _sessions_of_device(dev.value, fn):
                        ok = False
                finally:
                    _release(dev.value)
            return ok
        finally:
            _release(coll.value)
    finally:
        _release(enum.value)


# ------------------------------------------------------------------ 音量操作

def _ramp(set_level, start, end, steps=4, gap=0.02):
    """音量渐变。返回 (是否成功, 失败说明)；任何一步返回非 0 / 抛异常立刻停。"""
    for i in range(1, steps + 1):
        try:
            hr = set_level(start + (end - start) * i / steps)
        except Exception as e:
            return False, "第 %d/%d 步异常 %s: %s" % (i, steps, type(e).__name__, e)
        if hr != 0:
            return False, "第 %d/%d 步 SetMasterVolume 返回 HRESULT 0x%08X" % (i, steps, hr)
        if i < steps:
            time.sleep(gap)
    return True, ""


def _set_once(set_level, value):
    try:
        return set_level(value) == 0
    except Exception:
        return False


def _apply_duck(targets, r):
    """压低匹配会话。先落盘恢复记录再动音量；返回实际压住的会话 id 列表。"""
    hit = []
    write_warned = [False]

    def visit(inst, exe, pid, level, set_level):
        if exe not in targets or level <= 0.005 or inst in _saved:
            return
        pending = dict(_saved)
        pending[inst] = level
        if not _write_state(pending):
            if not write_warned[0]:     # 一次扫描只报一遍，别每个会话刷一行
                write_warned[0] = True
                _warn("写恢复记录失败（%s）：本次不压，音量没动（%s pid=%d 原音量 %.3f）"
                      % (STATE_FILE, exe, pid, level))
            return                      # 记不下恢复依据就不动音量（否则可能永久压低）
        ok, why = _ramp(set_level, level, level * r)
        if ok:
            _saved[inst] = level
            hit.append(inst)
            _log_detail("压低 %s pid=%d 音量 %.3f → %.3f（[%s]）" % (exe, pid, level, level * r, inst))
            return
        # 压到一半失败：立刻退回原值；退不回就留记录，等 restore/recover 重试
        if _set_once(set_level, level):
            _warn("压低 %s pid=%d 中途失败（%s），已退回原音量 %.3f，本次不算压住（[%s]）"
                  % (exe, pid, why, level, inst))
            if _saved:
                _write_state(_saved)
            else:
                _clear_state()
        else:
            _saved[inst] = level
            hit.append(inst)
            _warn("压低 %s pid=%d 中途失败（%s），退回原音量 %.3f 也失败 —— 已留记录，下次开口/启动重试（[%s]）"
                  % (exe, pid, why, level, inst))

    try:
        _for_sessions(visit)
    except Exception as e:
        _warn("压低时枚举音频会话异常 %s: %s" % (type(e).__name__, e))
    return hit


def _apply_restore(saved):
    """尽量把 saved 里的会话还原。返回 (done, keep)：

    done —— 已还原成功的会话 id；
    keep —— 没还原成功、或扫描没走全无法断定会话已结束的（留着下次重试）。
    扫描完整且确实没再出现的会话 = 应用已退出/会话已结束，记录作废（不算 keep）。
    """
    if not saved:
        return set(), set()
    done, failed, seen = set(), set(), set()

    def visit(inst, exe, pid, level, set_level):
        seen.add(inst)
        orig = saved.get(inst)
        if orig is None or inst in done or inst in failed:
            return
        ok, why = _ramp(set_level, level, orig)
        if ok:
            done.add(inst)
            _log_detail("恢复 %s pid=%d 音量 %.3f → %.3f（[%s]）" % (exe, pid, level, orig, inst))
        else:
            failed.add(inst)
            _warn("恢复 %s pid=%d 失败（%s）：当前音量 %.3f，原值应为 %.3f —— 已保留记录，下次开口/启动重试（[%s]）"
                  % (exe, pid, why, level, orig, inst))

    try:
        complete = _for_sessions(visit)
    except Exception as e:
        complete = False
        _warn("恢复时枚举音频会话异常 %s: %s" % (type(e).__name__, e))
    keep = set(failed)
    unseen = [inst for inst in saved if inst not in done and inst not in failed]
    if not complete:
        for inst in unseen:
            keep.add(inst)              # 没扫全：没见到不等于会话结束了
        _warn("音频会话没扫全（COM 中途失败或无在用输出设备）：先保留 %d 条记录，下次开口/启动重试（未见到 %d 条，失败 %d 条）"
              % (len(keep), len(unseen), len(failed)))
    else:
        for inst in unseen:
            _log_detail("记录 %s 的音频会话已结束（扫描完整未再出现），划掉恢复记录" % inst)
    return done, keep


def _write_state(saved):
    """原子写 run/duck.json。返回是否写成功 —— 失败时调用方不得动音量/删记录。"""
    try:
        os.makedirs(RUNDIR, exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(saved, f)
        os.replace(tmp, STATE_FILE)
        return True
    except OSError:
        return False


def _read_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {str(k): float(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError, AttributeError) as e:
        _warn("恢复记录 %s 读不了（%s: %s），按空处理 —— 如果之前压低过，游戏音量可能停在低值，请手动调回"
              % (STATE_FILE, type(e).__name__, e))
        return {}


def _clear_state():
    try:
        os.remove(STATE_FILE)
    except OSError:
        pass


def _retry_locked():
    """把 _saved 里记着的（上轮没恢复成功的 / 上次硬杀留下的）再还原一遍。返回还原路数。"""
    if not _saved:
        return 0
    snap = dict(_saved)
    done, keep = _apply_restore(snap)
    _saved.clear()
    for k in keep:
        _saved[k] = snap[k]
    if _saved:
        _write_state(_saved)
    else:
        _clear_state()
    _log_detail("遗留记录重试：还原 %d 路，仍留 %d 路待下次" % (len(done), len(_saved)))
    return len(done)


# ------------------------------------------------------------------ 对外四个函数

def duck():
    """压低目标进程的会话音量。返回本次实际压住的会话数（0 = 没找到/关掉/写盘失败）。"""
    global _depth
    with _lock:
        if _depth > 0:
            _depth += 1
            return len(_saved)
        # 先接管遗留记录：上次硬杀留下的（文件里）或上轮 restore 没成功的（内存里）
        for k, v in _read_state().items():
            _saved.setdefault(k, v)
        if _saved:
            _retry_locked()
        try:
            r = duck_ratio()
            targets = target_procs()
        except Exception:
            r, targets = 1.0, set()
        if not enabled() or r >= 1.0 or not targets:
            _depth = 1 if _saved else 0
            return 0
        before = set(_saved)
        try:
            hit = _apply_duck(targets, r)
        except Exception:
            hit = [k for k in _saved if k not in before]
        if _saved:
            _depth = 1
        return len(hit)


def restore():
    """恢复 duck() 压下去的音量。重入计数归零才真恢复；失败项保留记录等重试。"""
    global _depth
    with _lock:
        if _depth <= 0:
            return 0
        _depth -= 1
        if _depth > 0:
            return 0
        snap = dict(_saved)
        _saved.clear()
        try:
            done, keep = _apply_restore(snap)
        except Exception:
            done, keep = set(), set(snap)
        for k in keep:
            _saved[k] = snap[k]
        if _saved:
            _write_state(_saved)
        else:
            _clear_state()
        return len(done)


def recover():
    """启动 / 下次开口前调：把上次进程被硬杀（或上轮失败）没还的音量还回去。返回还原路数。"""
    with _lock:
        if _depth > 0:
            return 0
        saved = _read_state()
        if not saved:
            return 0
        for k, v in saved.items():
            _saved.setdefault(k, v)
        return _retry_locked()


class game_ducked:
    """with game_ducked(): 说话期间压低游戏，退出（含 cut 掐断、异常）恢复。绝不外抛。"""

    def __enter__(self):
        try:
            self.n = duck()
        except Exception:
            self.n = 0
        return self

    def __exit__(self, *exc):
        try:
            restore()
        except Exception:
            pass
        return False


def list_sessions():
    """诊断用：[(实例 id, exe, pid, 音量)]（只列有进程名的会话）。"""
    out = []

    def visit(inst, exe, pid, level, set_level):
        if exe:
            out.append((inst, exe, pid, round(level, 3)))

    try:
        _for_sessions(visit)
    except Exception:
        pass
    return out


# ------------------------------------------------------------------ 自检 / 命令行

def _selftest():
    assert _parse_procs(" F1_25.exe , f1_25_dx12.exe ") == {"f1_25.exe", "f1_25_dx12.exe"}
    assert _parse_procs("") == set()
    assert duck_ratio("0.3") == 0.3
    assert duck_ratio("abc") == DEFAULT_RATIO      # 非法值退回默认，不抛错
    assert duck_ratio("5") == 1.0 and duck_ratio("-1") == 0.0
    print("duck selftest ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
    elif "--duck" in sys.argv:
        targets = target_procs()
        print("目标进程:", ", ".join(sorted(targets)), "| 压到", duck_ratio())
        for row in list_sessions():
            print("  %-6s pid=%-6d vol=%.2f  %s" % (row[1], row[2], row[3], row[0][:70]))
        n = duck()
        print("已压 %d 路，3 秒后恢复…" % n)
        time.sleep(3.0)
        print("已恢复 %d 路" % restore())
    else:
        print("进程名                 PID    音量  是否目标")
        targets = target_procs()
        rows = list_sessions()
        if not rows:
            print("(枚举不到音频会话：可能没有在用输出设备，或被系统拒了)")
        for inst, exe, pid, level in rows:
            print("%-22s %-6d %.2f  %s" % (exe, pid, level, "是" if exe in targets else ""))
