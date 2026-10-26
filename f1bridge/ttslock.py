# -*- coding: utf-8 -*-
"""同一个喇叭，两套程序都想说话——得排队。

为什么需要这个：
    桥（bridge.py）自己有一套 TTS，语音助手（listen.py → voice.py）另有一套，
    两个是不同的进程，各自起一个 PowerShell 调 System.Speech。
    它们**都**遵守"只在直道说"，所以经常在同一条直道上同时开口——
    结果就是两句话叠在一起，谁也听不清。

    这里用 Windows 的文件锁（msvcrt.locking）做跨进程互斥：
    谁先抢到谁说，另一个等它说完。

设计上宁可"等一会儿"，也不要"卡死"：
    抢不到锁最多等 30 秒，超时就照说不误——总比整段播报消失好。
"""

import os
import time

try:
    import msvcrt
except ImportError:          # 非 Windows：不锁，直接说
    msvcrt = None

HERE = os.path.dirname(os.path.abspath(__file__))
LOCK_PATH = os.path.join(HERE, "run", "tts.lock")
MAX_WAIT = 30.0


class speak_lock:
    """with speak_lock(): 想说多久说多久，别人等着。"""

    def __enter__(self):
        if msvcrt is None:
            return self
        try:
            os.makedirs(os.path.dirname(LOCK_PATH), exist_ok=True)
            self.f = open(LOCK_PATH, "a+b")
            if self.f.tell() == 0:
                self.f.write(b"\0")
                self.f.flush()
            self.f.seek(0)
        except Exception:
            self.f = None
            return self

        end = time.time() + MAX_WAIT
        while True:
            try:
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
                return self
            except OSError:
                if time.time() > end:
                    return self          # 等太久了，强行说，别让播报整段消失
                time.sleep(0.05)

    def __exit__(self, *exc):
        f = getattr(self, "f", None)
        if not f:
            return False
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        except Exception:
            pass
        try:
            f.close()
        except Exception:
            pass
        return False
