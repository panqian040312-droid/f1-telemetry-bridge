# -*- coding: utf-8 -*-
"""对手轮胎推算（配方读不到，就用圈速和历史反推）。

为什么要有
----------
F1 25 给 AI 车的 `m_actualTyreCompound` 基本恒为 0，SessionHistory 里的胎段也常常是 0，
所以"他换没换硬胎"这种问题直接读是读不出来的（2026-12-11 正赛语音原话："未知(0)"）。
但每台车每帧都带 `lastLapTimeInMS`、`m_pitStatus`、圈号 —— 这三样足够反推：

  1. **进站是硬事件**：`pitStatus` 变 1/2，或者圈速突然多 20 秒以上。
     一次进站之后，那套新胎的第 1 圈就有明确起点。
  2. **配方有下界，不靠猜**：拿我们自己的实测寿命表比 ——
     软胎 12 圈就到 75%、掉速 0.4 s/圈；黄胎 19 圈；白胎 25 圈且几乎不掉。
     一台车跑到第 15 圈还在 0.2 秒以内波动，**它不可能是软胎**。
     这是排除法，不是猜。
  3. **还要不要再停一次**：laps_used + 剩余圈数 vs 该配方的寿命。

置信度一律标出来：`推算`（不是读出）。样本 <3 圈、或圈速本身在抖，就给"低"。

用法
    python rivals.py --selftest
    python rivals.py --raw raw/xxx.bin        # 赛后：整场逐车推算
"""
import struct

try:
    import manualtyre
except Exception:          # 单独跑 rivals.py 时也能用
    manualtyre = None

# 实测寿命（拉斯维加斯 15°C，来自 stints.json 与正赛回归）：
# 到 75% 磨损的圈数、以及该配方每圈掉速（秒）
LIFE_75_LAPS = {"软": 12, "黄": 19, "白": 25}
DEGR_S_PER_LAP = {"软": 0.45, "黄": 0.30, "白": 0.05}
PIT_JUMP_MS = 15000          # 逐帧：比上一圈多 15 s → 判进站圈
HIST_PIT_MS = 22000          # 历史包没有 pitStatus，只能靠"异常长的一圈"，
                             # 阈值要更严：18–20 s 的慢圈常是打滑/出赛道，不是进站
# 油量效应：车越跑越轻、圈速自然变快。不算上它，"掉速"会被油量抵消成负数，
# 于是所有车看起来都在"变快"，配方判据全错（2026-12-11 首版实测：全部 -1.2 s/圈）。
FUEL_S_PER_KG = 0.03
FUEL_KG_PER_LAP = 1.94


def _median(xs):
    xs = sorted(x for x in xs if x)
    if not xs:
        return None
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0


class RivalTracker(object):
    """按车跟踪：每圈圈速、进站次数、当前这套胎的起点。"""

    def __init__(self, max_laps=30):
        self.cars = {}          # idx -> {"laps": [(lapno, ms)], "stops": [], "name": None}
        self.max_laps = max_laps

    def set_name(self, idx, name):
        c = self.cars.setdefault(idx, {"laps": [], "stops": [], "name": None})
        c["name"] = name or c["name"]

    def ingest(self, grid_lap, player_idx=None):
        """喂一帧 22 车表（packets.parse_grid_lap 的输出）。只在圈号前进时记一条。"""
        for g in grid_lap or []:
            idx = g.get("carIdx")
            if idx is None or idx == player_idx:
                continue
            ms = g.get("lastLapMs")
            lapno = g.get("lap")
            if not ms or not lapno:
                continue
            c = self.cars.setdefault(idx, {"laps": [], "stops": [], "name": None})
            if g.get("position"):
                c["pos"] = g["position"]
            laps = c["laps"]
            if laps and laps[-1][0] == lapno:
                continue                      # 同一圈重复帧
            if laps and lapno < laps[-1][0]:
                # 倒带/重开：把更晚的圈丢掉，别把两次跑的圈拼起来
                c["laps"] = [(l, t) for (l, t) in laps if l < lapno]
                laps = c["laps"]
            if g.get("pit") in (1, 2):
                if not c["stops"] or c["stops"][-1] != lapno:
                    c["stops"].append(lapno)
            elif laps:
                prev_ms = laps[-1][1]
                if ms - prev_ms >= PIT_JUMP_MS and (not c["stops"] or c["stops"][-1] != lapno):
                    c["stops"].append(lapno)   # pitStatus 没抓到，但圈速露馅
            laps.append((lapno, ms))
            if len(laps) > self.max_laps:
                del laps[0]

    def ingest_tyresets(self, ts, current_lap=None, player_idx=None):
        """喂包 12（Tyre Sets）：这车现在装着哪套胎、磨了多少、还剩几圈。

        🔴 2026-12-11 更正：对手配方**游戏是给的**，就在这个包里。
        之前一直没用它（只用了 SessionHistory 的胎段，那个对 AI 全 0），
        于是错判成"游戏不给对手配方"。实测同一份正赛 raw：
          车 1 装配 C4 中 磨损 22% 剩余 9 圈；车 2 装配 C3 硬 磨损 19% 剩余 11 圈。
        """
        if not ts:
            return
        idx = ts.get("carIdx")
        if idx is None or idx == player_idx:
            return
        fit = None
        for x in ts.get("sets") or []:
            if x.get("fitted"):
                fit = x
                break
        if not fit or not fit.get("actual"):
            return
        c = self.cars.setdefault(idx, {"laps": [], "stops": [], "name": None})
        c["ts"] = {"compound": fit.get("actual"), "visual": fit.get("visual"),
                   "wear": fit.get("wear"), "lifeSpan": fit.get("lifeSpanLaps"),
                   "usableLife": fit.get("usableLifeLaps"),
                   "lapDeltaMs": fit.get("lapDeltaMs"),
                   "lap": current_lap, "at": __import__("time").time()}

    def ingest_history(self, hist, player_idx=None):
        """喂包 11（SessionHistory）：每车完整圈速历史。

        为什么它比逐帧 lastLapMs 强：桥中途重启 / 开局没连上时，逐帧只能从零攒；
        历史包一来就是"这车 1..N 圈的圈速 + 最快圈"。实测 2026-12-11 正赛：
        每车 numLaps=25、24 条圈速，连玩家车自己的胎段都是 0，
        **但圈速是全的** —— 所以配方还得推，圈速不用等。
        """
        if not hist:
            return
        idx = hist.get("carIdx")
        if idx is None or idx == player_idx:
            return
        c = self.cars.setdefault(idx, {"laps": [], "stops": [], "name": None})
        # 胎段"数量"是准的，内容（配方/endLap）是 0 —— 实测：玩家车 2 段（1 停），
        # AI 车 3 段（2 停）。所以进站次数直接信它，圈号再用圈速跳变定位。
        n_st = len(hist.get("tyreStints") or [])
        if n_st:
            c["n_stints"] = max(c.get("n_stints") or 0, n_st)
        have = {l for (l, _t) in c["laps"]}
        for x in hist.get("laps") or []:
            ms = x.get("lapTimeMs")
            ln = x.get("lap")
            if not ms or not ln or ln in have:
                continue
            c["laps"].append((ln, ms))
        c["laps"].sort(key=lambda z: z[0])
        if len(c["laps"]) > self.max_laps:
            del c["laps"][:-self.max_laps]
        # 历史包里没有 pitStatus，但"进站那圈特别长"在圈速里看得见 ——
        # 和相邻圈的中位比，多出 15 秒以上就记一次进站。
        ls = c["laps"]
        for i in range(1, len(ls) - 1):
            nb = _median([ls[i - 1][1], ls[i + 1][1]])
            if nb and ls[i][1] - nb >= 15000 and ls[i][0] not in c["stops"]:
                c["stops"].append(ls[i][0])
        c["stops"].sort()

    # ---- 推算 ----------------------------------------------------
    def estimate(self, idx, current_lap, total_laps, uid=None):
        c = self.cars.get(idx)
        if not c or len(c["laps"]) < 3:
            return None
        laps = c["laps"]
        stops = list(c["stops"])
        n_st = c.get("n_stints")
        if n_st and len(stops) > n_st - 1:
            stops = stops[-(n_st - 1):]       # 胎段数才是准的，多出来的跳变是打滑
            c["stops"] = stops
        last_stop = stops[-1] if stops else 0
        used = max(0, current_lap - last_stop) if last_stop else len(laps)
        if not last_stop and n_st and n_st > 1:
            used = int(len(laps) / n_st)       # 找不到进站圈时，按段数均分
        # 只取"出站之后"的圈：进站那圈本身多 20 秒、出站第一圈冷胎又多 3-4 秒，
        # 混进去会把"掉速"算成 -1.2 s/圈（首版实测踩到）。
        seg = [t for (l, t) in laps if (last_stop == 0 or l >= last_stop + 2)]
        if len(seg) < 2:
            return None
        early = _median(seg[:2])
        late = _median(seg[-2:])
        span = max(1, len(seg) - 1)
        loss = (late - early) / 1000.0 / span
        # 扣掉油量带来的"自然变快"
        loss_corrected = loss + FUEL_S_PER_KG * FUEL_KG_PER_LAP

        # 排除法定配方：先看"跑了多久"，再看"掉多快"
        if used >= 14 and loss_corrected < 0.12:
            comp, conf, why = "白", "中", "第 %d 圈仍几乎不掉速（%.2f s/圈）" % (used, loss_corrected)
        elif used >= 9 and loss_corrected < 0.22:
            comp, conf, why = "黄", "中", "第 %d 圈还稳（%.2f s/圈），软胎撑不到" % (used, loss_corrected)
        elif loss_corrected >= 0.30:
            comp, conf, why = "软", "中", "掉速 %.2f s/圈，只有软胎这么陡" % loss_corrected
        elif used >= 12:
            comp, conf, why = "白", "低", "跑满 %d 圈、掉速 %.2f，倾向白但样本不够" % (used, loss_corrected)
        else:
            comp, conf, why = "黄", "低", "第 %d 圈、掉速 %.2f，落在软与白之间" % (used, loss_corrected)

        # 优先级：你报的 > 游戏 TyreSets 给的实际装配 > 圈速排除法
        ts = c.get("ts") or {}
        ts_fresh = (ts.get("compound") and ts.get("lap") is not None
                    and current_lap is not None
                    and 0 <= (current_lap - ts["lap"]) <= 3)
        if ts_fresh:
            comp = str(ts["compound"]).replace("C5", "软").replace("C4", "黄") \
                       .replace("C3", "白").replace("C2", "白").replace("C1", "白")
            conf = "游戏"
            why = "TyreSets：磨 %s%%、游戏估还剩 %s 圈" % (ts.get("wear"), ts.get("lifeSpan"))

        # 你亲口报的配方优先于一切（含游戏数据）—— 人的眼睛比握手包更可信
        # 只在"报完之后没有再进站"时采信：进站了那套胎就换了，旧情报作废。
        if manualtyre is not None:
            man = manualtyre.lookup(c["name"] or ("车 %d" % idx), current_lap, uid)
            if man and (not last_stop or last_stop <= (man.get("lap") or 0)):
                comp = man["compound"]
                conf = "手动"
                why = "你第 %d 圈报的（%d 圈前）" % (man.get("lap") or 0, man.get("ageLaps") or 0)

        if ts_fresh and ts.get("lifeSpan") is not None:
            left = max(0, int(ts["lifeSpan"]))
        else:
            life = LIFE_75_LAPS.get(comp, 19)
            left = max(0, life - used)
        remain = max(0, (total_laps or 0) - (current_lap or 0))
        return {
            "carIdx": idx, "name": c["name"] or ("车 %d" % idx),
            "position": c.get("pos"),
            "lapsUsed": used, "stops": (n_st - 1) if n_st else len(stops),
            "paceLossSPerLap": round(loss_corrected, 3),
            "compoundGuess": comp, "confidence": conf, "why": why,
            "wearPct": (ts.get("wear") if ts_fresh else None),
            "lapsLeftGuess": left, "lapsRemaining": remain,
            "needsAnotherStop": left < remain,
            "lastStopLap": last_stop or None,
        }

    def estimate_all(self, current_lap, total_laps, uid=None):
        out = []
        for idx in sorted(self.cars):
            e = self.estimate(idx, current_lap, total_laps, uid)
            if e:
                out.append(e)
        return out


# ---------------------------------------------------------------- 自检
def _selftest():
    ok = bad = 0

    def check(name, cond, detail=""):
        nonlocal ok, bad
        if cond:
            ok += 1
            print("  ✓ %s" % name)
        else:
            bad += 1
            print("  ✗ %s  %s" % (name, detail))

    def frames(laps_ms, stop_at=None, laps_from=1):
        """造一串 22 车表：只有 3 号车有数据。"""
        out = []
        for i, ms in enumerate(laps_ms, start=laps_from):
            pit = 0
            if stop_at and i == stop_at:
                pit = 1
            out.append([{"carIdx": 3, "lap": i, "lastLapMs": ms, "pit": pit,
                         "position": 2, "lapDistanceM": 0, "gapAheadMs": 0,
                         "leaderMs": 0}])
        return out

    # 白胎：16 圈几乎不掉
    tr = RivalTracker()
    for f in frames([97500 + 15 * i for i in range(16)]):
        tr.ingest(f)
    e = tr.estimate(3, 16, 25)
    check("白胎：16 圈不掉速 → 判白", e and e["compoundGuess"] == "白", str(e))

    # 软胎：每圈掉 0.45 s，10 圈
    tr = RivalTracker()
    for f in frames([96500 + 450 * i for i in range(10)]):
        tr.ingest(f)
    e = tr.estimate(3, 10, 25)
    check("软胎：0.45 s/圈掉速 → 判软", e and e["compoundGuess"] == "软", str(e))

    # 进站检测：第 8 圈 pit=1，圈速暴涨
    tr = RivalTracker()
    ms = [96500 + 400 * i for i in range(7)] + [140000] + [97000 + 400 * i for i in range(6)]
    for f in frames(ms, stop_at=8):
        tr.ingest(f)
    e = tr.estimate(3, 14, 25)
    check("识别进站（pit 标记）", e and e["stops"] == 1 and e["lastStopLap"] == 8, str(e))
    check("进站后按新胎重算 used", e and e["lapsUsed"] == 6, str(e and e["lapsUsed"]))

    # 圈速露馅（没有 pit 标记，只有 20 秒跳变）
    tr = RivalTracker()
    ms = [96500 + 300 * i for i in range(7)] + [120000] + [97000] * 5
    for f in frames(ms):
        tr.ingest(f)
    e = tr.estimate(3, 13, 25)
    check("识别进站（圈速跳 20 s）", e and e["stops"] == 1, str(e))

    # 游戏 TyreSets 给的配方优先于推算
    tr = RivalTracker()
    for f in frames([97500 + 100 * i for i in range(6)]):
        tr.ingest(f)
    tr.ingest_tyresets({"carIdx": 3, "sets": [
        {"fitted": False, "actual": "C4", "wear": 40, "lifeSpanLaps": 8},
        {"fitted": True, "actual": "C4", "visual": "中", "wear": 12,
         "lifeSpanLaps": 9, "usableLifeLaps": 19, "lapDeltaMs": 0}]}, current_lap=6)
    e = tr.estimate(3, 6, 25)
    check("TyreSets 给 C4 → 判黄、来源=游戏",
          e and e["compoundGuess"] == "黄" and e["confidence"] == "游戏", str(e))
    check("TyreSets 的剩余寿命被采用", e and e["lapsLeftGuess"] == 9, str(e and e["lapsLeftGuess"]))

    # 剩余圈数够 → 不需要再停
    tr = RivalTracker()
    for f in frames([97500] * 16):
        tr.ingest(f)
    e = tr.estimate(3, 16, 25)
    check("白胎 16 圈、剩 9 圈 → 不需要再停", e and e["needsAnotherStop"] is False, str(e))

    # 软胎 10 圈、还剩 15 圈 → 必须再停
    tr = RivalTracker()
    for f in frames([96500 + 450 * i for i in range(10)]):
        tr.ingest(f)
    e = tr.estimate(3, 10, 25)
    check("软胎 10 圈、剩 15 圈 → 还要再停", e and e["needsAnotherStop"] is True, str(e))

    print("\n结果：%d 通过，%d 失败" % (ok, bad))
    return 0 if bad == 0 else 1


def _run_raw(path):
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import packets as pk
    HDR = struct.Struct("<dH")
    tr = RivalTracker()
    names = {}
    cur, tot = 0, 0
    stop_at = 0
    if "--at-lap" in sys.argv:
        stop_at = int(sys.argv[sys.argv.index("--at-lap") + 1])
    with open(path, "rb") as f:
        while True:
            h = f.read(10)
            if len(h) < 10:
                break
            _t, ln = HDR.unpack(h)
            data = f.read(ln)
            if len(data) < ln:
                break
            if len(data) > 6 and data[6] == 2:
                ld = pk.parse_lap_data(data, 0)
                cur = ld.get("currentLapNum") or cur
                if stop_at and cur > stop_at and tr.cars:
                    break
                gl = pk.parse_grid_lap(data)
                tr.ingest(gl, player_idx=0)
            elif len(data) > 6 and data[6] == 12:
                tr.ingest_tyresets(pk.parse_tyre_sets(data), cur, player_idx=0)
            elif len(data) > 6 and data[6] == 11:
                tr.ingest_history(pk.parse_session_history(data), player_idx=0)
            elif len(data) > 6 and data[6] == 1:
                s = pk.parse_session(data)
                tot = s.get("totalLaps") or tot
            elif len(data) > 6 and data[6] == 4:
                part = pk.parse_participants(data) or {}
                for d in (part.get("drivers") or []):
                    names[d.get("carIdx")] = d.get("name")
    for idx, n in names.items():
        tr.set_name(idx, n)
    print("回放：%s（第 %d/%d 圈%s）" % (os.path.basename(path), cur, tot,
                                       "，止于第 %d 圈" % stop_at if stop_at else ""))
    rows = tr.estimate_all(cur, tot)
    if not rows:
        print("对手数据不足")
        return 1
    print("%-3s %-16s %-4s %-4s %-8s %-6s %-10s %s" % (
        "名次", "车手", "胎龄", "停站", "掉速", "推算", "还剩", "结论"))
    for r in sorted(rows, key=lambda x: (x.get("position") or 99, x["carIdx"])):
        print("%-3s %-16s %-4d %-4d %-8.3f %-6s %-10s %s" % (
            r.get("position") or "-", (r["name"] or "")[:16], r["lapsUsed"], r["stops"],
            r["paceLossSPerLap"], r["compoundGuess"] + "(" + r["confidence"] + ")",
            "%d/%d" % (r["lapsLeftGuess"], r["lapsRemaining"]),
            "还要再停" if r["needsAnotherStop"] else "撑得完"))
    return 0


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        raise SystemExit(_selftest())
    if "--raw" in sys.argv:
        p = sys.argv[sys.argv.index("--raw") + 1]
        raise SystemExit(_run_raw(p))
    print(__doc__)
