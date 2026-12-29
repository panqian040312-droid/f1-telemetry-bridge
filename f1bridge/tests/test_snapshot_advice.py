# -*- coding: utf-8 -*-
"""时序一致性重构（2026-12-29）的回归用例。

覆盖：
  · 快照版本/回退代数/字段年龄 + /briefing_snapshot 的 state 与 strategy 同 id
  · 回退清空待播行动建议、代数 +1
  · 电台对带门禁建议：前提失效/超时 → 丢弃不念
  · 罚时净领先（P1 领先 22 秒吃 3 秒罚时不追；领先 2 秒要求追但不提额外进站）
  · _pit_state 读数值 pitStatusId（中文枚举永远不等于 (1,2) 的旧坑）
  · context.build 优先走同源接口
"""
import os
import sys
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import bridge
import coach
import context
import radio


def _drive_state(brake=0.9, speed=200):
    """judge 会拒绝“正在刹车”的状态（用来让电台停在等待循环里）。"""
    return {"scope": {
        "1": {"sessionTypeId": 16, "totalLaps": 29},
        "2": {"lapData": {"currentLapNum": 5, "pitStatus": "在赛道",
                          "pitStatusId": 0}},
        "6": {"carTelemetry": {"brake": brake, "steer": 0.0,
                               "speedKph": speed, "surfaceType": [0, 0, 0, 0]}},
    }}


def test_penalty_net_lead():
    st = {"lapData": {"numPitStops": 1}}
    a = coach.penalty_plan(st, {"lapsRemaining": 10.0, "gapBehindMs": 22000,
                                "position": 1}, 3)
    assert "不用追" in a and "净领先" in a and "P1" in a and "22" in a, a
    b = coach.penalty_plan(st, {"lapsRemaining": 10.0, "gapBehindMs": 2000,
                                "position": 1}, 3)
    assert "净落后" in b and "进站" not in b, b
    # 后车差距读不到：不凭空要求追，只按最坏情况给每圈补多少
    c = coach.penalty_plan({"lapData": {"numPitStops": 0}},
                           {"lapsRemaining": 12.0}, 3)
    assert "差距没读到" in c and "追" not in c, c
    # 还没进站但领先 24 秒：也不该要求追，正常窗口进站即可
    d = coach.penalty_plan({"lapData": {"numPitStops": 0}},
                           {"lapsRemaining": 12.0, "gapBehindMs": 24000,
                            "position": 1}, 3)
    assert "不用追" in d and "正常进站" in d and "净领先 21" in d, d
    # 用户原话场景：领先 24 秒，罚 10 秒也还净领先 14 秒 → 不追、不额外进站
    e = coach.penalty_plan(st, {"lapsRemaining": 10.0, "gapBehindMs": 24000,
                                "position": 1}, 10)
    assert "净领先 14" in e and "不用追" in e, e
    assert "进站" not in e and "追" not in e.replace("不用追", ""), e
    # 领先只剩 2 秒、罚 3 秒 → 净落后 1 秒，明确要追但不提进站
    f = coach.penalty_plan(st, {"lapsRemaining": 10.0, "gapBehindMs": 2000,
                                "position": 1}, 3)
    assert "净落后 1.0 秒" in f and "每圈追 0.10 秒" in f, f
    assert "进站" not in f, f


def test_pit_state_numeric():
    assert coach._pit_state({"pitStatus": "在赛道", "pitStatusId": 0}) == 0
    assert coach._pit_state({"pitStatus": "进站中", "pitStatusId": 1}) == 1
    assert coach._pit_state({"pitStatus": "维修区"}) == 2
    # 旧实现拿中文枚举和 (1,2) 比，永远为假
    assert coach._pit_state({"pitStatus": "维修区", "pitStatusId": 2}) in (1, 2)


def test_snapshot_meta_and_briefing_same_id():
    with bridge.LOCK:
        bridge.LIVE["session"] = {"totalLaps": 29, "sessionTypeId": 16,
                                  "trackId": 32, "trackLengthM": 5417,
                                  "weather": "晴", "trackTemperatureC": 25}
        bridge.LIVE["lapData"] = {"currentLapNum": 5, "lapDistanceM": 1000,
                                  "position": 1, "numPitStops": 1,
                                  "resultStatus": "比赛中"}
        bridge.LIVE["carStatus"] = {"fuelInTankKg": 40.0, "actualTyreCompound": "C2",
                                    "tyresAgeLaps": 5}
        bridge.LIVE["carDamage"] = {"tyresWearPercent": [20, 8, 20, 12]}
        bridge.STATE["lastLiveAt"] = time.time()
        bridge.STATE["lastPacketAt"] = time.time()
        bridge._mark_live("session", "lapData", "carStatus", "carDamage")
    n0 = bridge._SNAP_SEQ[0]
    b = bridge.briefing_snapshot()
    assert b["snapshot"]["id"] == b["state"]["snapshotId"]
    assert b["strategy"]["snapshot"]["id"] == b["snapshot"]["id"]
    assert b["snapshot"]["id"] > n0
    assert "lapData" in b["snapshot"]["fieldAgeSec"]
    s1 = bridge.current_for_analysis()
    s2 = bridge.current_for_analysis()
    assert s2["snapshot"]["id"] == s1["snapshot"]["id"] + 1
    assert s1["snapshot"]["rewindEpoch"] == bridge._REWIND_EPOCH[0]


def test_rewind_bumps_epoch_and_purges_advice():
    calls = {"n": 0}

    class FakeRadio:
        def purge_advice(self):
            calls["n"] += 1
            return 2

    old = bridge.RADIO
    try:
        bridge.RADIO = FakeRadio()
        e0 = bridge._REWIND_EPOCH[0]
        bridge._rewind_clear_caches()
        assert bridge._REWIND_EPOCH[0] == e0 + 1
        assert calls["n"] == 1
    finally:
        bridge.RADIO = old


def _wait_until(fn, timeout=3.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if fn():
            return True
        time.sleep(0.05)
    return False


def test_radio_drops_invalid_advice_before_speaking():
    spoken, logs = [], []
    r = radio.Radio(lambda t: spoken.append(t), on_log=logs.append,
                    get_state=lambda: _drive_state(brake=0.9))
    r.start()
    try:
        r.put("Box box。进。", urgent=True,
              advice={"ttl": 30, "check": lambda: (False, "已经进站")})
        assert _wait_until(lambda: r.dropped_advice == 1)
        assert not spoken, spoken
        assert any("已经进站" in x for x in logs), logs[-3:]
        assert r.pending() == 0
    finally:
        r._running = False


def test_radio_drops_expired_advice():
    spoken, logs = [], []
    r = radio.Radio(lambda t: spoken.append(t), on_log=logs.append,
                    get_state=lambda: _drive_state(brake=0.9))
    r.start()
    try:
        # 校验一直通过，但车在重刹（judge 不让说），ttl 0.2 秒后应作废而不等到 4 秒强制播
        r.put("Box box。进。", urgent=True,
              advice={"ttl": 0.2, "check": lambda: (True, "")})
        assert _wait_until(lambda: r.dropped_advice == 1, timeout=2.0)
        assert not spoken, spoken
        assert any("有效期" in x for x in logs), logs[-3:]
    finally:
        r._running = False


def test_advice_guard_invalidates_on_rewind():
    old = bridge._REWIND_EPOCH[0]
    try:
        bridge.STATE["lastLiveAt"] = time.time()
        g = bridge._advice_guard(max_age=5, ttl=10)
        ok, why = g["check"]()
        assert ok, why
        bridge._REWIND_EPOCH[0] = old + 1
        ok, why = g["check"]()
        assert not ok and "回退" in why, (ok, why)
    finally:
        bridge._REWIND_EPOCH[0] = old


def test_context_prefers_briefing_snapshot(monkeypatch=None):
    paths = []

    def fake_get(path, timeout=4):
        paths.append(path)
        if path == "/briefing_snapshot":
            return {"snapshot": {"id": 7, "rewindEpoch": 1,
                                 "capturedAt": time.time()},
                    "state": {"scope": {}, "snapshotId": 7}, "strategy": {}}
        raise AssertionError("不该再走 " + path)

    old = context._get
    try:
        context._get = fake_get
        txt = context.build()
        assert paths == ["/briefing_snapshot"], paths
        assert isinstance(txt, str) and len(txt) > 0
    finally:
        context._get = old


def main():
    test_penalty_net_lead()
    test_pit_state_numeric()
    test_snapshot_meta_and_briefing_same_id()
    test_rewind_bumps_epoch_and_purges_advice()
    test_radio_drops_invalid_advice_before_speaking()
    test_radio_drops_expired_advice()
    test_advice_guard_invalidates_on_rewind()
    test_context_prefers_briefing_snapshot()
    print("test_snapshot_advice: 8/8 OK")


if __name__ == "__main__":
    main()
