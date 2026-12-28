# -*- coding: utf-8 -*-
"""直接读方向盘/手柄上的物理按键，不需要 JoyToKey 之类的映射软件。

为什么能用：
    Windows 老接口 winmm 的 joyGetPosEx 对 **DirectInput 设备也有效**。
    MOZA 在 PC 模式下面是 DirectInput，XInput 读不到（之前试过），
    但 joyGetPosEx 能拿到它 32 个按钮的位掩码。

    → 所以"按方向盘上的键说话"这件事，零安装就能做到，
      不需要把按钮映射成键盘键，也不需要 F13 这种怪键。

用法：
    python wheel.py --list            列出所有设备（编号、名字、按钮数、在不在线）
    python wheel.py --probe           挨个按你的方向盘按钮，它告诉你每个是几号
    python wheel.py --probe --device 0
    python wheel.py --watch 3         盯着 3 号键，按一下报一次（验证手感）

配合语音助手（推荐先 --probe 找到按钮号）：
    .venv\\Scripts\\python listen.py --ptt-button 3
"""

import argparse
import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes as w

winmm = ctypes.WinDLL("winmm", use_last_error=True)

JOYERR_NOERROR = 0
JOY_RETURNALL = 0xFF


class JOYCAPSW(ctypes.Structure):
    _fields_ = [("wMid", w.WORD), ("wPid", w.WORD),
                ("szPname", w.WCHAR * 32),
                ("wXmin", w.UINT), ("wXmax", w.UINT),
                ("wYmin", w.UINT), ("wYmax", w.UINT),
                ("wZmin", w.UINT), ("wZmax", w.UINT),
                ("wNumButtons", w.UINT), ("wPeriodMin", w.UINT),
                ("wPeriodMax", w.UINT),
                ("wRmin", w.UINT), ("wRmax", w.UINT),
                ("wUmin", w.UINT), ("wUmax", w.UINT),
                ("wVmin", w.UINT), ("wVmax", w.UINT),
                ("wCaps", w.UINT), ("wMaxAxes", w.UINT),
                ("wNumAxes", w.UINT), ("wMaxButtons", w.UINT),
                ("szRegKey", w.WCHAR * 32),
                ("szOEMVxD", w.WCHAR * 260)]


class JOYINFOEX(ctypes.Structure):
    _fields_ = [("dwSize", w.DWORD), ("dwFlags", w.DWORD),
                ("dwXpos", w.DWORD), ("dwYpos", w.DWORD),
                ("dwZpos", w.DWORD), ("dwRpos", w.DWORD),
                ("dwUpos", w.DWORD), ("dwVpos", w.DWORD),
                ("dwButtons", w.DWORD), ("dwButtonNumber", w.DWORD),
                ("dwPOV", w.DWORD), ("dwReserved1", w.DWORD),
                ("dwReserved2", w.DWORD)]


def devices():
    """返回 [(设备号, 名字, 按钮数, 是否在线)]"""
    out = []
    n = winmm.joyGetNumDevs()
    for i in range(min(int(n), 16)):
        caps = JOYCAPSW()
        if winmm.joyGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) != JOYERR_NOERROR:
            continue
        info = JOYINFOEX()
        info.dwSize = ctypes.sizeof(info)
        info.dwFlags = JOY_RETURNALL
        online = winmm.joyGetPosEx(i, ctypes.byref(info)) == JOYERR_NOERROR
        out.append((i, caps.szPname, int(caps.wNumButtons), online))
    return out


def buttons(dev=0):
    """当前按下的按钮位掩码。读不到返回 None。"""
    info = JOYINFOEX()
    info.dwSize = ctypes.sizeof(info)
    info.dwFlags = JOY_RETURNALL
    if winmm.joyGetPosEx(dev, ctypes.byref(info)) != JOYERR_NOERROR:
        return None
    return int(info.dwButtons)


def pressed_numbers(mask):
    """位掩码 → 按钮编号列表（1 开始，和方向盘上的第几个键对得上）"""
    if not mask:
        return []
    return [i + 1 for i in range(32) if mask & (1 << i)]


class Watcher(threading.Thread):
    """后台盯着某个按钮，按一下调一次 on_press。

    为什么要独立线程：录音是阻塞的，按键要在录音期间也能被看见。
    """

    def __init__(self, button, on_press=None, device=0, poll=0.03):
        super().__init__(daemon=True)
        self.button = int(button)
        self.device = int(device)
        self.poll = poll
        self.on_press = on_press
        self._want = threading.Event()
        self._stop = False
        self.alive = True

    def arm(self):
        """等下一次按下（阻塞）"""
        self._want.clear()
        while not self._want.is_set():
            # 方向盘拔了（run() 会把 alive 置 False）就立刻返回，别在这里死等
            if self._stop or not self.alive:
                return False
            time.sleep(0.02)
        return True

    def stop(self):
        self._stop = True
        self._want.set()

    def run(self):
        bit = 1 << (self.button - 1)
        was = False
        while not self._stop:
            mask = buttons(self.device)
            if mask is None:
                self.alive = False
                time.sleep(0.5)
                continue
            self.alive = True
            now = bool(mask & bit)
            if now and not was:                 # 只在"刚按下"时触发，按住不连发
                self._want.set()
                if self.on_press:
                    try:
                        self.on_press()
                    except Exception:
                        pass
            was = now
            time.sleep(self.poll)


def _main():
    ap = argparse.ArgumentParser(description="读方向盘按键（winmm joyGetPosEx，零安装）")
    ap.add_argument("--list", action="store_true", help="列出设备")
    ap.add_argument("--probe", action="store_true", help="挨个按按钮，报编号")
    ap.add_argument("--watch", type=int, metavar="N", help="盯着 N 号键")
    ap.add_argument("--device", type=int, default=0, help="设备号（默认 0）")
    ap.add_argument("--seconds", type=float, default=20, help="观察多少秒（默认 20）")
    ap.add_argument("--pick", action="store_true",
                    help="按一下你想用来说话的键，把它记进 ptt.txt（以后启动自动用它）")
    args = ap.parse_args()

    if args.pick:
        out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ptt.txt")
        print("\n按一下你想用来通话的那个键（游戏里不常用的，比如 S1 或旋钮按下）。")
        print("等你按…（Ctrl+C 取消）\n")
        last = buttons(args.device) or 0
        while True:
            mask = buttons(args.device)
            if mask is None:
                print("读不到设备 %d" % args.device)
                return 1
            new = mask & ~last
            if new:
                n = pressed_numbers(new)[0]
                with open(out, "w", encoding="utf-8") as f:
                    f.write(str(n) + "\n")
                print("  记下了：按钮 %d" % n)
                print("  已写入 %s" % out)
                print("  下次 start-all.cmd 起来，按这个键就能说话。")
                return 0
            last = mask
            time.sleep(0.02)

    devs = devices()
    if not devs:
        print("没找到任何游戏控制器。方向盘插好了吗？切到 PC 模式了吗？")
        return 1

    if args.list or not (args.probe or args.watch):
        print("设备列表：")
        for i, name, nb, online in devs:
            print("  %d  %-34s 按钮 %2d 个  %s"
                  % (i, name, nb, "在线" if online else "离线（没连/在睡眠）"))
        print("\n用 --probe 找按钮号：python wheel.py --probe")

    if args.probe:
        print("\n现在开始按方向盘上的按钮，我告诉你每个是几号。")
        print("（%.0f 秒内，全部按钮都按一遍）\n" % args.seconds)
        seen = {}
        t0 = time.time()
        last = 0
        while time.time() - t0 < args.seconds:
            mask = buttons(args.device)
            if mask is None:
                print("  读不到设备 %d" % args.device)
                return 1
            new = mask & ~last
            for n in pressed_numbers(new):
                if n not in seen:
                    seen[n] = time.time() - t0
                    print("  按钮 %-2d   （%.1f 秒时按的）" % (n, seen[n]))
            last = mask
            time.sleep(0.02)
        print("\n一共认到 %d 个按钮：%s" % (len(seen), sorted(seen)))
        if seen:
            print("挑一个游戏里不常用的，然后用：")
            print("  .venv\\Scripts\\python listen.py --ptt-button %d" % sorted(seen)[0])
        return 0

    if args.watch:
        print("盯着按钮 %d（%.0f 秒）。按一下应该打印一行。" % (args.watch, args.seconds))
        bit = 1 << (args.watch - 1)
        t0 = time.time()
        was = False
        while time.time() - t0 < args.seconds:
            mask = buttons(args.device) or 0
            now = bool(mask & bit)
            if now and not was:
                print("  ✓ 按钮 %d 按下（%.1f 秒）" % (args.watch, time.time() - t0))
            elif was and not now:
                print("    松开")
            was = now
            time.sleep(0.02)
        return 0
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(_main())
