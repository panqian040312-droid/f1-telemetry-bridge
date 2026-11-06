# -*- coding: utf-8 -*-
"""原始 UDP 包存档：把收到的每一帧原样写盘，供开发期回溯。

为什么要它：
    逐帧 trace 只存"我们挑出来的 23 个字段"。包 10（车损 18 个字段）、包 3（罚时）
    这些收是收了，但算完就丢 —— 2026-10-20 想补记车损和罚时，发现历史上一个字都没有。
    开发阶段存全量，以后不管发现漏解了什么，都能从原始字节里重新捞。

体积（实测口径，见 udp-coverage 那次的测算）：
    约 350 KB/s ≈ 1.2 GB/小时。够大，所以：
      · 按 512 MB 自动切文件，不会长出单个几 GB 的文件
      · 默认只在开发期开（--raw），跑正式比赛前记得关

文件格式（简单到以后用 C/Go/JS 都能读）：
    每条 = <d 时间戳（秒，double）> <H 包长（uint16）> <包长字节的原始 UDP 负载>
    .bin 结尾。一条一行是没有的，别用文本编辑器打开。

读法见 rawread.py。
"""
import os
import struct
import time

MAX_FILE = 512 * 1024 * 1024      # 单个文件 512 MB，约 25 分钟就切一次
HDR = struct.Struct("<dH")


class RawDump:
    """收到就写。写盘在后台缓冲里攒，不阻塞收包线程。"""

    def __init__(self, directory, enabled=True):
        self.dir = directory
        self.enabled = enabled
        self.f = None
        self.path = None
        self.size = 0
        self.files = 0
        self.bytes = 0
        self.packets = 0
        self.broken = False      # True = 存档已停，后面的包一包都进不去
        self.broken_why = ""
        self.dropped = 0         # broken 之后被丢掉的包数
        if enabled:
            os.makedirs(directory, exist_ok=True)
            # 不在这里 _open（改进表 P2-7）：以前一启动就建文件，
            # 结果 raw/ 里一堆 0 字节的空文件（实测 8 个里 5 个是空的）。
            # 现在第一包来了才建，没数据就不留垃圾。

    # ---------------------------------------------------------------- 内部
    def _fail(self, exc):
        """写不进去时把状态置成 broken，并当场喊一声。

        🔴 2026-11-05（改进表 P0-5）：以前 put() 整段 `except: pass`，
           文件句柄一失效（磁盘满、_open 失败、杀软占用），之后每个包都写失败、
           每个异常都被吞 —— stats() 只是不再增长，看上去一切正常，实际存档已经停了。
           宁可吵一次，也不要留一个"看着在跑、其实没写"的假象。
        """
        self.broken = True
        self.broken_why = "%s: %s" % (type(exc).__name__, exc)
        try:
            if self.f is not None:
                self.f.close()
        except Exception:
            pass
        self.f = None
        try:
            print("[原始档] 已停止存档：%s（之后收到的包不再保存）" % self.broken_why,
                  flush=True)
        except Exception:
            pass

    def _open(self):
        stamp = time.strftime("%Y%m%d_%H%M%S")
        # 🔴 文件名带 pid（改进表 P2-7）：以前是「启动时刻 + 序号」，同一秒重启
        #    就落到同一个名字上，`open(..., "wb")` 直接截断上一份。
        #    序号也逐次试到不冲突为止，双保险。
        while True:
            name = "raw_%s_%05d_%02d.bin" % (stamp, os.getpid(), self.files)
            self.path = os.path.join(self.dir, name)
            if not os.path.exists(self.path):
                break
            self.files += 1
        # 1 MB 缓冲：350 KB/s 的写入量，每秒 flush 一次就够，不会卡住 60Hz 的收包
        try:
            self.f = open(self.path, "wb", buffering=1024 * 1024)
        except OSError as exc:
            # 关键：这里不把 f 留在"已关闭的旧句柄"上，直接置 broken。
            # 以前 _rotate() 先 close 再 open，open 抛异常时 self.f 还指向已关闭文件，
            # 之后每个包都在关闭句柄上 write → ValueError → 被吞 → 永久静默停止。
            self.f = None
            self._fail(exc)
            return False
        self.size = 0
        self.files += 1
        return True

    def _rotate(self):
        try:
            self.f.close()
        except Exception:
            pass
        self.f = None
        self._open()             # 失败时 _open 内部已经把 broken 置上了

    # ---------------------------------------------------------------- 对外
    def put(self, data, t=None):
        """写一个原始包。任何异常都不该影响收包线程 —— 但也不许静默。"""
        if not self.enabled:
            return
        if self.broken:
            self.dropped += 1    # 已经报过一次了，之后只累加，不再刷屏
            return
        if self.f is None and not self._open():
            self.dropped += 1    # 第一包才建文件（见 __init__ 的注释）
            return
        try:
            ts = time.time() if t is None else t
            self.f.write(HDR.pack(ts, len(data)))
            self.f.write(data)
            self.size += HDR.size + len(data)
            self.bytes += len(data)
            self.packets += 1
            if self.size >= MAX_FILE:
                self._rotate()
        except Exception as exc:
            self._fail(exc)

    def close(self):
        """收尾：刷缓冲 + fsync，别让最后那 1 MB 停在内存里。

        改进表 P0-4：1 MB 缓冲 × 237 包/秒 ≈ 最后 4 秒的原始包会丢，而且日志没提示。
        """
        if self.f is None:
            return
        try:
            self.f.flush()
            os.fsync(self.f.fileno())
        except Exception:
            pass
        try:
            self.f.close()
        except Exception:
            pass
        self.f = None

    def stats(self):
        d = {"enabled": self.enabled, "files": self.files,
             "packets": self.packets,
             "mb": round(self.bytes / 1048576.0, 1),
             "current": os.path.basename(self.path) if self.path else None}
        if self.broken:
            d["broken"] = True           # 面板/日志一眼能看到"存档已经停了"
            d["brokenWhy"] = self.broken_why
            d["dropped"] = self.dropped
        return d

    def close(self):
        if self.f is not None:
            try:
                self.f.close()
            except Exception:
                pass
            self.f = None


if __name__ == "__main__":
    # 自检：写三个包再读回来
    import tempfile
    import rawread
    d = tempfile.mkdtemp()
    rd = RawDump(d)
    for i in range(3):
        rd.put(b"\x00\x01" * (10 + i))
    rd.close()
    items = list(rawread.iter_packets(rd.path))
    print("写入 3 条，读回 %d 条，第一条长度 %d" % (len(items), len(items[0][1])))
    assert len(items) == 3
    print("自检通过：%s" % rd.stats())
