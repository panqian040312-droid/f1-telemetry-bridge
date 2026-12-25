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

失败不拦播报：没声卡、COM 拒绝、权限不够 —— 一律当没压，照常说。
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
DEFAULT_PROCS = "f1_25.exe,f1_25_dx12.exe"
DEFAULT_RATIO = 0.40

_lock = threading.RLock()
_saved = {}             # 会话实例 id -> 压低前的原始音量（本进程正压着的）
_depth = 0              # duck() 重入计数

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


# ------------------------------------------------------------------ COM 底层

HRESULT = ctypes.c_long
c_float = ctypes.c_float
c_int = ctypes.c_int
PV = ctypes.POINTER(ctypes.c_void_p)

CLSCTX_ALL = 23
DEV_STATE_ACTIVE = 1
eRENDER = 0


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
    """当前线程 CoInitializeEx 一次（STA，和常规音频会话用法一致）。有别的模式也凑合用。"""
    if getattr(_tls, "ready", False) or os.name != "nt":
        return
    _tls.ready = True
    try:
        _ole32.CoInitializeEx(None, 2)      # COINIT_APARTMENTTHREADED
    except Exception:
        pass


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
    """看一个音频会话：拿实例 id / PID / 音量，回调 fn(inst, exe, pid, level, set_level)。"""
    s2 = ctypes.c_void_p()
    hr = _vcall(sess, 0, HRESULT, (ctypes.POINTER(GUID), PV),
                ctypes.byref(IID_CTRL2), ctypes.byref(s2))
    if hr != 0 or not s2.value:
        return
    try:
        pid = wintypes.DWORD(0)
        _vcall(s2.value, 14, HRESULT, (ctypes.POINTER(wintypes.DWORD),), ctypes.byref(pid))
        raw = ctypes.c_void_p()
        hr = _vcall(s2.value, 13, HRESULT, (PV,), ctypes.byref(raw))
        inst = ctypes.wstring_at(raw.value) if (hr == 0 and raw.value) else "pid:%d" % pid.value
        if raw.value:
            _ole32.CoTaskMemFree(raw.value)
        exe = _exe_name(pid.value)
        if not exe:
            return
        vol = ctypes.c_void_p()
        hr = _vcall(s2.value, 0, HRESULT, (ctypes.POINTER(GUID), PV),
                    ctypes.byref(IID_VOL), ctypes.byref(vol))
        if hr != 0 or not vol.value:
            return
        try:
            lvl = c_float(0.0)
            if _vcall(vol.value, 4, HRESULT, (ctypes.POINTER(c_float),), ctypes.byref(lvl)) != 0:
                return

            def set_level(v):
                return _vcall(vol.value, 3, HRESULT, (c_float, ctypes.c_void_p), c_float(v), None)

            fn(inst, exe, pid.value, lvl.value, set_level)
        finally:
            _release(vol.value)
    finally:
        _release(s2.value)


def _sessions_of_device(dev, fn):
    """一台输出设备上的全部会话。"""
    mgr = ctypes.c_void_p()
    hr = _vcall(dev, 3, HRESULT, (ctypes.POINTER(GUID), wintypes.DWORD, ctypes.c_void_p, PV),
                ctypes.byref(IID_SMGR2), CLSCTX_ALL, None, ctypes.byref(mgr))
    if hr != 0 or not mgr.value:
        return
    try:
        senum = ctypes.c_void_p()
        if _vcall(mgr.value, 5, HRESULT, (PV,), ctypes.byref(senum)) != 0 or not senum.value:
            return
        try:
            cnt = c_int(0)
            if _vcall(senum.value, 3, HRESULT, (ctypes.POINTER(c_int),), ctypes.byref(cnt)) != 0:
                return
            for i in range(cnt.value):
                sess = ctypes.c_void_p()
                if _vcall(senum.value, 4, HRESULT, (c_int, PV), i, ctypes.byref(sess)) != 0:
                    continue
                if sess.value:
                    try:
                        _visit_session(sess.value, fn)
                    finally:
                        _release(sess.value)
        finally:
            _release(senum.value)
    finally:
        _release(mgr.value)


def _for_sessions(fn):
    """枚举所有在用输出设备（不只默认设备——游戏可能挂在切走前的那台上）的会话。"""
    if os.name != "nt":
        return
    _enter_com()
    enum = ctypes.c_void_p()
    hr = _ole32.CoCreateInstance(ctypes.byref(CLSID_ENUM), None, CLSCTX_ALL,
                                 ctypes.byref(IID_ENUM), ctypes.byref(enum))
    if hr != 0 or not enum.value:
        return
    try:
        coll = ctypes.c_void_p()
        hr = _vcall(enum.value, 3, HRESULT, (c_int, wintypes.DWORD, PV),
                    eRENDER, DEV_STATE_ACTIVE, ctypes.byref(coll))
        if hr != 0 or not coll.value:
            return
        try:
            n = wintypes.UINT(0)
            if _vcall(coll.value, 3, HRESULT, (ctypes.POINTER(wintypes.UINT),),
                      ctypes.byref(n)) != 0:
                return
            for i in range(n.value):
                dev = ctypes.c_void_p()
                if _vcall(coll.value, 4, HRESULT, (wintypes.UINT, PV),
                          i, ctypes.byref(dev)) != 0 or not dev.value:
                    continue
                try:
                    _sessions_of_device(dev.value, fn)
                finally:
                    _release(dev.value)
        finally:
            _release(coll.value)
    finally:
        _release(enum.value)


# ------------------------------------------------------------------ 音量操作

def _ramp(set_level, start, end, steps=4, gap=0.02):
    """渐变，不要一下子跳 —— 音量阶跃会被听成「卡了一下」。失败就算了。"""
    for i in range(1, steps + 1):
        try:
            set_level(start + (end - start) * i / steps)
        except Exception:
            return
        if i < steps:
            time.sleep(gap)


def _apply_duck(targets, r):
    hit = []

    def visit(inst, exe, pid, level, set_level):
        if exe not in targets or level <= 0.005:
            return
        _ramp(set_level, level, level * r)
        _saved[inst] = level
        hit.append(inst)

    _for_sessions(visit)
    return hit


def _apply_restore(saved):
    done = []

    def visit(inst, exe, pid, level, set_level):
        orig = saved.get(inst)
        if orig is None:
            return
        _ramp(set_level, level, orig)
        done.append(inst)

    _for_sessions(visit)
    return len(done)


def _write_state(saved):
    try:
        os.makedirs(RUNDIR, exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(saved, f)
        os.replace(tmp, STATE_FILE)
    except OSError:
        pass


def _read_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {str(k): float(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _clear_state():
    try:
        os.remove(STATE_FILE)
    except OSError:
        pass


# ------------------------------------------------------------------ 对外四个函数

def duck():
    """压低目标进程的会话音量并记住原值。返回压了几路（0 = 没找到游戏或没开）。"""
    global _depth
    with _lock:
        if _depth > 0:
            _depth += 1
            return len(_saved)
        _depth = 1
        if not enabled():
            return 0
        r = duck_ratio()
        targets = target_procs()
        if r >= 1.0 or not targets:
            return 0
        try:
            _recover_locked()               # 上次被硬杀留下的，先还原再压
            _saved.clear()
            hit = _apply_duck(targets, r)
            if hit:
                _write_state(_saved)
            return len(hit)
        except Exception:
            return 0


def restore():
    """恢复 duck() 压下去的音量。重入计数归零才真恢复。"""
    global _depth
    with _lock:
        if _depth <= 0:
            return 0
        _depth -= 1
        if _depth > 0:
            return 0
        saved = dict(_saved)
        _saved.clear()
        try:
            n = _apply_restore(saved)
        except Exception:
            n = 0
        _clear_state()
        return n


def recover():
    """把上次进程被硬杀（taskkill /F 等）没恢复的音量还给游戏。启动时或下次说话前调。"""
    with _lock:
        if _depth > 0:
            return 0
        return _recover_locked()


def _recover_locked():
    saved = _read_state()
    if not saved:
        return 0
    try:
        n = _apply_restore(saved)
    except Exception:
        n = 0
    _clear_state()
    return n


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
    """诊断用：[(实例 id, exe, pid, 音量)]。"""
    out = []

    def visit(inst, exe, pid, level, set_level):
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
