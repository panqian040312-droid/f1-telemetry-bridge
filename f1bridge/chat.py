# -*- coding: utf-8 -*-
"""
对话窗口：直接跟 F1 语音大脑（独立网关）打字聊天

为什么要它：
    麦克风、Whisper、唤醒词那一整条链路还没搭好之前，先用这个验证"AI 这一半"通不通。
    它和 QQ 那个机器人**完全隔离**——走自己的端口 8098、自己的密码、自己的会话 id。

前置：
    先双击 start-serve-f1.cmd（自己的网关，:8098）
    再把新的 API Key 放到 f1bridge\apikey.txt 第一行

用法：
    python chat.py                     开聊
    python chat.py --speak             回答也念出来
    python chat.py --ask "要不要进站"    只问一句就退出
    python chat.py --no-telemetry      不带遥测（纯闲聊，测连通性）
"""

import argparse
import atomicio
import json
import os
import subprocess
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from listen import ask_gateway, gateway_alive  # noqa: E402
import context as rctx                            # noqa: E402

BRIDGE = "http://127.0.0.1:8765"
GATEWAY_DEFAULT = "http://127.0.0.1:8098"
PASSWORD_DEFAULT = "f1voice-2026"
AI_Q = os.path.join(HERE, "AI_question.json")
VOICE = os.path.join(HERE, "voice.py")

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def bridge_get(path):
    try:
        with _OPENER.open(BRIDGE + path, timeout=3) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def telemetry_text():
    """实时情报：交给 context.py 统一生成，别在这里再写一份（两份必然走样）"""
    return rctx.build()


def prime_telemetry(text):
    """把遥测写进 AI_question.json —— ask_gateway 会从那里读上下文"""
    try:
        snap = {"t": "", "question": "", "telemetry": text, "strategy": {}}
        atomicio.write_json_atomic(AI_Q, snap)
    except Exception as e:
        print("  [警告] 写遥测快照失败：%s" % e)


def speak(text):
    try:
        # 无窗口：python.exe 是控制台程序，直接起会闪一个黑窗并把游戏弹回桌面
        subprocess.run([sys.executable, VOICE, "--say", text],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=0x08000000 if sys.platform == "win32" else 0)
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser(description="跟 F1 语音大脑打字聊天（独立网关）")
    ap.add_argument("--gateway", default=GATEWAY_DEFAULT)
    ap.add_argument("--password", default=PASSWORD_DEFAULT)
    ap.add_argument("--conv", default="f1-chat", help="会话 id（同一个 id 会记住上下文）")
    ap.add_argument("--timeout", type=int, default=90)
    ap.add_argument("--ask", help="只问一句就退出")
    ap.add_argument("--speak", action="store_true", help="回答也念出来")
    ap.add_argument("--no-telemetry", action="store_true", help="不带遥测")
    args = ap.parse_args()

    alive = gateway_alive(args.gateway, args.password, timeout=4)
    print("=" * 60)
    print("  F1 语音大脑 · 对话窗口")
    print("  网关    %s   %s" % (args.gateway, "✓ 在跑" if alive else "✗ 连不上"))
    print("  会话    %s" % args.conv)
    if not alive:
        print()
        print("  先双击 start-serve-f1.cmd 把网关起起来（占 8098 端口）。")
        print("  还要把 API Key 放到 f1bridge\\apikey.txt 第一行。")
        print("=" * 60)
        return 1
    fixed_ctx = None
    if args.no_telemetry:
        fixed_ctx = "（这次不需要遥测数据）"
        print("  情报    关")
    else:
        print("  情报    ✓ 已挂上桥的实时数据（每次提问都会重读）")
    print("=" * 60)
    print("  输入问题回车；输入 exit 退出。")
    print()

    def one(q, ctx=None):
        ans = ask_gateway(args.gateway, args.password, q, args.conv,
                          args.timeout, ctx=ctx)
        if not ans:
            print("  [失败] 没拿到回答。检查网关窗口有没有报错。\n")
            return
        print("  AI: %s\n" % ans)
        if args.speak:
            speak(ans)

    if args.ask:
        print("  你: %s" % args.ask)
        one(args.ask, ctx=fixed_ctx)
        return 0

    try:
        while True:
            try:
                q = input("  你: ").strip()
            except EOFError:
                break
            if not q:
                continue
            if q.lower() in ("exit", "quit", "退出"):
                break
            one(q, ctx=fixed_ctx)      # 每问一次都重新读一遍桥，情报永远是最新的
    except KeyboardInterrupt:
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
