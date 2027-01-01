# -*- coding: utf-8 -*-
"""2027-01-02 两个遗留异常的回归：
  1) analysis._wear_fallback：stint_compound 是 int（actualTyreCompoundId）时不再 int + str
  2) lapctx._on_lap_number：rewound=False 但圈号倒退时 rseq 不再未定义
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import analysis
import lapctx


def test_wear_fallback_accepts_numeric_compound_id():
    L = analysis.LapLog()
    L.stint_compound = 18          # actualTyreCompoundId: 18 = C3
    assert L.tyre_deg_per_lap() == 2.9
    L.stint_compound = "C3"        # 字符串也要照旧
    assert L.tyre_deg_per_lap() == 2.9
    # 没样本、C2 不在兜底表里 → None，不抛异常
    L.stint_compound = 19
    assert L.tyre_deg_per_lap() is None


def test_lapctx_rseq_defined_when_cross_lap_rewind_without_flag():
    t = lapctx.LapTracker()
    t.lap = 5
    t._last_st = 100.0
    t._last_ofid = 500
    t._max_fid = 1000
    t._last_dist = 500.0
    t.closed = {3: 0, 4: 0, 5: 0}
    # ofid 倒退 → _rewound_now 不判回退；但圈号 5→3 仍进 Flashback 分支
    evs = t._on_lap_number(3, 50.0, 10, {"lapDistanceM": 100.0}, 400)
    types = [e.get("type") for e in evs]
    assert "FlashbackAnomaly" in types, types
    ev = [e for e in evs if e.get("type") == "FlashbackAnomaly"][0]
    assert isinstance(ev.get("rewindSeq"), int) and ev["rewindSeq"] >= 1, ev


def main():
    test_wear_fallback_accepts_numeric_compound_id()
    test_lapctx_rseq_defined_when_cross_lap_rewind_without_flag()
    print("test_regressions_20270102: 2/2 OK")


if __name__ == "__main__":
    main()
