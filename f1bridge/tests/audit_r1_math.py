# -*- coding: utf-8 -*-
"""R1 审计 · 数学侧反例套件（高 R² 陷阱 / β<0 / 油量重复扣减 / 留出泄漏）。

约定同 audit_r1_data.py：只 import 生产实现，不改；✓/✗/⊘ + 退出码。

用法
    cd f1bridge && python tests\\audit_r1_math.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TREE = ROOT
if "--tree" in sys.argv:
    TREE = os.path.abspath(sys.argv[sys.argv.index("--tree") + 1])
sys.path.insert(0, TREE)

import stint_fit  # noqa: E402

OK, BAD, SKIP = "✓", "✗", "⊘"
_n = {"ok": 0, "bad": 0, "skip": 0}


def check(name, cond, detail=""):
    if cond:
        _n["ok"] += 1
        print("  %s %s" % (OK, name))
    else:
        _n["bad"] += 1
        print("  %s %s  %s" % (BAD, name, detail))
    return bool(cond)


def skip(name, why):
    _n["skip"] += 1
    print("  %s %s  （跳过：%s）" % (SKIP, name, why))


def lap(n, ms, age, compound=18, fuel=None, wear=None):
    return {"session": 1, "lap": n, "trackId": 16, "lapTimeMs": ms, "ms": ms,
            "compoundId": compound, "compound": compound,
            "visualId": compound, "tyreAgeLaps": age, "age": age,
            "fuelKg": fuel, "fuel": fuel, "pitStatus": "在赛道", "pit": False,
            "invalid": False, "wearRear": wear}


def fit(laps, min_laps=3):
    fn = getattr(stint_fit, "analyse", None)
    if fn is None:
        return None
    res = fn(laps, min_laps=min_laps)
    return res[0] if isinstance(res, tuple) else res


def first(res):
    if isinstance(res, tuple):
        res = res[0]
    for r in res or []:
        if isinstance(r, dict) and (r.get("degr_s_per_lap") is not None
                                    or r.get("linear")):
            return r
    return None


# ---------------------------------------------------------------- 9
def case_r2_trap():
    print("\n[9] 高 R² 陷阱：3 点近乎共线、残差极小 → 不得报高置信度")
    laps = [lap(2, 96000, 0, wear=3.0), lap(3, 96401, 1, wear=9.0),
            lap(4, 96800, 2, wear=15.0)]
    res = fit(laps)
    if res is None:
        skip("高 R² 陷阱", "没有拟合入口")
        return
    r = first(res)
    if not r:
        check("3 点直接不出参数（最稳）", True, "")
        return
    if r.get("insufficient"):
        check("3 点被标为“样本不足”、不出数", True, "")
        return
    r2 = r.get("degr_r2") if r.get("degr_r2") is not None else r.get("r2All")
    n = r.get("nLaps") or r.get("laps") or 0
    check("3 点不出参数，或至少不报高 R²（实得 R²=%s，%d 圈）" % (r2, n),
          not (r2 is not None and r2 >= 0.99 and n <= 3),
          "R²≈1 但只有 3 个点 = 伪精确")


# ---------------------------------------------------------------- 10
def case_negative_slope():
    print("\n[10] 参数为负（β<0）→ 必须标异常（胎越跑越快是数据/模型有问题）")
    laps = [lap(i + 2, 96000 - 300 * i, i, wear=3.0 + 6.0 * i) for i in range(6)]
    res = fit(laps)
    if res is None:
        skip("β<0 必须标异常", "没有拟合入口")
        return
    r = first(res)
    if not r:
        check("β<0 时不出参数（可接受）", True, "")
        return
    b = r.get("degr_s_per_lap")
    if b is None and isinstance(r.get("linear"), dict):
        b = r["linear"].get("b")
    note = str(r.get("note") or r.get("flags") or r.get("chosenReason") or "")
    if r.get("anomaly"):
        note += " anomaly"
    check("β<0 时标注异常（实得 β=%s，标注=%r）" % (b, note[:40]),
          b is not None and b < 0 and any(k in note for k in ("异常", "负", "anomal",
                                                              "warning", "cliff")),
          "负退化会被当成“胎越跑越快”直接播报")


# ---------------------------------------------------------------- 11
def case_fuel_double_deduct():
    print("\n[11] 油量修正不得重复扣减：k_fuel 0.03→0.06 必须线性放大")
    laps = [lap(i + 2, 96000 + 400 * i, i, fuel=50.0 - 1.9 * i,
                wear=3.0 + 6.0 * i) for i in range(6)]
    attr = ("FUEL_S_PER_KG" if hasattr(stint_fit, "FUEL_S_PER_KG")
            else "K_FUEL_SPER_KG" if hasattr(stint_fit, "K_FUEL_SPER_KG") else None)
    if attr is None:
        skip("油量修正线性性", "模块里没有油量系数常量，无法做敏感性测试")
        return
    old = getattr(stint_fit, attr)
    got = {}
    try:
        for k in (0.0, 0.03, 0.06):
            setattr(stint_fit, attr, k)
            r = first(fit(laps))
            got[k] = None if not r else r.get("degr_s_per_lap")
    finally:
        setattr(stint_fit, attr, old)
    if any(v is None for v in got.values()):
        check("三种 k 都能出斜率", False, str(got))
        return
    d1 = got[0.03] - got[0.0]
    d2 = got[0.06] - got[0.0]
    check("修正量与 k 成正比：Δ(0.06)=%.4f 应为 2×Δ(0.03)=%.4f"
          % (d2, d1), abs(d2 - 2 * d1) < 2e-3,
          "比例实测 %.2f（2 才对；4 说明把 k 平方了）" % (d2 / d1 if d1 else 0))


# ---------------------------------------------------------------- 12
def case_holdout():
    print("\n[12] 留出数据泄漏：留出集不得参与拟合，且必须报留出误差")
    src = open(os.path.join(TREE, "stint_fit.py"), encoding="utf-8").read()
    has_api = hasattr(stint_fit, "fit_stints")
    try:
        laps = [lap(i + 2, 96000 + 400 * i + (60 if i % 2 else 0), i,
                    fuel=50.0 - 1.9 * i, wear=3.0 + 6.0 * i) for i in range(10)]
        res = (stint_fit.fit_stints(laps) if has_api
               else fit(laps, min_laps=8))
    except Exception as e:                      # noqa: BLE001
        check("留出评估入口可调用", False, "%s: %s" % (type(e).__name__, e))
        return
    r = first(res) if not isinstance(res, tuple) else first(res[0])
    if not r:
        check("有留出误差可报", False, "没有参数，也就没有留出误差")
        return
    hold = None
    lin = r.get("linear") if isinstance(r.get("linear"), dict) else {}
    for k in ("holdoutMAE", "holdout_rmse", "holdout", "test_rmse", "cv_rmse"):
        if k in r and r[k] is not None:
            hold = r[k]
            break
        if k in lin and lin[k] is not None:
            hold = lin[k]
            break
    check("输出里有留出误差字段（实得 %r）" % (hold,), hold is not None,
          "只有训练集 R² 不能证明泛化")
    check("代码里存在留出/交叉验证机制",
          any(w in src.lower() for w in ("holdout", "留出", "train_test",
                                         "cross_val")),
          "stint_fit.py 全文没有留出概念 → 所有参数都在全量上算")


def main():
    print("=" * 70)
    print("  R1 审计 · 数学侧反例套件")
    print("=" * 70)
    case_r2_trap()
    case_negative_slope()
    case_fuel_double_deduct()
    case_holdout()
    print("\n结果：%d 通过，%d 失败，%d 跳过" % (_n["ok"], _n["bad"], _n["skip"]))
    return 0 if _n["bad"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
