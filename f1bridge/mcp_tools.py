# -*- coding: utf-8 -*-
"""F1 遥测 MCP 工具层（只读，stdio JSON-RPC）—— 给 CLI 网关里的云端模型调本地数据。

为什么要有它
------------
2026-12-26 CLI 带本机登录态可以 `--serve`（网关 8098）；`--tools ""` 把内置工具
（Bash/Write/Edit/Read…）全关掉，再通过 `--mcp-config` 挂这个进程，模型就**只能**
调这里列出的只读工具，拿得到遥测数据、碰不到文件和命令。

工具（数据都从桥 127.0.0.1:8765 现有的 HTTP 接口取，不另算一套）：
    f1_briefing      当前比赛情报简报（与语音 AI 收到的是同一份 context.build()）
    f1_race_state    当前状态摘要（场次/圈数/位置/胎/油/ERS/车损/对手估算/新鲜度）
    f1_strategy      当前策略结论（油量/轮胎/进站/干湿/抓地）
    f1_laps          本场已完成最近 N 圈
    f1_compare_laps  两圈对比（圈速、三段差值）
    f1_weather       未来两小时天气预报（桥给的中文文本）

红线：只读。不写业务文件、不执行命令、不改遥测；桥没开/游戏在菜单里时返回
一句明确说明（"没有实时数据，别猜数字"），不编数据。

用法
----
    python mcp_tools.py                 # stdio MCP 服务器（CLI 的 --mcp-config 拉起）
    python mcp_tools.py --list          # 打印工具清单（自检）
    python mcp_tools.py --write-config run/ai/mcp_f1.json   # 写 CLI 用的 MCP 配置
    python mcp_tools.py --call f1_race_state
    python mcp_tools.py --call f1_compare_laps --args '{"lap_a": 3, "lap_b": 4}'

日志：logs/mcp.log，一行一条 JSON（时间、请求号、工具、参数摘要、耗时 ms、
数据新鲜度、状态、异常摘要）；目录可用 F1_MCP_LOGDIR 覆盖（测试隔离用）。
桥地址可用 F1_BRIDGE 覆盖；请求超时 F1_MCP_TIMEOUT（默认 4 秒）。
"""

import argparse
import json
import os
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BRIDGE = os.getenv("F1_BRIDGE", "http://127.0.0.1:8765").rstrip("/")
TIMEOUT = float(os.getenv("F1_MCP_TIMEOUT", "4"))
LOGDIR = os.getenv("F1_MCP_LOGDIR") or os.path.join(HERE, "logs")
LOGFILE = os.path.join(LOGDIR, "mcp.log")
PROTO = "2024-11-05"
MAX_TEXT = 6000
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_LOG_LOCK = threading.Lock()

TOOLS = [
    {"name": "f1_briefing",
     "description": "当前 F1 比赛情报简报（与语音 AI 收到的同一份）：场次/天气/位置/差距/油/胎/圈速/对手/事件。问比赛现状、要不要进站、胎还能撑多久之前先调它。",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "f1_race_state",
     "description": "当前遥测状态的结构化摘要：场次、圈数位置、胎配方/胎龄、油量、ERS、车损、对手估算、数据新鲜度（silentForSec）。",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "f1_strategy",
     "description": "当前策略结论（本地规则算的，不是模型猜的）：油量够不够、胎剩余圈数、进站损失、干湿/抓地趋势、建议。",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "f1_laps",
     "description": "本场已完成圈速（最近 N 圈，默认 5，最多 20），含三段、胎、油、位置、电量、磨损。",
     "inputSchema": {"type": "object",
                     "properties": {"last": {"type": "integer", "minimum": 1, "maximum": 20}},
                     "additionalProperties": False}},
    {"name": "f1_compare_laps",
     "description": "两圈对比：总圈速差与 S1/S2/S3 差值（b − a，正数=第二圈更慢），并列出两圈的胎/油/磨损。",
     "inputSchema": {"type": "object",
                     "properties": {"lap_a": {"type": "integer", "minimum": 0},
                                    "lap_b": {"type": "integer", "minimum": 0}},
                     "required": ["lap_a", "lap_b"], "additionalProperties": False}},
    {"name": "f1_weather",
     "description": "未来两小时天气预报文本（相对现在的分钟数、天气、降雨概率、赛道温度）。",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
]


def _log(entry):
    """追加一行 JSON 到 logs/mcp.log；失败绝不影响工具返回。"""
    try:
        os.makedirs(LOGDIR, exist_ok=True)
        with _LOG_LOCK, open(LOGFILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _digest(args):
    """参数摘要：只留短字符串，防大参数灌日志。"""
    try:
        s = json.dumps(args or {}, ensure_ascii=False)
    except Exception:
        s = str(args)
    return s if len(s) <= 160 else s[:157] + "..."


def _http(path, timeout=None):
    """GET 桥的接口，返回 (文本, 错误)。不抛异常。"""
    try:
        with _OPENER.open(BRIDGE + path, timeout=timeout or TIMEOUT) as r:
            return r.read().decode("utf-8", "replace"), ""
    except Exception as e:
        return None, str(e)[:120]


def _json(path, timeout=None):
    text, err = _http(path, timeout)
    if text is None:
        return None, err
    try:
        return json.loads(text), ""
    except ValueError as e:
        return None, "桥返回的不是 JSON：%s" % str(e)[:80]


def _fresh(st):
    """状态新鲜度：silentForSec 是距上一包的秒数；没有包时为 None。"""
    if not isinstance(st, dict):
        return "无数据"
    s = st.get("silentForSec")
    if s is None:
        return "还没收到遥测包"
    return "最近一包 %.1f 秒前" % float(s)


BRIDGE_DOWN = "遥测桥没响应（%s）：游戏可能在菜单里，或者桥没启动。没有实时数据，别猜任何数字。" % BRIDGE


def _trim(text, limit=MAX_TEXT):
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…（已截断，共 %d 字）" % len(text)


def t_briefing(args):
    """同语音 AI 的情报简报，直接复用 context.build()。"""
    try:
        import context
    except Exception as e:
        return "取不到 context 模块：%s" % e, {}
    context.BRIDGE = BRIDGE
    try:
        return context.build(), {}
    except Exception as e:
        return BRIDGE_DOWN + "（%s）" % str(e)[:80], {}


def t_state(args):
    st, err = _json("/state")
    if st is None:
        return BRIDGE_DOWN + "（%s）" % err, {"fresh": "无"}
    sc = st.get("scope") or {}
    sess = sc.get("1") or {}
    lap = (sc.get("2") or {}).get("lapData") or {}
    status = (sc.get("7") or {}).get("carStatus") or {}
    dmg = (sc.get("10") or {}).get("carDamage") or {}
    fresh = _fresh(st)
    out = {
        "数据新鲜度": fresh,
        "场次": {k: sess.get(k) for k in ("trackId", "sessionType", "sessionTypeId",
                                        "weather", "trackTemperatureC", "airTemperatureC",
                                        "totalLaps") if sess.get(k) is not None},
        "位置圈数": {"圈": lap.get("currentLapNum"), "位置": lap.get("position"),
                "离前车ms": lap.get("deltaToCarInFrontMs"), "离领跑ms": lap.get("deltaToLeaderMs")},
        "车况": {
            "胎(物理)": status.get("actualTyreCompound"), "胎(视觉)": status.get("visualTyreCompound"),
            "胎龄圈": status.get("tyresAgeLaps"), "油kg": status.get("fuelInTankKg"),
            "游戏估剩余油圈": status.get("fuelRemainingLaps"), "油模式": status.get("fuelMix"),
            "ERS%": status.get("ersStorePercent"), "ERS模式": status.get("ersDeployMode"),
            "限速": status.get("pitLimiterOn"),
        },
        "游戏胎估值(包12)": st.get("ourTyres") or {},
        "车损": {k: dmg.get(k) for k in ("tyresWearPercent", "frontLeftWingDamage",
                                       "frontRightWingDamage", "rearWingDamage", "floorDamage",
                                       "diffuserDamage", "engineDamage", "gearBoxDamage",
                                       "drsFault", "ersFault", "engineBlown") if k in dmg},
        "对手估算": st.get("rivalsEst") or [],
        "已记录圈数": st.get("lapsRecorded"),
        "告警(近5)": (st.get("warnings") or [])[-5:],
    }
    return _trim(json.dumps(out, ensure_ascii=False, indent=1)), {"fresh": fresh}


def t_strategy(args):
    data, err = _json("/strategy")
    if data is None:
        return BRIDGE_DOWN + "（%s）" % err, {"fresh": "无"}
    return _trim(json.dumps(data, ensure_ascii=False, indent=1)), {}


def t_laps(args):
    data, err = _json("/laps")
    if data is None:
        return BRIDGE_DOWN + "（%s）" % err, {"fresh": "无"}
    if not data:
        return "本场还没有记录到完整圈（或桥没收到数据）。", {}
    last = args.get("last", 5)
    if not isinstance(last, int) or isinstance(last, bool) or not (1 <= last <= 20):
        return "参数 last 必须是 1~20 的整数。", {"bad_args": True}
    rows = data[-last:]
    lines = []
    for r in rows:
        lines.append("第%s圈 %s｜S %s/%s/%s｜胎 %s %s圈｜油 %skg(用%s)｜P%s｜电 %s%%｜磨 %s%s"
                     % (r.get("lap"), _fmt_ms(r.get("lapTimeMs")),
                        _fmt_ms(r.get("sector1Ms")), _fmt_ms(r.get("sector2Ms")),
                        _fmt_ms(r.get("sector3Ms")), r.get("compound") or "?", r.get("tyreAgeLaps"),
                        r.get("fuelInTankKg"), r.get("fuelUsedKg"), r.get("position"),
                        r.get("ersAtLinePercent"), r.get("tyresWearPercent"),
                        "｜未落库(内存)" if r.get("source") == "memory" else ""))
    return "\n".join(lines), {"n": len(rows)}


def _fmt_ms(v):
    try:
        return "%.3f" % (float(v) / 1000.0)
    except (TypeError, ValueError):
        return "?"


def t_compare(args):
    a, b = args.get("lap_a"), args.get("lap_b")
    if not isinstance(a, int) or not isinstance(b, int) or isinstance(a, bool) or isinstance(b, bool):
        return "参数要两个整数：lap_a、lap_b。", {"bad_args": True}
    data, err = _json("/laps")
    if data is None:
        return BRIDGE_DOWN + "（%s）" % err, {"fresh": "无"}
    by = {r.get("lap"): r for r in (data or [])}
    if a not in by or b not in by:
        return "没找到圈 %s 或 %s；本场有：%s" % (a, b, sorted(by) or "（空）"), {}
    ra, rb = by[a], by[b]

    def delta(key):
        try:
            return "%+.3f" % ((float(rb[key]) - float(ra[key])) / 1000.0)
        except (TypeError, ValueError, KeyError):
            return "?"

    lines = ["第%s圈 → 第%s圈" % (a, b),
             "总圈速 %s → %s（差 %s 秒，正=后一圈慢）" % (_fmt_ms(ra.get("lapTimeMs")),
                                                 _fmt_ms(rb.get("lapTimeMs")), delta("lapTimeMs")),
             "S1 差 %s 秒｜S2 差 %s 秒｜S3 差 %s 秒" % (delta("sector1Ms"), delta("sector2Ms"),
                                                delta("sector3Ms")),
             "胎：%s %s圈 → %s %s圈" % (ra.get("compound"), ra.get("tyreAgeLaps"),
                                     rb.get("compound"), rb.get("tyreAgeLaps")),
             "油：%s kg → %s kg｜磨：%s → %s" % (ra.get("fuelInTankKg"), rb.get("fuelInTankKg"),
                                              ra.get("tyresWearPercent"), rb.get("tyresWearPercent"))]
    return "\n".join(lines), {}


def t_weather(args):
    text, err = _http("/weather")
    if text is None:
        return BRIDGE_DOWN + "（%s）" % err, {"fresh": "无"}
    return _trim(text), {}


HANDLERS = {"f1_briefing": t_briefing, "f1_race_state": t_state, "f1_strategy": t_strategy,
            "f1_laps": t_laps, "f1_compare_laps": t_compare, "f1_weather": t_weather}


def call_tool(name, args, rid="local"):
    """执行一个工具：返回 (text, is_error, meta)，写一行日志。不抛异常。"""
    t0 = time.time()
    args = args if isinstance(args, dict) else {}
    fn = HANDLERS.get(name)
    meta = {}
    is_err = False
    if fn is None:
        text, is_err = "没有这个工具：%s。可用：%s" % (name, ", ".join(sorted(HANDLERS))), True
    else:
        try:
            text, meta = fn(args)
            is_err = bool(meta.get("bad_args"))
        except Exception as e:                  # 工具内部意外：返回错误说明，不崩协议
            text, is_err, meta = "工具 %s 出错：%s" % (name, str(e)[:160]), True, {}
    ms = int((time.time() - t0) * 1000)
    _log({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "rid": rid, "tool": name,
          "args": _digest(args), "ms": ms, "fresh": meta.get("fresh", "-"),
          "status": "error" if is_err else "ok",
          "note": (text or "")[:120].replace("\n", " ")})
    return text, is_err, meta


def handle(msg):
    """处理一条 JSON-RPC 消息。返回要写回的 dict；通知（无 id）返回 None。"""
    mid = msg.get("id")
    meth = msg.get("method")
    if meth == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": PROTO, "capabilities": {"tools": {}},
            "serverInfo": {"name": "f1tools", "version": "1.0"}}}
    if meth in ("notifications/initialized", "notifications/cancelled"):
        return None
    if meth == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if meth == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if meth == "tools/call":
        p = msg.get("params") or {}
        name = p.get("name")
        text, is_err, _ = call_tool(name, p.get("arguments") or {}, rid=mid)
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "content": [{"type": "text", "text": text or ""}], "isError": bool(is_err)}}
    if mid is None:
        return None
    return {"jsonrpc": "2.0", "id": mid,
            "error": {"code": -32601, "message": "method not found: %s" % meth}}


def _send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def serve():
    """stdio 主循环：一行一条 JSON-RPC，写回一行一条。"""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            _send({"jsonrpc": "2.0", "id": None,
                   "error": {"code": -32700, "message": "parse error"}})
            continue
        resp = handle(msg) if isinstance(msg, dict) else None
        if resp is not None:
            _send(resp)


def write_config(path):
    """写 CLI 用的 --mcp-config 文件（command 用当前 Python 的绝对路径）。返回路径。"""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    cfg = {"mcpServers": {"f1tools": {"command": sys.executable,
                                      "args": [os.path.join(HERE, "mcp_tools.py")],
                                      "env": {}}}}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return path


def main():
    ap = argparse.ArgumentParser(description="F1 遥测只读 MCP 工具（stdio）")
    ap.add_argument("--list", action="store_true", help="打印工具清单")
    ap.add_argument("--write-config", metavar="PATH", help="写 CLI 的 --mcp-config 文件")
    ap.add_argument("--call", help="本地直接调一个工具（自检/排错）")
    ap.add_argument("--args", default="{}", help="--call 的参数 JSON")
    a = ap.parse_args()
    if a.write_config:
        print(write_config(a.write_config))
        return 0
    if a.list:
        for t in TOOLS:
            print("%s\t%s" % (t["name"], t["description"]))
        return 0
    if a.call:
        try:
            args = json.loads(a.args)
        except ValueError as e:
            print("--args 不是合法 JSON：%s" % e)
            return 2
        text, is_err, _ = call_tool(a.call, args)
        print(text)
        return 1 if is_err else 0
    serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
