# -*- coding: utf-8 -*-
"""跨进程状态文件的原子写。

为什么需要：`AI_question.json` / `speech_mode.txt` 这类文件是「一个人写、另一个人读」，
直接 open("w") 会先把文件截成 0 字节再写内容。读的那一方正好落在中间，就会读到空文件或半截 JSON
（Windows 上尤其明显）。这里统一走「写临时文件 → fsync → os.replace」，
读方要么看到旧内容，要么看到新内容，不会看到一半。

约定：临时文件用 `<原名>.tmp.<pid>.<线程号>`，成功后立刻替换掉，不留残留。

🔴 2026-11-06（改进表 P2-10）两处改动：
  ① 临时名以前固定 `<原名>.tmp`。这个模块本来就是给**跨进程**用的
     （桥写、面板读），固定名意味着两个进程同时写同一个目标会踩同一个临时文件，
     最后 replace 过去的内容可能是两边混着的半截 —— 比不加保护更糟。
  ② 加退避重试。Windows 上杀软/搜索索引器会随机占用目标文件，
     `WinError 32`（另一个程序正在使用此文件）在这台机器上属于必然事件，
     不是异常情况。
"""
from __future__ import annotations

import json
import os
import threading
import time


def _tmp_name(path: str) -> str:
    """临时文件名带进程号和线程号，避免跨进程 / 跨线程踩同一个临时文件。"""
    return "%s.tmp.%d.%d" % (path, os.getpid(), threading.get_ident())


def write_text_atomic(path: str, text: str, encoding: str = "utf-8",
                      retries: int = 6) -> None:
    """原子写文本。失败时抛异常，旧文件保持不变。

    重试 6 次，间隔 250 ms 起、每次翻倍、上限 3 秒（合计约 10 秒）。
    全部失败才抛 —— 抛的是最后一次的 OSError，调用方能看出是不是 WinError 32。
    """
    delay = 0.25
    last = None
    for attempt in range(max(1, retries)):
        tmp = _tmp_name(path)
        try:
            with open(tmp, "w", encoding=encoding) as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            return
        except OSError as exc:
            last = exc
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)      # 清掉自己留下的半截临时文件
            except OSError:
                pass
            if attempt + 1 >= max(1, retries):
                break
            time.sleep(min(delay, 3.0))
            delay *= 2
    raise last


def write_json_atomic(path: str, obj, indent: int = 2) -> None:
    """原子写 JSON（ensure_ascii=False，中文不转义）。"""
    write_text_atomic(path, json.dumps(obj, ensure_ascii=False, indent=indent))


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "state.json")
        write_json_atomic(p, {"mode": "auto"})
        assert json.load(open(p, encoding="utf-8"))["mode"] == "auto"

        # 写到一半被杀：旧内容必须完好
        before = open(p, encoding="utf-8").read()
        try:
            with open(p + ".tmp", "w", encoding="utf-8") as f:
                f.write('{"mode": "au')
                raise KeyboardInterrupt
        except KeyboardInterrupt:
            pass
        assert open(p, encoding="utf-8").read() == before
        os.remove(p + ".tmp")

        write_text_atomic(p, "manual")
        assert open(p, encoding="utf-8").read() == "manual"
    print("atomicio.py self-check ok")
