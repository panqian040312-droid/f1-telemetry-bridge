# -*- coding: utf-8 -*-
"""AI 直连网关：替掉 codebuddy CLI 的 serve，直接用访问密钥调模型。

为什么要它
----------
2026-12-09 查出来的：CLI 的认证流程只认账号登录态（/login 换来的 access token）
或 OAuth bearer，不认后台签发的访问密钥（ck_ 开头）。表现就是不管怎么设
CODEBUDDY_API_KEY + CODEBUDDY_INTERNET_ENVIRONMENT，`-p` 一律回
「Authentication required. Please use /login」。

而同一个密钥直接打接口是通的：

    POST https://copilot.tencent.com/v2/chat/completions
    X-Api-Key: <访问密钥>
    {"model":"deepseek-v4.1-flash","messages":[...],"stream":true}
    -> 200，delta.content 正常吐字

既然本来就是一个 OpenAI 兼容的流式接口，就没必要为了问一句话去绕 CLI 那套
认证、工具白名单和权限模式。这个服务只做三件事：收问题、调模型、按 SSE 吐回答。

接口和原网关完全一致，listen.py / chat.py / 面板一行都不用改：
    POST /api/v1/runs                {"payload":{"text":"..."}}
                                     -> {"data":{"runId":"..."}}
    GET  /api/v1/runs/<id>/stream    SSE: data: {"content":{"markdown":"..."},"status":"completed"}

安全边界
--------
只读。没有工具调用、没有文件访问、不落地任何对话内容；密钥只从 apikey.txt
第一行读，进程内使用，不写日志。默认只绑 127.0.0.1。

2026-12-26 起：CLI 带着本机登录态就能起 `--serve`（实测 2~3 秒出字），
`sup.start_gateway()` 改为优先 CLI、本文件降为兜底（CLI 找不到或 12 秒没起来才用）。

用法
----
    python ai_direct.py                 起在 8098（和原网关同端口）
    python ai_direct.py --port 8097     换个端口
    python ai_direct.py --ask "要不要进站"   只问一句就退出（自检用）
"""

import argparse
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
KEYFILE = os.path.join(HERE, "apikey.txt")

API_URL = os.getenv("F1_AI_URL", "https://copilot.tencent.com/v2/chat/completions")
MODEL = os.getenv("F1_AI_MODEL", "deepseek-v4.1-flash")
TIMEOUT = float(os.getenv("F1_AI_TIMEOUT", "90"))
KEEP_SECONDS = 600          # 跑完的回答留 10 分钟，够 SSE 取走

RUNS = {}
LOCK = threading.Lock()
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def log(msg):
    print("%s  %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def read_key():
    env = os.getenv("F1_AI_KEY", "").strip()
    if env:
        return env
    try:
        with open(KEYFILE, encoding="utf-8-sig") as f:
            for line in f:
                if line.strip():
                    return line.strip()
    except OSError as e:
        log("[配置] 读不到 %s：%s" % (KEYFILE, e))
    return ""


def ask_model(prompt, key):
    """调一次模型，流式累积，返回完整文本。失败抛异常。"""
    body = json.dumps({
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "temperature": 0.3,
    }, ensure_ascii=False).encode("utf-8")

    req = urllib.request.Request(API_URL, data=body, headers={
        "X-Api-Key": key,
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }, method="POST")

    out = []
    with _OPENER.open(req, timeout=TIMEOUT) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            chunk = line[5:].strip()
            if chunk in ("", "[DONE]"):
                if chunk == "[DONE]":
                    break
                continue
            try:
                d = json.loads(chunk)
            except ValueError:
                continue
            if d.get("error"):
                raise RuntimeError(str(d["error"])[:200])
            for c in (d.get("choices") or []):
                piece = (c.get("delta") or {}).get("content")
                if piece:
                    out.append(piece)
    return "".join(out)


def ask_via_gateway(prompt, base=None, password=None, timeout=None):
    """经本机 8098 网关问一句（CLI 登录态或本文件自己都行），返回完整文本。失败抛异常。

    给 calc.py 这类不走语音、只要文本结果的小工具用：apikey 直连不通时的第二条路。
    """
    base = (base or os.getenv("F1_GATEWAY", "http://127.0.0.1:8098")).rstrip("/")
    password = password or os.getenv("F1_GW_PASSWORD", "f1voice-2026")
    timeout = timeout or TIMEOUT
    hdr = {"X-CodeBuddy-Request": "1",
           "Authorization": "Bearer " + password,
           "Content-Type": "application/json"}
    body = {
        "id": "calc-" + str(int(time.time() * 1000)),
        "type": "message", "version": "1.0",
        "source": {"platform": "f1",
                   "sender": {"id": "driver", "name": "driver"},
                   "conversation": {"id": "calc-%d" % int(time.time() * 1000),
                                    "type": "private"}},
        "payload": {"text": prompt},
    }
    req = urllib.request.Request(base + "/api/v1/runs",
                                 data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers=hdr, method="POST")
    with _OPENER.open(req, timeout=timeout) as r:
        j = json.loads(r.read().decode("utf-8", "replace"))
    run_id = ((j.get("data") or {}).get("runId")) if isinstance(j, dict) else None
    if not run_id:
        raise RuntimeError("网关没给 runId：%s" % str(j)[:100])
    req2 = urllib.request.Request(base + "/api/v1/runs/%s/stream" % run_id, headers=hdr)

    text, err = "", None
    with _OPENER.open(req2, timeout=timeout) as r:
        for rawline in r:
            line = rawline.decode("utf-8", "replace").rstrip("\r\n")
            if not line.startswith("data:"):
                continue
            try:
                d = json.loads(line[5:].strip())
            except ValueError:
                continue
            c = d.get("content") or {}
            md = c.get("markdown") or c.get("text")
            if md:
                text = md                  # 网关给的是累积全文，不是增量
            if d.get("status") in ("completed", "error"):
                if d.get("status") == "error":
                    err = d.get("error")
                break
    text = text.strip()
    if not text:
        raise RuntimeError("网关回答为空%s" % ("：%s" % str(err)[:100] if err else ""))
    return text


def _worker(run_id, prompt):
    key = read_key()
    if not key:
        with LOCK:
            RUNS[run_id].update(status="error", error="apikey.txt 是空的")
        return
    try:
        text = ask_model(prompt, key)
        with LOCK:
            RUNS[run_id].update(status="done", reply=text, t_end=time.time())
        log("[AI] %s 完成，%d 字" % (run_id[:8], len(text)))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read()[:200].decode("utf-8", "replace")
        except Exception:
            pass
        with LOCK:
            RUNS[run_id].update(status="error",
                                error="HTTP %s %s" % (e.code, detail))
        log("[AI] %s 失败：HTTP %s %s" % (run_id[:8], e.code, detail))
    except Exception as e:
        with LOCK:
            RUNS[run_id].update(status="error", error="%s: %s" % (type(e).__name__, str(e)[:160]))
        log("[AI] %s 失败：%s" % (run_id[:8], str(e)[:160]))


def _gc():
    cutoff = time.time() - KEEP_SECONDS
    with LOCK:
        for k in [k for k, v in RUNS.items() if v.get("t_end", 0) and v["t_end"] < cutoff]:
            RUNS.pop(k, None)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send_json(self, obj, code=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8", "replace"))
        except ValueError:
            return {}

    # ---------------------------------------------------------------- POST
    def do_POST(self):
        p = self.path.split("?")[0]
        if p != "/api/v1/runs":
            return self._send_json({"error": {"code": "not_found", "message": p}}, 404)

        body = self._read_body()
        payload = body.get("payload") or {}
        prompt = (payload.get("text") or body.get("text") or "").strip()
        if not prompt:
            return self._send_json(
                {"error": {"code": "empty_question",
                           "message": "payload.text 为空，没东西可问"}}, 409)

        _gc()
        run_id = uuid.uuid4().hex[:16]
        with LOCK:
            RUNS[run_id] = {"status": "running", "reply": None, "t": time.time()}
        threading.Thread(target=_worker, args=(run_id, prompt), daemon=True).start()
        return self._send_json({"data": {"runId": run_id}})

    # ---------------------------------------------------------------- GET
    def do_GET(self):
        p = self.path.split("?")[0]
        m = re.match(r"^/api/v1/runs/([0-9a-zA-Z]+)/stream$", p)
        if not m:
            return self._send_json({"error": {"code": "not_found", "message": p}}, 404)

        run_id = m.group(1)
        with LOCK:
            rec = RUNS.get(run_id)
        if not rec:
            return self._send_json(
                {"error": {"code": "no_such_run",
                           "message": "没有这个 runId，可能已经过期"}}, 404)

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        deadline = time.time() + TIMEOUT + 10
        while time.time() < deadline:
            with LOCK:
                cur = RUNS.get(run_id)
            if not cur:
                break
            if cur["status"] == "done":
                self._emit(cur.get("reply") or "（模型没给内容）")
                break
            if cur["status"] == "error":
                self._emit("（AI 那边出错了：%s）" % cur.get("error", "未知"))
                break
            time.sleep(0.15)

        if time.time() >= deadline:
            self._emit("（AI 超时了，%d 秒没答完）" % int(TIMEOUT))

    def _emit(self, text):
        line = json.dumps({"content": {"markdown": text}, "status": "completed"},
                          ensure_ascii=False)
        try:
            self.wfile.write(("data: " + line + "\n\n").encode("utf-8"))
            self.wfile.flush()
        except Exception:
            pass


# ---------------------------------------------------------------- 自检
def selftest(question):
    key = read_key()
    if not key:
        print("✗ 读不到密钥（apikey.txt 第一行）")
        return 1
    print("密钥      %d 字符" % len(key))
    print("端点      %s" % API_URL)
    print("模型      %s" % MODEL)
    t0 = time.time()
    try:
        text = ask_model(question, key)
    except Exception as e:
        print("✗ 调用失败：%s: %s" % (type(e).__name__, str(e)[:200]))
        return 1
    print("✓ %.1f 秒，%d 字：%s" % (time.time() - t0, len(text), text[:120]))
    return 0


def main():
    ap = argparse.ArgumentParser(description="F1 AI 直连网关")
    ap.add_argument("--port", type=int, default=int(os.getenv("F1_GW_PORT", "8098")))
    ap.add_argument("--ask", help="只问一句就退出（自检）")
    args = ap.parse_args()

    if args.ask:
        return selftest(args.ask)

    key = read_key()
    print("=" * 58)
    print("  F1 AI 直连网关")
    print("  监听      127.0.0.1:%d" % args.port)
    print("  端点      %s" % API_URL)
    print("  模型      %s" % MODEL)
    print("  密钥      %s" % ("✓ %d 字符" % len(key) if key else "✗ 缺失，去填 apikey.txt"))
    print("=" * 58)

    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    srv.daemon_threads = True
    log("就绪，Ctrl+C 结束")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
