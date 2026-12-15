# -*- coding: utf-8 -*-
"""回退判据（P1-1 ofid 交叉验证 / P1-3 lapDistance 兜底）与统一清场（P1-2）的测试。

没装 pytest，直接跑，退出码表达结果：

    cd f1bridge
    python tests\\test_rewind_detect.py            # 单元（快，<1s）
    python tests\\test_rewind_detect.py --real-raw # 另跑真实 raw 对照（~30s）

事实锚点（2026-12-16 实测，见 docs/Flashback与UDP_核查调研与改进方案.md）：
  · 巴西 501,103 包 13 个 FLBK；维加斯 499,258 包 31 个 FLBK；
  · 帧号回退次数 > FLBK 数（巴西 14 vs 13，维加斯 37 vs 31），多出来的是
    fid/ofid 同归 0 的包头重置 —— 不能当回退；
  · 同圈 lapDistance 回跳 >50 m：巴西 10 次全伴 FLBK；维加斯 37 次里 28 次伴
    FLBK、2 次是正常过线 6200→0（圈号晚一包才升）、7 次是 st=0 的场次开始；
  · 去掉 FLBK 事件包后：旧判据只抓到 1 次同圈回退，新判据抓到 12 次。
"""
import os
import struct
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import lapctx          # noqa: E402

OK, BAD = "✓", "✗"
_stat = {"ok": 0, "bad": 0}


def check(name, cond, detail=""):
    if cond:
        _stat["ok"] += 1
        print("  %s %s" % (OK, name))
    else:
        _stat["bad"] += 1
        print("  %s %s  %s" % (BAD, name, detail))
    return bool(cond)


def info(t):
    print("      · " + t)


def _p(st, fid, lap, ofid=None, dist=None, uid=None):
    """一包玩家 LapData（带可选 ofid / lapDistance）。"""
    lp = {"currentLapNum": lap, "position": 5, "sector1": 30000,
          "sector2": 30000, "pitStatusId": 0}
    if dist is not None:
        lp["lapDistanceM"] = dist
    d = {"packetId": 2, "sessionTime": st, "frameIdentifier": fid,
         "sessionUID": lapctx.SYNTH_UID if uid is None else uid, "lapData": lp}
    if ofid is not None:
        d["overallFrameIdentifier"] = ofid
    return d


def _fresh():
    tr = lapctx.LapTracker()
    # 基准：第 5 圈中段，st=100.1 / fid=6001 / ofid=6001 / 已跑 1100 m
    tr.on_packet(_p(100.0, 6000, 5, 6000, 1000))
    tr.on_packet(_p(100.1, 6001, 5, 6001, 1100))
    return tr


def _rewound_evs(tr, pkt):
    return [e for e in tr.on_packet(pkt) if e["type"] == "LapRewoundInLap"]


def t01_ofid_guard():
    """fid 回退 + ofid 不减 → 判回退；ofid 也归 0（包头重置）→ 不判。"""
    tr = _fresh()
    evs = _rewound_evs(tr, _p(100.1, 5000, 5, 6001, 1200))
    check("fid 6001→5000 且 ofid 6001 不变 → 判回退（st 未变也能抓到）",
          len(evs) == 1, evs)
    tr2 = _fresh()
    evs2 = _rewound_evs(tr2, _p(100.1, 5000, 5, 0, 1200))
    check("fid 掉但 ofid→0（包头重置）→ 不判回退", not evs2, evs2)
    check("不判回退时圈上下文还在", tr2.ctx is not None)


def t02_st_drop():
    """st 回退的旧腿要 ofid 不减才生效。"""
    tr = _fresh()
    evs = _rewound_evs(tr, _p(99.0, 6002, 5, 6002, 1200))
    check("st 100.1→99.0、ofid 不减 → 判回退", len(evs) == 1, evs)
    tr2 = _fresh()
    evs2 = _rewound_evs(tr2, _p(99.0, 6002, 5, 0, 1200))
    check("st 掉了但 ofid→0 → 不判回退", not evs2, evs2)


def t03_header_reset_clears_baseline():
    """包头重置后从 fid=0 重新涨，不许被旧 max_fid 误判成回退。"""
    tr = _fresh()
    e0 = tr.on_packet(_p(100.1, 0, 5, 0, 1200))     # 重置帧
    check("重置帧本身不产事件", not e0, e0)
    evs = []
    for f in (1, 2, 3, 20, 200):
        evs.extend(_rewound_evs(tr, _p(100.1, f, 5, f, 1200 + f)))
    check("重置后 fid 从 0 涨回来：全程无假回退", not evs, evs)


def t04_dist_fallback():
    """同圈 lapDistance 回跳 >50 m 且新距离 >100 m → 判回退；过线回卷不算。"""
    tr = _fresh()                                    # _last_dist = 1100
    evs = _rewound_evs(tr, _p(100.1, 6002, 5, 6002, 600))
    check("距离 1100→600（σ 500 m）→ 判回退", len(evs) == 1, evs)

    tr2 = _fresh()
    e_wrap = _rewound_evs(tr2, _p(100.1, 6002, 5, 6002, 5))
    check("距离 1100→5（过线回卷，圈号晚一包才升）→ 不判回退", not e_wrap, e_wrap)

    tr3 = _fresh()
    e_small = _rewound_evs(tr3, _p(100.1, 6002, 5, 6002, 1080))
    check("距离只掉 20 m（<50 m 阈值）→ 不判回退", not e_small, e_small)

    tr4 = _fresh()
    e_jump = _rewound_evs(tr4, _p(100.1, 6002, 6, 6002, 40))
    check("圈号变了（正常进圈）→ 距离规则不插手", not e_jump, e_jump)


def t05_legacy_no_ofid():
    """旧合成帧没有 overallFrameIdentifier → 退回旧口径（st 回退仍能判）。"""
    tr = lapctx.LapTracker()
    tr.on_packet(_p(100.0, 6000, 5, None, 1000))
    tr.on_packet(_p(100.1, 6001, 5, None, 1100))
    evs = [e for e in tr.on_packet(_p(99.0, 6002, 5, None, 1200))
           if e["type"] == "LapRewoundInLap"]
    check("无 ofid：st 回退照样判（兼容）", len(evs) == 1, evs)


def t06_rivals_on_rewind():
    """RIVALS.on_rewind(lap_now)：只删 > lap_now 的（lap_now 那条是上一圈的圈速）。"""
    import rivals
    tr = rivals.RivalTracker()
    tr.cars[3] = {"laps": [(1, 90000), (2, 90500), (4, 91000), (6, 91500)],
                  "stops": [2, 4, 6], "name": "X", "pos": 1,
                  "ts": {"compound": "C3", "lap": 6}}
    tr.cars[4] = {"laps": [(1, 91000), (2, 91500)], "stops": [], "name": "Y"}
    touched = tr.on_rewind(4)
    c3 = tr.cars[3]
    check("laps 只留 ≤4", [l for l, _ in c3["laps"]] == [1, 2, 4], c3["laps"])
    check("stops 只留 ≤4", c3["stops"] == [2, 4], c3["stops"])
    check("ts.lap=6 > 4 → 快照被丢", "ts" not in c3, c3.get("ts"))
    check("未受影响的对手不动（laps 原样、不计 touched）",
          len(tr.cars[4]["laps"]) == 2 and touched == 1, (touched, tr.cars[4]["laps"]))


def t07_bridge_on_rewind():
    """bridge._on_rewind 统一清场：计数、去重、RIVALS 接上。"""
    import bridge
    old_t = bridge._REWIND_AT[0]
    old_riv = bridge.RIVALS
    try:
        bridge._REWIND_AT[0] = 0.0
        bridge.RIVALS = type("R", (), {"on_rewind": lambda self, n: bridge._RTEST.append(n)})()
        bridge._RTEST = []
        before = bridge.STATE.get("rewinds", 0)
        f0 = bridge.STATE.get("flashbacks", 0)
        bridge._on_rewind("FLBK", 1146, 15.054, lap_now=7)
        bridge._on_rewind("lapctx", lap_now=7)                # 回声：0.5s 内应跳过
        check("FLBK 一次 + lapctx 回声不重复计数",
              bridge.STATE.get("rewinds", 0) - before == 1,
              bridge.STATE.get("rewinds", 0) - before)
        check("flashbacks 只在 FLBK 时 +1",
              bridge.STATE.get("flashbacks", 0) - f0 == 1)
        check("RIVALS.on_rewind 收到 lap_now=7（一次）", bridge._RTEST == [7], bridge._RTEST)
        check("lastRewindTarget 记录了目标", (bridge.STATE.get("lastRewindTarget") or {}).get("fid") == 1146,
              bridge.STATE.get("lastRewindTarget"))
    finally:
        bridge._REWIND_AT[0] = old_t
        bridge.RIVALS = old_riv


def t08_real_raw():
    """真实 raw：去掉 FLBK 事件包后，新判据补回多少次同圈回退（须 ≥10）。"""
    rd = None
    for c in (os.environ.get("F1_RAW_DIR"), os.path.join(ROOT, "raw")):
        if c and os.path.isdir(c):
            rd = c
            break
    if not rd:
        print("  ⊘ 跳过真实 raw（没有 raw 目录）")
        return
    path = os.path.join(rd, "raw_20261025_151531_00.bin")
    if not os.path.exists(path):
        print("  ⊘ 跳过真实 raw（缺巴西 10-25 文件）")
        return
    import packets as pk
    H = struct.Struct("<dH")
    tr = lapctx.LapTracker()
    n = rew = inv = 0
    t0 = time.time()
    with open(path, "rb") as f:
        while True:
            h = f.read(10)
            if len(h) < 10:
                break
            _t, ln = H.unpack(h)
            d = f.read(ln)
            if len(d) < ln:
                break
            n += 1
            _pid, parsed = pk.parse_packet(d)
            if not parsed:
                continue
            if parsed.get("code") == "FLBK":
                continue                 # 模拟事件包全部丢失
            for ev in tr.on_packet(parsed):
                if ev["type"] == "LapRewoundInLap":
                    rew += 1
                elif ev["type"] == "LapInvalidated":
                    inv += 1
    check("丢掉 FLBK 后仍抓到 ≥10 次同圈回退（旧判据是 1 次）",
          rew >= 10, "rew=%d inv=%d" % (rew, inv))
    check("跨圈回退（LapInvalidated）仍为 2", inv == 2, inv)
    info("扫 %d 包 %.1fs：无 FLBK 时 LapRewoundInLap=%d, LapInvalidated=%d"
         % (n, time.time() - t0, rew, inv))


CASES = [t01_ofid_guard, t02_st_drop, t03_header_reset_clears_baseline,
         t04_dist_fallback, t05_legacy_no_ofid, t06_rivals_on_rewind,
         t07_bridge_on_rewind]


def main():
    real = "--real-raw" in sys.argv
    for fn in CASES:
        print("\n[%s]" % fn.__name__)
        fn()
    if real:
        print("\n[t08_real_raw]")
        t08_real_raw()
    else:
        print("\n[t08_real_raw] 未跑（加 --real-raw；~14 s）")
    print("\n结果：%d 通过，%d 失败" % (_stat["ok"], _stat["bad"]))
    return 0 if _stat["bad"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
