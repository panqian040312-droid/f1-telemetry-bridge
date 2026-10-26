# -*- coding: utf-8 -*-
"""全场抓取器：把 22 台车的逐帧数据录成一条 JSONL，供赛后解读。

为什么要有：
    《F1 25》保存的 .frr 回放是加密的（实测熵 7.997 bit/byte、固定密钥流），
    站外打不开。但回放播放时游戏照常通过 UDP 广播全场 22 台车的状态 —— 这是唯一出口。
    现有的 bridge.Recorder 只录玩家自己一台车，要做"他这个弯为什么比我快 0.3 秒"
    这种对比，必须把全场都录下来。

每台车录 12 个数：
    [车速 km/h, 油门, 刹车, 挡位, 赛道位置 m, 名次, 圈号, 进站状态, DRS,
     世界坐标 x, y, z]
    油门/刹车是 0~1 的开度，不是开关。
    后三位是世界坐标，判"并排/贴身/被挤"只能靠它 —— 赛道位置只给纵向进度。
    加 --no-motion 就只录前 9 个数。

另外单独记三类事件（游戏自己报的，不靠推算）：
    OVTK 超车（谁超谁） / COLL 碰撞（哪两台） / SCAR 安全车

体积：22 台 × 20 Hz，带坐标约 100 MB/小时，不带约 60 MB。回放只能 1x 播。

用法：
    python replaycap.py                     录到按 Ctrl+C
    python replaycap.py --hz 30             采样率（默认 20，弯道足够）
    python replaycap.py --seconds 300       录 5 分钟自动停
    python replaycap.py --out trace/x.jsonl 指定输出

文件格式（每行一个 JSON）：
    第一行  {"meta": {...赛道/赛段/总圈数/自己车号/有没有坐标...}}
    之后    {"t": 本地时间戳, "st": 游戏赛段秒数, "cars": [[12 个数] × 22]}
    插入    {"t":…, "st":…, "event":"OVTK", "overtakingVehicleIdx":3, ...}
    插入    {"lapPositions": {...}}  每圈每车名次，重建"第几圈被谁超过"用
    末尾    {"drivers": {carIdx: {name, team}}}
    读的时候先扫全文件拿走 meta / drivers / lapPositions 和事件行，
    剩下带 cars 的才是逐帧行。

只读：只监听 UDP，不发任何包，不碰游戏进程。
"""
import argparse
import json
import os
import re
import socket
import sys
import time

import packets

XML_PATH = os.path.join(os.path.expanduser("~"), "Documents", "My Games", "F1 25",
                        "hardwaresettings", "hardware_settings_config.xml")


def port_from_xml():
    """从游戏 XML 读遥测目标。这是唯一的权威来源，别信端口表。"""
    try:
        with open(XML_PATH, "r", encoding="utf-8", errors="ignore") as fh:
            txt = fh.read()
    except OSError:
        return None, None
    m = re.search(r"<udp\b[^>]*>", txt)
    if not m:
        return None, None
    tag = m.group(0)
    p = re.search(r'port="(\d+)"', tag)
    ip = re.search(r'ip="([^"]+)"', tag)
    return (int(p.group(1)) if p else None), (ip.group(1) if ip else None)


class GridCap:
    """把每帧的 22 台车合成一行，按固定频率落盘。"""

    def __init__(self, path, hz, motion=True):
        self.path = path
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.f = open(path, "w", encoding="utf-8", buffering=1)
        self.interval = 1.0 / float(hz)
        self.next_due = 0.0
        self.with_motion = motion
        self.tele = None
        self.motion = None
        self.lap = {}
        self.status = {}
        self.drivers = {}
        self.events = 0
        self.meta_done = False
        self.frames = 0
        self.nbytes = 0
        self.track = None
        self.session_type = None

    def _write(self, obj):
        line = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
        self.f.write(line + "\n")
        self.nbytes += len(line.encode("utf-8")) + 1

    def feed(self, p):
        """按包类型更新缓存。只有到采样点才会真正落盘，避免 60Hz 全写。"""
        pid = p.get("packetId")
        if pid == 0:
            self.motion = p.get("gridMotion")
        elif pid == 6:
            self.tele = p.get("gridTelemetry")
        elif pid == 2:
            for c in p.get("gridLap") or []:
                self.lap[c["carIdx"]] = c
        elif pid == 7:
            for c in p.get("gridStatus") or []:
                self.status[c["carIdx"]] = c
        elif pid == 4:
            for c in (p.get("participants") or {}).get("drivers") or []:
                self.drivers[c["carIdx"]] = {"name": c["name"], "team": c["team"]}
        elif pid == 3:
            self._write_event(p)
        elif pid == 1:
            self._write_meta(p)
        elif pid == 15:
            self._write({"lapPositions": p.get("lapPositions")})

    def _write_event(self, p):
        """超车 / 碰撞 / 安全车——缠斗的硬证据，游戏自己报的，不靠推算。"""
        code = p.get("code")
        if code not in ("OVTK", "COLL", "SCAR"):
            return
        ev = {"t": round(time.time(), 3), "st": p.get("sessionTime"), "event": code}
        for k in ("overtakingVehicleIdx", "beingOvertakenVehicleIdx",
                  "vehicle1Idx", "vehicle2Idx", "safetyCarType",
                  "safetyCarEvent", "involvesPlayer"):
            if p.get(k) is not None:
                ev[k] = p[k]
        self._write(ev)
        self.events += 1

    def _write_meta(self, p):
        if self.meta_done:
            return
        self.track = p.get("trackId")
        self.session_type = p.get("sessionTypeId")
        self._write({"meta": {
            "trackId": p.get("trackId"),
            "sessionType": p.get("sessionTypeId"),
            "totalLaps": p.get("totalLaps"),
            "trackLengthM": p.get("trackLengthM"),
            "playerCar": p.get("playerCarIndex"),
            "isSpectating": p.get("isSpectating"),
            "hasMotion": self.with_motion,
            "hz": round(1.0 / self.interval, 2),
            "recordedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        }})
        self.meta_done = True

    def tick(self, st):
        """到采样点就落一行。没有车遥测（还没进赛道）就跳过。"""
        now = time.monotonic()
        if now < self.next_due or not self.tele:
            return
        self.next_due = now + self.interval
        pos = {}
        if self.with_motion and self.motion:
            pos = {m["carIdx"]: (m["x"], m["y"], m["z"]) for m in self.motion}
        cars = []
        for t in self.tele:
            i = t["carIdx"]
            lp = self.lap.get(i) or {}
            row = [t["speedKph"], t["throttle"], t["brake"], t["gear"],
                   lp.get("lapDistanceM", -1), lp.get("position", 0),
                   lp.get("lap", 0), lp.get("pit", 0), 1 if t["drs"] else 0]
            if pos:
                # 后三位是世界坐标。判"并排"全靠它，lapDistance 判不出来。
                row.extend(pos.get(i, (0.0, 0.0, 0.0)))
            cars.append(row)
        self._write({"t": round(time.time(), 3), "st": st, "cars": cars})
        self.frames += 1

    def close(self):
        if self.drivers:
            self._write({"drivers": self.drivers})
        self.f.close()


def main():
    ap = argparse.ArgumentParser(description="录全场 22 台车的逐帧数据")
    ap.add_argument("--port", type=int, default=None, help="监听端口，默认读游戏 XML")
    ap.add_argument("--ip", default=None, help="监听地址，默认读游戏 XML")
    ap.add_argument("--hz", type=float, default=20.0, help="采样率，默认 20")
    ap.add_argument("--no-motion", action="store_true",
                    help="不录世界坐标（体积少约四成，但判不了并排/贴身）")
    ap.add_argument("--seconds", type=float, default=0.0, help="录多久，0 = 到 Ctrl+C")
    ap.add_argument("--out", default=None, help="输出文件，默认 trace/grid_时间戳.jsonl")
    a = ap.parse_args()

    xport, xip = port_from_xml()
    port = a.port or xport or 20777
    ip = a.ip or xip or "127.0.0.1"
    out = a.out or os.path.join("trace", "grid_%s.jsonl" % time.strftime("%Y%m%d_%H%M%S"))

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind((ip, port))
    except OSError as e:
        print("[X] 绑不上 %s:%d —— %s" % (ip, port, e))
        print("    bridge.py 或 MOZA Pit House 占着这个端口，先关掉再跑。")
        return 2

    cap = GridCap(out, a.hz, motion=not a.no_motion)
    print("=" * 60)
    print("全场抓取（只读，只监听不发包）")
    print("=" * 60)
    print("监听 %s:%d   采样 %g Hz   输出 %s" % (ip, port, a.hz, out))
    if a.seconds:
        print("时长 %.0f 秒" % a.seconds)
    else:
        print("按 Ctrl+C 结束\n")

    s.settimeout(1.0)
    st = 0.0
    t0 = time.time()
    last_say = t0
    try:
        while True:
            if a.seconds and time.time() - t0 >= a.seconds:
                break
            try:
                data, _ = s.recvfrom(65535)
            except socket.timeout:
                if time.time() - last_say >= 15:
                    last_say = time.time()
                    print("  …已录 %d 帧，%.1f MB" % (cap.frames, cap.nbytes / 1048576.0))
                continue
            _pid, p = packets.parse_packet(data)
            if not p:
                continue
            if p.get("sessionTime") is not None:
                st = p["sessionTime"]
            cap.feed(p)
            cap.tick(st)
            if cap.frames and cap.frames % 1200 == 0:
                print("  …已录 %d 帧，%.1f MB" % (cap.frames, cap.nbytes / 1048576.0))
                last_say = time.time()
    except KeyboardInterrupt:
        print("\n收到 Ctrl+C，收尾中……")
    finally:
        s.close()
        cap.close()

    print()
    print("=" * 60)
    print("录完：%d 帧，%.1f MB" % (cap.frames, cap.nbytes / 1048576.0))
    print("文件：%s" % out)
    if cap.frames == 0:
        print("一帧都没录到。游戏没开、回放没播，或者端口不对。")
        return 1
    print("赛道 trackId=%s  赛段 sessionType=%s  车手 %d 位"
          % (cap.track, cap.session_type, len(cap.drivers)))
    if 0 < cap.frames:
        span = cap.frames / max(a.hz, 0.1)
        print("覆盖比赛时间约 %.1f 分钟" % (span / 60.0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
