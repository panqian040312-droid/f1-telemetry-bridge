# -*- coding: utf-8 -*-
"""回放抓取探针：验证《F1 25》回放模式到底发不发 UDP 遥测。

为什么要有：
    .frr 回放文件是加密的专有格式 —— 实测熵 7.997 bit/byte（理论上限 8.0），
    前 20 KB 一个可读字符串都没有，三份不同比赛的文件在 0x10-0x2E 这 31 个字节
    上完全相同（说明用的是固定密钥流）。站外没有公开解析器。
    所以唯一能拿到回放里数据的办法是：在游戏里播一遍，同时抓 UDP。

    但"回放模式会不会发 UDP"，官方规格里没写，必须先用 60 秒验证 ——
    否则一场正赛 1x 播完要 90 分钟，白等。

用法：
    python replayprobe.py                  收 60 秒（端口自动从游戏 XML 读）
    python replayprobe.py --seconds 120    收 2 分钟
    python replayprobe.py --port 20777     手动指定端口

判读（脚本最后会自己给结论）：
    有包 + 观战=1  → 回放确实发数据，可以正式抓
    有包 + 观战=0  → 发数据，但游戏认为你在开车（那是在跑比赛，不是在放回放）
    一个包都没有   → 回放不发，改走录屏 + 手动读 HUD

只读：只监听 UDP，不发任何包，不碰游戏进程。
"""
import argparse
import collections
import os
import re
import socket
import sys
import time

import packets

# 官方 packetId → 中文名（跟 references/udp-spec-2025.md 一致）
PKG = {
    0: "Motion", 1: "Session", 2: "LapData", 3: "Event", 4: "Participants",
    5: "CarSetups", 6: "CarTelemetry", 7: "CarStatus", 8: "FinalClassification",
    9: "LobbyInfo", 10: "CarDamage", 11: "SessionHistory",
    12: "TyreSets", 13: "MotionEx", 14: "TimeTrial", 15: "LapPositions",
}

TRACK = {
    0: "墨尔本", 1: "保罗·里卡尔", 2: "上海", 3: "巴林", 4: "加泰罗尼亚",
    5: "摩纳哥", 6: "蒙特利尔", 7: "银石", 8: "霍根海姆", 9: "匈牙利",
    10: "斯帕", 11: "蒙扎", 12: "新加坡", 13: "铃鹿", 14: "阿布扎比",
    15: "奥斯汀", 16: "英特拉格斯", 17: "奥地利", 18: "索契", 19: "墨西哥城",
    20: "巴库", 21: "巴林短道", 22: "银石短道", 23: "奥斯汀短道",
    24: "铃鹿短道", 25: "河内", 26: "赞德沃特", 27: "伊莫拉",
    28: "吉达", 29: "迈阿密", 30: "拉斯维加斯", 31: "卢塞尔",
}

SESSION = {
    0: "未知", 1: "一练", 2: "二练", 3: "三练", 4: "短练习",
    5: "Q1", 6: "Q2", 7: "Q3", 8: "短排位", 9: "单圈排位",
    10: "冲刺排位1", 11: "冲刺排位2", 12: "冲刺排位3",
    13: "短冲刺排位", 14: "单圈冲刺排位",
    15: "正赛", 16: "正赛2", 17: "正赛3", 18: "计时赛",
}

WEATHER = {0: "晴", 1: "少云", 2: "阴", 3: "小雨", 4: "大雨", 5: "暴雨"}

XML_PATH = os.path.join(os.path.expanduser("~"), "Documents", "My Games", "F1 25",
                        "hardwaresettings", "hardware_settings_config.xml")


def port_from_xml():
    """从游戏的 hardware_settings_config.xml 读遥测目标。权威来源是这份文件。"""
    try:
        with open(XML_PATH, "r", encoding="utf-8", errors="ignore") as fh:
            txt = fh.read()
    except OSError:
        return None, None, None
    m = re.search(r"<udp\b[^>]*>", txt)
    if not m:
        return None, None, None
    tag = m.group(0)
    p = re.search(r'port="(\d+)"', tag)
    ip = re.search(r'ip="([^"]+)"', tag)
    rate = re.search(r'sendRate="(\d+)"', tag)
    return (int(p.group(1)) if p else None,
            ip.group(1) if ip else None,
            int(rate.group(1)) if rate else None)


def game_running():
    """查游戏进程在不在。返回 True/False，查不出来返回 None。

    为什么不直接下"0 包＝回放不发"：游戏压根没开的时候也是 0 包，
    两种情况的处理办法完全不同，必须分开说。
    """
    try:
        import subprocess
        out = subprocess.run(["tasklist"], capture_output=True, text=True,
                             timeout=10, errors="ignore").stdout
    except Exception:
        return None
    # F1 25 的可执行文件叫 F1_25.exe；老版本是 F1_2023.exe 这类，一起认
    for line in out.splitlines():
        head = line.split()[0].lower() if line.split() else ""
        if head.startswith("f1_") and head.endswith(".exe"):
            return True
    return False


def main():
    ap = argparse.ArgumentParser(description="验证 F1 25 回放模式是否发 UDP 遥测")
    ap.add_argument("--port", type=int, default=None, help="监听端口，默认读游戏 XML")
    ap.add_argument("--ip", default=None, help="监听地址，默认读游戏 XML")
    ap.add_argument("--seconds", type=float, default=60.0, help="收多久（秒）")
    a = ap.parse_args()

    xport, xip, xrate = port_from_xml()
    port = a.port or xport or 20777
    ip = a.ip or xip or "127.0.0.1"

    print("=" * 62)
    print("回放抓取探针（只读，只监听不发包）")
    print("=" * 62)
    if xport is None:
        print("游戏配置：没读到 hardware_settings_config.xml，用默认值")
    else:
        print(f"游戏配置：{xip}:{xport}  发送率 {xrate} Hz")
    print(f"本次监听：{ip}:{port}  时长 {a.seconds:.0f} 秒")
    print()

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind((ip, port))
    except OSError as e:
        print(f"[X] 绑不上 {ip}:{port} —— {e}")
        print("    多半是 bridge.py 或 MOZA Pit House 已经占着这个端口。")
        print("    先关掉它们再跑；如果要同时用 MOZA，得走转发（bridge.py 就是干这个的）。")
        return 2

    counter = collections.Counter()
    frames = set()
    uids = set()
    first_t = None
    last_t = None
    sess = None
    last_report = 0.0
    t0 = time.time()
    s.settimeout(0.5)

    print("等包中……（进游戏 → 加载回放 → 开始播放）")
    print()

    while True:
        now = time.time()
        if now - t0 >= a.seconds:
            break
        try:
            data, _addr = s.recvfrom(65535)
        except socket.timeout:
            # 每 15 秒说一句还活着，避免用户以为卡死
            if now - last_report >= 15:
                last_report = now
                print(f"  …{now - t0:5.1f}s  已收 {sum(counter.values())} 包")
            continue

        h = packets.parse_header(data)
        if h is None:
            continue
        pid = h["packetId"]
        counter[pid] += 1
        frames.add(h["frameIdentifier"])
        uids.add(h["sessionUID"])
        if first_t is None:
            first_t = now
        last_t = now

        if pid == 1:
            sess = packets.parse_session(data)

    s.close()
    return report(counter, frames, uids, first_t, last_t, t0, sess)


def report(counter, frames, uids, first_t, last_t, t0, sess):
    """把收到的结果打印成人能读的结论。返回进程退出码。"""
    elapsed = max(0.001, (last_t or t0) - (first_t or t0))
    total = sum(counter.values())

    print()
    print("=" * 62)
    print("结果")
    print("=" * 62)
    if total == 0:
        return _report_empty()

    print(f"共收到 {total} 个包，{len(frames)} 个不同的帧号，"
          f"实测 {len(frames) / elapsed:.1f} 帧/秒（跨度 {elapsed:.1f} 秒）")
    print(f"sessionUID 有 {len(uids)} 个（1 个 = 同一场，多个 = 中途重开过）")
    print()
    print("包类型分布：")
    for pid, n in sorted(counter.items()):
        print(f"  {pid:>2}  {PKG.get(pid, '?'):<18} {n:>7}")
    print()

    if not sess:
        print("→ 收到了包，但没收到包 1（SessionData），读不到赛道信息。")
        print("  可能赛段信息包正好没进来，再多收一会儿。")
        return 0

    tname = TRACK.get(sess.get("trackId"), f"未知({sess.get('trackId')})")
    sname = SESSION.get(sess.get("sessionTypeId"), f"未知({sess.get('sessionTypeId')})")
    print("赛段信息（来自包 1 SessionData）：")
    print(f"  赛道      {tname} (trackId={sess.get('trackId')})")
    print(f"  赛段      {sname} (sessionType={sess.get('sessionTypeId')})")
    print(f"  总圈数    {sess.get('totalLaps')}")
    print(f"  赛道长度  {sess.get('trackLengthM')} 米")
    print(f"  天气      {WEATHER.get(sess.get('weatherId'), sess.get('weatherId'))}  "
          f"气温 {sess.get('airTemperatureC')}℃  路温 {sess.get('trackTemperatureC')}℃")
    print(f"  观战标记  isSpectating={sess.get('isSpectating')}  "
          f"spectatorCarIndex={sess.get('spectatorCarIndex')}")
    print(f"  暂停      gamePaused={sess.get('gamePaused')}")
    print()
    print("=" * 62)
    if sess.get("isSpectating"):
        print("结论：回放模式确实在发 UDP，而且游戏自己标了 isSpectating=1。")
        print("      → 可以正式抓。用 bridge.py 录，别加 --voice（回放不该播报）。")
    else:
        print("结论：有数据，但 isSpectating=0 —— 游戏认为你在开车。")
        print("      → 如果此刻你确实在放回放，说明这一位不随回放置位；")
        print("        数据照样能用，只是没法靠这一位区分回放和实时比赛。")
    print("=" * 62)
    return 0


def _report_empty():
    """0 个包。先分清是"游戏没开"还是"回放真不发"，两种处理办法完全不同。"""
    alive = game_running()
    if alive is False:
        print("一个包都没有 —— 但《F1 25》根本没在运行。")
        print()
        print("→ 这次不算数。先把游戏开着、回放播起来，再跑一次这个脚本。")
        return 1
    if alive is None:
        print("一个包都没有（查不到进程列表，无法确认游戏是否在运行）。")
    else:
        print("一个包都没有，而游戏确实在运行。")
    print()
    print("→ 回放模式不发 UDP。三条退路：")
    print("  1. 在回放里看 HUD 手抄关键数（圈速、分段、胎况）")
    print("  2. NVIDIA 录屏 + 事后逐帧看刹车点/油门")
    print("  3. 去 Racenet 拉同一条赛道的标准行车线和幽灵车（如果这条赛道有提交过）")
    return 1


if __name__ == "__main__":
    sys.exit(main())
