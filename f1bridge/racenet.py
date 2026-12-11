"""Racenet 取数：赛道几何、EA 标准行车线、任意一圈的真实走线。

数据来源（都是 EA 官方 web-api.racenet.com，只读）：
  GET /api/F125Stats/values
      赛道编号表、天气、模式
  GET /api/F125Stats/performanceAnalysis/spline?trackId=NN
      赛道几何：每个"门"的位置 + 法线 + 左右边界（赛道宽度）+ 刹车线 + 弯角起止
      **门的连线就是 EA 的标准行车线**（实测：车手走线离它平均 1.07 m，
        离几何中线 2.80 m → 门是铺在行车线上，不是铺在中线上）
  GET /api/F125Stats/leaderboard/{tid}?platform=3&mode=00&weather=D...
      榜单（含 ssid，取 ghost 要用）
  GET /api/F125Stats/performanceAnalysis/ghost?platform=3&ssid=...&trackId=NN...
      某一圈的完整遥测：251~339 个采样点，每点带 x/y/z、速度、油门、刹车、
      方向盘、档位、转速 → 真实走线

坐标：门和 ghost 用的是同一套游戏世界坐标（x/z 平面），不需要跟经纬度对齐。

用法：
    python racenet.py --list                      赛道编号表
    python racenet.py --track brazil              取英特拉格斯：几何 + 榜单 + 第 1 名
    python racenet.py --track 16 --top 3          取前三名
    python racenet.py --track 16 --ssid 1022...   指定某一圈
    python racenet.py --track 16 --me             取你自己在榜上的圈
    python racenet.py --track 16 --render         生成对比页

令牌：默认读 trace/.racenet-token（一行）。没有就用 --from-browser 从比特浏览器
     已经登录的 Racenet 页面里取（需要 --port）。
"""

import argparse
import json
import math
import os
import pathlib
import sys
import urllib.error

import atomicio
import urllib.request
from datetime import datetime

HERE = pathlib.Path(__file__).resolve().parent
TRACE = HERE / "trace"
STORE = TRACE / "racenet"
TOKEN_FILE = TRACE / ".racenet-token"
BASE = "https://web-api.racenet.com"

# 接口返回的编号；车迷习惯用名字
TRACK_ALIAS = {
    "australia": "00", "melbourne": "00",
    "china": "02", "shanghai": "02",
    "bahrain": "03",
    "spain": "04", "barcelona": "04",
    "monaco": "05",
    "canada": "06", "montreal": "06",
    "greatbritain": "07", "silverstone": "07", "britain": "07",
    "hungary": "09", "hungaroring": "09",
    "belgium": "10", "spa": "10",
    "monza": "11", "italy": "11",
    "singapore": "12",
    "japan": "13", "suzuka": "13",
    "abudhabi": "14", "yasmarina": "14",
    "texas": "15", "austin": "15", "cota": "15", "usa": "15",
    "brazil": "16", "interlagos": "16",
    "austria": "17", "redbullring": "17",
    "mexico": "19",
    "azerbaijan": "20", "baku": "20",
    "netherlands": "26", "zandvoort": "26",
    "imola": "27",
    "saudiarabia": "29", "jeddah": "29",
    "miami": "30",
    "lasvegas": "31", "vegas": "31",
    "qatar": "32", "losail": "32",
}


def norm_track(arg: str) -> str:
    a = str(arg).strip().lower().replace("_", "").replace("-", "").replace(" ", "")
    if a in TRACK_ALIAS:
        return TRACK_ALIAS[a]
    if a.isdigit():
        return f"{int(a):02d}"
    raise SystemExit(f"认不出赛道：{arg}（用 --list 看编号）")


def load_token() -> str:
    if TOKEN_FILE.exists():
        t = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if t:
            return t
    env = os.getenv("RACENET_TOKEN", "").strip()
    if env:
        return env
    raise SystemExit(
        "没有令牌。先登录 racenet.com，然后：\n"
        "  python racenet.py --from-browser --port <比特浏览器窗口的 CDP 端口>\n"
        "或把令牌写进 trace/.racenet-token（一行）。"
    )


def api_get(path: str, token: str, timeout: int = 30):
    req = urllib.request.Request(BASE + path, headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:300]
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}"


def _grab_token_via_ws(port: int) -> str:
    """不依赖 playwright 的取令牌方式：直连 CDP（websocket-client）。

    2026-12-10 加：本机没装 playwright，--from-browser 直接 ModuleNotFoundError。
    其实只要连上 CDP、让页面刷新一次、再从 performance 资源里正则抠 access_token 就行。
    注意：Chrome 会拒绝带 Origin 的 WebSocket，必须 suppress_origin=True。
    """
    import re as _re
    import time as _time
    import json as _json
    import urllib.request as _req
    import websocket as _ws

    pages = _json.load(_req.urlopen("http://127.0.0.1:%d/json/list" % port, timeout=5))
    page = next((p for p in pages if "racenet" in (p.get("url") or "").lower()), None)
    if not page:
        raise SystemExit("比特浏览器里没有 Racenet 页面，先打开 racenet.com 并登录")
    conn = _ws.create_connection(page["webSocketDebuggerUrl"], timeout=30, suppress_origin=True)
    conn.send(_json.dumps({"id": 1, "method": "Page.reload", "params": {"ignoreCache": True}}))
    _time.sleep(12)                       # 等 SignalR 重连，令牌才会出现在资源 URL 里
    expr = ("JSON.stringify([...new Set(performance.getEntriesByType('resource')"
            ".map(e=>e.name))])")
    conn.send(_json.dumps({"id": 2, "method": "Runtime.evaluate",
                           "params": {"expression": expr, "returnByValue": True}}))
    tok = None
    while True:
        msg = _json.loads(conn.recv())
        if msg.get("id") != 2:
            continue
        for u in _json.loads(msg["result"]["result"]["value"]):
            m = _re.search(r"[?&]access_token=([A-Za-z0-9_\-\.]+)", u)
            if m:
                tok = m.group(1)
        break
    conn.close()
    if not tok:
        raise SystemExit("页面里没找到 access_token，确认 Racenet 是登录状态")
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(tok, encoding="utf-8")
    return tok


def grab_token_from_browser(port: int) -> str:
    """从已登录的 Racenet 页面里把 access_token 抠出来（它在 SignalR 的 URL 参数里）。"""
    import re
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return _grab_token_via_ws(port)
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        for ctx in b.contexts:
            for pg in ctx.pages:
                if "racenet" not in (pg.url or "").lower():
                    continue
                urls = pg.evaluate(
                    "() => [...new Set(performance.getEntriesByType('resource').map(e=>e.name))]")
                for u in urls:
                    m = re.search(r"[?&]access_token=([A-Za-z0-9_\-\.]+)", u)
                    if m:
                        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
                        TOKEN_FILE.write_text(m.group(1), encoding="utf-8")
                        return m.group(1)
    raise SystemExit("页面里没找到 access_token，确认 Racenet 是登录状态并刷新一次")


def dir_of(tid: str) -> pathlib.Path:
    d = STORE / f"t{tid}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_json(path: pathlib.Path, data) -> None:
    # 走 atomicio（改进表 P2-10）：临时名带 pid、被占用自动重试，不再自己抄一份
    atomicio.write_json_atomic(str(path), data, indent=None)


# ---------------------------------------------------------------- 赛道几何

def gates_of(spline: dict) -> list[dict]:
    """取出主赛道（不含维修区）的门，按 id 排序。"""
    tr = spline["track"]
    routes = (tr.get("routes") or {}).get("route") or []
    main = next((r for r in routes if r.get("type") == "track"), None)
    gates = {g["id"]: g for g in (tr.get("gates") or {}).get("gate") or []}
    if not main:
        return [gates[k] for k in sorted(gates)]
    links = (tr.get("links") or {}).get("link") or []
    ids = []
    for ln in links:
        if main["from_link"] <= ln["id"] <= main["to_link"]:
            ids.append(ln["to_gate"])
    return [gates[i] for i in ids if i in gates]


def gate_offsets(gate: dict) -> dict:
    return {w["type"]: w["length"]
            for w in (gate.get("waypoints") or {}).get("waypoint") or []}


def ea_line(gates: list[dict]) -> list[tuple[float, float]]:
    """EA 标准行车线 = 门的位置连起来。"""
    return [(g["position"]["x"], g["position"]["z"]) for g in gates]


def track_edges(gates: list[dict]) -> tuple[list, list, list]:
    """左右赛道边缘（用门的位置 + 法线 + 左右限制推出来）。"""
    left, right, width = [], [], []
    for g in gates:
        p, nm = g["position"], g["normal"]
        ln = math.hypot(nm["x"], nm["z"]) or 1.0
        nx, nz = nm["x"] / ln, nm["z"] / ln
        d = gate_offsets(g)
        lo, hi = d.get("left_track_limit", 0.0), d.get("right_track_limit", 0.0)
        left.append((p["x"] + nx * lo, p["z"] + nz * lo))
        right.append((p["x"] + nx * hi, p["z"] + nz * hi))
        width.append(abs(hi - lo))
    return left, right, width


def corners_of(spline: dict, valid: set | None = None) -> list[dict]:
    """弯角：起点门 + 终点门。接口没给弯名，按顺序编号 T1..Tn。

    valid 传主线门的 id 集合：维修区那些门（386 以上）上的弯要剔掉，
    否则会凭空多出几个"弯"，而且弯号跟图上标的对不上。
    """
    tr = spline["track"]
    starts = sorted((tr.get("corner_start_lines") or {}).get("corner_start_line") or [],
                    key=lambda c: c["gate_id"])
    ends = sorted((tr.get("corner_end_lines") or {}).get("corner_end_line") or [],
                  key=lambda c: c["gate_id"])
    eids = [e["gate_id"] for e in ends]
    out = []
    for i, s in enumerate(starts):
        sid = s["gate_id"]
        # 起点之后最近的那个终点；跨过起终线（id 变小）时取最小的那个
        after = [x for x in eids if x > sid]
        eid = after[0] if after else (eids[0] if eids else None)
        if valid is not None and sid not in valid:
            continue
        out.append({"no": len(out) + 1, "start": sid, "end": eid})
    return out


def brake_gate_ids(spline: dict) -> list[int]:
    bl = (spline["track"].get("brake_lines") or {}).get("brake_line") or []
    return [b["gate_id"] for b in bl]


# ---------------------------------------------------------------- 一圈数据

def lap_points(ghost: dict) -> list[dict]:
    """把 ghost 的并行数组拼成逐点记录。"""
    d = ghost["data"]
    n = len(d.get("position") or [])
    out = []
    for i in range(n):
        p = d["position"][i]
        out.append({
            "x": p["x"], "z": p["z"], "y": p.get("y", 0.0),
            "dist": _at(d.get("distance"), i),
            "t": _at(d.get("millis"), i),
            "spd": _at(d.get("speed"), i),
            "thr": _at(d.get("throttle"), i),
            "brk": _at(d.get("brake"), i),
            "gear": _at(d.get("gear"), i),
            "rpm": _at(d.get("rpm"), i),
            "steer": _at(d.get("steering"), i),
        })
    return out


def _at(arr, i, default=None):
    return arr[i] if isinstance(arr, list) and i < len(arr) else default


def lap_meta(ghost: dict) -> dict:
    md = ghost["data"].get("performanceAnalysisMetadata") or {}
    return {
        "lap_time": md.get("lapTime"),
        "sectors": md.get("sectorTimes") or [],
        "driver": md.get("playerName"),
        "team": md.get("teamName"),
        "distance": ghost["data"].get("maxDistance"),
        "top_speed": ghost["data"].get("maxSpeed"),
    }


def my_ssid(token: str) -> tuple[str, str]:
    """自己的 ssid 与显示名（/api/F125Stats/player 不给 ssid，要从身份接口取）。"""
    st, body = api_get("/api/identity/secured", token)
    if st != 200:
        raise SystemExit(f"取身份失败 {st}：{body[:120]}")
    d = json.loads(body)
    ssid = str(d.get("ssid") or "")
    if not ssid:
        raise SystemExit("身份接口里没有 ssid，确认已登录")
    names = [p.get("displayName") for p in (d.get("preferences") or {}).get("providers") or []
             if p.get("displayName")]
    return ssid, (names[0] if names else d.get("displayName") or ssid)


def my_times(token: str) -> list[dict]:
    st, body = api_get("/api/F125Stats/player/leaderboardSummary"
                       "?platform=3&mode=00&weather=D", token)
    if st != 200:
        raise SystemExit(f"取成绩失败 {st}：{body[:120]}")
    return json.loads(body)


# ---------------------------------------------------------------- 偏差分析

def dist_to_polyline(pt, poly):
    best = 1e9
    n = len(poly)
    for i in range(n):
        ax, az = poly[i]
        bx, bz = poly[(i + 1) % n]
        dx, dz = bx - ax, bz - az
        L2 = dx * dx + dz * dz
        t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((pt[0] - ax) * dx + (pt[1] - az) * dz) / L2))
        cx, cz = ax + t * dx, az + t * dz
        d = math.hypot(pt[0] - cx, pt[1] - cz)
        if d < best:
            best = d
    return best


def nearest_gate(pt, gates) -> int:
    best, bi = 1e9, 0
    for i, g in enumerate(gates):
        p = g["position"]
        d = (p["x"] - pt[0]) ** 2 + (p["z"] - pt[1]) ** 2
        if d < best:
            best, bi = d, i
    return bi


def deviation_report(points: list[dict], gates: list[dict], spline: dict) -> list[dict]:
    """逐弯给出「这一圈离 EA 标准线最远偏了多少米，偏在哪一侧」。"""
    line = ea_line(gates)
    idx = [nearest_gate((p["x"], p["z"]), gates) for p in points]
    valid = {g["id"] for g in gates}
    out = []
    for c in corners_of(spline, valid):
        s, e = c["start"], c["end"]
        if e is None:
            continue
        offs = []
        for k, gi in enumerate(idx):
            gid = gates[gi]["id"] if gi < len(gates) else None
            if gid is None:
                continue
            inside = (s <= gid <= e) if s <= e else (gid >= s or gid <= e)
            if not inside:
                continue
            d = dist_to_polyline((points[k]["x"], points[k]["z"]), line)
            offs.append((d, gid, points[k]["spd"]))
        if not offs:
            continue
        worst = max(offs, key=lambda x: x[0])
        out.append({
            "no": c["no"], "start": s, "end": e,
            "max_off": round(worst[0], 2),
            "at_gate": worst[1],
            "spd": round(worst[2], 0) if worst[2] is not None else None,
        })
    out.sort(key=lambda r: -r["max_off"])
    return out


def track_metres(gates):
    """每个门对应的沿赛道距离（米）。门是沿赛道顺序排的，累加相邻直线距离即可。

    实测蒙扎：287 个门累加 5728 米，spline 声明 5793 米，差 0.5%（折线近似）。
    要精确定位"第几米"的时候，宁可相信游戏遥测里的 m_lapDistance，这个只用来分弯。
    """
    acc = [0.0]
    for i in range(1, len(gates)):
        a = gates[i - 1]["position"]
        b = gates[i]["position"]
        acc.append(acc[-1] + math.dist((a["x"], a["y"], a["z"]),
                                       (b["x"], b["y"], b["z"])))
    return acc


def lateral_offsets(points, gates, acc=None):
    """把一串 (x, z) 投影到赛道，返回 [(门的 id, 沿赛道米数, 横向偏移)]。

    横向偏移带符号：负 = 左，正 = 右（跟 waypoints 里 left/right limit 同一套符号）。
    这是"走外线 / 走中线 / 左边留空"唯一能量化的路 ——
    dist_to_polyline 只给绝对距离，分不出偏哪一边。

    实测（蒙扎 ghost 一整圈 310 个点）：平均绝对值 0.78 米，范围 -2.18 ~ +4.54 米，
    落在这条赛道 8 米路宽以内 → 游戏世界坐标和 Racenet 的门是同一套坐标系，
    可以直接拿 UDP 抓来的 worldPosition 投进来。
    """
    if acc is None:
        acc = track_metres(gates)
    out = []
    for pt in points:
        i = nearest_gate(pt, gates)
        g = gates[i]
        p, n = g["position"], g["normal"]
        dx, dz = pt[0] - p["x"], pt[1] - p["z"]
        out.append((g["id"], acc[i], round(dx * n["x"] + dz * n["z"], 2)))
    return out


def _nearest_idx(pt, poly):
    """pt / poly 都是 (x, z) 元组。"""
    best, bi = 1e9, 0
    for i, q in enumerate(poly):
        d = (q[0] - pt[0]) ** 2 + (q[1] - pt[1]) ** 2
        if d < best:
            best, bi = d, i
    return bi


def corner_times(points: list[dict], gates: list[dict], spline: dict) -> dict:
    """每个弯用掉多少秒（按弯起止门对应的采样点时刻相减）。

    门 → 采样点用「最近点」匹配，所以要求这一圈跑完整（有起有终）。
    """
    poly = [(p["x"], p["z"]) for p in points]
    idx_of_gate = {}
    for g in gates:
        i = _nearest_idx((g["position"]["x"], g["position"]["z"]), poly)
        if points[i].get("t") is not None:
            idx_of_gate[g["id"]] = i
    valid = {g["id"] for g in gates}
    out = {}
    for c in corners_of(spline, valid):
        s, e = c["start"], c["end"]
        if e is None or s not in idx_of_gate or e not in idx_of_gate:
            continue
        i, j = idx_of_gate[s], idx_of_gate[e]
        if j <= i:
            continue
        out[c["no"]] = (points[j]["t"] - points[i]["t"]) / 1000.0
    return out


# ---------------------------------------------------------------- 着色 / 画图

# 慢=深紫 → 快=亮黄（viridis 五档，色弱友好，也不跟"红色=刹车"打架）
SPEED_RAMP = [(68, 1, 84), (59, 82, 139), (33, 145, 140), (94, 201, 98), (253, 231, 37)]


def speed_color(v, lo, hi):
    if v is None or hi <= lo:
        return "rgb(120,120,120)"
    t = max(0.0, min(1.0, (v - lo) / (hi - lo))) * (len(SPEED_RAMP) - 1)
    i = min(int(t), len(SPEED_RAMP) - 2)
    f = t - i
    a, b = SPEED_RAMP[i], SPEED_RAMP[i + 1]
    return "rgb(%d,%d,%d)" % tuple(round(a[k] + (b[k] - a[k]) * f) for k in range(3))


def poly_d(pts, close=True):
    if not pts:
        return ""
    s = "M%.2f,%.2f" % pts[0] + "".join(" L%.2f,%.2f" % p for p in pts[1:])
    return s + (" Z" if close else "")


def lateral_profile(points: list[dict], gates: list[dict]):
    """每个采样点相对 EA 标准线的横向偏移（米，左正右负）+ 沿赛道的进度 0~1。"""
    line = ea_line(gates)
    n = len(line)
    cum = [0.0]
    for i in range(n):
        a, b = line[i], line[(i + 1) % n]
        cum.append(cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    total = cum[-1] or 1.0
    out = []
    for p in points:
        px, pz = p["x"], p["z"]
        best = (1e9, 0.0, 0.0)
        for i in range(n):
            ax, az = line[i]
            bx, bz = line[(i + 1) % n]
            dx, dz = bx - ax, bz - az
            L2 = dx * dx + dz * dz
            u = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (pz - az) * dz) / L2))
            cx, cz = ax + u * dx, az + u * dz
            d = math.hypot(px - cx, pz - cz)
            if d < best[0]:
                cross = dx * (pz - az) - dz * (px - ax)
                best = (d, cum[i] + u * math.hypot(dx, dz), cross)
        frac = (best[1] / total) % 1.0
        sign = 1.0 if best[2] > 0 else -1.0
        out.append((frac, sign * best[0]))
    out.sort(key=lambda q: q[0])
    return out


def build_chart(laps, gates, spline, W=980, H=132):
    """横向偏移曲线：横轴赛道进度，纵轴离标准线左右偏多少米。"""
    pad_l, pad_r, pad_t, pad_b = 8, 8, 10, 18
    lim = 8.0
    for L in laps:
        prof = L.get("profile") or []
        if prof:
            lim = max(lim, min(20.0, max(abs(v) for _, v in prof) * 1.15))

    def X(f):
        return pad_l + f * (W - pad_l - pad_r)

    def Y(m):
        h = H - pad_t - pad_b
        return pad_t + h / 2 - (m / lim) * (h / 2)

    parts = ['<rect width="%d" height="%d" fill="#0b0f14"/>' % (W, H)]
    for v in (-lim, -lim / 2, lim / 2, lim):
        parts.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#1e293b" '
                     'stroke-width="1"/>' % (pad_l, Y(v), W - pad_r, Y(v)))
    parts.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#475569" '
                 'stroke-width="1.2"/>' % (pad_l, Y(0), W - pad_r, Y(0)))

    line = ea_line(gates)
    n = len(line)
    cum = [0.0]
    for i in range(n):
        a, b = line[i], line[(i + 1) % n]
        cum.append(cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    total = cum[-1] or 1.0
    for c in corners_of(spline, {g["id"] for g in gates}):
        gi = next((k for k, g in enumerate(gates) if g["id"] == c["start"]), None)
        if gi is None:
            continue
        x = X(cum[gi] / total)
        parts.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" stroke="#334155" '
                     'stroke-width="1" stroke-dasharray="2 3"/>' % (x, pad_t, x, H - pad_b))
        parts.append('<text x="%.1f" y="%d" font-size="9" fill="#64748b" '
                     'text-anchor="middle">T%d</text>' % (x, H - 5, c["no"]))

    for L in laps:
        prof = L.get("profile") or []
        if len(prof) < 2:
            continue
        d = "M" + " L".join("%.1f,%.1f" % (X(f), Y(v)) for f, v in prof)
        parts.append('<path d="%s" fill="none" stroke="%s" stroke-width="%.1f" '
                     'opacity=".92"/>' % (d, L["color"], 2.0 if L.get("is_me") else 1.4))
    parts.append('<text x="%d" y="%d" font-size="9" fill="#64748b" text-anchor="end">'
                 '左 +%.0fm</text>' % (pad_l + 34, pad_t + 9, lim))
    return ('<svg viewBox="0 0 %d %d" preserveAspectRatio="none" id="chart">%s</svg>'
            % (W, H, "".join(parts)))


def build_svg(gates, laps, spline, scale_wh=(1040, 660)):
    """赛道 + EA 标准线（虚线）+ 若干条实跑线。"""
    line = ea_line(gates)
    left, right, width = track_edges(gates)
    braked = set(brake_gate_ids(spline))
    xs = [q[0] for q in left + right]
    zs = [q[1] for q in left + right]
    minx, maxx, minz, maxz = min(xs), max(xs), min(zs), max(zs)
    W, H = scale_wh
    pad = 26
    k = min((W - 2 * pad) / (maxx - minx), (H - 2 * pad) / (maxz - minz))
    ox = pad + ((W - 2 * pad) - (maxx - minx) * k) / 2
    oz = pad + ((H - 2 * pad) - (maxz - minz) * k) / 2

    def T(q):
        return (ox + (q[0] - minx) * k, H - oz - (q[1] - minz) * k)

    tl = [T(q) for q in left]
    tr_ = [T(q) for q in right]
    surface = ("M" + " L".join("%.2f,%.2f" % q for q in tl)
               + " L" + " L".join("%.2f,%.2f" % q for q in reversed(tr_)) + " Z")
    el = [T(q) for q in line]

    body = []
    for lap in laps:
        pts = lap["points"]
        dl = [T((q["x"], q["z"])) for q in pts]
        if lap.get("heat"):
            spds = [q["spd"] for q in pts if q["spd"] is not None]
            lo, hi = (min(spds), max(spds)) if spds else (0, 1)
            segs = []
            for i in range(len(dl) - 1):
                c = speed_color(pts[i]["spd"], lo, hi)
                segs.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s"/>'
                            % (dl[i][0], dl[i][1], dl[i + 1][0], dl[i + 1][1], c))
            body.append('<g stroke-width="3.4" stroke-linecap="round" fill="none">%s</g>'
                        % "".join(segs))
        else:
            w = 2.8 if lap.get("is_me") else 1.6
            body.append('<path d="%s" fill="none" stroke="%s" stroke-width="%.1f" '
                        'opacity=".95" stroke-linejoin="round"/>'
                        % (poly_d(dl), lap["color"], w))

    bl_dots = []
    for g in gates:
        if g["id"] in braked:
            x, y = T((g["position"]["x"], g["position"]["z"]))
            bl_dots.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#f59e0b" '
                           'stroke-width="1.6" opacity=".8"/>' % (x - 5, y - 5, x + 5, y + 5))

    corner_lab = []
    for c in corners_of(spline, {g["id"] for g in gates}):
        g = next((x for x in gates if x["id"] == c["start"]), None)
        if not g:
            continue
        x, y = T((g["position"]["x"], g["position"]["z"]))
        corner_lab.append('<circle cx="%.1f" cy="%.1f" r="8.5" fill="#111827" '
                          'stroke="#475569" stroke-width="1"/>'
                          '<text x="%.1f" y="%.1f" font-size="9" fill="#cbd5e1" '
                          'text-anchor="middle" dominant-baseline="central">%d</text>'
                          % (x, y, x, y, c["no"]))

    return (
        '<svg viewBox="0 0 %d %d" preserveAspectRatio="xMidYMid meet" id="map">'
        '<rect width="%d" height="%d" fill="#0b0f14"/>'
        '<path d="%s" fill="#2b3949" stroke="#4b5f78" stroke-width="0.8"/>'
        '<path d="%s" fill="none" stroke="#f1f5f9" stroke-width="2.4" '
        'stroke-dasharray="9 6" opacity=".9" stroke-linecap="round"/>'
        '%s%s%s%s</svg>'
        % (W, H, W, H, surface, poly_d(el), "".join(body),
           "".join(bl_dots), "".join(corner_lab), "")
    )


def _dev_rows_html(dev):
    """离标准线最远的弯：数字 + 一根长度成比例的横条。"""
    dmax = max((d["max_off"] for d in dev), default=1.0) or 1.0
    return "".join(
        "<tr><td>T%d</td><td>%.1f m</td>"
        "<td><span style=\"display:inline-block;height:6px;border-radius:3px;"
        "background:#38bdf8;width:%dpx\"></span></td></tr>"
        % (d["no"], d["max_off"], max(2, round(d["max_off"] / dmax * 72)))
        for d in dev[:8])


def _corner_table(laps, gates, spline):
    """逐弯耗时表，返回 (表头, 行)。只有一圈时只列用时。"""
    ct = {L["label"]: corner_times(L["points"], gates, spline) for L in laps}
    nos = sorted({n for v in ct.values() for n in v})
    rows = ""
    if len(laps) >= 2:
        a, b = laps[0]["label"], laps[1]["label"]
        head = ('<th style="width:26%%">%s</th><th style="width:26%%">%s</th>'
                '<th style="width:30%%">差</th>' % (a, b))
        for n in nos:
            ta, tb = ct[a].get(n), ct[b].get(n)
            if ta is None or tb is None:
                continue
            dv = ta - tb
            rows += ("<tr><td>T%d</td><td>%.3f</td><td>%.3f</td>"
                     "<td class=\"%s\">%+.3f</td></tr>"
                     % (n, ta, tb, "slow" if dv > 0 else "fast", dv))
        return head, rows
    a = laps[0]["label"]
    for n in nos:
        rows += "<tr><td>T%d</td><td colspan=2>%.3f</td></tr>" % (n, ct[a][n])
    return '<th style="width:58%%">用时（秒）</th>', rows


def _lap_rows_html(laps):
    out = ""
    for L in laps:
        m = L["meta"]
        out += ("<tr><td title=\"%s\"><span class=\"sw\" "
                "style=\"background:%s\"></span>%s</td>"
                "<td>%ss</td><td>%.0f</td></tr>"
                % (m["team"] or "", L["color"], L["label"],
                   m["lap_time"], m["top_speed"] or 0))
    return out


def _legend_html(laps):
    out = "".join(
        "<div><span class=\"sw\" style=\"background:%s\"></span>%s　%s s</div>"
        % (L["color"], L["label"], L["meta"]["lap_time"]) for L in laps)
    if any(L.get("heat") for L in laps):
        out += ('<div><span class="sw" style="background:linear-gradient(90deg,'
                '#440154,#fde725)"></span>速度：慢（紫）→ 快（黄）</div>')
    return out


PAGE_HTML = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>%s</title>
<style>
html,body{margin:0;height:100%%;background:#0b0f14;color:#e2e8f0;
  font:14px/1.7 "Microsoft YaHei",system-ui,sans-serif;overflow:hidden}
.wrap{display:flex;height:100vh;box-sizing:border-box;padding:14px;gap:16px}
.left{flex:1 1 auto;display:flex;flex-direction:column;min-width:0;
  height:calc(100vh - 28px)}
#map{flex:1 1 auto;width:100%%;height:100%%;min-height:0}
#chart{flex:0 0 132px;width:100%%;height:132px;margin-top:8px}
.right{flex:0 0 372px;width:372px;max-height:calc(100vh - 28px);
  overflow-y:auto;overflow-x:hidden;padding-right:4px}
.right::-webkit-scrollbar{width:6px}
.right::-webkit-scrollbar-thumb{background:#1f2937;border-radius:3px}
h1{font-size:16px;margin:0 0 10px;font-weight:600}
.card{background:#111827;border:1px solid #1f2937;border-radius:10px;padding:12px 14px;
  margin-bottom:12px}
.card h2{font-size:12px;color:#94a3b8;margin:0 0 8px;font-weight:500}
.stats div{display:flex;justify-content:space-between;padding:3px 0;
  border-bottom:1px dashed #1f2937}
.stats div:last-child{border:0}
.stats span{color:#94a3b8}
.stats b{color:#e2e8f0;font-weight:500}
table{width:100%%;border-collapse:collapse;font-size:12px;table-layout:fixed}
td,th{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
th,td{text-align:left;padding:4px 6px;border-bottom:1px solid #1f2937}
th{color:#94a3b8;font-weight:500;font-size:11px}
td.slow{color:#f87171}
td.fast{color:#4ade80}
.legend div{display:flex;align-items:center;gap:8px;padding:2px 0;font-size:12px;
  color:#cbd5e1}
.sw{display:inline-block;width:14px;height:4px;border-radius:2px;margin-right:6px;
  vertical-align:middle}
</style></head><body>
<div class="wrap">
  <div class="left" style="position:relative">%s%s
    <span class="hint">滚轮放大 · 拖动平移 · 双击复位</span></div>
  <div class="right">
    <h1>%s</h1>
    <div class="card stats">%s</div>
    <div class="card"><h2>圈速</h2>
      <table><tr><th style="width:46%%">车手</th><th style="width:30%%">圈速</th>
      <th style="width:24%%">极速</th></tr>
      %s</table></div>
    <div class="card"><h2>逐弯耗时（秒）</h2>
      <table><tr><th style="width:18%%">弯</th>%s</tr>%s</table></div>
    <div class="card"><h2>离标准线最远的弯</h2>
      <table><tr><th style="width:16%%">弯</th><th style="width:26%%">最远偏离</th>
      <th style="width:58%%"></th></tr>%s</table></div>
    <div class="card legend"><h2>图例</h2>
      <div><span class="sw" style="background:#7dd3fc"></span>EA 标准行车线（门连线，虚线）</div>
      %s
      <div><span style="color:#f59e0b">✕</span>赛道自带刹车线</div>
    </div>
    <div class="card" style="color:#64748b;font-size:11.5px">
      数据：EA Racenet 官方接口（只读）。标准线取自 spline 的门，实跑取自 ghost。
    </div>
  </div>
<script>
(function(){
  var svg = document.getElementById('map');
  if (!svg) { return; }
  var vb0 = svg.getAttribute('viewBox').split(/[ ,]+/).map(Number);
  var vb = vb0.slice();
  function apply(){ svg.setAttribute('viewBox', vb.join(' ')); }
  svg.addEventListener('wheel', function(e){
    e.preventDefault();
    var r = svg.getBoundingClientRect();
    var px = vb[0] + (e.clientX - r.left) / r.width * vb[2];
    var py = vb[1] + (e.clientY - r.top) / r.height * vb[3];
    var k = e.deltaY > 0 ? 1.18 : 1 / 1.18;
    var w = Math.min(vb0[2] * 1.2, Math.max(vb0[2] / 26, vb[2] * k));
    var h = w * vb0[3] / vb0[2];
    vb[0] = px - (px - vb[0]) * (w / vb[2]);
    vb[1] = py - (py - vb[1]) * (h / vb[3]);
    vb[2] = w; vb[3] = h;
    apply();
  }, {passive: false});
  var down = null;
  svg.addEventListener('mousedown', function(e){
    down = {x: e.clientX, y: e.clientY, vb: vb.slice()};
    svg.classList.add('drag');
  });
  window.addEventListener('mousemove', function(e){
    if (!down) { return; }
    var r = svg.getBoundingClientRect();
    vb[0] = down.vb[0] - (e.clientX - down.x) / r.width * down.vb[2];
    vb[1] = down.vb[1] - (e.clientY - down.y) / r.height * down.vb[3];
    apply();
  });
  window.addEventListener('mouseup', function(){ down = null; svg.classList.remove('drag'); });
  svg.addEventListener('dblclick', function(){ vb = vb0.slice(); apply(); });
})();
</script>
</div></body></html>"""


def render(track_name, tid, spline, laps, out_path, my_ssid_val=None):
    """laps: [{"ssid","ghost","meta","label","color","heat"}]，按圈速排好序。"""
    gates = gates_of(spline)
    left, right, width = track_edges(gates)
    for L in laps:
        L["points"] = lap_points(L["ghost"])
        L["profile"] = lateral_profile(L["points"], gates)
    draw_order = [L for L in laps if not L.get("is_me")] + \
                 [L for L in laps if L.get("is_me")]
    svg = build_svg(gates, draw_order, spline)
    chart = build_chart(draw_order, gates, spline)

    speed_lap = next((L for L in laps if L.get("heat")), laps[0])
    dev = deviation_report(speed_lap["points"], gates, spline)
    dev_rows = _dev_rows_html(dev)
    corner_head, corner_rows = _corner_table(laps, gates, spline)
    lap_rows = _lap_rows_html(laps)
    legend = _legend_html(laps)

    m0 = laps[0]["meta"]
    stats = [
        ("赛道", track_name),
        ("圈速", "%ss" % m0["lap_time"]),
        ("分段", " / ".join(m0["sectors"])),
        ("车手", m0["driver"] or "-"),
        ("极速", "%.0f km/h" % (m0["top_speed"] or 0)),
        ("赛道宽度", "%.1f–%.1f m" % (min(width), max(width))),
    ]
    stat_html = "".join("<div><span>%s</span><b>%s</b></div>" % (k, v) for k, v in stats)

    head = "　".join([p for p in [track_name, "你的圈 vs 世界第一"] if p]) if len(laps) >= 2         else "　".join([track_name, "标准行车线 vs 实跑"])

    html = PAGE_HTML % (
        head, svg, chart, head, stat_html, lap_rows,
        corner_head, corner_rows, dev_rows, legend)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")
    return out_path, dev


# ---------------------------------------------------------------- 命令行

def _fetch_spline(token, tid, d):
    """取赛道几何，落盘，打印一行摘要。返回 (spline, 赛道名)。"""
    st, body = api_get("/api/F125Stats/performanceAnalysis/spline?trackId=%s" % tid, token)
    if st != 200:
        print("[X] spline 失败 %s：%s" % (st, body[:150]))
        return None, tid
    spline = json.loads(body)
    save_json(d / "spline.json", spline)
    gates = gates_of(spline)
    _, _, width = track_edges(gates)
    st2, b2 = api_get("/api/F125Stats/values", token)
    name = tid
    if st2 == 200:
        name = json.loads(b2)["f12025TrackTitle"].get(tid, tid)
    print("[OK] %s（%s）：%d 个门，%s m，宽 %.1f–%.1f m" % (
        name, tid, len(gates), spline["distance"]["metres"], min(width), max(width)))
    return spline, name


def _fetch_leaderboard(token, tid, weather, top, d):
    st, body = api_get("/api/F125Stats/leaderboard/%s?platform=3&pageNumber=1"
                       "&mode=00&weather=%s&pageSize=%d&playerFocus=false"
                       "&type=0&version=1&isCrossPlay=true"
                       % (tid, weather, max(top, 10)), token)
    if st != 200:
        print("[X] 榜单失败 %s：%s" % (st, body[:150]))
        return None
    lb = json.loads(body)
    save_json(d / "leaderboard.json", lb)
    print("[OK] 榜单：共 %s 条" % lb.get("totalEntries"))
    return lb


def _fetch_laps(token, tid, weather, want, mine, my_name, d):
    """按 want=[(ssid, 强制标签)] 逐个取 ghost。"""
    laps = []
    for ssid, forced in want:
        st, body = api_get("/api/F125Stats/performanceAnalysis/ghost?platform=3&ssid=%s"
                           "&trackId=%s&mode=00&weather=%s&version=1"
                           % (ssid, tid, weather), token)
        if st != 200:
            print("  [X] %s → %s %s" % (ssid, st, body[:80]))
            continue
        g = json.loads(body)
        save_json(d / ("lap-%s.json" % ssid), g)
        m = lap_meta(g)
        is_me = (mine is not None and str(ssid) == str(mine))
        label = forced or ("你" if is_me else (m["driver"] or ssid))
        laps.append({"ssid": ssid, "ghost": g, "meta": m, "label": label, "is_me": is_me})
        print("  [OK] %s：%ss，%d 点，%.0f km/h" % (
            label, m["lap_time"], len(g["data"]["position"]), m["top_speed"] or 0))
        if my_name and is_me:
            print("        （登录账号 %s）" % my_name)
    return laps


def _style_laps(laps):
    """自己的圈排最前；配色；只有一圈时用速度着色。"""
    order = ["#f97316", "#38bdf8", "#a78bfa", "#4ade80"]
    laps.sort(key=lambda L: (0 if L["is_me"] else 1, float(L["meta"]["lap_time"] or 9999)))
    for i, L in enumerate(laps):
        L["color"] = order[i % len(order)]
        L["heat"] = False
    if len(laps) == 1:
        laps[0]["heat"] = True


def main():
    ap = argparse.ArgumentParser(description="从 Racenet 取赛道几何与真实走线")
    ap.add_argument("--list", action="store_true", help="列出赛道编号")
    ap.add_argument("--my-times", action="store_true", help="列出你自己各赛道的圈速")
    ap.add_argument("--track", default="16", help="赛道编号或名字，如 16 / brazil")
    ap.add_argument("--top", type=int, default=1, help="参考圈取榜单前几名（默认 1）")
    ap.add_argument("--ssid", default=None, help="指定某一圈的 ssid")
    ap.add_argument("--me", action="store_true", help="同时取你自己在榜上的圈做对比")
    ap.add_argument("--only-me", action="store_true", help="只要自己的圈")
    ap.add_argument("--weather", default="D", choices=["D", "W"], help="D 干 / W 湿")
    ap.add_argument("--render", action="store_true", help="生成对比页")
    ap.add_argument("--from-browser", action="store_true", help="从浏览器里取令牌")
    ap.add_argument("--port", type=int, default=0, help="比特浏览器的 CDP 端口")
    a = ap.parse_args()

    if a.from_browser:
        if not a.port:
            raise SystemExit("要 --port")
        tok = grab_token_from_browser(a.port)
        print("令牌已保存（%d 字符）" % len(tok))
        if not a.render and not a.list and not a.my_times:
            return 0

    token = load_token()

    if a.list:
        st, body = api_get("/api/F125Stats/values", token)
        if st != 200:
            print("取赛道表失败", st, body[:120]); return 1
        titles = json.loads(body)["f12025TrackTitle"]
        for k in sorted(titles, key=lambda x: int(x)):
            print("  %s  %s" % (k, titles[k]))
        return 0

    if a.my_times:
        rows = my_times(token)
        print("你记录过的赛道：%d 条" % len(rows))
        for e in sorted(rows, key=lambda x: x.get("trackName") or ""):
            ms = e.get("time")
            print("  %s  %-16s %s  %s  有效=%s" % (
                e.get("trackID"), e.get("trackName", "?"), e.get("weather"),
                ("%.3fs" % (ms / 1000)) if ms else "—", e.get("isValid")))
        return 0

    tid = norm_track(a.track)
    d = dir_of(tid)

    # 1. 赛道几何
    spline, track_name = _fetch_spline(token, tid, d)
    if spline is None:
        return 1
    gates = gates_of(spline)

    # 2. 榜单
    lb = _fetch_leaderboard(token, tid, a.weather, a.top, d)
    if lb is None:
        return 1

    # 自己的 ssid 总要拿到：榜单第一条通常就是「你自己」，选参考圈时必须排除
    mine, my_name = None, None
    try:
        mine, my_name = my_ssid(token)
    except SystemExit as e:
        if a.me or a.only_me:
            print("[!] %s" % e)

    def _rank(e):
        r = e.get("rank")
        return r if isinstance(r, int) else 10 ** 9

    refs = [e for e in sorted(lb["entries"], key=_rank)
            if str(e.get("ssid")) != str(mine)]

    want = []
    if a.only_me:
        want = [(mine, "你")] if mine else []
    elif a.ssid:
        want = [(str(a.ssid), "指定圈")]
    else:
        want = [(e["ssid"], None) for e in refs[:max(1, a.top)]]
        if a.me and mine:
            want.append((mine, "你"))

    # 3. 取圈
    laps = _fetch_laps(token, tid, a.weather, want, mine, my_name, d)

    if not laps:
        print("[X] 一圈都没拿到"); return 1

    _style_laps(laps)

    if a.render:
        slug = (track_name or tid).lower().replace(" ", "-")
        out, dev = render(track_name, tid, spline, laps,
                          HERE / "map" / "复盘" / ("racenet-%s-%s.html" % (tid, slug)),
                          mine if a.me else None)
        print("[OK] 页面 → %s" % out)
        if len(laps) > 1:
            print("     逐弯差距（你 − 参考，正数=你慢）：")
            base = laps[1]["label"]
            for L in [laps[0]]:
                ct0 = corner_times(lap_points(L["ghost"]), gates, spline)
                ct1 = corner_times(lap_points(laps[1]["ghost"]), gates, spline)
                rows = sorted(((n, ct0[n] - ct1[n]) for n in ct0 if n in ct1),
                              key=lambda x: -x[1])
                for n, dv in rows[:5]:
                    print("       T%-2d %+.3f s" % (n, dv))
            del base
        print("     离标准线最远：")
        for r in dev[:3]:
            print("       T%-2d %.1f m（当时 %s km/h）" % (r["no"], r["max_off"], r["spd"]))

    save_json(STORE / "index.json", {
        "updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "track": {"id": tid, "name": track_name},
        "laps": [{"ssid": L["ssid"], "label": L["label"], **L["meta"]} for L in laps],
    })
    return 0


if __name__ == "__main__":
    sys.exit(main())
