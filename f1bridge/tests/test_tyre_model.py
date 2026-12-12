# -*- coding: utf-8 -*-
"""轮胎模型接口回归测试（无 pytest，直接 python 跑）。

    python tests\\test_tyre_model.py

覆盖第二轮 A 的硬要求：
  1. 按 (赛道, 配方) 精确匹配 —— 巴西拿不到维加斯的数
  2. 找不到标定 = available=False + 中文原因，**不许**跨赛道兜底
  3. 视觉名（"软"）不许推 C 号
  4. predict_loss 只给相对量（不含拟合基准 a），age_to < age_from 返回负值不钳位
  5. degrade_per_lap 是瞬时斜率，不做钳位
  6. life_laps 在样本覆盖不够时返回 None（不外推）
  7. stints.json 旧标定只给 trackId=31，且必须 legacy=True
  8. 高频调用走进程级缓存（连调 1000 次不随次数线性变慢）

退出码 0 = 全通过。
"""
import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import tyre_model as tm
import tyre_labels as tl

FITS = os.path.join(ROOT, "fits")
# 契约字段（主 Agent 定的，B 照这个写 —— 少一个就是接口被改坏了）
CONTRACT = ("available", "reason", "trackId", "compoundId", "compoundName",
            "modelVersion", "kind", "a", "b", "alpha", "beta", "confidence",
            "sampleLaps", "ageRange", "source", "commit", "computedAt",
            "degradeComputedAt", "legacy")


class Checker(object):
    def __init__(self):
        self.ok = 0
        self.bad = 0

    def check(self, name, cond, detail=""):
        if cond:
            self.ok += 1
            print("  ✓ %s" % name)
        else:
            self.bad += 1
            print("  ✗ %s  %s" % (name, detail))

    def report(self):
        print("\n结果：%d 通过，%d 失败" % (self.ok, self.bad))
        return 0 if self.bad == 0 else 1


def _load_raw_fits(name):
    with open(os.path.join(FITS, name), encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- 1 契约与精确匹配
def test_contract(c):
    print("[1] 契约字段 + 真实标定")
    m = tm.get_model(31, 18)
    c.check("31/C3 可用", m["available"] is True, m["reason"])
    c.check("契约字段一个不少", all(k in m for k in CONTRACT),
            str(sorted(set(CONTRACT) - set(m))))
    c.check("31/C3 kind=linear", m["kind"] == "linear", m["kind"])
    c.check("31/C3 confidence 非空", bool(m["confidence"]) and m["confidence"] != "none",
            m["confidence"])
    c.check("31/C3 source 非空", bool(m["source"]), m["source"])
    c.check("31/C3 modelVersion 来自 fits", m["modelVersion"] == "stint-fit.v2",
            m["modelVersion"])
    c.check("31/C3 compoundName=C3", m["compoundName"] == "C3", m["compoundName"])
    c.check("31/C3 系数与拟合文件一致（b）",
            abs(m["b"] - (-0.12942181818181794)) < 1e-12, repr(m["b"]))
    c.check("31/C3 sampleLaps / ageRange 来自拟合",
            m["sampleLaps"] == 15 and m["ageRange"] == [1, 15],
            repr((m["sampleLaps"], m["ageRange"])))
    # 颜色不参与、也不出现在返回值里
    keys = " ".join(m.keys())
    c.check("返回值里没有颜色字段", "color" not in keys and "visual" not in keys
            and "颜色" not in keys, keys)
    c.check("(31,18) 与 (31,'C3') 等价", tm.get_model(31, "C3")["b"] == m["b"])


def test_no_cross_track(c):
    print("\n[2] 巴西不许拿到维加斯的参数")
    br = tm.get_model(16, 18)
    lv = tm.get_model(31, 18)
    br_file = _load_raw_fits("v2_16_20261212_214854.json")
    lv_file = _load_raw_fits("v2_31_race_20261212.json")
    br_pairs = [(e["linear"]["a"], e["linear"]["b"]) for e in br_file["fits"]
                if e.get("compoundId") == 18 and e.get("linear")]
    lv_pairs = [(e["linear"]["a"], e["linear"]["b"]) for e in lv_file["fits"]
                if e.get("compoundId") == 18 and e.get("linear")]
    c.check("巴西 C3 有标定（有就用，没有就必须 available=False）",
            (br["available"] is True) or (not br_pairs and br["reason"]),
            br["reason"])
    c.check("巴西 trackId=16", br["trackId"] == 16, repr(br["trackId"]))
    c.check("巴西参数来自巴西拟合文件",
            (br["a"], br["b"]) in br_pairs, repr((br["a"], br["b"])))
    c.check("巴西参数不等于维加斯的任何一组",
            (br["a"], br["b"]) not in lv_pairs, repr(lv_pairs))
    c.check("巴西 source 不是维加斯 raw",
            br["source"] != lv["source"] and not br["source"].startswith(
                lv["source"].split("+")[0]), repr((br["source"], lv["source"])))
    c.check("巴西有多份时取最新+最优，其余进 superseded",
            len(br["superseded"]) >= 1 and (br["a"], br["b"]) in br_pairs,
            str(br["superseded"])[:120])


def test_missing(c):
    print("\n[3] 没有标定 = 明确拒绝")
    m = tm.get_model(99, 18)
    c.check("99/C3 available=False", m["available"] is False)
    c.check("99/C3 kind=none", m["kind"] == "none", m["kind"])
    c.check("99/C3 reason 非空且说了缺什么", "stint_fit" in m["reason"], m["reason"])
    c.check("99/C3 trackId 仍如实回填", m["trackId"] == 99, repr(m["trackId"]))
    c.check("不可用时 predict_loss 返回 None（不是 0）", tm.predict_loss(m, 0, 10) is None)
    c.check("不可用时 degrade_per_lap 返回 None", tm.degrade_per_lap(m, 5) is None)
    c.check("不可用时 life_laps 返回 None", tm.life_laps(m) is None)
    # 真的"标定过但样本不足"的配方：chosen=none
    c.check("16/全雨胎（样本不足）available=False",
            tm.get_model(16, 8)["available"] is False, tm.get_model(16, 8)["reason"])


def test_visual_name(c):
    print("\n[4] 视觉名不许猜 C 号")
    m = tm.get_model(31, "软")
    c.check("(31,'软') available=False", m["available"] is False)
    c.check("(31,'软') compoundId=None", m["compoundId"] is None, repr(m["compoundId"]))
    c.check("(31,'软') reason 说明是视觉名", "C 号" in m["reason"], m["reason"])
    c.check("(31,'白') 同样拒绝", tm.get_model(31, "白")["available"] is False)
    c.check("tyre_labels 确实不认视觉名",
            all(tl.actual_id_of(x) is None for x in ("软", "中", "硬")))
    c.check("但 '半雨胎' 这类配方名可以（有赛道才看得到）",
            tm.get_model(16, "半雨胎")["compoundId"] == 7)


# ---------------------------------------------------------------- 2 数学
def _quad_model():
    return {"available": True, "kind": "quadratic", "a": None, "b": None,
            "alpha": 0.2, "beta": 0.01, "ageRange": [0, 30],
            "degradeComputedAt": None}


def test_predict(c):
    print("\n[5] predict_loss 与手算一致（±1e-9）")
    lin = {"available": True, "kind": "linear", "a": 99.5, "b": 0.3}
    got = tm.predict_loss(lin, 2, 7)
    c.check("线性 0.3×(7−2)=1.5", abs(got - 1.5) <= 1e-9, repr(got))
    c.check("线性不含基准 a（a 改了结果不变）",
            tm.predict_loss(dict(lin, a=1.0), 2, 7) == got)
    q = _quad_model()
    got = tm.predict_loss(q, 2, 12)      # 0.2*10 + 0.01*(144-4) = 3.4
    c.check("二次 0.2×10+0.01×(144−4)=3.4", abs(got - 3.4) <= 1e-9, repr(got))
    got = tm.predict_loss(q, 0, 25)      # 0.2*25 + 0.01*625 = 5+6.25 = 11.25
    c.check("二次 0→25 = 11.25", abs(got - 11.25) <= 1e-9, repr(got))

    print("\n[6] age_to < age_from 返回负值，不钳位")
    got = tm.predict_loss(lin, 10, 4)
    c.check("线性 10→4 = −1.8", abs(got - (-1.8)) <= 1e-9, repr(got))
    got = tm.predict_loss(q, 10, 5)      # 0.2*(-5) + 0.01*(25-100) = -1 - 0.75
    c.check("二次 10→5 = −1.75", abs(got - (-1.75)) <= 1e-9, repr(got))
    c.check("负值没有被钳到 0", got < 0)
    c.check("非法年龄返回 None", tm.predict_loss(lin, None, 5) is None)

    print("\n[7] degrade_per_lap 是瞬时斜率")
    c.check("线性任何 age 都是 b", tm.degrade_per_lap(dict(lin), 0) == 0.3
            and tm.degrade_per_lap(dict(lin), 30) == 0.3)
    vals = [tm.degrade_per_lap(_quad_model(), a) for a in range(0, 21)]
    c.check("β>0 时随胎龄单调递增", all(vals[i] < vals[i + 1] for i in range(len(vals) - 1)),
            repr(vals[:5]))
    c.check("二次 age=10 → 0.2+2×0.01×10=0.4",
            abs(vals[10] - 0.4) <= 1e-9, repr(vals[10]))
    neg = {"available": True, "kind": "quadratic", "alpha": 0.5, "beta": -0.01}
    c.check("β<0 时斜率转负、不被钳到 0",
            tm.degrade_per_lap(neg, 60) < 0, repr(tm.degrade_per_lap(neg, 60)))
    m = _quad_model()
    tm.degrade_per_lap(m, 12)
    c.check("算了掉速就记下 degradeComputedAt", m["degradeComputedAt"] == 12,
            repr(m["degradeComputedAt"]))


def test_life(c):
    print("\n[8] life_laps 不外推")
    m = tm.get_model(31, 18)              # 算出 23.7 圈，样本只到 15 圈
    c.check("31/C3 覆盖不足 → None", tm.life_laps(m) is None, repr(tm.life_laps(m)))
    c.check("并在 lifeReason 里说明", "不外推" in m["lifeReason"], m["lifeReason"])
    fake = {"available": True, "kind": "linear", "b": 0.1, "wearPctPerLap": 1.0,
            "ageRange": [0, 5]}        # 75 圈 vs 覆盖 5 圈 → 差太远
    c.check("合成模型（覆盖 5 圈、算 75 圈）→ None", tm.life_laps(fake) is None,
            fake.get("lifeReason"))
    ok = {"available": True, "kind": "linear", "b": 0.1, "wearPctPerLap": 5.0,
          "ageRange": [0, 20]}       # 15 圈 vs 覆盖 20 圈 → 不外推，可以给
    c.check("覆盖够时给 75/5=15 圈", abs((tm.life_laps(ok) or -1) - 15.0) <= 1e-9,
            repr(tm.life_laps(ok)))
    c.check("没有磨损参数 → None", tm.life_laps({"available": True, "kind": "linear",
                                                 "b": 0.1}) is None)
    c.check("磨损非正（不增）→ None",
            tm.life_laps({"available": True, "kind": "linear", "b": -0.1,
                          "wearPctPerLap": -0.29, "ageRange": [1, 6]}) is None)
    c.check("旧标定的实测寿命可以直接用",
            tm.life_laps(tm.get_model(31, 17)) == 19.0,
            repr(tm.life_laps(tm.get_model(31, 17))))


# ---------------------------------------------------------------- 3 旧标定与缓存
def test_legacy(c):
    print("\n[9] stints.json 只能给 trackId=31")
    m = tm.get_model(31, 17)              # fits 里没有 C4，只有旧标定有
    c.check("31/C4 退到旧标定", m["available"] is True, m["reason"])
    c.check("31/C4 legacy=True", m["legacy"] is True)
    c.check("旧标定理由写清楚", "stints.json" in m["reason"], m["reason"])
    c.check("旧标定置信度不吹高", m["confidence"] == "low", m["confidence"])
    tmp_root = tempfile.mkdtemp(prefix="tm_legacy_")
    try:
        fits = os.path.join(tmp_root, "fits")
        os.makedirs(fits)
        shutil.copy(os.path.join(ROOT, "stints.json"),
                    os.path.join(tmp_root, "stints.json"))
        # 空 fits + 有 stints.json：31 的 C4 还能兜底，16 的一律不许借
        c.check("空 fits 下 31/C4 仍可从旧标定兜底",
                tm.get_model(31, 17, fits_dir=fits)["legacy"] is True)
        m16 = tm.get_model(16, 17, fits_dir=fits)
        c.check("16/C4 不许用 31 的旧标定", m16["available"] is False, m16["reason"])
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def test_cache(c):
    print("\n[10] 高频调用的进程级缓存")
    tm.get_model(31, 18)                  # 预热（第一次要读盘）
    t0 = time.time()
    for _ in range(1000):
        tm.get_model(31, 18)
    dt = time.time() - t0
    c.check("连调 1000 次 < 2 s（实际 %.3f s）" % dt, dt < 2.0, "%.3f s" % dt)
    c.check("缓存没有把返回值变成同一个对象（下游改了也不污染）",
            tm.get_model(31, 18) is not tm.get_model(31, 18))
    a = tm.get_model(31, 18)
    tm.degrade_per_lap(a, 9)
    b = tm.get_model(31, 18)
    c.check("degradeComputedAt 不会串到别次调用",
            a["degradeComputedAt"] == 9 and b["degradeComputedAt"] is None,
            repr((a["degradeComputedAt"], b["degradeComputedAt"])))


def test_misc(c):
    print("\n[11] 条件 / 列表 / 模型版本")
    m = tm.get_model(31, 18, conditions={"trackTempC": 15})
    c.check("带条件仍能给模型，且说明条件没参与筛选",
            m["available"] is True and m["conditionsNote"], m["conditionsNote"])
    c.check("conditions 被原样带回来", m["conditions"] == {"trackTempC": 15},
            repr(m["conditions"]))
    rows = tm.list_models()
    c.check("list_models 覆盖两个赛道", {r["trackId"] for r in rows} >= {16, 31},
            repr(sorted({r["trackId"] for r in rows})))
    c.check("list_models 有 kind/availability",
            all(("kind" in r and "available" in r) for r in rows))
    rows16 = tm.list_models(16)
    c.check("list_models(16) 只给巴西", rows16 and all(r["trackId"] == 16 for r in rows16),
            repr([r["trackId"] for r in rows16]))
    c.check("list_models 里没有颜色字段",
            not any("color" in k or "visual" in k for r in rows for k in r))


def main():
    c = Checker()
    print("=" * 66)
    print("  轮胎模型接口（tyre_model）")
    print("=" * 66)
    test_contract(c)
    test_no_cross_track(c)
    test_missing(c)
    test_visual_name(c)
    test_predict(c)
    test_life(c)
    test_legacy(c)
    test_cache(c)
    test_misc(c)
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
