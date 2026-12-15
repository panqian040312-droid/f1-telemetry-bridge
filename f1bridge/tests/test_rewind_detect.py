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
    """bridge._on_rewind 两阶段（审计 P1-A/P1-B）：FLBK 先清缓存、不裁对手；
    lapctx 带确认圈号回来再裁；去重按 (uid, rewindSeq)，不看 0.5 s 墙钟。"""
    import bridge
    old_riv = bridge.RIVALS
    old_pend = list(bridge._REWIND_PENDING)
    old_sum = list(bridge._REWIND_SUMMARY)
    old_last = dict(bridge._REWIND_LAST)
    old_tgt = bridge.STATE.get("lastRewindTarget")
    try:
        bridge._REWIND_PENDING.clear()
        bridge._REWIND_SUMMARY.clear()
        bridge._REWIND_LAST.clear()
        bridge.RIVALS = type("R", (), {
            "on_rewind": lambda self, n: bridge._RTEST.append(n)})()
        bridge._RTEST = []
        before = bridge.STATE.get("rewinds", 0)
        f0 = bridge.STATE.get("flashbacks", 0)

        # 阶段1：FLBK 到达（12→11 场景）
        bridge._on_rewind("FLBK", 1146, 15.054, uid=777)
        check("阶段1 后 RIVALS 还没被裁（此时圈号还是旧的）",
              bridge._RTEST == [], bridge._RTEST)
        check("FLBK 计一次 flashback", bridge.STATE.get("flashbacks", 0) - f0 == 1)

        # 阶段2：lapctx 带确认目标圈号 11 回来
        bridge._on_rewind("lapctx", lap_now=11, uid=777,
                          rewind_seq=1, event_st=15.080)
        check("阶段2 按确认圈号 11 裁对手", bridge._RTEST == [11], bridge._RTEST)
        check("两阶段只计 1 次 rewind",
              bridge.STATE.get("rewinds", 0) - before == 1,
              bridge.STATE.get("rewinds", 0) - before)
        check("lastRewindTarget 补上 lap=11，仍保留 FLBK 的 fid/st",
              (bridge.STATE.get("lastRewindTarget") or {}).get("lap") == 11
              and (bridge.STATE.get("lastRewindTarget") or {}).get("fid") == 1146,
              bridge.STATE.get("lastRewindTarget"))

        # 同一条通知重复到达：即使过很久（用同 seq 表示）也不重复处理
        r = bridge._on_rewind("lapctx", lap_now=11, uid=777,
                              rewind_seq=1, event_st=15.080)
        check("同 rewindSeq 重复通知：跳过，不重复裁/计数",
              r is False and bridge._RTEST == [11]
              and bridge.STATE.get("rewinds", 0) - before == 1,
              (r, bridge._RTEST))

        # 两次不同回退间隔很短（第二次 FLBK 丢了）：都处理
        bridge._on_rewind("lapctx", lap_now=8, uid=777,
                          rewind_seq=2, event_st=30.0)
        check("第二条独立回退(seq=2)也处理：计数 2、裁 8",
              bridge._RTEST == [11, 8]
              and bridge.STATE.get("rewinds", 0) - before == 2,
              (bridge._RTEST, bridge.STATE.get("rewinds", 0) - before))

        # 挂起目标属于别的场次 → 不算同一次回退；按独立回退处理
        bridge._on_rewind("FLBK", 2000, 50.0, uid=111)
        bridge._on_rewind("lapctx", lap_now=6, uid=222,
                          rewind_seq=3, event_st=50.02)
        check("场次 uid 不同的挂起不匹配 → 独立回退照常裁并计数",
              bridge._RTEST[-1] == 6
              and bridge.STATE.get("rewinds", 0) - before == 4,
              (bridge._RTEST, bridge.STATE.get("rewinds", 0) - before))
    finally:
        bridge.RIVALS = old_riv
        bridge._REWIND_PENDING.clear()
        bridge._REWIND_PENDING.extend(old_pend)
        bridge._REWIND_SUMMARY.clear()
        bridge._REWIND_SUMMARY.extend(old_sum)
        bridge._REWIND_LAST.clear()
        bridge._REWIND_LAST.update(old_last)
        if old_tgt is not None:
            bridge.STATE["lastRewindTarget"] = old_tgt


def _feed_synth(tr, laps, t0=100.0):
    """把第 1..laps 圈合成帧喂给 tracker，返回事件列表。"""
    evs = []
    for n in range(1, laps + 1):
        for p in lapctx._synth_frame(t0 + n * 10, n,
                                     lap_ms=90000 if n > 1 else 0):
            evs.extend(tr.on_packet(p))
    return evs


def _dispatch(tr, evs):
    """把 lapctx 事件交给 bridge._on_lap_event（屏蔽落盘/日志副作用）。"""
    import bridge
    old_p, old_f = bridge._persist_lap_event, bridge._lap_event_fh
    old_tr = bridge.LAPCTX
    bridge._persist_lap_event = lambda ev: None
    bridge._lap_event_fh = lambda: None
    bridge.LAPCTX = tr
    try:
        for ev in evs:
            bridge._on_lap_event(ev)
    finally:
        bridge._persist_lap_event, bridge._lap_event_fh = old_p, old_f
        bridge.LAPCTX = old_tr


def t08_cross_lap_flbk_then_lapdata():
    """跨圈回退：FLBK 先到(旧圈号 5) → LapData 后到(确认目标 4) → 对手表按 4 裁。

    审计 P1-A 的反例：旧实现 FLBK 时用 lap_now=LAPCTX.lap=5 裁（只删 >5，等于没删），
    随后 lapctx 的回声又被 0.5 s 墙钟吞掉 → 对手表中的 5 号圈历史永远留着。
    """
    import bridge, rivals
    tr = lapctx.LapTracker()
    _feed_synth(tr, 5)                         # 在跑第 5 圈，closed=1..4
    rv = rivals.RivalTracker()
    rv.cars[3] = {"laps": [(1, 90000), (2, 90000), (4, 90000), (5, 90000)],
                  "stops": [2, 4, 5], "name": "X", "pos": 1, "ts": {"lap": 5}}
    old_riv = bridge.RIVALS
    bridge.RIVALS = rv
    old_pend = list(bridge._REWIND_PENDING)
    old_sum = list(bridge._REWIND_SUMMARY)
    old_last = dict(bridge._REWIND_LAST)
    before = bridge.STATE.get("rewinds", 0)
    try:
        bridge._REWIND_PENDING.clear()
        bridge._REWIND_SUMMARY.clear()
        bridge._REWIND_LAST.clear()
        # 模拟 FLBK 事件包：lapctx 只置 _pending_rewind；bridge 阶段1
        fb = lapctx._synth_pkt(3, 163.2, 600, code="FLBK")
        tr.on_packet(fb)
        bridge._on_rewind("FLBK", 601, 141.0, uid=lapctx.SYNTH_UID)
        check("阶段1 后对手表原样（还没拿旧圈号裁）",
              rv.cars[3]["laps"] == [(1, 90000), (2, 90000), (4, 90000), (5, 90000)],
              rv.cars[3]["laps"])

        # 下一帧 LapData 回到第 4 圈（时间更早）→ lapctx 发出 LapInvalidated(to=4)
        p = lapctx._synth_pkt(2, 141.5, 601, lapData={
            "currentLapNum": 4, "position": 5, "sector1": 30000,
            "sector2": 30000, "pitStatusId": 0})
        evs = tr.on_packet(p)
        check("lapctx 发出回退事件且带 rewindSeq/st",
              evs and evs[0]["type"] == "LapInvalidated"
              and evs[0].get("rewindSeq") == 1 and evs[0].get("st") == 141.5,
              [(e["type"], e.get("rewindSeq"), e.get("st")) for e in evs])
        _dispatch(tr, evs)
        check("阶段2 用确认的目标 4 裁对手：laps/stops 只剩 ≤4，ts 被丢",
              [l for l, _ in rv.cars[3]["laps"]] == [1, 2, 4]
              and rv.cars[3]["stops"] == [2, 4] and "ts" not in rv.cars[3],
              (rv.cars[3]["laps"], rv.cars[3]["stops"], rv.cars[3].get("ts")))
        check("跨圈 FLBK + 回声只计 1 次 rewind",
              bridge.STATE.get("rewinds", 0) - before == 1,
              bridge.STATE.get("rewinds", 0) - before)
    finally:
        bridge.RIVALS = old_riv
        bridge._REWIND_PENDING.clear()
        bridge._REWIND_PENDING.extend(old_pend)
        bridge._REWIND_SUMMARY.clear()
        bridge._REWIND_SUMMARY.extend(old_sum)
        bridge._REWIND_LAST.clear()
        bridge._REWIND_LAST.update(old_last)


def t09_multilap_anomaly_triggers_cleanup():
    """跨两圈以上回退发的是 FlashbackAnomaly（不是 LapInvalidated），必须也清对手。"""
    import bridge, rivals
    tr = lapctx.LapTracker()
    _feed_synth(tr, 5)                         # closed=1..4
    rv = rivals.RivalTracker()
    rv.cars[3] = {"laps": [(1, 1), (2, 2), (3, 3), (4, 4), (5, 5)],
                  "stops": [2, 3, 4, 5], "name": "X", "pos": 1, "ts": {"lap": 5}}
    old_riv = bridge.RIVALS
    bridge.RIVALS = rv
    old_pend = list(bridge._REWIND_PENDING)
    old_sum = list(bridge._REWIND_SUMMARY)
    old_last = dict(bridge._REWIND_LAST)
    before = bridge.STATE.get("rewinds", 0)
    try:
        bridge._REWIND_PENDING.clear()
        bridge._REWIND_SUMMARY.clear()
        bridge._REWIND_LAST.clear()
        tr.on_packet(lapctx._synth_pkt(3, 163.2, 600, code="FLBK"))
        bridge._on_rewind("FLBK", 601, 121.0, uid=lapctx.SYNTH_UID)
        # 回到第 3 圈 → killed=[3,4] → FlashbackAnomaly(to=3)
        p = lapctx._synth_pkt(2, 121.5, 601, lapData={
            "currentLapNum": 3, "position": 5, "sector1": 30000,
            "sector2": 30000, "pitStatusId": 0})
        evs = tr.on_packet(p)
        check("跨多圈回退发 FlashbackAnomaly(to=3) 且带 rewindSeq",
              evs and evs[0]["type"] == "FlashbackAnomaly"
              and evs[0].get("to") == 3 and evs[0].get("rewindSeq") == 1,
              [(e["type"], e.get("to"), e.get("rewindSeq")) for e in evs])
        _dispatch(tr, evs)
        check("FlashbackAnomaly 也触发对手裁剪：只留 ≤3",
              [l for l, _ in rv.cars[3]["laps"]] == [1, 2, 3]
              and rv.cars[3]["stops"] == [2, 3] and "ts" not in rv.cars[3],
              (rv.cars[3]["laps"], rv.cars[3]["stops"], rv.cars[3].get("ts")))
        check("跨多圈 FLBK 同样只计 1 次 rewind",
              bridge.STATE.get("rewinds", 0) - before == 1,
              bridge.STATE.get("rewinds", 0) - before)
    finally:
        bridge.RIVALS = old_riv
        bridge._REWIND_PENDING.clear()
        bridge._REWIND_PENDING.extend(old_pend)
        bridge._REWIND_SUMMARY.clear()
        bridge._REWIND_SUMMARY.extend(old_sum)
        bridge._REWIND_LAST.clear()
        bridge._REWIND_LAST.update(old_last)


def t10_event_history_has_flbk_targets():
    """审计 P2-A：事件历史 d 里必须有 FLBK 的目标帧/目标时间（连续两次各有）。"""
    import bridge
    old_ev = list(bridge.STATE.get("events") or [])
    try:
        bridge.STATE["events"] = []
        with bridge.LOCK:
            bridge._record_event_history({
                "packetId": 3, "sessionTime": 10.0, "code": "FLBK",
                "rawData": "aabbcc", "flashbackFrameId": 500,
                "flashbackSessionTime": 5.5})
            bridge._record_event_history({
                "packetId": 3, "sessionTime": 20.0, "code": "FLBK",
                "rawData": "ddeeff", "flashbackFrameId": 900,
                "flashbackSessionTime": 15.25})
        ev = bridge.STATE["events"]
        check("连续两条 FLBK 历史都在", len(ev) == 2
              and [e["code"] for e in ev] == ["FLBK", "FLBK"], ev)
        check("第 1 条 d 里有目标 500 / 5.5",
              ev[0]["d"].get("flashbackFrameId") == 500
              and abs(ev[0]["d"].get("flashbackSessionTime") - 5.5) < 1e-9,
              ev[0]["d"])
        check("第 2 条 d 里有目标 900 / 15.25",
              ev[1]["d"].get("flashbackFrameId") == 900
              and abs(ev[1]["d"].get("flashbackSessionTime") - 15.25) < 1e-9,
              ev[1]["d"])
    finally:
        bridge.STATE["events"] = old_ev


def t11_pending_queue_multiple_flbk():
    """复核关注 1/2：挂起改队列（连续 FLBK 不覆盖）+ 目标帧号参与排序匹配。

    · 两个 FLBK 先到、对应确认后到：两条都还在队列里，按序/按帧号各配各的；
    · 同一目标 st 极近的两条挂起：靠目标帧号区分，不靠先入先出；
    · 帧号不是硬性相等：恢复 fid 比目标晚几帧（丢包/延迟）仍算吻合；
    · 缺 event_fid 时退回时间区间匹配。
    """
    import bridge
    old_pend = list(bridge._REWIND_PENDING)
    old_sum = list(bridge._REWIND_SUMMARY)
    old_last = dict(bridge._REWIND_LAST)
    old_riv = bridge.RIVALS
    try:
        bridge._REWIND_PENDING.clear()
        bridge._REWIND_SUMMARY.clear()
        bridge._REWIND_LAST.clear()
        bridge.RIVALS = type("R", (), {
            "on_rewind": lambda self, n: bridge._RTEST.append(n)})()
        bridge._RTEST = []
        before = bridge.STATE.get("rewinds", 0)
        f0 = bridge.STATE.get("flashbacks", 0)

        # ---- 两个 FLBK 先到，中间没有任何 LapData ----
        bridge._on_rewind("FLBK", 500, 10.005, uid=777)
        bridge._on_rewind("FLBK", 400, 5.005, uid=777)
        check("两条 FLBK 都留在挂起队列里（不覆盖）",
              len(bridge._REWIND_PENDING) == 2, bridge._REWIND_PENDING)
        check("阶段1 仍未裁对手", bridge._RTEST == [], bridge._RTEST)

        # 对应确认 1：目标 500/10.005，恢复 fid=500 st=10.020
        bridge._on_rewind("lapctx", lap_now=9, uid=777, rewind_seq=1,
                          event_st=10.020, event_fid=500)
        check("确认1 配到第一条（fid=500）→ 裁对手到 9，队列剩 1 条",
              bridge._RTEST == [9] and len(bridge._REWIND_PENDING) == 1,
              (bridge._RTEST, bridge._REWIND_PENDING))
        # 对应确认 2：目标 400/5.005，恢复时丢了几包 fid=403 st=5.030
        bridge._on_rewind("lapctx", lap_now=7, uid=777, rewind_seq=2,
                          event_st=5.030, event_fid=403)
        check("确认2 配到第二条（fid 403 晚于目标 400 仍吻合）→ 裁 7，队列清空",
              bridge._RTEST == [9, 7] and bridge._REWIND_PENDING == [],
              (bridge._RTEST, bridge._REWIND_PENDING))
        check("两次 FLBK 各计一次 rewind/flashback，阶段2 不重复计数",
              bridge.STATE.get("rewinds", 0) - before == 2
              and bridge.STATE.get("flashbacks", 0) - f0 == 2,
              (bridge.STATE.get("rewinds", 0) - before,
               bridge.STATE.get("flashbacks", 0) - f0))

        # ---- 同一弯反复回退：两条挂起 st 几乎相同（甚至相同），靠帧号配 ----
        bridge._REWIND_PENDING.clear()
        bridge._on_rewind("FLBK", 800, 20.000, uid=777)
        bridge._on_rewind("FLBK", 700, 20.001, uid=777)
        # 先来的确认属于第二条（fid=700），不是队头 fid=800
        bridge._on_rewind("lapctx", lap_now=6, uid=777, rewind_seq=3,
                          event_st=20.050, event_fid=700)
        left = [p.get("fid") for p in bridge._REWIND_PENDING]
        check("st 极近时按目标帧号配到 fid=700，队列剩 fid=800",
              bridge._RTEST[-1] == 6 and left == [800], (bridge._RTEST, left))
        # 缺 event_fid 的回退通知：退回时间区间，消费剩下的 fid=800
        bridge._on_rewind("lapctx", lap_now=5, uid=777, rewind_seq=4,
                          event_st=20.060, event_fid=None)
        check("缺 event_fid 时仍能按时间区间匹配剩下那条",
              bridge._RTEST[-1] == 5 and bridge._REWIND_PENDING == [],
              (bridge._RTEST, bridge._REWIND_PENDING))
    finally:
        bridge.RIVALS = old_riv
        bridge._REWIND_PENDING.clear()
        bridge._REWIND_PENDING.extend(old_pend)
        bridge._REWIND_SUMMARY.clear()
        bridge._REWIND_SUMMARY.extend(old_sum)
        bridge._REWIND_LAST.clear()
        bridge._REWIND_LAST.update(old_last)


def t12_two_flbk_before_lapdata_natural():
    """连续两个 FLBK 先到、对应 LapData 后到的自然链路（LapTracker→bridge→RIVALS）。"""
    import bridge, rivals
    tr = lapctx.LapTracker()
    _feed_synth(tr, 5)                         # 在跑第 5 圈，closed=1..4
    rv = rivals.RivalTracker()
    rv.cars[3] = {"laps": [(1, 1), (2, 2), (3, 3), (4, 4), (5, 5)],
                  "stops": [2, 3, 4, 5], "name": "X", "pos": 1, "ts": {"lap": 5}}
    old_riv = bridge.RIVALS
    bridge.RIVALS = rv
    old_pend = list(bridge._REWIND_PENDING)
    old_sum = list(bridge._REWIND_SUMMARY)
    old_last = dict(bridge._REWIND_LAST)
    before = bridge.STATE.get("rewinds", 0)
    try:
        bridge._REWIND_PENDING.clear()
        bridge._REWIND_SUMMARY.clear()
        bridge._REWIND_LAST.clear()
        # 两个 FLBK 连续到达（中间没有 LapData）
        tr.on_packet(lapctx._synth_pkt(3, 163.0, 610, code="FLBK"))
        bridge._on_rewind("FLBK", 601, 141.0, uid=lapctx.SYNTH_UID)
        tr.on_packet(lapctx._synth_pkt(3, 163.1, 620, code="FLBK"))
        bridge._on_rewind("FLBK", 571, 121.5, uid=lapctx.SYNTH_UID)
        check("两个 FLBK 都挂在队列", len(bridge._REWIND_PENDING) == 2,
              bridge._REWIND_PENDING)

        # LapData 1：回到第 4 圈 st=141.5 fid=601
        p1 = lapctx._synth_pkt(2, 141.5, 601, lapData={
            "currentLapNum": 4, "position": 5, "sector1": 30000,
            "sector2": 30000, "pitStatusId": 0})
        e1 = tr.on_packet(p1)
        check("第 1 个 LapData 确认回退并带 fid",
              e1 and e1[0].get("fid") == 601 and e1[0].get("rewindSeq") == 1,
              [(e["type"], e.get("fid"), e.get("rewindSeq")) for e in e1])
        _dispatch(tr, e1)
        check("第 1 次确认后对手裁到 4、队列剩 1 条",
              [l for l, _ in rv.cars[3]["laps"]] == [1, 2, 3, 4]
              and len(bridge._REWIND_PENDING) == 1,
              (rv.cars[3]["laps"], bridge._REWIND_PENDING))

        # LapData 2：回到第 3 圈 st=121.8 fid=571（靠 st 回退腿判出）
        p2 = lapctx._synth_pkt(2, 121.8, 571, lapData={
            "currentLapNum": 3, "position": 5, "sector1": 30000,
            "sector2": 30000, "pitStatusId": 0})
        e2 = tr.on_packet(p2)
        check("第 2 个 LapData 确认第二次回退（带 fid/rewindSeq=2）",
              e2 and e2[0].get("fid") == 571 and e2[0].get("rewindSeq") == 2,
              [(e["type"], e.get("fid"), e.get("rewindSeq")) for e in e2])
        _dispatch(tr, e2)
        check("第 2 次确认后对手只留 ≤3、挂起队列清空",
              [l for l, _ in rv.cars[3]["laps"]] == [1, 2, 3]
              and rv.cars[3]["stops"] == [2, 3] and "ts" not in rv.cars[3]
              and bridge._REWIND_PENDING == [],
              (rv.cars[3]["laps"], bridge._REWIND_PENDING))
        check("两次回退合计 rewind 计数 +2",
              bridge.STATE.get("rewinds", 0) - before == 2,
              bridge.STATE.get("rewinds", 0) - before)
    finally:
        bridge.RIVALS = old_riv
        bridge._REWIND_PENDING.clear()
        bridge._REWIND_PENDING.extend(old_pend)
        bridge._REWIND_SUMMARY.clear()
        bridge._REWIND_SUMMARY.extend(old_sum)
        bridge._REWIND_LAST.clear()
        bridge._REWIND_LAST.update(old_last)


def t13_fid_contradiction_not_consumed():
    """复核 P1-C：帧号明确矛盾的候选不得被悄悄消费（挂起保留 + 计数 + 独立处理）。

    故障注入序列：
      A(fid=5000, st=80.0)、B(fid=4500, st=79.8) 先后挂起；
      确认1 fid=4503 st=80.1 → 应配 fid 吻合的 B；
      确认2 fid=4505 st=80.2 → 只剩 A，但 df=-495 矛盾：不许消费 A，
        本次按独立回退裁对手 + 计数，A 留到正确确认或超时。
    """
    import bridge
    old_pend = list(bridge._REWIND_PENDING)
    old_sum = list(bridge._REWIND_SUMMARY)
    old_last = dict(bridge._REWIND_LAST)
    old_riv = bridge.RIVALS
    try:
        bridge._REWIND_PENDING.clear()
        bridge._REWIND_SUMMARY.clear()
        bridge._REWIND_LAST.clear()
        bridge.RIVALS = type("R", (), {
            "on_rewind": lambda self, n: bridge._RTEST.append(n)})()
        bridge._RTEST = []
        before = bridge.STATE.get("rewinds", 0)
        amb0 = bridge.STATE.get("pendingAmbiguous", 0)

        bridge._on_rewind("FLBK", 5000, 80.0, uid=777)
        bridge._on_rewind("FLBK", 4500, 79.8, uid=777)
        bridge._on_rewind("lapctx", lap_now=9, uid=777, rewind_seq=1,
                          event_st=80.100, event_fid=4503)
        check("确认1 按目标帧号配到 B(4500)，队列剩 A(5000)",
              bridge._RTEST == [9] and [p["fid"] for p in bridge._REWIND_PENDING] == [5000],
              (bridge._RTEST, [p.get("fid") for p in bridge._REWIND_PENDING]))

        r = bridge._on_rewind("lapctx", lap_now=8, uid=777, rewind_seq=2,
                              event_st=80.200, event_fid=4505)
        check("确认2（fid=4505）：帧号矛盾的 A 不被消费",
              [p["fid"] for p in bridge._REWIND_PENDING] == [5000],
              [p.get("fid") for p in bridge._REWIND_PENDING])
        check("确认2 仍按独立回退处理：裁对手到 8、返回 True",
              r is True and bridge._RTEST == [9, 8], (r, bridge._RTEST))
        check("计数：2 次 FLBK + 1 次独立确认 = 3（矛盾配对不没收计数）",
              bridge.STATE.get("rewinds", 0) - before == 3,
              bridge.STATE.get("rewinds", 0) - before)
        check("pendingAmbiguous +1 且记录诊断",
              bridge.STATE.get("pendingAmbiguous", 0) - amb0 == 1
              and (bridge.STATE.get("lastRewindAmbiguous") or {}).get("candidates") == 1,
              (bridge.STATE.get("pendingAmbiguous", 0) - amb0,
               bridge.STATE.get("lastRewindAmbiguous")))
        check("挂起 A 仍在、未进摘要（没过期没被驱逐）",
              bridge._REWIND_SUMMARY == [], bridge._REWIND_SUMMARY)

        # 之后 A 的正确确认到达（恢复帧晚 4 帧：5004）→ 消费 A，不重复计数
        bridge._on_rewind("lapctx", lap_now=7, uid=777, rewind_seq=3,
                          event_st=80.300, event_fid=5004)
        check("A 的正确确认仍能消费它（裁 7、不再加计数）",
              bridge._REWIND_PENDING == [] and bridge._RTEST == [9, 8, 7]
              and bridge.STATE.get("rewinds", 0) - before == 3,
              (bridge._REWIND_PENDING, bridge._RTEST, bridge.STATE.get("rewinds", 0) - before))

        # 反向：fid 比目标晚超过 600 帧（df>600）同样是矛盾
        bridge._on_rewind("FLBK", 6000, 90.0, uid=777)
        bridge._on_rewind("lapctx", lap_now=6, uid=777, rewind_seq=4,
                          event_st=90.050, event_fid=7000)
        check("df=1000>600：不消费挂起，计入 ambiguous 并按独立回退裁 6",
              [p["fid"] for p in bridge._REWIND_PENDING] == [6000]
              and bridge._RTEST == [9, 8, 7, 6]
              and bridge.STATE.get("pendingAmbiguous", 0) - amb0 == 2,
              ([p.get("fid") for p in bridge._REWIND_PENDING], bridge._RTEST,
               bridge.STATE.get("pendingAmbiguous", 0) - amb0))
    finally:
        bridge.RIVALS = old_riv
        bridge._REWIND_PENDING.clear()
        bridge._REWIND_PENDING.extend(old_pend)
        bridge._REWIND_SUMMARY.clear()
        bridge._REWIND_SUMMARY.extend(old_sum)
        bridge._REWIND_LAST.clear()
        bridge._REWIND_LAST.update(old_last)


def t14_pause_beyond_ttl_late_confirm():
    """复核 P1-D：FLBK 后挂起 TTL 过期（模拟暂停 >10s），晚到确认不得重复计数/清场。"""
    import bridge
    old_pend = list(bridge._REWIND_PENDING)
    old_sum = list(bridge._REWIND_SUMMARY)
    old_last = dict(bridge._REWIND_LAST)
    old_riv = bridge.RIVALS
    old_clear = bridge._rewind_clear_caches
    calls = [0]

    def _wrapped_clear():
        calls[0] += 1
        old_clear()

    try:
        bridge._REWIND_PENDING.clear()
        bridge._REWIND_SUMMARY.clear()
        bridge._REWIND_LAST.clear()
        bridge.RIVALS = type("R", (), {
            "on_rewind": lambda self, n: bridge._RTEST.append(n)})()
        bridge._RTEST = []
        bridge._rewind_clear_caches = _wrapped_clear
        before = bridge.STATE.get("rewinds", 0)
        exp0 = bridge.STATE.get("pendingExpired", 0)
        late0 = bridge.STATE.get("rewindLateConfirmed", 0)

        bridge._on_rewind("FLBK", 500, 80.5, uid=777)
        check("阶段1 清缓存一次", calls[0] == 1, calls)
        # 模拟暂停：墙钟过去 15 s（sessionTime 不变），挂起超过 TTL 10 s
        for p in bridge._REWIND_PENDING:
            p["at"] = time.time() - 15.0
        r = bridge._on_rewind("lapctx", lap_now=7, uid=777, rewind_seq=1,
                              event_st=80.52, event_fid=500)
        check("过期项移入摘要并计 pendingExpired",
              bridge.STATE.get("pendingExpired", 0) - exp0 == 1,
              bridge.STATE.get("pendingExpired", 0) - exp0)
        check("晚到确认仍被识别为同一次回退：裁对手到 7、返回 True",
              r is True and bridge._RTEST == [7], (r, bridge._RTEST))
        check("不重复计数 rewinds（仍为 1）",
              bridge.STATE.get("rewinds", 0) - before == 1,
              bridge.STATE.get("rewinds", 0) - before)
        check("不重复清场（只清过 1 次）", calls[0] == 1, calls)
        check("rewindLateConfirmed +1，lastRewindTarget 标 matchedFrom=summary",
              bridge.STATE.get("rewindLateConfirmed", 0) - late0 == 1
              and (bridge.STATE.get("lastRewindTarget") or {}).get("matchedFrom") == "summary"
              and (bridge.STATE.get("lastRewindTarget") or {}).get("lap") == 7,
              (bridge.STATE.get("rewindLateConfirmed", 0) - late0,
               bridge.STATE.get("lastRewindTarget")))
        check("队列空、摘要已消费、无残留",
              bridge._REWIND_PENDING == [] and bridge._REWIND_SUMMARY == [],
              (bridge._REWIND_PENDING, bridge._REWIND_SUMMARY))
    finally:
        bridge._rewind_clear_caches = old_clear
        bridge.RIVALS = old_riv
        bridge._REWIND_PENDING.clear()
        bridge._REWIND_PENDING.extend(old_pend)
        bridge._REWIND_SUMMARY.clear()
        bridge._REWIND_SUMMARY.extend(old_sum)
        bridge._REWIND_LAST.clear()
        bridge._REWIND_LAST.update(old_last)


def t15_queue_overflow_and_counters():
    """复核 P2-D：队列上限驱逐有计数、被驱逐项仍能识别晚到确认。"""
    import bridge
    old_pend = list(bridge._REWIND_PENDING)
    old_sum = list(bridge._REWIND_SUMMARY)
    old_last = dict(bridge._REWIND_LAST)
    old_riv = bridge.RIVALS
    try:
        bridge._REWIND_PENDING.clear()
        bridge._REWIND_SUMMARY.clear()
        bridge._REWIND_LAST.clear()
        bridge.RIVALS = type("R", (), {
            "on_rewind": lambda self, n: bridge._RTEST.append(n)})()
        bridge._RTEST = []
        before = bridge.STATE.get("rewinds", 0)
        ev0 = bridge.STATE.get("pendingEvicted", 0)
        late0 = bridge.STATE.get("rewindLateConfirmed", 0)

        for i in range(17):
            bridge._on_rewind("FLBK", 1000 + i, 100.0 + i, uid=777)
        check("挂起上限 16，最早的 1 条被驱逐并计 pendingEvicted",
              len(bridge._REWIND_PENDING) == 16
              and bridge.STATE.get("pendingEvicted", 0) - ev0 == 1,
              (len(bridge._REWIND_PENDING), bridge.STATE.get("pendingEvicted", 0) - ev0))
        check("被驱逐项进摘要（fid=1000，why=evicted）",
              len(bridge._REWIND_SUMMARY) == 1
              and bridge._REWIND_SUMMARY[0].get("fid") == 1000
              and bridge._REWIND_SUMMARY[0].get("why") == "evicted",
              bridge._REWIND_SUMMARY)
        check("17 次 FLBK 计 17 次 rewind/flashback",
              bridge.STATE.get("rewinds", 0) - before == 17)

        bridge._on_rewind("lapctx", lap_now=5, uid=777, rewind_seq=1,
                          event_st=100.02, event_fid=1000)
        check("被驱逐 FLBK 的晚到确认仍识别：裁 5、不重复计数、计入摘要确认",
              bridge._RTEST == [5] and bridge._REWIND_SUMMARY == []
              and bridge.STATE.get("rewinds", 0) - before == 17
              and bridge.STATE.get("rewindLateConfirmed", 0) - late0 == 1,
              (bridge._RTEST, bridge._REWIND_SUMMARY,
               bridge.STATE.get("rewinds", 0) - before,
               bridge.STATE.get("rewindLateConfirmed", 0) - late0))
    finally:
        bridge.RIVALS = old_riv
        bridge._REWIND_PENDING.clear()
        bridge._REWIND_PENDING.extend(old_pend)
        bridge._REWIND_SUMMARY.clear()
        bridge._REWIND_SUMMARY.extend(old_sum)
        bridge._REWIND_LAST.clear()
        bridge._REWIND_LAST.update(old_last)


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
         t07_bridge_on_rewind, t08_cross_lap_flbk_then_lapdata,
         t09_multilap_anomaly_triggers_cleanup, t10_event_history_has_flbk_targets,
         t11_pending_queue_multiple_flbk, t12_two_flbk_before_lapdata_natural,
         t13_fid_contradiction_not_consumed, t14_pause_beyond_ttl_late_confirm,
         t15_queue_overflow_and_counters]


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
