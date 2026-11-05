# -*- coding: utf-8 -*-
"""在桌面生成一个带 F1 图标的「F1控制台」快捷方式。

为什么要有这个脚本：桌面那个快捷方式是用 pylnk3 手写的 .lnk，
图标指向游戏 exe 的绝对路径。游戏换盘、或者图标被误删，快捷方式就废了 ——
那时候跑一遍这个脚本就能重建，不用再翻聊天记录。

    python desktop_icon.py            重建（默认）
    python desktop_icon.py --check    只看现有快捷方式的状态，不写文件

图标来源：F1 25 的 F1_25.exe。它不在默认位置时，用环境变量指一下：
    set F1_25_EXE=<游戏安装目录>\\F1_25.exe
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TARGET = os.path.join(HERE, "F1控制台.cmd")
DESKTOP = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")), "Desktop")
LNK = os.path.join(DESKTOP, "F1控制台.lnk")

# 图标源：优先环境变量 F1_25_EXE，否则去 Steam 库里找。
# 🔴 不写死盘符 —— 换台机器、换块盘就废了。Steam 装在哪问注册表，
#    库列表在 steamapps\libraryfolders.vdf 里，一层层查下去。
def _steam_libraries():
    try:
        import winreg
    except ImportError:
        return []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            steam = winreg.QueryValueEx(k, "SteamPath")[0]
    except OSError:
        return []
    libs = [steam.replace("/", os.sep)]
    vdf = os.path.join(libs[0], "steamapps", "libraryfolders.vdf")
    try:
        with open(vdf, encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"path"' not in line:
                    continue
                seg = line.split('"path"', 1)[1].strip().lstrip('"').rstrip('"')
                seg = seg.strip().strip('"').replace("\\\\", "\\")
                if seg and os.path.isdir(seg):
                    libs.append(seg)
    except OSError:
        pass
    return libs


def find_icon():
    p = os.environ.get("F1_25_EXE", "")
    if p and os.path.exists(p):
        return p
    for lib in _steam_libraries():
        common = os.path.join(lib, "steamapps", "common")
        if not os.path.isdir(common):
            continue
        try:
            dirs = os.listdir(common)
        except OSError:
            continue
        for d in dirs:
            if not d.upper().startswith("F1"):
                continue
            full = os.path.join(common, d)
            if not os.path.isdir(full):
                continue
            try:
                files = os.listdir(full)
            except OSError:
                continue
            for fn in files:
                low = fn.lower()
                if low.startswith("f1_") and low.endswith(".exe"):
                    cand = os.path.join(full, fn)
                    try:
                        if os.path.getsize(cand) > (1 << 20):   # 排除小工具
                            return cand
                    except OSError:
                        pass
    return None


def check():
    if not os.path.exists(LNK):
        print("快捷方式不存在：%s" % LNK)
        return False
    try:
        import pylnk3
    except ImportError:
        print("缺 pylnk3，先装：python -m pip install pylnk3")
        return False
    lnk = pylnk3.parse(LNK)
    icon = getattr(lnk, "icon", "") or ""
    icon_path = icon.split(",")[0] if icon else ""
    print("快捷方式 : %s" % LNK)
    print("图标     : %s" % (icon or "（没设）"))
    print("工作目录 : %s" % (lnk.work_dir or "（没设）"))
    ok = True
    if icon_path and not os.path.exists(icon_path):
        print("  [X] 图标源文件不存在了（游戏换盘或卸载？）")
        ok = False
    if not os.path.exists(TARGET):
        print("  [X] 启动器不存在：%s" % TARGET)
        ok = False
    if not icon:
        print("  [X] 没设图标")
        ok = False
    print("结论：" + ("正常" if ok else "需要重建（不带参数跑一遍本脚本）"))
    return ok


def build():
    try:
        import pylnk3
    except ImportError:
        print("缺 pylnk3，先装：python -m pip install pylnk3")
        return False
    if not os.path.exists(TARGET):
        print("启动器不存在：%s" % TARGET)
        return False
    icon = find_icon()
    if icon is None:
        print("找不到 F1_25.exe，快捷方式不会带图标。")
        print("用环境变量指一下再跑：set F1_25_EXE=<游戏目录>\\F1_25.exe")
    else:
        print("图标源：%s" % icon)
    os.makedirs(DESKTOP, exist_ok=True)
    lnk = pylnk3.for_file(
        TARGET,
        description="F1 25 遥测控制台",
        icon_file=icon or "",
        icon_index=0,
        work_dir=HERE,
    )
    lnk.save(LNK)
    print("已生成：%s（%d 字节）" % (LNK, os.path.getsize(LNK)))
    return True


def main():
    if "--check" in sys.argv:
        return 0 if check() else 1
    return 0 if build() and check() else 1


if __name__ == "__main__":
    sys.exit(main())
