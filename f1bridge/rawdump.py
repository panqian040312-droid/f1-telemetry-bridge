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
        if enabled:
            os.makedirs(directory, exist_ok=True)
            self._open()

    # ---------------------------------------------------------------- 内部
    def _open(self):
        stamp = time.strftime("%Y%m%d_%H%M%S")
        self.path = os.path.join(self.dir, "raw_%s_%02d.bin" % (stamp, self.files))
        # 1 MB 缓冲：350 KB/s 的写入量，每秒 flush 一次就够，不会卡住 60Hz 的收包
        self.f = open(self.path, "wb", buffering=1024 * 1024)
        self.size = 0
        self.files += 1

    def _rotate(self):
        try:
            self.f.close()
        except Exception:
            pass
        self._open()

    # ---------------------------------------------------------------- 对外
    def put(self, data, t=None):
        """写一个原始包。任何异常都不该影响收包线程，所以整段吞掉。"""
        if not self.enabled or self.f is None:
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
        except Exception:
            pass

    def stats(self):
        return {"enabled": self.enabled, "files": self.files,
                "packets": self.packets,
                "mb": round(self.bytes / 1048576.0, 1),
                "current": os.path.basename(self.path) if self.path else None}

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
