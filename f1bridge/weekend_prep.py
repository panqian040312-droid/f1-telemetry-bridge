# -*- coding: utf-8 -*-
"""weekend_prep —— 从本周末练习赛 raw 自动汇总 evidence（R25 未做完的那块）。

用途：Q3 后（或桥的 auto_fallback 兜底）把本周末练习赛 raw 里的干净圈、配方、
磨损/退化整理成 race_plan.build_plan() 要吃的 evidence.json，**不写死旧周末常数**。

用法：
    python weekend_prep.py build --track 32 --total-laps 29 --grid 1 --write-plan
    python weekend_prep.py build --since-hours 48 --out run/evidence.json

规则（都写进 evidence 的 notes，便于复核）：
  · 仅取本周末（mtime 在 --since-hours 内）同赛道 **练习赛**（sessionTypeId 1–4）的 raw；
  · 干净圈 = 有效 + 非进站圈 + 单圈 55–200 秒；圈速按 --fuel-coef（默认 0.025 s/kg，知识库 0.02–0.03）扣油；
  · 每个配方：offset=该配方最好扣油圈 − 全场最好；deg=扣油圈速对胎龄的 OLS 斜率（负值截 0）；
    wear=同一套胎相邻两圈的最大轮磨损增量的中位数；lifeLaps=floor(65 / wear)（65% 经验阈值）；
  · 样本 < 3 圈的配方标 calibrated=false（build_plan 会拒用，不硬编）；
  · 进站损失：优先 --pit-loss-sec；否则从 garage.db 同赛道历史正赛的两圈法实测取（注明来源）；
    再没有就 pitLossSec=null，build_plan 会报错而不是瞎填。
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import sqlite3
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import packets
import rawread
import race_plan

PRACTICE_IDS = (1, 2, 3, 4)
FUEL_COEF_DEFAULT = 0.025      # s/kg（知识库起点 0.02–0.03）
CLIFF_WEAR = 65.0              # 经验阈值（%）
LAP_MIN_MS, LAP_MAX_MS = 55000, 200000


def _peek_session(path):
    """读这个文件里第一个 session 包（raw 可能先在菜单里录了几分钟才有 session 包）。"""
    for t, body in rawread.iter_packets(path):
        if rawread.pid_of(body) != 1:
            continue
        _, d = packets.parse_packet(body)
        if d:
            return {"trackId": d.get("trackId"),
                    "sessionTypeId": d.get("sessionTypeId"),
                    "trackLengthM": d.get("trackLengthM")}
    return None


def _ols_slope(xs, ys):
    """最小二乘斜率；点数 < 2 或 x 无方差返回 None。"""
    n = len(xs)
    if n < 2:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    if den <= 1e-9:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den


def scan_file(path, fuel_coef=FUEL_COEF_DEFAULT):
    """扫一个 raw，抽出练习赛里的完整圈记录。返回 dict(laps=[...], session_type_ids=set())。"""
    laps = []
    seen_types = set()
    cur_sid = None
    t_sess, t_lap, t_stat, t_dmg = -9.0, -9.0, -9.0, -9.0
    compound, age, fuel = None, None, None
    wear = None
    prev = None                     # 上一采样帧的 LapData 关心的字段
    pit_seen = False                # 本圈是否进过维修区
    uid = None
    for t, body in rawread.iter_packets(path):
        pid = rawread.pid_of(body)
        if pid == 1:
            if t - t_sess < 0.25:
                continue
            t_sess = t
            _, d = packets.parse_packet(body)
            if d:
                cur_sid = d.get("sessionTypeId")
                if cur_sid is not None:
                    seen_types.add(cur_sid)
                uid = d.get("sessionUID") or uid
            continue
        if cur_sid not in PRACTICE_IDS:
            continue
        if pid == 2:
            if t - t_lap < 0.05:
                continue
            t_lap = t
        elif pid == 7:
            if t - t_stat < 0.25:
                continue
            t_stat = t
        elif pid == 10:
            if t - t_dmg < 1.0:
                continue
            t_dmg = t
        else:
            continue
        _, d = packets.parse_packet(body)
        if not d:
            continue
        if pid == 7:
            cs = d.get("carStatus") or {}
            compound = cs.get("actualTyreCompound") or compound
            age = cs.get("tyresAgeLaps") if cs.get("tyresAgeLaps") is not None else age
            fuel = cs.get("fuelInTankKg") if cs.get("fuelInTankKg") is not None else fuel
            continue
        if pid == 10:
            cd = d.get("carDamage") or {}
            w = cd.get("tyresWearPercent")
            if isinstance(w, list) and len(w) == 4:
                wear = [float(x) for x in w]
            continue
        # pid == 2
        L = d.get("lapData") or {}
        lap_no = L.get("currentLapNum")
        last_ms = L.get("lastLapTimeMs")
        pit_now = (L.get("pitStatusId") or 0) in (1, 2)
        if prev is not None and lap_no == prev["lap"] + 1 and last_ms and last_ms > 1000:
            laps.append({
                "session": uid or os.path.basename(path),
                "sessionTypeId": cur_sid,
                "lap": int(prev["lap"]),
                "timeMs": int(last_ms),
                "invalid": bool(prev["invalid"]),
                "pit": bool(pit_seen or prev["pit"]),
                "compound": compound,
                "age": age,
                "fuel": fuel,
                "wear": wear,
            })
            pit_seen = pit_now
        else:
            pit_seen = pit_seen or pit_now
        prev = {"lap": lap_no,
                "invalid": bool(L.get("currentLapInvalid")),
                "pit": pit_now}
    return {"path": path, "laps": laps, "sessionTypeIds": sorted(seen_types)}


def summarize(runs, fuel_coef=FUEL_COEF_DEFAULT, cliff_wear=CLIFF_WEAR, sources=True):
    """把 scan_file 的 laps 汇总成 compounds / fuelPerLapKg / notes。纯函数，便于单测。"""
    all_laps = []
    for r in runs:
        all_laps.extend(r.get("laps") or [])
    notes = []
    # ---- 每圈油耗：同一 session 相邻圈油量差（正且 < 5 kg）
    fuel_drops = []
    by_sess = {}
    for l in all_laps:
        by_sess.setdefault(l["session"], []).append(l)
    for _s, ls in by_sess.items():
        ls = sorted(ls, key=lambda x: x["lap"])
        for a, b in zip(ls, ls[1:]):
            if b["lap"] == a["lap"] + 1 and b.get("fuel") is not None and a.get("fuel") is not None:
                d = a["fuel"] - b["fuel"]
                if 0.3 < d < 5.0:
                    fuel_drops.append(d)
    fpl = round(statistics.median(fuel_drops), 3) if fuel_drops else None

    # ---- 干净圈
    clean = []
    for l in all_laps:
        t = l.get("timeMs") or 0
        if l.get("invalid") or l.get("pit") or not (LAP_MIN_MS <= t <= LAP_MAX_MS):
            continue
        comp = l.get("compound")
        if not comp or not str(comp).startswith("C"):
            continue
        fuel_end = l.get("fuel")
        adj = t - (fuel_coef * 1000.0 * fuel_end if fuel_end is not None else 0.0)
        clean.append({"compound": comp, "timeMs": t, "adjMs": adj,
                      "age": l.get("age"), "session": l["session"], "lap": l["lap"]})
    if len(clean) < len(all_laps):
        notes.append("有效圈 %d / 全部 %d（剔除无效、进站、异常时长的圈）" % (len(clean), len(all_laps)))

    # ---- 每配方磨损增量（同 session 相邻圈、同配方、胎龄 +1、最大轮）
    wear_deltas = {}
    for _s, ls in by_sess.items():
        ls = sorted(ls, key=lambda x: x["lap"])
        for a, b in zip(ls, ls[1:]):
            if b["lap"] != a["lap"] + 1:
                continue
            if a.get("compound") != b.get("compound") or not b.get("compound"):
                continue
            if a.get("age") is None or b.get("age") is None or b["age"] != a["age"] + 1:
                continue
            if not a.get("wear") or not b.get("wear"):
                continue
            d = max(b["wear"]) - max(a["wear"])
            if 0.0 <= d <= 25.0:
                wear_deltas.setdefault(b["compound"], []).append(d)

    # ---- 每配方
    comps = {}
    best_adj = min((c["adjMs"] for c in clean), default=None)
    for comp in sorted({c["compound"] for c in clean}):
        cl = [c for c in clean if c["compound"] == comp]
        best_c = min(c["adjMs"] for c in cl)
        age_pts = [(c["age"], c["adjMs"] / 1000.0) for c in cl if c.get("age") is not None]
        slope = _ols_slope([p[0] for p in age_pts], [p[1] for p in age_pts]) if len(age_pts) >= 3 else None
        deg = round(max(0.0, slope), 3) if slope is not None else 0.0
        if slope is not None and slope < 0:
            notes.append("%s：圈速随胎龄的原始斜率 %.3f s/圈（负值，按 0 记）" % (comp, slope))
        wd = wear_deltas.get(comp) or []
        wear = round(statistics.median(wd), 2) if wd else None
        life = int(math.floor(cliff_wear / wear)) if (wear and wear > 0) else None
        comps[comp] = {
            "offsetSecPerLap": round((best_c - best_adj) / 1000.0, 3),
            "degSecPerLap": deg,
            "lifeLaps": life,
            "wearPctPerLap": wear,
            "samples": len(cl),
            "calibrated": len(cl) >= 3 and wear is not None,
            "bestLapSec": round(best_c / 1000.0, 3),
        }
    for comp, c in comps.items():
        if not c["calibrated"]:
            notes.append("配方 %s 样本不足/缺磨损（干净圈 %d），标 calibrated=false，不参与方案"
                         % (comp, c["samples"]))
    notes.append("油量校正 %.3f s/kg；寿命按 %d%% 磨损经验阈值折算；退化只取同配方干净圈"
                 % (fuel_coef, int(cliff_wear)))
    out = {"compounds": comps, "fuelPerLapKg": fpl, "notes": notes,
           "fuels": fuel_drops}
    if sources:
        out["sources"] = ["%s（练习 %s，圈数 %d）" % (os.path.basename(r["path"]),
                                                    r.get("sessionTypeIds"), len(r.get("laps") or []))
                          for r in runs]
    return out


def pit_loss_from_garage(track_id, db_path=None):
    """同赛道历史正赛的两圈法实测进站损失（进站圈+出站圈−2×干净圈中位数）。"""
    db_path = db_path or os.path.join(HERE, "garage.db")
    if not os.path.exists(db_path):
        return None
    try:
        con = sqlite3.connect(db_path)
        con.row_factory = sqlite3.Row
        sids = [r[0] for r in con.execute(
            "select id from sessions where track_id=? and session_type like '正赛%' order by id desc",
            (int(track_id),))]
        for sid in sids:
            rows = [dict(r) for r in con.execute(
                "select lap,lap_ms,pit_status,invalid from laps where session_id=? order by lap", (sid,))]
            clean = [r["lap_ms"] for r in rows
                     if r.get("lap_ms") and not r.get("invalid") and r.get("pit_status") == "在赛道"
                     and r["lap"] != 1]
            pits = [r for r in rows if r.get("pit_status") and r["pit_status"] != "在赛道"
                    and r.get("lap_ms")]
            if not clean or not pits:
                continue
            med = statistics.median(clean)
            for p in reversed(pits):
                out_lap = next((r for r in rows if r["lap"] == p["lap"] + 1), None)
                if not out_lap or not out_lap.get("lap_ms"):
                    continue
                total = round((p["lap_ms"] + out_lap["lap_ms"] - 2 * med) / 1000.0, 1)
                if 10.0 <= total <= 60.0:
                    con.close()
                    return {"pitLossSec": total, "source": "garage.db session %s lap %s" % (sid, p["lap"])}
        con.close()
    except Exception:
        pass
    return None


def collect_evidence(raw_dir=None, since_hours=48.0, track=None, total_laps=None,
                     grid=None, pit_loss_sec=None, mandatory=True, fuel_coef=FUEL_COEF_DEFAULT,
                     now=None, paths=None, max_stops=2, min_stint=3):
    """扫描 raw → evidence dict（可直接喂 race_plan.build_plan）。"""
    raw_dir = raw_dir or os.path.join(HERE, "raw")
    now = now or time.time()
    if paths is None:
        cands = []
        for name in os.listdir(raw_dir):
            if not name.endswith(".bin"):
                continue
            p = os.path.join(raw_dir, name)
            try:
                if now - os.path.getmtime(p) <= since_hours * 3600.0:
                    cands.append(p)
            except OSError:
                continue
        paths = sorted(cands, key=os.path.getmtime, reverse=True)
    notes = []
    if not paths:
        raise ValueError("最近 %.0f 小时内没有 raw 文件（%s）" % (since_hours, raw_dir))
    infos = []
    for p in paths:
        meta = _peek_session(p)
        if meta:
            infos.append((p, meta))
    if not infos:
        raise ValueError("这些 raw 里读不到 session 包")
    if track is None:
        track = infos[0][1].get("trackId")
    use = [p for p, m in infos if m.get("trackId") == track]
    if not use:
        raise ValueError("没有赛道 %s 的 raw（候选：%s）"
                         % (track, sorted({m.get("trackId") for _, m in infos})))
    runs = []
    for p in use:
        r = scan_file(p, fuel_coef)
        if r["laps"]:
            runs.append(r)
        else:
            notes.append("%s 里没有练习赛完整圈（sessionTypeId=%s），跳过"
                         % (os.path.basename(p), r.get("sessionTypeIds")))
    if not runs:
        raise ValueError("赛道 %s 的 raw 里没有练习赛完整圈" % track)
    sm = summarize(runs, fuel_coef=fuel_coef)

    pit, pit_meas, pit_src = None, False, ""
    if pit_loss_sec is not None:
        pit, pit_meas, pit_src = float(pit_loss_sec), True, "命令行 --pit-loss-sec 传入"
    else:
        g = pit_loss_from_garage(track)
        if g:
            pit, pit_meas, pit_src = g["pitLossSec"], True, g["source"]
    if pit is None:
        notes.append("进站损失未提供且库里查不到同赛道历史实测 → pitLossSec=null（build_plan 会拒绝，不瞎填）")
    else:
        notes.append("进站损失 %.1f s 来源：%s" % (pit, pit_src))

    ev = {
        "trackId": track, "trackName": "track-%s" % track, "sessionTypeId": 16,
        "totalLaps": int(total_laps) if total_laps else None,
        "gridPosition": grid,
        "mandatoryStop": bool(mandatory),
        "pitLossSec": pit, "pitLossMeasured": pit_meas,
        "fuelPerLapKg": sm["fuelPerLapKg"],
        "maxStops": int(max_stops), "minStint": int(min_stint),
        "compounds": sm["compounds"],
        "sources": sm.get("sources") or [],
        "notes": notes + sm["notes"],
        "collectedAt": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    return ev


def main(argv=None):
    ap = argparse.ArgumentParser(description="练习赛 raw → 周末 evidence")
    sub = ap.add_subparsers(dest="cmd")
    b = sub.add_parser("build")
    b.add_argument("--raw-dir", default=os.path.join(HERE, "raw"))
    b.add_argument("--since-hours", type=float, default=48.0)
    b.add_argument("--track", type=int)
    b.add_argument("--total-laps", type=int)
    b.add_argument("--grid", type=int)
    b.add_argument("--pit-loss-sec", type=float)
    b.add_argument("--fuel-coef", type=float, default=FUEL_COEF_DEFAULT)
    b.add_argument("--max-stops", type=int, default=2)
    b.add_argument("--min-stint", type=int, default=3)
    b.add_argument("--no-mandatory-stop", action="store_true")
    b.add_argument("--out", default=os.path.join(HERE, "run", "evidence.json"))
    b.add_argument("--write-plan", action="store_true")
    b.add_argument("--plan-out", default=race_plan.PLAN_PATH)
    a = ap.parse_args(argv)
    if a.cmd != "build":
        ap.print_help()
        return 2
    try:
        ev = collect_evidence(a.raw_dir, since_hours=a.since_hours, track=a.track,
                              total_laps=a.total_laps, grid=a.grid,
                              pit_loss_sec=a.pit_loss_sec,
                              mandatory=not a.no_mandatory_stop,
                              fuel_coef=a.fuel_coef, max_stops=a.max_stops,
                              min_stint=a.min_stint)
    except Exception as e:
        print("[X] %s" % e)
        return 1
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(ev, f, ensure_ascii=False, indent=2)
    print("[OK] evidence → %s" % a.out)
    print("  赛道 %s；配方 %s；油耗 %s kg/圈；进站损失 %s（实测=%s）"
          % (ev["trackId"], ", ".join("%s(%d圈,校准=%s)" % (k, v["samples"], v["calibrated"])
                                      for k, v in ev["compounds"].items()),
             ev["fuelPerLapKg"], ev["pitLossSec"], ev["pitLossMeasured"]))
    for n in ev["notes"]:
        print("  · " + n)
    if a.write_plan:
        try:
            plan = race_plan.build_plan(ev, source="weekend_prep")
            race_plan.save(plan, a.plan_out)
        except Exception as e:
            print("[X] 生成/保存计划失败：%s" % e)
            return 1
        print("[OK] 赛前策略 → %s" % a.plan_out)
        print("  " + race_plan.summary_line(plan))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
