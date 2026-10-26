# -*- coding: utf-8 -*-
"""
检查 apikey.txt 格式对不对 —— 只看格式，不显示内容

为什么单独做一个：
    Windows 的 set /p 读第一行，对 BOM、引号、空格、换行都敏感。
    一旦格式错了，网关会以"没鉴权"的方式启动，然后每次提问都失败，
    报错还很难懂。先跑这个，能把格式问题当场逮住。

用法：
    双击 check-apikey.cmd
    或  python check-apikey.py
"""

import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "apikey.txt")
if len(sys.argv) > 1:                 # 允许指定别的文件（测试用）
    PATH = sys.argv[1]


def main():
    print("=" * 58)
    print("  apikey.txt 格式检查")
    print("=" * 58)
    if not os.path.exists(PATH):
        print("  ✗ 文件不存在：%s" % PATH)
        return 1

    raw = open(PATH, "rb").read()
    print("  文件大小    %d 字节" % len(raw))

    if len(raw) == 0:
        print("  ✗ 空文件 —— 把 key 粘贴进第一行再保存")
        return 1

    problems = []

    # BOM（记事本/写字板/Word 有时会加）
    if raw.startswith(b"\xef\xbb\xbf"):
        problems.append("开头有 UTF-8 BOM（用记事本另存为，别用 Word/写字板）")
    elif raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        problems.append("是 UTF-16 编码（要存成 ANSI 或 UTF-8）")

    # 非 ASCII 字节
    non_ascii = sum(1 for b in raw if b > 127)
    if non_ascii:
        problems.append("有 %d 个非 ASCII 字节（key 应该全是英文数字）" % non_ascii)

    try:
        text = raw.decode("ascii", "replace")
    except Exception:
        text = ""

    lines = [l for l in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    first = lines[0] if lines else ""
    body = first.strip()

    print("  第一行长度  %d 字符" % len(first))
    if first != body:
        problems.append("第一行首尾有空白（粘贴时带进来的，会被一起传给服务端）")
    if not body:
        problems.append("第一行是空的")
    if '"' in body or "'" in body:
        problems.append("带了引号（直接把 key 粘贴进来，不要加引号）")
    if not body.startswith("ck_"):
        problems.append("不是以 ck_ 开头（可能粘错了，或者粘了别的东西）")
    if len(body) < 30:
        problems.append("太短了（%d 字符），像是没粘全" % len(body))
    extra = [l for l in lines[1:] if l.strip()]
    if extra:
        print("  下面还有 %d 行内容（set /p 只读第一行，其余会被忽略）" % len(extra))

    # 默认连首尾都不显示；真要确认粘的是哪把 key 再加 --show-hint
    if "--show-hint" in sys.argv and len(body) >= 6:
        print("  首 4 位     %s****" % body[:4])
        print("  末 2 位     ****%s" % body[-2:])

    print()
    if problems:
        print("  ✗ 有 %d 个问题：" % len(problems))
        for p in problems:
            print("     - %s" % p)
        return 1
    print("  ✓ 格式正确，可以直接启动网关（start-serve-f1.cmd）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
