# -*- coding: utf-8 -*-
"""
改 F1 25 的 UDP 遥测端口（直接改游戏的配置文件，不用在游戏里一格格按）

为什么要这个工具：
    游戏里那个端口是用 ◀ ▶ 一格格调的。从 22027 调到 20777 要按 1250 下，不现实。
    游戏的这个设置就存在 hardware_settings_config.xml 里，改文件等价，而且一次到位。

为什么必须先关游戏：
    游戏退出时会把这份配置文件整个重写一遍。游戏开着的时候改，退出就被覆盖了。

用法（在本文件夹下）：
    python set-port.py --show          只看现在是多少
    python set-port.py 20777           改成 20777
    python set-port.py 20777 --force   游戏开着也硬改（不推荐，会被覆盖）
"""

import argparse
import datetime
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKUP_DIR = os.path.join(os.path.dirname(HERE), "backup")


def find_config():
    """找游戏的遥测配置文件。用户目录可能被 OneDrive 重定向，所以几个位置都试。"""
    cands = []
    home = os.path.expanduser("~")
    for base in (os.path.join(home, "Documents"),
                 os.path.join(home, "OneDrive", "Documents"),
                 os.path.join(home, "OneDrive", "文档"),
                 os.path.join(home, "文档")):
        p = os.path.join(base, "My Games", "F1 25", "hardwaresettings",
                         "hardware_settings_config.xml")
        if os.path.exists(p):
            cands.append(p)
    return cands


def read_udp_tag(path):
    """返回 (完整<udp>标签, 在文件里的起始位置, 原始字节)"""
    raw = open(path, "rb").read()
    m = re.search(rb"<udp\b[^>]*>", raw)
    if not m:
        return None, None, raw
    return m.group(0).decode("utf-8", "replace"), m.start(), raw


def field(tag, name):
    m = re.search(name + r'="([^"]*)"', tag)
    return m.group(1) if m else "?"


def game_running():
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq F1_25.exe", "/NH"],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=10).stdout
        return "F1_25" in out
    except Exception:
        return False


def show(paths):
    if not paths:
        print("没找到 F1 25 的配置文件。")
        print("  游戏从没启动过就不会有这个文件 —— 先启动一次游戏再来看。")
        return 1
    for p in paths:
        tag, _pos, _raw = read_udp_tag(p)
        print("配置文件：%s" % p)
        if tag is None:
            print("  里面没有 <udp> 那一行")
            continue
        print("  %s" % tag)
        print()
        print("  UDP 遥测    %s" % field(tag, "enabled"))
        print("  广播模式    %s" % field(tag, "broadcast"))
        print("  IP 地址     %s" % field(tag, "ip"))
        print("  端口        %s" % field(tag, "port"))
        print("  发送率      %s" % field(tag, "sendRate"))
        print("  赛制        %s" % field(tag, "format"))
    return 0


def set_port(port, force):
    paths = find_config()
    if not paths:
        print("没找到 F1 25 的配置文件。")
        return 1
    if game_running() and not force:
        print("游戏还在运行（F1_25.exe）。")
        print("游戏退出时会把这份配置整个重写，现在改等于白改。")
        print()
        print("请先完全退出 F1 25，再跑一次这条命令。")
        print("（真要在游戏开着时改，加 --force，但退出后会被覆盖）")
        return 1

    ok = 0
    for p in paths:
        tag, pos, raw = read_udp_tag(p)
        if tag is None:
            print("%s：里面没有 <udp> 那一行，跳过" % p)
            continue
        old = field(tag, "port")

        # 备份（用户习惯：改之前先留一份）
        os.makedirs(BACKUP_DIR, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        bak = os.path.join(BACKUP_DIR, "hardware_settings_config_%s.xml" % stamp)
        shutil.copy2(p, bak)

        # 只改 <udp> 标签里的 port，不碰文件里别的地方
        m = re.search(rb"<udp\b[^>]*>", raw)
        new_tag = re.sub(rb'port="\d+"', b'port="%d"' % port, m.group(0), count=1)
        out = raw[:m.start()] + new_tag + raw[m.end():]
        with open(p, "wb") as f:
            f.write(out)

        # 复核
        tag2, _p2, _r2 = read_udp_tag(p)
        got = field(tag2, "port")
        print("配置文件：%s" % p)
        print("  端口  %s  →  %s   %s" % (old, got, "✓" if got == str(port) else "✗ 没改成"))
        print("  备份  %s" % bak)
        ok += 1 if got == str(port) else 0

    if ok:
        print()
        print("下一步：")
        print("  1. 双击 start-bridge.cmd（横幅里的「游戏配置」应变成 ✓ 已指向本桥）")
        print("  2. 启动 F1 25")
        print()
        print("提醒：以后在 MOZA Pit House 里点「一键配置」，它会把端口写回原来的值。")
        print("      真被写回去了，再跑一次这条命令就行。")
    return 0 if ok else 1


def set_broadcast(on, force=False):
    """把游戏 XML 里的 <udp broadcast="true/false"> 改掉。

    为什么要单独一个开关：广播模式（游戏一份、MOZA 与桥各收一份）是做
    「两路同时收、逐帧比对」的唯一办法，但 `broadcast` 这个字段没法在游戏 UI 里点，
    set-port.py 之前也只能改端口。改错了桥就零包，所以这里带备份、带游戏检测。

    ⚠️ 和改端口一样：游戏退出时才写这个文件，所以必须先退游戏。
    """
    paths = find_config()
    if not paths:
        print("没找到 F1 25 的配置文件。")
        return 1
    if game_running() and not force:
        print("游戏还在运行（F1_25.exe）。游戏退出时会重写这份配置，现在改等于白改。")
        return 1
    want = b"true" if on else b"false"
    ok = 0
    for p in paths:
        tag, pos, raw = read_udp_tag(p)
        if tag is None:
            print("%s：没有 <udp> 那一行，跳过" % p)
            continue
        # tag 是 str（read_udp_tag 已经 decode 过），别混 bytes/str
        new_tag = re.sub(r'broadcast="(true|false)"', 'broadcast="%s"' % want.decode(), tag)
        if new_tag == tag:
            new_tag = tag.replace("<udp ", '<udp broadcast="%s" ' % want.decode(), 1)
        if new_tag == tag:
            print("%s：<udp> 里没有 broadcast 字段，改不了" % p)
            continue
        os.makedirs(BACKUP_DIR, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        bak = os.path.join(BACKUP_DIR, "hardware_settings_config_%s.xml" % stamp)
        open(bak, "wb").write(raw)
        open(p, "wb").write(raw[:pos] + new_tag.encode("utf-8") + raw[pos + len(tag):])
        print("%s：broadcast → %s（备份 %s）" % (os.path.basename(p), want.decode(), os.path.basename(bak)))
        ok += 1
    if ok:
        print()
        print("下一步：开游戏跑一节练习/排位，同时用两种方式收包做逐帧比对。")
    return 0 if ok else 1


def set_telemetry(mode, force=False):
    """改 <udp yourTelemetry="restricted|public">。

    为什么要在意：Pit House 点「配置」会把它写成 public —— 线上跑时**别人能读到你的遥测**。
    单人/练习无所谓，跑线上排位前改回 restricted。
    """
    paths = find_config()
    if not paths:
        print("没找到 F1 25 的配置文件。")
        return 1
    if game_running() and not force:
        print("游戏还在运行（F1_25.exe）。游戏退出时会重写这份配置，现在改等于白改。")
        return 1
    ok = 0
    for p in paths:
        tag, pos, raw = read_udp_tag(p)
        if tag is None:
            print("%s：没有 <udp> 那一行，跳过" % p)
            continue
        new_tag = re.sub(r'yourTelemetry="[^"]*"', 'yourTelemetry="%s"' % mode, tag)
        if new_tag == tag:
            print("%s：已经是 %s 或没有这个字段" % (os.path.basename(p), mode))
            continue
        os.makedirs(BACKUP_DIR, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        bak = os.path.join(BACKUP_DIR, "hardware_settings_config_%s.xml" % stamp)
        open(bak, "wb").write(raw)
        open(p, "wb").write(raw[:pos] + new_tag.encode("utf-8") + raw[pos + len(tag):])
        print("%s：yourTelemetry → %s（备份 %s）"
              % (os.path.basename(p), mode, os.path.basename(bak)))
        ok += 1
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description="改 F1 25 的 UDP 遥测端口")
    ap.add_argument("port", nargs="?", type=int, help="要改成的端口，如 20777")
    ap.add_argument("--show", action="store_true", help="只看当前设置，不改")
    ap.add_argument("--force", action="store_true", help="游戏开着也硬改")
    ap.add_argument("--broadcast", choices=["on", "off"],
                    help="改 XML 里的 broadcast 属性（广播模式对照实验用）")
    ap.add_argument("--telemetry", choices=["restricted", "public"],
                    help="改 yourTelemetry：restricted=别人看不到你的遥测（线上用这个）")
    args = ap.parse_args()

    paths = find_config()
    if args.broadcast:
        return set_broadcast(args.broadcast == "on", args.force)
    if args.telemetry:
        return set_telemetry(args.telemetry, args.force)
    if args.show or args.port is None:
        return show(paths)
    if not (1 <= args.port <= 65535):
        print("端口要在 1~65535 之间")
        return 1
    return set_port(args.port, args.force)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已中断。")
        sys.exit(1)
