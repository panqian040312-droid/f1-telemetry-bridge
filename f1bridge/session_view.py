# -*- coding: utf-8 -*-
"""session_view —— 场次复盘：把 bridge.py 录的逐帧遥测做成能回放、能看走线的一页。

覆盖所有场次类型：一练/排位（Q1–Q3）/冲刺/正赛。场次名从 garage.db 里对出来
（按圈速匹配到 laps 表，再取 sessions.session_type），不是靠文件名猜的。

页面上：
  赛道 + **我的走线**（按速度着色，平滑过）+ **最快圈走线** + **EA 标准线**（虚线）
  左下九条实时输入条（方向盘/速度/刹车/油门/档位/转速/电量/放电/ERS模式）
  右侧四条曲线（速度/油门/ERS电量/刹车），灰线是最快圈参照
  顶部：圈速、三段分段、与最快圈实时差值、轮胎颜色与胎龄
  底部：播放、真实时间、倍速、拖动、**跟随镜头**、全屏

⚠️ 走线要世界坐标（x 和 z）。**2026-10-22 之前的 trace 只存了 x 和 y（y 是海拔）**，
   所以那些场次只能显示"车在赛道上的位置点"，画不出左右偏移的线。
   补了 z 之后新录的场次，会自动切成"走线模式"。

用法：
    python session_view.py                        # 所有可用场次放一页
    python session_view.py --trace xxx.jsonl      # 只看这一份
    python session_view.py --laps 6,7             # 只做这几圈
    python session_view.py --session Q3           # 只做这类场次
    python session_view.py --hz 15                # 采样率
"""

import argparse
import json
import math
import pathlib
import sqlite3
import sys
from collections import Counter, OrderedDict

HERE = pathlib.Path(__file__).resolve().parent
TRACE_DIR = HERE / "trace"
RACENET = TRACE_DIR / "racenet"
OUT_DIR = HERE / "map" / "复盘"
MAP_W, MAP_H = 900, 640
CHART_W = 1000
GAP_S = 0.10
FULL_LAP_M = 3800
MAX_LAPS_PER_SESSION = 20

TYRE_COLOR = {
    16: ("红胎", "#ef4444"), 17: ("黄胎", "#eab308"), 18: ("白胎", "#e5e7eb"),
    7: ("绿胎", "#22c55e"), 8: ("蓝胎", "#3b82f6"),
    9: ("经典干胎", "#a3a3a3"), 10: ("经典雨胎", "#60a5fa"),
}
TYRE_COLOR_BY_NAME = {
    "软胎": "#ef4444", "红胎": "#ef4444", "中性胎": "#eab308", "黄胎": "#eab308",
    "硬胎": "#e5e7eb", "白胎": "#e5e7eb", "半雨胎": "#22c55e", "绿胎": "#22c55e",
    "全雨胎": "#3b82f6", "蓝胎": "#3b82f6",
}
ERS_CODE = {"无": 0, "中等": 1, "热圈": 2, "超车": 3}
# 干胎在数据库里只有编号（C1–C6）。同一场里 C 越大越软：
# 最软=红胎、中间=黄胎、最硬=白胎。这是按软硬排序推的，不是录下来的颜色。
DRY_BY_RANK = ["红胎", "黄胎", "白胎", "红胎", "黄胎", "白胎"]


def mode_code(v) -> int:
    """ERS 模式可能是中文名（解析层）也可能是数字（老数据/测试），两种都认。"""
    if isinstance(v, bool):
        return 0
    if isinstance(v, int):
        return max(0, min(3, v))
    if isinstance(v, str):
        if v.strip().isdigit():
            return max(0, min(3, int(v.strip())))
        return ERS_CODE.get(v.strip(), 0)
    return 0


# ---------------------------------------------------------------- 读遥测

def scan_traces(only: str | None) -> list[pathlib.Path]:
    if only:
        p = pathlib.Path(only)
        if not p.is_absolute():
            p = HERE / only
        if not p.exists():
            raise SystemExit("找不到 trace：%s" % only)
        return [p]
    cands = [p for p in TRACE_DIR.glob("*.jsonl") if p.stat().st_size > 300_000]
    cands.sort(key=lambda p: p.stat().st_mtime)
    if not cands:
        raise SystemExit("trace/ 里没有可用的 jsonl")
    return cands


def load_frames(path: pathlib.Path) -> dict:
    laps = OrderedDict()
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            if d.get("lap") is None or d.get("t") is None:
                continue
            laps.setdefault(int(d["lap"]), []).append(d)
    return laps


def split_runs(frames: list[dict]) -> list[list[dict]]:
    segs, cur = [], []
    for d in frames:
        if cur:
            prev = cur[-1]
            if d["t"] - prev["t"] > 100 * GAP_S or (d.get("dist") or 0) < (prev.get("dist") or 0) - 50:
                segs.append(cur)
                cur = []
        cur.append(d)
    if cur:
        segs.append(cur)
    return segs


def sector_times(seg: list[dict]) -> list[float]:
    out, start, cur = [], seg[0]["t"], seg[0].get("sec") or 1
    for d in seg[1:]:
        s = d.get("sec") or cur
        if s != cur:
            out.append(round(d["t"] - start, 3))
            start, cur = d["t"], s
    out.append(round(seg[-1]["t"] - start, 3))
    return out[:3]


def smooth_arr(vals: list[float], win: int = 5) -> list[float]:
    """滑动平均，按环回处理首尾（一圈本来首尾相接）。"""
    n = len(vals)
    if n < 3 or win < 3:
        return list(vals)
    h = win // 2
    out = []
    for i in range(n):
        acc, cnt = 0.0, 0
        for j in range(i - h, i + h + 1):
            acc += vals[j % n]
            cnt += 1
        out.append(acc / cnt)
    return out


# ---------------------------------------------------------------- 数据库

def db_index() -> dict:
    """garage.db：圈速 → 场次类型 / 配方 / 胎龄 / ERS。"""
    p = HERE / "garage.db"
    if not p.exists():
        return {"laps": [], "sessions": {}}
    con = sqlite3.connect(str(p))
    con.row_factory = sqlite3.Row
    sessions = {r["id"]: dict(r) for r in con.execute("SELECT * FROM sessions")}
    laps = []
    try:
        for r in con.execute("SELECT session_id, lap, lap_ms, compound, tyre_age, "
                             "ers_at_line, ers_mj FROM laps WHERE lap_ms > 30000"):
            laps.append(dict(r))
    except Exception:
        pass
    con.close()
    return {"laps": laps, "sessions": sessions}


def trace_time(path: pathlib.Path):
    """trace 文件名里的时间（bridge.py 用 trace_YYYYMMDD_HHMMSS 命名）。"""
    from datetime import datetime
    try:
        stamp = path.stem.split("_", 1)[1]
        return datetime.strptime(stamp, "%Y%m%d_%H%M%S")
    except Exception:
        return None


def match_db(lap_ms_list, db: dict, started=None):
    """把一串圈对到数据库里的场次。

    先用圈速匹配（|差| <= 120ms），命中至少 2 圈才算数；
    不行再用 trace 开始时间找「之前最近的那一场」，但只当参考、标 ?
    两样都靠不住就老实写「未知场次」。
    """
    rows = db["laps"]
    hits, per_lap = [], []
    for ms in lap_ms_list:
        best, bd = None, 1e9
        for r in rows:
            d = abs(r["lap_ms"] - ms)
            if d < bd:
                best, bd = r, d
        if best is not None and bd <= 120:
            hits.append(best["session_id"])
            per_lap.append(best)
        else:
            per_lap.append({})

    if hits:
        sid, cnt = Counter(hits).most_common(1)[0]
        if cnt >= (2 if len(lap_ms_list) >= 2 else 1):
            s = db["sessions"].get(sid) or {}
            return (s.get("session_type") or "未知场次"), s.get("track_id"), per_lap

    guess = None
    if started:
        best_s, bs = None, None
        for s in db["sessions"].values():
            try:
                from datetime import datetime
                st = datetime.strptime(s["started_at"], "%Y-%m-%d %H:%M:%S")
            except Exception:
                continue
            if st <= started and (bs is None or st > bs):
                best_s, bs = s, st
        if best_s and (started - bs).total_seconds() <= 6 * 3600:
            guess = best_s
    if guess:
        return "%s?" % (guess.get("session_type") or "未知场次"), guess.get("track_id"), per_lap
    return "未知场次", None, per_lap


# ---------------------------------------------------------------- 赛道几何

def racenet_track(track_id):
    """Racenet 的赛道几何（世界坐标）：中线 + 左右边缘。没有就返回 None。"""
    if track_id is None:
        return None
    f = RACENET / ("t%s" % track_id) / "spline.json"
    if not f.exists():
        return None
    sp = json.loads(f.read_text(encoding="utf-8"))
    routes = (sp["track"].get("routes") or {}).get("route") or []
    main = next((r for r in routes if r.get("type") == "track"), None)
    gates = {g["id"]: g for g in (sp["track"].get("gates") or {}).get("gate") or []}
    if not main or not gates:
        return None
    ids = [ln["to_gate"] for ln in (sp["track"].get("links") or {}).get("link") or []
           if main["from_link"] <= ln["id"] <= main["to_link"]]
    order = [gates[i] for i in ids if i in gates]
    line, left, right = [], [], []
    for g in order:
        p, nm = g["position"], g["normal"]
        L = math.hypot(nm["x"], nm["z"]) or 1.0
        nx, nz = nm["x"] / L, nm["z"] / L
        off = {w["type"]: w["length"]
               for w in (g.get("waypoints") or {}).get("waypoint") or []}
        lo = off.get("left_track_limit", 0.0)
        hi = off.get("right_track_limit", 0.0)
        line.append((p["x"], p["z"]))
        left.append((p["x"] + nx * lo, p["z"] + nz * lo))
        right.append((p["x"] + nx * hi, p["z"] + nz * hi))
    return {"line": line, "left": left, "right": right}


def aligned_ring():
    """没有世界坐标时的退路：沿圈每 5 米的经纬度环。"""
    f = HERE / "map" / "aligned.json"
    if not f.exists():
        return None
    d = json.loads(f.read_text(encoding="utf-8"))
    eq = d.get("eq") or []
    if not eq:
        return None
    lat0 = sum(p[0] for p in eq) / len(eq)
    lon0 = sum(p[1] for p in eq) / len(eq)
    kx = math.cos(math.radians(lat0))
    return [((p[1] - lon0) * kx, (p[0] - lat0)) for p in eq]


# ---------------------------------------------------------------- 组装

def lap_payload(seg: list[dict], step: int) -> dict:
    s = seg[::step]
    if s[-1] is not seg[-1]:
        s.append(seg[-1])
    t0 = s[0]["t"]
    return {
        "lap": round(s[-1]["t"] - t0, 3),
        "sectors": sector_times(seg),
        "t": [int(round((x["t"] - t0) * 1000)) for x in s],
        "dist": [int(round(x.get("dist") or 0)) for x in s],
        "spd": [int(round(x.get("spd") or 0)) for x in s],
        "thr": [int(round((x.get("thr") or 0) * 100)) for x in s],
        "brk": [int(round((x.get("brk") or 0) * 100)) for x in s],
        "gear": [int(x.get("gear") or 0) for x in s],
        "steer": [int(round(x.get("steer") or 0)) for x in s],
        "rpm": [int(round((x.get("rpm") or 0) / 50.0) * 50) for x in s],
        "_raw": s,
    }


def build_session(path: pathlib.Path, hz: float, keep, db: dict):
    frames = load_frames(path)
    step = max(1, int(round(60.0 / hz)))
    laps = []
    for no in sorted(frames):
        segs = [x for x in split_runs(frames[no]) if len(x) > 60]
        if not segs:
            continue
        seg = max(segs, key=lambda x: max(d["dist"] for d in x) - min(d["dist"] for d in x))
        span = max(d["dist"] for d in seg) - min(d["dist"] for d in seg)
        if span < FULL_LAP_M or (keep and no not in keep):
            continue
        L = lap_payload(seg, step)
        if not (20.0 <= L["lap"] <= 300.0):
            continue          # 会话时间重置过，算出来的圈速是负数/离谱值，直接丢
        L["no"] = no
        laps.append(L)
    if not laps:
        return None

    laps.sort(key=lambda r: r["lap"])
    laps = laps[:MAX_LAPS_PER_SESSION]
    for i, L in enumerate(laps):
        L["rank"] = i + 1
    laps[0]["best"] = True

    stype, tid, rows = match_db([L["lap"] * 1000 for L in laps], db, trace_time(path))
    row_of = {L["no"]: r for L, r in zip(laps, rows) if r}
    has_world = all(L["_raw"][0].get("z") is not None for L in laps)

    for L in laps:
        raw = L.pop("_raw")
        if has_world:
            L["x"] = smooth_arr([d["x"] for d in raw])
            L["z"] = smooth_arr([d["z"] for d in raw])
        if any(d.get("e") is not None for d in raw):
            L["e"] = [round(d["e"], 1) if d.get("e") is not None else -1 for d in raw]
        if any(d.get("mk") is not None for d in raw):
            L["mk"] = [int(round(d["mk"] or 0)) for d in raw]
        if any(d.get("em") is not None for d in raw):
            L["em"] = [mode_code(d["em"]) for d in raw]
        cp = [d.get("cp") for d in raw if d.get("cp") is not None]
        row = row_of.get(L["no"]) or {}
        if cp:
            name, col = TYRE_COLOR.get(max(set(cp), key=cp.count), ("未知", "#64748b"))
            L["tyre"], L["tyreColor"] = name, col
            L["age"] = next((d.get("age") for d in reversed(raw)
                             if d.get("age") is not None), None)
        elif row.get("compound"):
            L["cpRaw"] = row["compound"]          # 例如 "C3" / "半雨胎"
            L["age"] = row.get("tyre_age")
        if row.get("ers_at_line") is not None:
            L["ersLine"] = round(row["ers_at_line"], 1)
        if row.get("ers_mj") is not None:
            L["ersMj"] = round(row["ers_mj"], 2)

    dry = sorted({int(x[1:]) for x in
                  (L.get("cpRaw") or "" for L in laps)
                  if len(x) > 1 and x[0] == "C" and x[1:].isdigit()}, reverse=True)
    for L in laps:
        raw_cp = L.pop("cpRaw", None)
        if not raw_cp or L.get("tyre"):
            continue
        if raw_cp in TYRE_COLOR_BY_NAME:                    # 雨胎：本来就是颜色
            L["tyre"], L["tyreColor"] = raw_cp, TYRE_COLOR_BY_NAME[raw_cp]
        elif raw_cp[0] == "C" and raw_cp[1:].isdigit() and dry:
            i = dry.index(int(raw_cp[1:])) if int(raw_cp[1:]) in dry else 0
            L["tyre"], L["tyreColor"] = DRY_BY_RANK[i], TYRE_COLOR_BY_NAME[DRY_BY_RANK[i]]
        else:
            L["tyre"], L["tyreColor"] = "配方未知", "#64748b"

    first = rows[0]["session_id"] if rows and rows[0] else None
    return {
        "file": path.name,
        "label": "%s · %s" % (path.stem.split("_", 1)[-1], stype),
        "type": stype,
        "track": (db["sessions"].get(first) or {}).get("track_name", "") if first else "",
        "trackId": tid,
        "mode": "world" if has_world else "ring",
        "laps": laps,
    }


def project(sessions: list[dict]) -> dict:
    """把所有点投到同一块画布上。"""
    world = [s for s in sessions if s["mode"] == "world"]
    track = racenet_track(world[0]["trackId"]) if world else None
    # 有世界坐标就走「走线模式」；Racenet 几何只是额外画个赛道轮廓，没有也能画线
    use_world = bool(world)

    if use_world:
        pts = []
        for s in sessions:
            for L in s["laps"]:
                pts += list(zip(L.get("x") or [], L.get("z") or []))
        if track:
            pts += track["left"] + track["right"]
    else:
        ring = aligned_ring()
        if not ring:
            raise SystemExit("既没有世界坐标，也没有 map/aligned.json，画不出赛道")
        pts = list(ring)

    xs = [p[0] for p in pts]
    zs = [p[1] for p in pts]
    minx, maxx, minz, maxz = min(xs), max(xs), min(zs), max(zs)
    pad = 24
    k = min((MAP_W - 2 * pad) / (maxx - minx or 1), (MAP_H - 2 * pad) / (maxz - minz or 1))
    ox = pad + ((MAP_W - 2 * pad) - (maxx - minx) * k) / 2
    oz = pad + ((MAP_H - 2 * pad) - (maxz - minz) * k) / 2

    def T(p):
        return (ox + (p[0] - minx) * k, MAP_H - oz - (p[1] - minz) * k)

    out = {"mode": "world" if use_world else "ring", "surface": "", "center": "",
           "ea": "", "road": ""}
    if use_world:
        if track:
            tl = [T(p) for p in track["left"]]
            tr_ = [T(p) for p in track["right"]]
            out["surface"] = ("M" + " L".join("%.1f,%.1f" % q for q in tl)
                              + " L" + " L".join("%.1f,%.1f" % q for q in reversed(tr_)) + " Z")
            el = [T(p) for p in track["line"]]
            out["ea"] = "M" + " L".join("%.1f,%.1f" % q for q in el) + " Z"
        best_lap = min((L for s in sessions for L in s["laps"]), key=lambda r: r["lap"])
        bxy = [T((x, z)) for x, z in zip(best_lap.get("x") or [], best_lap.get("z") or [])]
        out["center"] = ("M" + " L".join("%.1f,%.1f" % q for q in bxy) + " Z") if bxy else ""
        for s in sessions:
            for L in s["laps"]:
                xy = [T((x, z)) for x, z in zip(L.get("x") or [], L.get("z") or [])]
                L["px"] = smooth_arr([q[0] for q in xy])
                L["py"] = smooth_arr([q[1] for q in xy])
    else:
        ring = [T(p) for p in aligned_ring()]
        out["center"] = "M" + " L".join("%.1f,%.1f" % q for q in ring) + " Z"
        out["road"] = out["center"]        # 没有真实宽度，用固定视觉宽度当路面
        for s in sessions:
            for L in s["laps"]:
                L["px"], L["py"] = [], []
    out["ring"] = {"x": [round(q[0], 1) for q in [T(p) for p in (aligned_ring() or [])]],
                   "y": [round(q[1], 1) for q in [T(p) for p in (aligned_ring() or [])]]}
    out["ring"]["n"] = len(out["ring"]["x"])
    return out


def add_delta(laps: list[dict]) -> None:
    best = min(laps, key=lambda r: r["lap"])
    bd, bt = best["dist"], best["t"]
    for L in laps:
        L["best"] = (L is best)
        if L is best:
            continue
        out = []
        for i, dist in enumerate(L["dist"]):
            lo, hi = 0, len(bd) - 1
            while lo < hi:
                mid = (lo + hi) // 2
                if bd[mid] < dist:
                    lo = mid + 1
                else:
                    hi = mid
            j = lo
            if j <= 0:
                ref = bt[0]
            elif j >= len(bd):
                ref = bt[-1]
            else:
                span = (bd[j] - bd[j - 1]) or 1
                ref = bt[j - 1] + (bt[j] - bt[j - 1]) * ((dist - bd[j - 1]) / span)
            out.append(round((L["t"][i] - ref) / 1000.0, 2))
        L["delta"] = out


def polyline(vals, vmax):
    n = len(vals)
    span = vmax or 1
    return " ".join("%.1f,%.1f" % (i / max(1, n - 1) * CHART_W,
                                   100 - max(0.0, min(1.0, float(v or 0) / span)) * 100)
                    for i, v in enumerate(vals))


PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>__TITLE__</title>
<style>
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:#0d1014;color:#e6edf3;
 font:14px/1.5 "Segoe UI","Microsoft YaHei",sans-serif;overflow:hidden}
.app{display:grid;grid-template-rows:52px 1fr 64px;height:100vh;padding:10px 14px;gap:10px}
header{display:flex;align-items:center;gap:12px}
h1{font-size:15px;font-weight:600;margin:0}
.big{font-size:22px;font-weight:600;font-variant-numeric:tabular-nums}
.sec{display:flex;gap:10px;font-size:12px;color:#8b949e}
.sec b{color:#c9d1d9;font-weight:500;font-variant-numeric:tabular-nums}
.delta{font-size:15px;font-variant-numeric:tabular-nums;color:#8b949e;min-width:72px;
 text-align:right}
.spacer{flex:1}
select{background:#161b22;color:#c9d1d9;border:1px solid #2b3440;border-radius:8px;
 padding:3px 8px;font-size:12.5px;max-width:250px}
.tyre{display:inline-flex;align-items:center;gap:7px;font-size:12.5px;color:#c9d1d9;
 border:1px solid #2b3440;border-radius:10px;padding:2px 10px}
.tyre i{width:9px;height:9px;border-radius:50%;display:inline-block}
.tyre b{font-weight:500;color:#e6edf3}
main{display:grid;grid-template-columns:1fr 500px;gap:10px;min-height:0}
.left{display:grid;grid-template-rows:1fr 158px;gap:10px;min-height:0}
.panel{background:#12161c;border:1px solid #222b36;border-radius:12px;position:relative;
 overflow:hidden}
#track{width:100%;height:100%;display:block}
.mode{position:absolute;right:10px;top:8px;font-size:11px;color:#64748b}
.inputs{display:grid;grid-template-columns:repeat(3,1fr);grid-template-rows:repeat(3,1fr);
 gap:3px 20px;padding:10px 16px}
.row{display:grid;grid-template-columns:56px 1fr 62px;align-items:center;gap:10px;
 font-size:12px;color:#8b949e}
.bar{height:9px;background:#1b222c;border-radius:5px;position:relative;overflow:hidden}
.fill{height:100%;width:0;border-radius:5px}
#fSteer{position:absolute;top:0;bottom:0;left:50%;width:0;background:#c9d1d9;border-radius:5px}
.mid{position:absolute;left:50%;top:-2px;bottom:-2px;width:1px;background:#2b3440}
.val{text-align:right;color:#e6edf3;font-variant-numeric:tabular-nums}
.right{display:grid;grid-template-rows:repeat(4,1fr);gap:10px;min-height:0}
.chart{padding:6px 8px}
.chart .lab{position:absolute;left:12px;top:5px;font-size:11px;color:#8b949e;z-index:2}
.chart .lab b{color:#e6edf3;font-weight:500;font-variant-numeric:tabular-nums}
.chart svg{width:100%;height:100%;display:block}
footer{display:flex;align-items:center;gap:12px;padding:0 4px}
button{background:#1b222c;color:#e6edf3;border:1px solid #2b3440;border-radius:9px;
 height:34px;min-width:38px;padding:0 10px;cursor:pointer;font-size:13px}
button:hover{background:#232c38}
button.on{background:#1e3a5f;border-color:#2f5d8a;color:#cfe4ff}
#seek{flex:1;-webkit-appearance:none;height:6px;border-radius:3px;background:#1b222c;
 outline:none}
#seek::-webkit-slider-thumb{-webkit-appearance:none;width:14px;height:14px;border-radius:50%;
 background:#e6edf3;cursor:pointer}
#clock{font-variant-numeric:tabular-nums;font-size:15px;min-width:130px}
#clock span{color:#5b6673}
</style></head><body>
<div class="app">
  <header>
    <h1>__TRACK__</h1>
    <select id="sess"></select>
    <span class="big" id="lapTime">--</span>
    <div class="sec" id="secs"></div>
    <span class="delta" id="delta">--</span>
    <span class="spacer"></span>
    <span class="tyre" id="tyre"><i></i><span>轮胎 —</span></span>
    <select id="pick"></select>
  </header>
  <main>
    <div class="left">
      <div class="panel"><svg id="track" viewBox="0 0 __MAPW__ __MAPH__"
        preserveAspectRatio="xMidYMid meet"><g id="cam">__TRACK_SVG__</g></svg>
        <span class="mode">__MODETEXT__</span></div>
      <div class="panel inputs">
        <div class="row"><span>方向盘</span>
          <div class="bar"><div class="mid"></div><div id="fSteer"></div></div>
          <span class="val" id="vSteer">0°</span></div>
        <div class="row"><span>速度</span>
          <div class="bar"><div class="fill" id="fSpd" style="background:#7dd3fc"></div></div>
          <span class="val" id="vSpd">0</span></div>
        <div class="row"><span>刹车</span>
          <div class="bar"><div class="fill" id="fBrk" style="background:#ef4444"></div></div>
          <span class="val" id="vBrk">0%</span></div>
        <div class="row"><span>油门</span>
          <div class="bar"><div class="fill" id="fThr" style="background:#22c55e"></div></div>
          <span class="val" id="vThr">0%</span></div>
        <div class="row"><span>档位</span>
          <div class="bar"><div class="fill" id="fGear" style="background:#a78bfa"></div></div>
          <span class="val" id="vGear">N</span></div>
        <div class="row"><span>转速</span>
          <div class="bar"><div class="fill" id="fRpm" style="background:#f59e0b"></div></div>
          <span class="val" id="vRpm">0</span></div>
        <div class="row"><span>电量</span>
          <div class="bar"><div class="fill" id="fErs" style="background:#38bdf8"></div></div>
          <span class="val" id="vErs">—</span></div>
        <div class="row"><span>放电</span>
          <div class="bar"><div class="fill" id="fMgu" style="background:#e879f9"></div></div>
          <span class="val" id="vMgu">—</span></div>
        <div class="row"><span>ERS 模式</span>
          <div class="bar"><div class="fill" id="fMode" style="background:#facc15"></div></div>
          <span class="val" id="vMode">—</span></div>
      </div>
    </div>
    <div class="right">
      <div class="panel chart"><div class="lab">速度 <b id="lSpd">0</b> km/h</div>
        <svg viewBox="0 0 __CHARTW__ 100" preserveAspectRatio="none">__GRID__
          <polyline id="gSpd" fill="none" stroke="#31404f" stroke-width="1.2"/>
          <polyline id="cSpd" fill="none" stroke="#7dd3fc" stroke-width="1.6"/>
          <line id="hSpd" x1="0" y1="0" x2="0" y2="100" stroke="#e6edf3" stroke-width="1.2"
            opacity=".85"/></svg></div>
      <div class="panel chart"><div class="lab">油门 <b id="lThr">0</b> %</div>
        <svg viewBox="0 0 __CHARTW__ 100" preserveAspectRatio="none">__GRID__
          <polyline id="gThr" fill="none" stroke="#2a3b2f" stroke-width="1.2"/>
          <polyline id="cThr" fill="none" stroke="#22c55e" stroke-width="1.6"/>
          <line id="hThr" x1="0" y1="0" x2="0" y2="100" stroke="#e6edf3" stroke-width="1.2"
            opacity=".85"/></svg></div>
      <div class="panel chart"><div class="lab">ERS 电量 <b id="lErs">—</b> %</div>
        <svg viewBox="0 0 __CHARTW__ 100" preserveAspectRatio="none">__GRID__
          <polyline id="gErs" fill="none" stroke="#24404f" stroke-width="1.2"/>
          <polyline id="cErs" fill="none" stroke="#38bdf8" stroke-width="1.6"/>
          <line id="hErs" x1="0" y1="0" x2="0" y2="100" stroke="#e6edf3" stroke-width="1.2"
            opacity=".85"/></svg></div>
      <div class="panel chart"><div class="lab">刹车 <b id="lBrk">0</b> %</div>
        <svg viewBox="0 0 __CHARTW__ 100" preserveAspectRatio="none">__GRID__
          <polyline id="gBrk" fill="none" stroke="#3d2a2a" stroke-width="1.2"/>
          <polyline id="cBrk" fill="none" stroke="#ef4444" stroke-width="1.6"/>
          <line id="hBrk" x1="0" y1="0" x2="0" y2="100" stroke="#e6edf3" stroke-width="1.2"
            opacity=".85"/></svg></div>
    </div>
  </main>
  <footer>
    <button id="play">▶</button>
    <span id="clock">00:00.000 <span>/ --</span></span>
    <button id="rate">x1</button>
    <input id="seek" type="range" min="0" max="1000" value="0">
    <button id="follow">跟随</button>
    <button id="full">⛶</button>
  </footer>
</div>
<script>
var SESSIONS = __SESSIONS__;
var RING = __RING__;
var si = 0, cur = 0, t = 0, playing = false, rate = 1, last = 0, bestIdx = 0;
var follow = false, camX = null, camY = null;   // 默认全览，先让人看到整条赛道
var CW = __MAPW__, CH = __MAPH__;
var $ = function(id){ return document.getElementById(id); };

function sess(){ return SESSIONS[si]; }
function lap(){ return sess().laps[cur]; }
function maxT(){ var a = lap().t; return a[a.length - 1] || 1; }

function fmt(ms){
  ms = Math.max(0, Math.round(ms));
  var m = Math.floor(ms / 60000), s = Math.floor(ms % 60000 / 1000), r = Math.round(ms % 1000);
  if (r === 1000) { s += 1; r = 0; }
  return (m < 10 ? "0" : "") + m + ":" + (s < 10 ? "0" : "") + s + "." +
         (r < 100 ? (r < 10 ? "00" : "0") : "") + r;
}
function idxAt(a, tt){
  var lo = 0, hi = a.length - 1;
  while (lo < hi) { var m = (lo + hi) >> 1; if (a[m] < tt) { lo = m + 1; } else { hi = m; } }
  return lo;
}
function lerp(a, b, f){ return a + (b - a) * f; }

function carPos(i, j, f){
  var L = lap();
  if (L.px && L.px.length) {
    return [lerp(L.px[i], L.px[j], f), lerp(L.py[i], L.py[j], f),
            Math.atan2(L.py[j] - L.py[i], L.px[j] - L.px[i]) * 180 / Math.PI];
  }
  if (!RING.n) { return null; }
  var dd = lerp(L.dist[i], L.dist[j], f) / (L.maxd || 1) * (RING.n - 1);
  var k = Math.min(RING.n - 2, Math.max(0, Math.floor(dd))), u = dd - k;
  return [lerp(RING.x[k], RING.x[k + 1], u), lerp(RING.y[k], RING.y[k + 1], u),
          Math.atan2(RING.y[k + 1] - RING.y[k], RING.x[k + 1] - RING.x[k]) * 180 / Math.PI];
}

function applyCam(p){
  var g = $("cam");
  if (!g) { return; }
  if (!follow || !p) { g.setAttribute("transform", ""); return; }
  var k = 2.6;
  if (camX === null) { camX = p[0]; camY = p[1]; }
  camX += (p[0] - camX) * 0.16;
  camY += (p[1] - camY) * 0.16;
  g.setAttribute("transform", "translate(" + (CW / 2 - k * camX).toFixed(1) + "," +
                 (CH / 2 - k * camY).toFixed(1) + ") scale(" + k + ")");
}

function draw(){
  var L = lap(), n = L.t.length, i = idxAt(L.t, t);
  var j = Math.min(i + 1, n - 1);
  var dt = (L.t[j] - L.t[i]) || 1;
  var f = Math.max(0, Math.min(1, (t - L.t[i]) / dt));

  $("clock").innerHTML = fmt(t) + ' <span>/ ' + fmt(maxT()) + '</span>';
  $("seek").value = String(Math.round(t / maxT() * 1000));

  var de = $("delta");
  var dv = (L.delta && L.delta.length > i) ? L.delta[i] : null;
  if (L.best) { de.textContent = "最快圈"; de.style.color = "#8b949e"; }
  else if (dv === null) { de.textContent = "--"; de.style.color = "#8b949e"; }
  else { de.textContent = (dv >= 0 ? "+" : "") + dv.toFixed(2) + "s";
         de.style.color = dv > 0 ? "#ef4444" : "#22c55e"; }

  var spd = lerp(L.spd[i], L.spd[j], f), thr = lerp(L.thr[i], L.thr[j], f);
  var brk = lerp(L.brk[i], L.brk[j], f), st = lerp(L.steer[i], L.steer[j], f);
  var gr = L.gear[i], rpm = lerp(L.rpm[i], L.rpm[j], f);

  $("vSpd").textContent = Math.round(spd);
  $("vThr").textContent = Math.round(thr) + "%";
  $("vBrk").textContent = Math.round(brk) + "%";
  $("vSteer").textContent = Math.round(st) + "°";
  $("vGear").textContent = gr > 0 ? gr : "N";
  $("vRpm").textContent = Math.round(rpm);
  $("lSpd").textContent = Math.round(spd);
  $("lThr").textContent = Math.round(thr);
  $("lBrk").textContent = Math.round(brk);
  $("fSpd").style.width = Math.min(100, spd / (L.vmax || 1) * 100) + "%";
  $("fThr").style.width = Math.max(0, Math.min(100, thr)) + "%";
  $("fBrk").style.width = Math.max(0, Math.min(100, brk)) + "%";
  $("fGear").style.width = Math.max(0, Math.min(100, gr / 8 * 100)) + "%";
  $("fRpm").style.width = Math.max(0, Math.min(100, rpm / 13000 * 100)) + "%";
  var sw = Math.max(-1, Math.min(1, st / 45)) * 50;
  $("fSteer").style.left = (50 + Math.min(0, sw)) + "%";
  $("fSteer").style.width = Math.abs(sw) + "%";

  var MODE = ["无", "中等", "热圈", "超车"];
  var ev = (L.e && L.e.length > i && L.e[i] >= 0) ? lerp(L.e[i], L.e[j], f) : null;
  if (ev === null) { $("vErs").textContent = "—"; $("lErs").textContent = "—";
                     $("fErs").style.width = "0%"; }
  else { $("vErs").textContent = Math.round(ev) + "%"; $("lErs").textContent = Math.round(ev);
         $("fErs").style.width = Math.max(0, Math.min(100, ev)) + "%"; }
  var mkv = (L.mk && L.mk.length > i) ? L.mk[i] : null;
  if (mkv === null) { $("vMgu").textContent = "—"; $("fMgu").style.width = "0%"; }
  else { $("vMgu").textContent = mkv + " kW";
         $("fMgu").style.width = Math.max(0, Math.min(100, mkv / 120 * 100)) + "%"; }
  var emv = (L.em && L.em.length > i) ? L.em[i] : null;
  if (emv === null) { $("vMode").textContent = "—"; $("fMode").style.width = "0%"; }
  else { $("vMode").textContent = MODE[emv] || "—";
         $("fMode").style.width = ((emv + 1) / 4 * 100) + "%"; }

  var px = t / maxT() * 1000;
  ["hSpd", "hThr", "hBrk", "hErs"].forEach(function(id){
    var l = $(id); if (l) { l.setAttribute("x1", px); l.setAttribute("x2", px); }
  });

  var p = carPos(i, j, f);
  var car = $("car");
  if (car && p) {
    car.setAttribute("transform", "translate(" + p[0].toFixed(1) + "," + p[1].toFixed(1) +
                     ") rotate(" + p[2].toFixed(1) + ")");
  }
  applyCam(p);

  var tr = $("trail");
  if (tr) {
    if (L.px && L.px.length) {
      var seg = [];
      for (var q = 0; q <= i; q++) { seg.push(L.px[q].toFixed(1) + "," + L.py[q].toFixed(1)); }
      tr.setAttribute("points", seg.join(" "));
    } else {
      var seg2 = [], dd2 = lerp(L.dist[i], L.dist[j], f) / (L.maxd || 1) * (RING.n - 1);
      var step2 = Math.max(1, Math.floor(RING.n / 400));
      for (var q2 = 0; q2 <= dd2; q2 += step2) {
        var k2 = Math.min(RING.n - 1, Math.round(q2));
        seg2.push(RING.x[k2].toFixed(1) + "," + RING.y[k2].toFixed(1));
      }
      tr.setAttribute("points", seg2.join(" "));
    }
  }
}

function tick(now){
  if (playing) {
    if (!last) { last = now; }
    var d = now - last; last = now;
    t += d * rate;
    if (t >= maxT()) { t = maxT(); playing = false; $("play").textContent = "▶"; }
    draw();
  } else { last = 0; }
  requestAnimationFrame(tick);
}

function pathOf(L){
  if (!L || !L.px || !L.px.length) { return ""; }
  var d = "M" + L.px[0].toFixed(1) + "," + L.py[0].toFixed(1);
  for (var i = 1; i < L.px.length; i++) {
    d += " L" + L.px[i].toFixed(1) + "," + L.py[i].toFixed(1);
  }
  return d + " Z";
}

function setChart(id, pts){ var e = $(id); if (e) { e.setAttribute("points", pts || ""); } }

function pickLap(k){
  cur = k; t = 0; playing = false; camX = camY = null;
  $("play").textContent = "▶";
  var L = lap(), B = sess().laps[bestIdx];
  $("lapTime").textContent = fmt(L.lap * 1000);
  $("secs").innerHTML = L.sectors.length === 3
    ? '<span>分段</span> <b>' + L.sectors.map(function(s){ return s.toFixed(3); }).join(" / ") + '</b>'
    : "";
  var ty = $("tyre");
  if (L.tyre) {
    ty.innerHTML = '<i style="background:' + L.tyreColor + '"></i><span>' + L.tyre +
      (L.age !== null && L.age !== undefined ? '　<b>第 ' + L.age + ' 圈胎龄</b>' : '') +
      (L.ersLine !== undefined ? '　<b>进线 ' + L.ersLine + '%</b>' : '') + '</span>';
  } else { ty.innerHTML = '<i style="background:#2b3440"></i><span>轮胎 —（没记录）</span>'; }
  setChart("cSpd", L.pSpd); setChart("gSpd", B.pSpd);
  setChart("cThr", L.pThr); setChart("gThr", B.pThr);
  setChart("cBrk", L.pBrk); setChart("gBrk", B.pBrk);
  setChart("cErs", L.pErs); setChart("gErs", B.pErs);
  var bl = $("bestline"), cl = $("curline");
  if (bl) { bl.setAttribute("d", pathOf(B)); }
  if (cl) { cl.setAttribute("d", L.best ? "" : pathOf(L)); }
  draw();
}

function loadSession(index){
  si = index; cur = 0;
  var S = sess();
  bestIdx = 0;
  S.laps.forEach(function(L, i){ if (L.best) { bestIdx = i; } });
  var p = $("pick");
  p.innerHTML = "";
  S.laps.forEach(function(L, i){
    var o = document.createElement("option");
    o.value = String(i);
    o.textContent = "第 " + L.no + " 圈　" + fmt(L.lap * 1000) + (L.best ? "　★最快" : "") +
      (L.tyre ? "　" + L.tyre : "");
    p.appendChild(o);
  });
  p.value = String(bestIdx);
  pickLap(bestIdx);
}

document.addEventListener("DOMContentLoaded", function(){
  var s = $("sess");
  SESSIONS.forEach(function(S, i){
    var o = document.createElement("option");
    o.value = String(i);
    o.textContent = S.label + "（" + S.laps.length + " 圈）";
    s.appendChild(o);
  });
  s.value = "0";
  loadSession(0);
  s.addEventListener("change", function(){ loadSession(parseInt(this.value, 10)); });
  $("pick").addEventListener("change", function(){ pickLap(parseInt(this.value, 10)); });
  $("play").addEventListener("click", function(){
    if (t >= maxT()) { t = 0; }
    playing = !playing; this.textContent = playing ? "❚❚" : "▶"; last = 0;
  });
  $("rate").addEventListener("click", function(){
    var seq = [1, 2, 4, 0.5];
    rate = seq[(seq.indexOf(rate) + 1) % seq.length];
    this.textContent = "x" + rate;
  });
  $("seek").addEventListener("input", function(){
    t = this.value / 1000 * maxT(); camX = camY = null; draw();
  });
  $("follow").addEventListener("click", function(){
    follow = !follow; camX = camY = null; this.className = follow ? "on" : "";
    applyCam(null); draw();
  });
  $("full").addEventListener("click", function(){
    if (document.fullscreenElement) { document.exitFullscreen(); }
    else { document.documentElement.requestFullscreen(); }
  });
  document.addEventListener("keydown", function(e){
    if (e.code === "Space") { e.preventDefault(); $("play").click(); }
    if (e.code === "ArrowRight") { t = Math.min(maxT(), t + 500); draw(); }
    if (e.code === "ArrowLeft") { t = Math.max(0, t - 500); draw(); }
  });
  requestAnimationFrame(tick);
});
</script></body></html>"""

TRACK_SVG = """__BG__
<path d="__ROAD__" fill="none" stroke="#26313f" stroke-width="24"
  stroke-linejoin="round" stroke-linecap="round"/>
<path d="__ROAD__" fill="none" stroke="#3b4b60" stroke-width="24" opacity=".45"/>
<path d="__SURFACE__" fill="#2b3949" stroke="#4b5f78" stroke-width="0.8"/>
<path d="__EA__" fill="none" stroke="#7dd3fc" stroke-width="1.5" stroke-dasharray="7 6"
      opacity=".5"/>
<path d="__CENTER__" fill="none" stroke="#4b5f78" stroke-width="1"/>
<path id="bestline" fill="none" stroke="#93a4b8" stroke-width="1.8" opacity=".55"/>
<path id="curline" fill="none" stroke="#f97316" stroke-width="1.8" opacity=".35"/>
<polyline id="trail" fill="none" stroke="#f59e0b" stroke-width="2.4" opacity=".9"
  stroke-linejoin="round" stroke-linecap="round"/>
<g id="car"><circle r="5" fill="#f97316" stroke="#0b0f14" stroke-width="1.2"/>
<polygon points="13,0 -6,-4.5 -6,4.5" fill="#f97316" opacity=".95"/></g>"""

GRID = ('<line x1="0" y1="25" x2="1000" y2="25" stroke="#1a222c" stroke-width=".6"/>'
        '<line x1="0" y1="50" x2="1000" y2="50" stroke="#1a222c" stroke-width=".6"/>'
        '<line x1="0" y1="75" x2="1000" y2="75" stroke="#1a222c" stroke-width=".6"/>')


def build_html(sessions: list[dict], proj: dict) -> str:
    vmax = max((max(L["spd"]) for s in sessions for L in s["laps"]), default=1) or 1
    for s in sessions:
        for L in s["laps"]:
            L["vmax"] = vmax
            L["pSpd"] = polyline(L["spd"], vmax)
            L["pThr"] = polyline(L["thr"], 100)
            L["pBrk"] = polyline(L["brk"], 100)
            L["pErs"] = polyline(L["e"], 100) if L.get("e") else ""
            L["maxd"] = max(L["dist"]) or 1
        add_delta(s["laps"])

    bg = '<rect x="-6000" y="-6000" width="24000" height="24000" fill="#0b0f14"/>'
    svg = (TRACK_SVG.replace("__BG__", bg)
           .replace("__ROAD__", proj.get("road") or "M0,0")
           .replace("__SURFACE__", proj["surface"] or "M0,0")
           .replace("__EA__", proj["ea"] or "M0,0")
           .replace("__CENTER__", proj["center"] or "M0,0"))

    mode_text = ("走线模式（有世界坐标 x/z）" if proj["mode"] == "world"
                 else "位置模式：这批 trace 没存水平坐标 z，画不出左右走线")
    track_name = next((s["track"] for s in sessions if s.get("track")), "") or "场次复盘"

    html = PAGE
    html = html.replace("__TITLE__", "场次复盘 · %s" % track_name)
    html = html.replace("__TRACK__", track_name)
    html = html.replace("__MODETEXT__", mode_text)
    html = html.replace("__MAPW__", str(MAP_W)).replace("__MAPH__", str(MAP_H))
    html = html.replace("__CHARTW__", str(CHART_W))
    html = html.replace("__GRID__", GRID)
    html = html.replace("__TRACK_SVG__", svg)
    html = html.replace("__RING__", json.dumps(proj["ring"], separators=(",", ":")))
    html = html.replace("__SESSIONS__", json.dumps(sessions, separators=(",", ":")))
    return html


def main(argv=None):
    ap = argparse.ArgumentParser(description="场次复盘：逐帧遥测做成可回放页面")
    ap.add_argument("--trace", default=None, help="只处理这一份 trace")
    ap.add_argument("--laps", default=None, help="只做这几圈，如 6,7")
    ap.add_argument("--session", default=None, help="只做这类场次，如 Q3 / 正赛2")
    ap.add_argument("--hz", type=float, default=15.0, help="采样率，默认 15")
    ap.add_argument("--out", default=None, help="输出 html")
    a = ap.parse_args(argv)

    keep = {int(x) for x in a.laps.replace("，", ",").split(",") if x.strip()} if a.laps else None
    db = db_index()
    sessions = []
    for path in scan_traces(a.trace):
        s = build_session(path, a.hz, keep, db)
        if not s:
            print("[i] %s：切不出完整圈，跳过" % path.name)
            continue
        if a.session and a.session not in s["type"]:
            continue
        sessions.append(s)
        print("[OK] %-14s %-8s %2d 圈  最快 %s  %s" % (
            path.stem.split("_", 1)[-1], s["type"], len(s["laps"]),
            "%.3fs" % s["laps"][0]["lap"], s["mode"]))
    if not sessions:
        print("[X] 没有可用场次")
        return 1

    proj = project(sessions)
    html = build_html(sessions, proj)
    out = pathlib.Path(a.out) if a.out else OUT_DIR / "场次复盘.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    size = len(html) / 1e6
    print("\n页面 %s → %s" % ("%.1f MB" % size if size >= 1 else "%.0f KB" % (size * 1000), out))
    print("模式：%s" % ("走线（世界坐标齐全）" if proj["mode"] == "world"
                       else "位置（缺 z，只显示沿赛道的位置点）"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
