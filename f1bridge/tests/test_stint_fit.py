# -*- coding: utf-8 -*-
"""stint_fit v2 的合成数据测试（没装 pytest，直接跑，退出码表达结果）。

    cd f1bridge
    python tests\\test_stint_fit.py

每条用例都对应一个已知反例 + 明确的期望行为。数据全部合成：
圈速按 t_corr(age) = a0 + α·age + β·age² 生成，再按"轻油更快"叠上油量效应
（t_obs = t_corr − k·(fuel_ref − fuel)），所以修不修油、修几次都能反推出来。
"""
import inspect
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import stint_fit as sf            # noqa: E402

K = sf.K_FUEL_SPER_KG


def synth(n, a0=96.5, alpha=0.05, beta=0.0, age0=0, fuel=True,
          fuel_ref=50.0, burn=1.9, noise=0.0, cid=18, session=1, seed=7):
    """生成契约 §7 形状的圈记录（n 圈，胎龄连续）。"""
    rnd = random.Random(seed)
    out = []
    for i in range(n):
        age = age0 + i
        t = a0 + alpha * age + beta * age * age
        f = (fuel_ref - burn * (i + 1)) if fuel else None
        obs = t if f is None else t - K * (fuel_ref - f)
        obs += rnd.gauss(0.0, noise) if noise else 0.0
        out.append({
            "session": session, "sessionUID": 100 + session, "lap": i + 1,
            "lapTimeMs": int(round(obs * 1000)),
            "compoundId": cid, "compoundName": sf.COMPOUND_NAME.get(cid),
            "visualId": 18, "visualColor": None,
            "tyreAgeLaps": age, "fuelKg": f, "pitStatus": "在赛道",
            "invalid": False,
            "wearRL": 2.0 + 6.0 * age, "wearRR": 2.0 + 6.0 * age,
            "wearFL": 1.0 + 4.0 * age, "wearFR": 1.0 + 4.0 * age,
            "trackId": 31,
        })
    return out


def one(laps, **kw):
    res, drop = sf.analyse(laps, **kw)
    return res, drop


# ---------------------------------------------------------------- 用例
def t01_quadratic_recovery():
    """α=0.05、β=0.01 的合成数据 → 二次拟合能还原（±10%），且选中二次。"""
    res, _ = one(synth(12, alpha=0.05, beta=0.01))
    assert len(res) == 1, "应只有一段，实际 %d" % len(res)
    q = res[0]["quadratic"]
    assert q is not None, "二次候选缺失"
    for name, want in (("alpha", 0.05), ("beta", 0.01)):
        got = q[name]
        assert abs(got - want) <= 0.10 * abs(want), \
            "%s 偏差过大：%.5f vs %.5f" % (name, got, want)
    assert res[0]["chosen"] == "quadratic", res[0]["chosenReason"]


def t02_linear_stays_linear():
    """纯线性数据（β=0）→ 二次 β 接近 0，选择逻辑倾向线性。"""
    res, _ = one(synth(12, alpha=0.08, noise=0.01))
    q = res[0]["quadratic"]
    assert abs(q["beta"]) < 0.002, "β 应接近 0，实际 %.5f" % q["beta"]
    assert res[0]["chosen"] == "linear", res[0]["chosenReason"]


def t03_no_fuel():
    """缺 fuel（全 None）→ 只做时间拟合，不假装扣过油；fuelRefKg=None。"""
    res, _ = one(synth(10, alpha=0.08, fuel=False))
    e = res[0]
    assert e["fuelRefKg"] is None, "fuelRefKg 应为 None，实际 %r" % e["fuelRefKg"]
    assert e["fuelMode"] == "none" and e["fuelCorrected"] is False, e["fuelMode"]
    assert e["linear"] is not None, "没有油量也应当出线性参数"
    assert e["confidence"] != "high", "无油量不许给 high：%s" % e["confidence"]


def t04_age_rollback():
    """胎龄回退（…5,6,5…）→ 该段必须断开，不能拼成一段。"""
    laps = synth(7, alpha=0.05)              # ages 0..6
    laps += synth(7, alpha=0.05, age0=5)     # ages 5..11（回退一圈）
    for i, l in enumerate(laps):
        l["lap"] = i + 1
    res, drop = one(laps)
    assert len(res) == 2, "应断成 2 段，实际 %d（%s）" % (
        len(res), [r["ageRange"] for r in res])
    assert res[0]["ageRange"] == [0, 6], res[0]["ageRange"]
    assert drop["ageGap"] == 1, drop


def t05_pit_lap():
    """进站圈在中间 → 被剔除，且段被断开。"""
    laps = synth(16, alpha=0.06)
    laps[7]["pitStatus"] = "进站中"
    res, drop = one(laps)
    assert drop["pit"] == 1, drop
    assert len(res) == 2, "进站圈必须断段，实际 %d 段" % len(res)
    assert res[0]["ageRange"] == [0, 6], res[0]["ageRange"]
    assert res[1]["ageRange"][0] == 8, res[1]["ageRange"]


def t06_flashback_duplicate():
    """同圈重复（Flashback 重录）→ 只留最后一版。"""
    laps = synth(10, alpha=0.06)
    dup = dict(laps[4])                      # 第 5 圈被重录了一版
    dup["lapTimeMs"] = 99000
    laps.append(dup)
    res, drop = one(laps)
    assert drop["dup"] == 1, drop
    assert len(res) == 1 and res[0]["nLaps"] == 10, res[0]["nLaps"]
    assert res[0]["lap_ms_range"][1] == 99000, "留下的不是最后一版：%s" % res[0]["lap_ms_range"]


def t07_cross_compound():
    """跨 compound 拼接（C3 后接 C5，胎龄连续）→ 必须分段。"""
    laps = synth(6, alpha=0.06, cid=18)
    laps += synth(6, alpha=0.06, cid=16, age0=6)
    for i, l in enumerate(laps):
        l["lap"] = i + 1
    res, _ = one(laps)
    assert len(res) == 2, "回退：不同配方拼成了一段（%d 段）" % len(res)
    assert {r["compoundId"] for r in res} == {16, 18}, [r["compoundId"] for r in res]


def t08_three_laps():
    """样本只有 3 圈 → insufficient，不出参数，并说清缺多少。"""
    res, _ = one(synth(3, alpha=0.05))
    assert len(res) == 1, len(res)
    e = res[0]
    assert e["insufficient"] is True, "3 圈必须判样本不足"
    assert e["chosen"] == "none" and e["degr_s_per_lap"] is None, e["degr_s_per_lap"]
    assert e["confidence"] == "none", e["confidence"]
    assert e["shortfall"]["laps"] == 3, e["shortfall"]
    assert e["shortfall"]["ageSpan"] == 2, e["shortfall"]


def t09_high_r2_trap():
    """高 R² 陷阱：训练集几乎完美共线，但留出圈偏 0.2–0.6 s → 不许报 high。"""
    laps = synth(8, alpha=0.40)
    laps[6]["lapTimeMs"] -= 200
    laps[7]["lapTimeMs"] -= 600
    res, _ = one(laps)
    e = res[0]
    assert e["linear"]["r2Train"] > 0.99, "构造失败：训练 R² 应很高（%.4f）" % \
        e["linear"]["r2Train"]
    assert e["linear"]["holdoutMAE"] > 0.15, e["linear"]["holdoutMAE"]
    assert e["confidence"] != "high", "R²=0.999 就报 high，这正是要防的"


def t10_negative_beta():
    """β<0（越跑越快）→ 标异常，不许当好消息报，也不许选二次。"""
    res, _ = one(synth(12, alpha=0.30, beta=-0.02))
    e = res[0]
    assert e["quadratic"]["beta"] < 0, e["quadratic"]["beta"]
    assert e["quadratic"]["betaNegative"] is True
    assert e["anomaly"] is True, "β<0 必须标异常"
    assert e["chosen"] != "quadratic", "β<0 不许当候选选中"
    assert e["confidence"] != "high", e["confidence"]


def t11_fuel_corrected_once():
    """油量只扣一次：扣对的斜率 = α；漏扣 = α−k·burn；扣两次 = α+k·burn。"""
    alpha, burn = 0.06, 1.9
    with_fuel, _ = one(synth(12, alpha=alpha, fuel=True, burn=burn))
    blind = synth(12, alpha=alpha, fuel=True, burn=burn)   # 现象里带着燃油效应
    for l in blind:                                        # 但油量数据被抹掉
        l["fuelKg"] = None
    no_fuel, _ = one(blind)
    b1 = with_fuel[0]["linear"]["b"]
    b0 = no_fuel[0]["linear"]["b"]
    assert abs(b1 - alpha) < 0.005, "扣油后斜率应该是 α=%.3f，实际 %.4f" % (alpha, b1)
    assert abs(b0 - (alpha - K * burn)) < 0.005, \
        "不扣油时应为 α−k·burn=%.4f，实际 %.4f" % (alpha - K * burn, b0)
    assert abs(b1 - (alpha + K * burn)) > 0.05, "看起来扣了两次油"


def t12_adapter_contract():
    """适配层契约：lapdata.load_laps 的签名与返回字段必须能被直接吃下。

    2026-12-12 集成：`load_laps` 多了一个 `snapshot=` 参数（raw 走圈尾快照扫描，
    见 `lapdata._scan_raw_snapshot`），所以桩要跟着收下这个 kwarg。
    """
    def load_laps(db_path=None, raw=None, track_id=None, snapshot=False):
        return synth(8, alpha=0.05)

    params = list(inspect.signature(load_laps).parameters)
    assert params == ["db_path", "raw", "track_id", "snapshot"], params
    old = sf.load_laps
    try:
        sf.load_laps = load_laps
        got = sf.read_laps(db_path="whatever.db", track_id=31)
        assert len(got) == 8, len(got)
        for key in ("lapTimeMs", "tyreAgeLaps", "fuelKg", "compoundId",
                    "pitStatus", "invalid"):
            assert key in got[0], "缺契约字段 %s" % key
        res, _ = sf.analyse(got)
        assert len(res) == 1 and res[0]["linear"] is not None
    finally:
        sf.load_laps = old


def t13_outlier_uses_median():
    """一个被挡 15 s 的圈：中位数判据只剔它自己，不连累旁边的正常圈。"""
    laps = synth(10, alpha=0.05)
    laps[5]["lapTimeMs"] += 15000
    res, drop = one(laps)
    assert drop["outlier"] == 1, drop
    assert res[0]["nLaps"] == 9, res[0]["nLaps"]


TESTS = [t01_quadratic_recovery, t02_linear_stays_linear, t03_no_fuel,
         t04_age_rollback, t05_pit_lap, t06_flashback_duplicate,
         t07_cross_compound, t08_three_laps, t09_high_r2_trap,
         t10_negative_beta, t11_fuel_corrected_once, t12_adapter_contract,
         t13_outlier_uses_median]


def main():
    ok = bad = 0
    for fn in TESTS:
        title = (fn.__doc__ or fn.__name__).strip().splitlines()[0]
        try:
            fn()
        except AssertionError as exc:
            bad += 1
            print("  ✗ %-28s %s" % (fn.__name__, exc))
        except Exception as exc:                     # noqa: BLE001
            bad += 1
            print("  ✗ %-28s 异常 %s: %s" % (fn.__name__, type(exc).__name__, exc))
        else:
            ok += 1
            print("  ✓ %-28s %s" % (fn.__name__, title))
    print("\n结果：%d 通过，%d 失败" % (ok, bad))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
