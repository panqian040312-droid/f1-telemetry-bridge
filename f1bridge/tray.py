# -*- coding: utf-8 -*-
"""
系统托盘图标（纯 ctypes 调 Win32，不依赖 pystray / pywin32）

桥放到后台以后没有窗口可看，这个模块负责在通知区域放一个图标：
    - 双击     执行默认动作（打开面板）
    - 右键     弹出菜单
    - 鼠标悬停 显示状态文字

用法：
    t = TrayIcon("F1 遥测桥", icon_exe_path, "正在启动")
    t.menu = [(1, "打开遥测面板"), (2, "显示状态"), None, (9, "退出")]
    t.run(lambda cmd: ...)      # 阻塞，直到退出
"""

import ctypes
import sys
from ctypes import wintypes

user32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32
kernel32 = ctypes.windll.kernel32

# 64 位下必须声明参数/返回类型，否则句柄和 LPARAM 会被截断或溢出
LRESULT = ctypes.c_ssize_t

user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                   wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                   wintypes.HINSTANCE, wintypes.LPVOID]
user32.CreateWindowExW.restype = wintypes.HWND
user32.RegisterClassExW.restype = wintypes.WORD
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                               wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
user32.AppendMenuW.restype = wintypes.BOOL
user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
user32.TrackPopupMenu.restype = ctypes.c_int
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyMenu.argtypes = [wintypes.HMENU]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT,
                                      wintypes.WPARAM, wintypes.LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL
shell32.ExtractIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, ctypes.c_int]
shell32.ExtractIconW.restype = wintypes.HICON


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_byte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", _GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_void_p, wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM)

WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_NULL = 0x0000
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_TRAY = 0x0400 + 20          # WM_APP + 20

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
MF_STRING, MF_SEPARATOR = 0x0, 0x800
TPM_LEFTALIGN, TPM_RIGHTBUTTON = 0x0, 0x2
IDI_APPLICATION = 32512


def find_game_icon():
    """找 F1 25 的 exe，用它的图标。找不到就返回空，走系统默认图标。"""
    import os
    pats = []
    for d in "CDEFGH":
        pats += [
            "%s:\\SteamLibrary\\steamapps\\common\\F1 25\\F1_25.exe" % d,
            "%s:\\Program Files (x86)\\Steam\\steamapps\\common\\F1 25\\F1_25.exe" % d,
            "%s:\\Steam\\steamapps\\common\\F1 25\\F1_25.exe" % d,
        ]
    for p in pats:
        if os.path.exists(p):
            return p
    return ""


class TrayIcon:
    def __init__(self, title, icon_path="", tooltip=""):
        self.title = title
        self.icon_path = icon_path
        self.tooltip = tooltip[:127]
        self.menu = []                 # [(id, text) 或 None 表示分隔线]
        self.default_cmd = None
        self.on_select = None
        self.hwnd = None
        self.hicon = None
        self._nid = None
        self._wndproc = None
        self._tid = None
        self._class_name = "F1BridgeTray_%d" % id(self)

    # ---- 图标 ----
    def _load_icon(self):
        if self.icon_path:
            try:
                h = shell32.ExtractIconW(kernel32.GetModuleHandleW(None),
                                         ctypes.c_wchar_p(self.icon_path), 0)
                if h:
                    return h
            except Exception:
                pass
        try:
            return user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
        except Exception:
            return None

    # ---- 窗口过程 ----
    def _wndproc_impl(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                ev = lparam & 0xFFFF
                if ev in (WM_RBUTTONUP,):
                    self._popup()
                    return 0
                if ev == WM_LBUTTONDBLCLK:
                    if self.on_select and self.default_cmd:
                        self.on_select(self.default_cmd)
                    return 0
            elif msg == WM_COMMAND:
                cmd = wparam & 0xFFFF
                if self.on_select:
                    self.on_select(cmd)
                return 0
            elif msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            elif msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            pass
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _popup(self):
        hmenu = user32.CreatePopupMenu()
        for item in self.menu:
            if item is None:
                user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            else:
                cid, text = item
                user32.AppendMenuW(hmenu, MF_STRING, cid, text)
        # 弹菜单前必须把窗口设成前台，否则点别处菜单不消失
        user32.SetForegroundWindow(self.hwnd)
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        cmd = user32.TrackPopupMenu(hmenu, TPM_LEFTALIGN | TPM_RIGHTBUTTON,
                                    pt.x, pt.y, 0, self.hwnd, None)
        user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(hmenu)
        if cmd and self.on_select:
            self.on_select(cmd)

    # ---- 对外 ----
    def quit(self):
        """从任意线程结束托盘消息循环。

        试过两种都不行：直接 DestroyWindow（窗口只能由创建它的线程销毁）、
        PostMessage(WM_CLOSE)（跨线程投给窗口收不到）。
        可靠做法是给消息循环所在线程投一个 WM_QUIT。
        """
        try:
            if self._tid:
                user32.PostThreadMessageW(self._tid, 0x0012, 0, 0)   # WM_QUIT
        except Exception:
            pass

    def set_tooltip(self, text):
        """可以从别的线程调（定时刷新状态用）"""
        if not self._nid:
            return
        try:
            self._nid.szTip = text[:127]
            self._nid.uFlags = NIF_TIP
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid))
        except Exception:
            pass

    def notify(self, title, text):
        """气泡提示"""
        if not self._nid:
            return
        try:
            self._nid.uFlags = 0x10          # NIF_INFO
            self._nid.szInfoTitle = title[:63]
            self._nid.szInfo = text[:255]
            self._nid.dwInfoFlags = 0x1      # NIIF_INFO
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid))
        except Exception:
            pass

    def run(self, on_select, default_cmd=None):
        self.on_select = on_select
        self.default_cmd = default_cmd
        self._tid = kernel32.GetCurrentThreadId()

        hinst = kernel32.GetModuleHandleW(None)
        self._wndproc = WNDPROC(self._wndproc_impl)

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p)
        wc.hInstance = hinst
        wc.lpszClassName = self._class_name
        if not user32.RegisterClassExW(ctypes.byref(wc)):
            raise OSError("注册窗口类失败")

        # 只做一个隐藏窗口，专门收托盘消息，不显示任何界面
        self.hwnd = user32.CreateWindowExW(0, self._class_name, self.title, 0,
                                           0, 0, 0, 0, None, None, hinst, None)
        if not self.hwnd:
            raise OSError("创建隐藏窗口失败")

        self.hicon = self._load_icon()
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self.hicon
        nid.szTip = self.tooltip
        self._nid = nid
        if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            raise OSError("添加托盘图标失败")

        msg = wintypes.MSG()
        try:
            while True:
                r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            try:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
            except Exception:
                pass
            self._nid = None
