# -*- coding: utf-8 -*-
"""只读 MCP 工具层（mcp_tools.py）回归测试：假桥 + 协议 + 日志 + 失败路径（不联网）。

    cd f1bridge
    python tests\\test_mcp_tools.py

覆盖：
  m01 工具清单：名字/必填参数齐全
  m02 正常取数：f1_briefing / f1_race_state / f1_strategy / f1_laps / f1_compare_laps / f1_weather
  m03 状态新鲜度：silentForSec 大时明确写出来（过期要看得出）
  m04 桥没开：每个工具都返回"没响应、别猜数字"，不抛异常
  m05 参数不对：compare/laps 给错类型/越界 → isError，说明清楚
  m06 日志：mcp.log 有工具名/请求号/耗时/新鲜度/状态，参数摘要截断
  m07 协议：initialize / tools/list / tools/call / 未知方法 / 通知无回包
  m08 子进程端到端：真的走 stdio JSON-RPC（和 CLI --mcp-config 同一个入口）
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import mcp_tools

OK = BAD = 0


def check(name, cond, detail=""):
    global OK, BAD
    if cond:
        OK += 1
    else:
        BAD += 1
        print("  ✗ %s %s" % (name, detail))


def _sample_state(silent=1.2):
    return {
        "scope": {
            "1": {"trackId": 1, "sessionType": "Race", "sessionTypeId": 15,
                  "weather": "Clear", "trackTemperatureC": 32.0, "airTemperatureC": 26.0,
                  "totalLaps": 20,
                  "weatherForecast": [{"inMin": 0, "weather": "Clear", "rainPercent": 0,
                                       "trackTempC": 32},
                                      {"inMin": 30, "weather": "Light Rain", "rainPercent": 60,
                                       "trackTempC": 28}]},
            "2": {"lapData": {"position": 3, "currentLapNum": 4, "deltaToCarInFrontMs": 1200,
                              "deltaToLeaderMs": 5000, "currentLapTimeMs": 30000}},
            "7": {"carStatus": {"actualTyreCompound": "C3", "visualTyreCompound": "黄",
                                "tyresAgeLaps": 4, "fuelInTankKg": 38.5,
                                "fuelRemainingLaps": 10.2, "fuelMix": "Standard",
                                "ersStorePercent": 62.0, "ersDeployMode": "Medium",
                                "pitLimiterOn": False}},
            "10": {"carDamage": {"tyresWearPercent": [12, 13, 11, 10], "frontLeftWingDamage": 0}},
            "4": {"participants": {"drivers": []}},
        },
        "ourTyres": {"lifeSpan": 8, "wear": 12},
        "rivalsEst": [{"name": "HAM", "position": 2, "lastStopLap": 2, "stops": 1,
                       "lapsUsed": 2, "paceLossSPerLap": 0.3, "compoundGuess": "C2",
                       "confidence": "中", "needsAnotherStop": False}],
        "lapsRecorded": 3, "sessionUID": 123, "silentForSec": silent,
        "lastPacketAt": time.time() - silent, "warnings": ["w1"],
        "raw": {}, "counters": {}, "scopeX": 1,
    }


SAMPLE_STRATEGY = {
    "currentLap": 4, "totalLaps": 20, "position": 3, "gapToCarInFrontMs": 1200,
    "fuel": {"inTankKg": 38.5, "avgPerLapKg": 2.05, "deltaKg": 1.38,
             "gameEstimateLapsLeft": 10.2},
    "tyres": {"compound": "C3", "ageLaps": 4, "wearNowPercent": 13.0,
              "degPerLapPercent": 2.0, "lapsLeftAtCurrentRate": 8.0,
              "innerTempC": [88, 90]},
    "ers": {"storePercent": 62.0, "deployMode": "Medium"},
}

SAMPLE_LAPS = [
    {"lap": 3, "lapTimeMs": 83210, "sector1Ms": 27100, "sector2Ms": 29000, "sector3Ms": 27110,
     "compound": "C3", "tyreAgeLaps": 3, "fuelInTankKg": 40.6, "fuelUsedKg": 2.05,
     "tyresWearPercent": [9, 10, 8, 8], "position": 3, "ersAtLinePercent": 58.0,
     "valid": True, "source": "db"},
    {"lap": 4, "lapTimeMs": 83450, "sector1Ms": 27250, "sector2Ms": 29050, "sector3Ms": 27150,
     "compound": "C3", "tyreAgeLaps": 4, "fuelInTankKg": 38.5, "fuelUsedKg": 2.1,
     "tyresWearPercent": [12, 13, 11, 10], "position": 3, "ersAtLinePercent": 62.0,
     "valid": True, "source": "db"},
]


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/state":
            body = json.dumps(_sample_state())
            ct = "application/json"
        elif p == "/strategy":
            body = json.dumps(SAMPLE_STRATEGY, ensure_ascii=False)
            ct = "application/json"
        elif p == "/laps":
            body = json.dumps(SAMPLE_LAPS)
            ct = "application/json"
        elif p == "/weather":
            body = "未来天气\n  +0 分钟 Clear 0% 32°C\n  +30 分钟 Light Rain 60% 28°C"
            ct = "text/plain; charset=utf-8"
        else:
            self.send_response(404)
            self.end_headers()
            return
        b = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _start_bridge():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


def _setup(tmp):
    old = (mcp_tools.BRIDGE, mcp_tools.LOGDIR, mcp_tools.LOGFILE)
    mcp_tools.LOGDIR = tmp
    mcp_tools.LOGFILE = os.path.join(tmp, "mcp.log")
    return old


def m01_list():
    print("[m01 工具清单]")
    names = [t["name"] for t in mcp_tools.TOOLS]
    want = ["f1_briefing", "f1_race_state", "f1_strategy", "f1_laps",
            "f1_compare_laps", "f1_weather"]
    check("六个工具齐全", sorted(names) == sorted(want), str(names))
    for t in mcp_tools.TOOLS:
        check(t["name"] + " 有 schema", t["inputSchema"].get("type") == "object")
    cmp_t = [t for t in mcp_tools.TOOLS if t["name"] == "f1_compare_laps"][0]
    check("compare 必填两参数", cmp_t["inputSchema"].get("required") == ["lap_a", "lap_b"])


def m02_normal(srv, base, tmp):
    print("[m02 正常取数]")
    mcp_tools.BRIDGE = base
    text, err, _ = mcp_tools.call_tool("f1_briefing", {})
    check("briefing 有情报", err is False and "【" in text and "遥测桥没响应" not in text,
          text[:120])

    text, err, _ = mcp_tools.call_tool("f1_race_state", {})
    d = json.loads(text)
    check("state 场次/胎/油", d["场次"]["totalLaps"] == 20 and d["车况"]["胎(物理)"] == "C3"
          and d["车况"]["油kg"] == 38.5, text[:160])
    check("state 对手/车损/新鲜度", d["对手估算"] and "tyresWearPercent" in d["车损"]
          and "秒前" in d["数据新鲜度"], text[:160])

    text, err, _ = mcp_tools.call_tool("f1_strategy", {})
    sd = json.loads(text)
    check("strategy 油/胎", sd["fuel"]["deltaKg"] == 1.38 and sd["tyres"]["compound"] == "C3")

    text, err, _ = mcp_tools.call_tool("f1_laps", {"last": 1})
    check("laps last=1", err is False and "第4圈" in text and "第3圈" not in text, text)
    text, err, _ = mcp_tools.call_tool("f1_laps", {})
    check("laps 默认返回两圈", "第3圈" in text and "第4圈" in text, text)

    text, err, _ = mcp_tools.call_tool("f1_compare_laps", {"lap_a": 3, "lap_b": 4})
    check("compare 总差+分段", err is False and "+0.240" in text and "S1 差 +0.150" in text
          and "-0.240" not in text, text)

    text, err, _ = mcp_tools.call_tool("f1_weather", {})
    check("weather 文本", err is False and "Light Rain" in text, text)


def m03_stale(base, tmp):
    print("[m03 状态新鲜度]")
    mcp_tools.BRIDGE = base
    orig = _Handler.do_GET

    def stale_get(self):
        if self.path.startswith("/state"):
            b = json.dumps(_sample_state(silent=123.4)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        else:
            orig(self)

    _Handler.do_GET = stale_get
    try:
        text, _, _ = mcp_tools.call_tool("f1_race_state", {})
        check("过期秒数写在数据新鲜度", "123.4 秒前" in text, str(json.loads(text).get("数据新鲜度")))
    finally:
        _Handler.do_GET = orig


def m04_bridge_down(tmp):
    print("[m04 桥没开]")
    mcp_tools.BRIDGE = "http://127.0.0.1:%d" % _free_port()
    mcp_tools.TIMEOUT = 1.0
    for name, args in (("f1_race_state", {}), ("f1_strategy", {}), ("f1_laps", {}),
                       ("f1_compare_laps", {"lap_a": 1, "lap_b": 2}), ("f1_weather", {})):
        t0 = time.time()
        text, err, _ = mcp_tools.call_tool(name, args)
        check(name + " 明确说没响应", "遥测桥没响应" in text and "别猜" in text
              and time.time() - t0 < 5, text[:120])
    import context
    saved = dict(context._LAST)
    context._LAST.update({"st": None, "strat": None, "at": 0.0})
    try:
        text, _, _ = mcp_tools.call_tool("f1_briefing", {})
        check("briefing 没桥也不抛", "遥测桥没响应" in text, text[:120])
    finally:
        context._LAST.update(saved)


def m05_bad_args(base, tmp):
    print("[m05 参数不对]")
    mcp_tools.BRIDGE = base
    for args in ({"lap_a": "3", "lap_b": 4}, {}, {"lap_a": True, "lap_b": 4}):
        text, err, _ = mcp_tools.call_tool("f1_compare_laps", args)
        check("compare 坏参数 %s" % args, err is True and "lap_a" in text, text[:100])
    text, err, _ = mcp_tools.call_tool("f1_compare_laps", {"lap_a": 1, "lap_b": 99})
    check("compare 圈不存在", "没找到" in text, text[:100])
    for last in (0, 21, "3", True):
        text, err, _ = mcp_tools.call_tool("f1_laps", {"last": last})
        check("laps last=%r 拦住" % (last,), err is True and "1~20" in text, text[:80])
    text, err, _ = mcp_tools.call_tool("no_such_tool", {})
    check("未知工具", err is True and "没有这个工具" in text, text[:80])


def m06_log(tmp):
    print("[m06 日志]")
    path = mcp_tools.LOGFILE
    check("mcp.log 存在", os.path.exists(path))
    rows = [json.loads(x) for x in open(path, encoding="utf-8") if x.strip()]
    check("有记录", len(rows) >= 5, str(len(rows)))
    for k in ("ts", "rid", "tool", "args", "ms", "fresh", "status"):
        check("字段 " + k, all(k in r for r in rows), str(rows[0].keys()))
    check("有 ok 也有 error", {r["status"] for r in rows} >= {"ok", "error"})
    mcp_tools.call_tool("f1_laps", {"last": 1, "pad": "x" * 500}, rid="big-args")
    last = json.loads(open(path, encoding="utf-8").read().strip().splitlines()[-1])
    check("参数摘要截断到 160 内", len(last["args"]) <= 160, str(len(last["args"])))
    check("请求号落日志", last["rid"] == "big-args")


def m07_protocol(base):
    print("[m07 协议]")
    mcp_tools.BRIDGE = base
    r = mcp_tools.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"protocolVersion": "2024-11-05"}})
    check("initialize", r["result"]["capabilities"].get("tools") is not None
          and r["result"]["serverInfo"]["name"] == "f1tools")
    check("通知不回包", mcp_tools.handle({"jsonrpc": "2.0",
                                     "method": "notifications/initialized"}) is None)
    r = mcp_tools.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    check("tools/list 六个", len(r["result"]["tools"]) == 6)
    r = mcp_tools.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                          "params": {"name": "f1_weather", "arguments": {}}})
    check("tools/call 返回 content", r["result"]["isError"] is False
          and "Light Rain" in r["result"]["content"][0]["text"])
    r = mcp_tools.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                          "params": {"name": "f1_laps", "arguments": {"last": 0}}})
    check("坏参数 isError=True", r["result"]["isError"] is True)
    r = mcp_tools.handle({"jsonrpc": "2.0", "id": 5, "method": "nope"})
    check("未知方法 -32601", r["error"]["code"] == -32601)


def m08_subprocess(base, tmp):
    print("[m08 子进程端到端]")
    env = dict(os.environ)
    env["F1_BRIDGE"] = base
    env["F1_MCP_LOGDIR"] = tmp
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                    "clientInfo": {"name": "t", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "f1_compare_laps", "arguments": {"lap_a": 3, "lap_b": 4}}},
    ]
    inp = "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in msgs)
    p = subprocess.Popen([sys.executable, os.path.join(ROOT, "mcp_tools.py")],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=env)
    try:
        out, errb = p.communicate(inp.encode("utf-8"), timeout=25)
    except subprocess.TimeoutExpired:
        p.kill()
        out, errb = p.communicate()
    lines = [x for x in out.decode("utf-8", "replace").splitlines() if x.strip()]
    check("三行回包（通知没回）", len(lines) == 3, "%d %r" % (len(lines), lines[:2]))
    if len(lines) == 3:
        rs = [json.loads(x) for x in lines]
        check("id 顺序", [r.get("id") for r in rs] == [1, 2, 3], str([r.get("id") for r in rs]))
        check("子进程 compare 正常", "+0.240" in rs[2]["result"]["content"][0]["text"])
    check("子进程 stderr 无异常栈", b"Traceback" not in errb, errb.decode("utf-8", "replace")[:200])


def main():
    tmp = tempfile.mkdtemp(prefix="f1mcp_")
    srv, base = _start_bridge()
    old = _setup(tmp)
    try:
        m01_list()
        m02_normal(srv, base, tmp)
        m03_stale(base, tmp)
        m04_bridge_down(tmp)
        m05_bad_args(base, tmp)
        m06_log(tmp)
        m07_protocol(base)
        m08_subprocess(base, tmp)
    finally:
        srv.shutdown()
        mcp_tools.BRIDGE, mcp_tools.LOGDIR, mcp_tools.LOGFILE = old
        mcp_tools.TIMEOUT = float(os.getenv("F1_MCP_TIMEOUT", "4"))
    print("\n结果：%d 通过，%d 失败" % (OK, BAD))
    return 0 if BAD == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
