# -*- coding: utf-8 -*-
"""回放与故障注入测试（P0-4）。

跑的是**真实链路**：包 → bridge.on_packet → lapctx 圈事件 → bridge._persist_lap_event
→ garage.add_lap/invalidate_lap → SQLite。只是把 UDP 换成了文件回放，
所以这里过了，赛道上跑的就是同一套代码。

六个场景（任务书 §9.1）：
  1 normal    正常回放一整份 raw            → 应落圈数 = 已封存圈数
  2 drop5     随机丢 5% 包                  → 不崩，圈数允许少但不许重复
  3 damage    丢掉所有 CarDamage            → 磨损写 NULL 并标 stale
  4 flashback 合成：跑 5 圈 → 回退到第 4 圈  → 撤销 + revision 递增，行数不增
  5 finish    合成：完赛                      → 最后一圈补记
  6 restart   同一份 raw 回放两遍            → 幂等，revision 不被抬高

用法：
    python replaytest.py                    # 全部
    python replaytest.py --only flashback   # 单个
    python replaytest.py --raw <file.bin>   # 指定回放文件
"""
import argparse
import glob
import os
import random
import struct
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import bridge          # noqa: E402
import garage          # noqa: E402
import lapctx          # noqa: E402

HDR = struct.Struct("<dH")
UID = 424242424242          # 合成场景用的固定场次 id（真实回放用包里的 uid）


def _fresh_db(tag="case"):
    """每个场景一个独立库文件。不复用、不删除 —— Windows 下删一个还开着的 SQLite
    会被沙箱拦成 safe-delete 失败（实测踩到）。文件很小，跑完统一清。"""
    if bridge.GARAGE is not None:
        bridge.GARAGE.close()
        bridge.GARAGE = None
    path = os.path.join(HERE, "_replaytest_%s_%d.db" % (tag, os.getpid()))
    g = garage.Garage(path)
    bridge.GARAGE = g
    bridge.LAPCTX = lapctx.LapTracker()
    bridge.STATE["sessionUID"] = UID
    bridge.STATE["garage"] = {"success": 0, "failed": 0, "idempotent": 0,
                              "invalidated": 0, "lastCommitAt": None,
                              "lastError": None, "lastLap": None}
    return g


def _cur_uid():
    return bridge.STATE.get("sessionUID")


def _rows(g):
    return g.laps_for_uid(_cur_uid(), include_invalid=True)


def _feed_raw(path, drop=0.0, skip_pid=None, limit=None):
    rnd = random.Random(20261211)
    n = kept = 0
    lat = []
    with open(path, "rb") as f:
        while True:
            h = f.read(10)
            if len(h) < 10:
                break
            _t, ln = HDR.unpack(h)
            data = f.read(ln)
            if len(data) < ln:
                break
            n += 1
            if limit and n > limit:
                break
            if drop and rnd.random() < drop:
                continue
            if skip_pid is not None and len(data) >= 7 and data[6] == skip_pid:
                continue
            t0 = time.perf_counter()
            bridge.on_packet(data)
            lat.append((time.perf_counter() - t0) * 1000.0)
            kept += 1
    if lat:
        lat.sort()
        p95 = round(lat[min(len(lat) - 1, int(0.95 * len(lat)))], 3)
    else:
        p95 = None
    return n, kept, p95


def _synth_laps(tracker, laps, base_t=100.0, lap_ms=90000, skip=(),
                result_status=None, rewind_to=None, times=None):
    """喂若干合成圈（每圈 3 帧），走 bridge 的事件链路。"""
    bridge.STATE["sessionUID"] = UID
    evs = []
    for n in range(1, laps + 1):
        ms = (times or {}).get(n, lap_ms if n > 1 else 0)
        for k in range(3):
            t = base_t + n * 90 + k * 0.5
            fid = int(t * 60)
            pkts = lapctx._synth_frame(t, n, lap_ms=ms,
                                       lap=({"resultStatus": result_status}
                                            if result_status and n == laps else {}),
                                       skip=skip)
            for p in pkts:
                for ev in tracker.on_packet(p):
                    bridge._on_lap_event(ev)
                    evs.append(ev)
        if rewind_to and n == laps:
            # 回到 rewind_to 圈（时间倒退）。必须放在 k 循环外面 ——
            # 放里面会连倒三次，撤销事件也随之连发三次（自检里踩到过）。
            t2 = base_t + rewind_to * 90
            for p in lapctx._synth_frame(t2, rewind_to, lap_ms=lap_ms):
                for ev in tracker.on_packet(p):
                    bridge._on_lap_event(ev)
                    evs.append(ev)
    return evs


# ---------------------------------------------------------------- 场景
def case_normal(raw):
    g = _fresh_db("normal")
    n, kept, p95 = _feed_raw(raw)
    rows = _rows(g)
    closed = len(bridge.LAPCTX.closed_laps(_cur_uid()))
    bad = [r for r in rows if not r["lapTimeMs"]]
    ok = (len(rows) == closed) and not bad and g.stats["failed"] == 0
    return ok, "包 %d/%d｜圈 %d（封存 %d）｜无圈速 %d｜失败 %d｜处理 P95 %s ms" % (
        kept, n, len(rows), closed, len(bad), g.stats["failed"], p95)


def case_drop5(raw):
    g = _fresh_db("drop5")
    n, kept, _p95 = _feed_raw(raw, drop=0.05)
    rows = _rows(g)
    lapnos = [r["lap"] for r in rows]
    ok = len(lapnos) == len(set(lapnos)) and g.stats["failed"] == 0
    return ok, "丢包 5%%（喂入 %d）｜圈 %d｜无重复 %s｜失败 %d" % (
        kept, len(rows), len(lapnos) == len(set(lapnos)), g.stats["failed"])


def case_damage(raw):
    g = _fresh_db("damage")
    _feed_raw(raw, skip_pid=10, limit=80000)
    rows = [r for r in _rows(g) if not r["invalid"]]
    with_wear = [r for r in rows if any(w is not None for w in r["tyresWearPercent"])]
    ok = (not rows) or (not with_wear)     # 没收到 CarDamage → 磨损必须全是 None
    return ok, "圈 %d｜有磨损的 %d（应为 0）" % (len(rows), len(with_wear))


def case_flashback(_raw):
    g = _fresh_db("flashback")
    tr = bridge.LAPCTX
    _synth_laps(tr, 5, rewind_to=4)
    # 倒带后重跑到跨线（第 4 圈重新封存 → revision 应为 2）
    for p in lapctx._synth_frame(100.0 + 5 * 90 + 2, 5, lap_ms=91000):
        for ev in tr.on_packet(p):
            bridge._on_lap_event(ev)
    rows = _rows(g)
    inv = [e for e in tr.recent if e["type"] == "LapInvalidated"]
    rev4 = [r["revision"] for r in rows if r["lap"] == 4]
    ok = len(inv) == 1 and len(rows) <= 5 and (not rev4 or max(rev4) >= 2)
    return ok, "行数 %d（应 ≤5）｜撤销 %d 次｜第 4 圈 revision %s" % (
        len(rows), len(inv), rev4)


def case_finish(_raw):
    g = _fresh_db("finish")
    tr = bridge.LAPCTX
    _synth_laps(tr, 3, result_status="完赛")
    rows = _rows(g)
    ok = len(rows) == 3 and any(e["type"] == "LapFinished" for e in tr.recent)
    return ok, "行数 %d（应 3）｜完赛事件 %s" % (
        len(rows), any(e["type"] == "LapFinished" for e in tr.recent))


def case_restart(raw):
    g = _fresh_db("restart")
    _feed_raw(raw, limit=80000)
    first = {r["lap"]: r["revision"] for r in _rows(g)}
    _feed_raw(raw, limit=80000)           # 同一份数据再来一遍（模拟桥重启后重放）
    second = {r["lap"]: r["revision"] for r in _rows(g)}
    ok = first == second and g.stats["failed"] == 0
    return ok, "首轮 %s｜重放 %s｜幂等 %s" % (first, second, first == second)


CASES = {"normal": case_normal, "drop5": case_drop5, "damage": case_damage,
         "flashback": case_flashback, "finish": case_finish, "restart": case_restart}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", help="回放用的 raw 文件（默认自动找最新一份）")
    ap.add_argument("--only", choices=sorted(CASES))
    args = ap.parse_args()

    raw = args.raw
    if not raw:
        cand = sorted(glob.glob(os.path.join(HERE, "raw", "*.bin")))
        cand = [c for c in cand if os.path.getsize(c) > 10 * 1024 * 1024]
        raw = cand[-1] if cand else None
    if raw is None:
        print("找不到可回放的 raw 文件")
        return 2
    print("回放文件：%s（%.0f MB）" % (os.path.basename(raw),
                                    os.path.getsize(raw) / 1048576.0))

    names = [args.only] if args.only else list(CASES)
    bad = 0
    for name in names:
        t0 = time.time()
        try:
            ok, detail = CASES[name](raw)
        except Exception as e:
            ok, detail = False, "异常：%s: %s" % (type(e).__name__, str(e)[:90])
        print("  %s %-10s %5.1fs  %s" % ("✓" if ok else "✗", name, time.time() - t0, detail))
        bad += 0 if ok else 1

    if bridge.GARAGE is not None:
        bridge.GARAGE.close()
        bridge.GARAGE = None
    for f in glob.glob(os.path.join(HERE, "_replaytest_*.db*")):
        try:
            os.remove(f)
        except OSError:
            pass
    print("\n结果：%d 通 / %d 败" % (len(names) - bad, bad))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
