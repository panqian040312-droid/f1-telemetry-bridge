# -*- coding: utf-8 -*-
"""racestrategy（第二轮：确定性策略数学）的边界用例。

没装 pytest，直接跑，退出码表达结果：

    cd f1bridge
    python tests\\test_racestrategy.py

每条用例对应任务书/审计里的一个已知反例。数据来源分两类：
  · **真实拟合**：直接读 `fits/v2_31_race_20261212.json`（拉斯维加斯正赛），
    换算成 tyre_model 契约 dict 后注入 `plan_race(models=...)` —— 全程不碰 IO、
    A 的 `tyre_model.py` 落不落地都能跑；
  · **合成模型**：只为把"过 cliff 加倍""寿命够长"这些分支逼出来。

🔴 2026-12-13（第三轮审计后）契约变更，两条都要记住：
  1. **实测斜率为负的配方不再进枚举**。负斜率不是"胎越跑越快"，是油量/赛道演化没扣净；
     把它钳成 0 会让优化器把几十圈塞给"免费"的那套胎（审计实测：推荐 C5 4 圈 + C3 21 圈）。
     现在这类配方直接判"不可用"，要出策略必须给 `assume_deg_s_per_lap`（float 只给起跑胎，
     dict 可按配方给），或重新标定。
  2. 维加斯正赛两套胎实测都是负斜率 → **默认路径现在会 available=False**。这不是回归，
     是修掉了"用不可信数据报确定结论"。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import racestrategy as rs      # noqa: E402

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


def info(text):
    print("      · " + text)


# ---------------------------------------------------------------- 数据构造
VEGAS_FITS = os.path.join(ROOT, "fits", "v2_31_race_20261212.json")


def vegas_models():
    """拉斯维加斯正赛拟合 → 契约 dict（不依赖 tyre_model.py 是否已落地）。"""
    with open(VEGAS_FITS, encoding="utf-8") as f:
        blob = json.load(f)
    out = {}
    for fit in blob.get("fits") or []:
        lin = fit.get("linear") or {}
        quad = fit.get("quadratic") or {}
        cliff = fit.get("cliff") or {}
        out[fit["compoundName"]] = {
            "available": not fit.get("insufficient"),
            "reason": "" if not fit.get("insufficient") else "样本不足",
            "kind": fit.get("chosen") or "none",
            "a": lin.get("a"), "b": lin.get("b"),
            "alpha": quad.get("alpha"), "beta": quad.get("beta"),
            "confidence": fit.get("confidence"),
            "sampleLaps": fit.get("nLaps"),
            "ageRange": list(fit.get("ageRange") or []),
            "modelVersion": fit.get("modelVersion"),
            "source": fit.get("source"), "commit": fit.get("commit"),
            "legacy": False,
            # 桩口径的寿命输入（真接口自己从拟合里取，测试只用它能识别的键）
            "wearPctPerLap": cliff.get("wearPctPerLap"),
        }
    return out


def lin(b, *, a=96.0, age_range=(1, 60), wear=None, name="C5", version="test"):
    """一条线性模型（b = 瞬时掉速 s/圈，不钳位）。"""
    return {"available": True, "reason": "", "kind": "linear", "a": a, "b": b,
            "alpha": b, "beta": 0.0, "confidence": "test", "sampleLaps": 12,
            "ageRange": list(age_range), "modelVersion": version,
            "source": "synthetic", "commit": None, "legacy": False,
            "wearPctPerLap": wear, "compound": name}


def quad(alpha, beta, *, a=96.0, age_range=(1, 60), name="C3"):
    return {"available": True, "reason": "", "kind": "quadratic", "a": a, "b": None,
            "alpha": alpha, "beta": beta, "confidence": "test", "sampleLaps": 12,
            "ageRange": list(age_range), "modelVersion": "test",
            "source": "synthetic", "commit": None, "legacy": False,
            "wearPctPerLap": None, "compound": name}


def naive(mods):
    return dict(mods)


# ---------------------------------------------------------------- 用例
IMPOSSIBLE = "C5"   # 负斜率，见文件头


def assumed_map():
    """维加斯真实拟合 + 按旧标定补正斜率（0.45 / 0.05），用于能出方案的分支。"""
    m = vegas_models()
    m["C5"] = dict(m["C5"], b=0.45, _assumed=True)
    m["C3"] = dict(m["C3"], b=0.05, _assumed=True)
    return m


def t00_negative_is_refused():
    """实测负斜率且没给假设 → 必须拒绝出结果（旧版会给一份看起来确定的方案）。"""
    plan = rs.plan_race(25, "C5", 31, models=vegas_models())
    check("负斜率 → available=False", plan["available"] is False, plan["reason"])
    check("原因里说清是负斜率、不是「胎越跑越快」",
          "负" in plan["reason"] and "assume" in plan["reason"], plan["reason"])
    check("不给任何候选", plan["candidates"] == [], plan["candidates"])


def t01_vegas_25_laps():
    """25 圈、C5 起跑、维加斯真实拟合（补正斜率后）→ 一停/两停都有，圈数严格相等。"""
    plan = rs.plan_race(25, "C5", 31, models=assumed_map())
    check("available=True", plan["available"], plan["reason"])
    if not plan["available"]:
        return
    stops = {c["stops"] for c in plan["candidates"] if c["feasible"]}
    check("有一停候选", 1 in stops, sorted(stops))
    check("有两停候选", 2 in stops, sorted(stops))
    check("best 存在且可行", plan["best"] and plan["best"]["feasible"], plan["best"])
    for c in plan["candidates"]:
        if not c["feasible"]:
            continue
        total = sum(s["laps"] for s in c["stints"])
        check("%d 停：Σ圈数 == 25" % c["stops"], total == 25, total)
        check("%d 停：pitLaps 与 stints 自洽" % c["stops"],
              c["pitLaps"] == [sum(s["laps"] for s in c["stints"][:i + 1])
                               for i in range(len(c["stints"]) - 1)], c["pitLaps"])
        check("%d 停：每段 ≥ min_stint=4" % c["stops"],
              all(s["laps"] >= 4 for s in c["stints"]),
              [(s["compound"], s["laps"]) for s in c["stints"]])
    info("候选（按总成本）：%s"
         % [(c["stops"], c["pitLaps"], round(c["totalCostS"], 2))
            for c in plan["candidates"] if c["feasible"]])
    info("best=%d 停 %s｜window=%s｜marginalPitFrom=%s"
         % (plan["best"]["stops"], plan["best"]["pitLaps"], plan["window"],
            plan["marginalPitFrom"]))
    check("window 是 [lo,hi] 且 lo<=hi",
          plan["window"] and len(plan["window"]) == 2
          and plan["window"][0] <= plan["window"][1], plan["window"])


def t02_three_stops():
    """max_stops=3 → 必须有 3 停候选（4 段、相邻配方不同、每段 ≥ 4 圈）。"""
    plan = rs.plan_race(25, "C5", 31, models=assumed_map(), max_stops=3)
    three = [c for c in plan["candidates"] if c["stops"] == 3]
    check("有 3 停候选", bool(three), [c["stops"] for c in plan["candidates"]])
    if three and three[0]["feasible"]:
        st = three[0]["stints"]
        check("3 停 = 4 段", len(st) == 4, st)
        check("3 停：相邻两段不同配方",
              all(st[i]["compound"] != st[i + 1]["compound"] for i in range(len(st) - 1)),
              [(s["compound"], s["laps"]) for s in st])
        check("3 停：pitLaps 两个以上且递增",
              len(three[0]["pitLaps"]) == 3
              and three[0]["pitLaps"] == sorted(three[0]["pitLaps"]), three[0]["pitLaps"])
        check("3 停：pitCostS == 3 × pitLossS",
              abs(three[0]["pitCostS"] - 3 * plan["pitLossS"]) < 1e-9,
              three[0]["pitCostS"])
    plan2 = rs.plan_race(25, "C5", 31, models=assumed_map(), max_stops=2)
    check("max_stops=2 时没有 3 停候选",
          all(c["stops"] <= 2 for c in plan2["candidates"]),
          [c["stops"] for c in plan2["candidates"]])


def t03_pit_loss_sensitivity():
    """pit_loss 22 → 30：停站次数不减、总成本上升、pitCostS 增量 == 次数 × 8。"""
    mods = assumed_map()
    low = rs.plan_race(25, "C5", 31, models=mods, pit_loss_s=22.0)
    high = rs.plan_race(25, "C5", 31, models=mods, pit_loss_s=30.0)
    check("两次都可用", low["available"] and high["available"])
    check("最佳停站次数不减", high["best"]["stops"] >= low["best"]["stops"],
          (low["best"]["stops"], high["best"]["stops"]))
    check("总成本上升", high["best"]["totalCostS"] > low["best"]["totalCostS"],
          (low["best"]["totalCostS"], high["best"]["totalCostS"]))
    lo_by = {c["stops"]: c for c in low["candidates"] if c["feasible"]}
    hi_by = {c["stops"]: c for c in high["candidates"] if c["feasible"]}
    for k in sorted(set(lo_by) & set(hi_by)):
        delta = hi_by[k]["pitCostS"] - lo_by[k]["pitCostS"]
        check("%d 停：pitCostS 增量 == %d×8" % (k, k),
              abs(delta - k * 8.0) < 1e-9, delta)
    check("pitLossS 如实回显", high["pitLossS"] == 30.0, high["pitLossS"])


def t04_uncalibrated_track():
    """没有标定的赛道 → available=False，一条候选都不给（不许套维加斯）。"""
    for label, kw in (("空模型表", {"models": {}}),
                      ("track 99 默认路径", {"track_id": 99})):
        plan = rs.plan_race(25, "C5", kw.get("track_id", 31),
                            models=kw.get("models"))
        check("%s：available=False" % label, plan["available"] is False, plan["reason"])
        check("%s：candidates 为空" % label, plan["candidates"] == [], plan["candidates"])
        check("%s：best/window 为 None" % label,
              plan["best"] is None and plan["window"] is None)
        info("%s → %s" % (label, plan["reason"]))


def t05_negative_degradation():
    """b=−0.13（维加斯硬胎实测）→ 拒绝出结果；给了假设后才允许规划。"""
    mods = {"C5": lin(-0.13, age_range=(1, 15), wear=0.5, name="C5"),
            "C3": lin(-0.129, age_range=(1, 15), wear=3.16, name="C3")}
    plan = rs.plan_race(25, "C5", 31, models=mods)
    check("负斜率全部配方 → available=False", plan["available"] is False, plan["reason"])
    check("没有候选（不许拿负退化当免费圈速）", plan["candidates"] == [],
          plan["candidates"])
    info("拒绝理由：%s" % plan["reason"])

    # 给起跑胎假设 0.45：仍只剩起跑胎可用（C3 是负的，照旧拒绝）
    plan2 = rs.plan_race(25, "C5", 31, models=mods, assume_deg_s_per_lap=0.45)
    check("只给起跑胎假设 → 可用，但 C3 仍被排除",
          plan2["available"] and all(s["compound"] == "C5"
                                     for c in plan2["candidates"] if c["feasible"]
                                     for s in c["stints"]), plan2.get("notes"))
    check("degCostS 全为非负",
          all((c["degCostS"] or 0) >= 0 for c in plan2["candidates"] if c["feasible"]))


def t06_insufficient_samples():
    """样本不足 / kind="none" → available=False，不出数。"""
    short = {"available": False, "reason": "样本 3 圈 < 8，不出数", "kind": "none",
             "modelVersion": "stint-fit.v2", "ageRange": [1, 3]}
    plan = rs.plan_race(25, "C5", 31, models={"C5": short, "C3": lin(0.05)})
    check("样本不足 → available=False", plan["available"] is False, plan["reason"])
    check("样本不足 → 无候选", plan["candidates"] == [])
    none_kind = lin(0.05)
    none_kind.update({"kind": "none", "reason": None})
    plan = rs.plan_race(25, "C5", 31, models={"C5": none_kind})
    check("kind=none → available=False", plan["available"] is False, plan["reason"])


def t07_illegal_compound():
    """非法配方名（视觉名"软"）→ available=False（推不出物理配方）。"""
    for bad in ("软", "黄胎", "", None, "C9"):
        plan = rs.plan_race(25, bad, 31, models=assumed_map())
        check("%r → available=False" % (bad,), plan["available"] is False, plan["reason"])
        check("%r → 无候选" % (bad,), plan["candidates"] == [])
    info("理由示例：%s" % rs.plan_race(25, "软", 31, models=assumed_map())["reason"])


def t08_short_race():
    """极短赛程（5 圈、min_stint=4）→ 不崩、候选为空、原因写清楚。"""
    plan = rs.plan_race(5, "C5", 31, models=assumed_map(), min_stint=4)
    check("没有抛异常、结构完整",
          isinstance(plan, dict) and "candidates" in plan and "notes" in plan)
    check("候选为空", plan["candidates"] == [], plan["candidates"])
    check("available=False 且 reason 说明原因",
          plan["available"] is False and len(plan["reason"]) > 10, plan["reason"])
    check("notes 提到段数不够",
          any("圈" in n and ("赛程" in n or "段" in n) for n in plan["notes"]),
          plan["notes"])
    info("reason：%s" % plan["reason"])
    # 同一赛程把 min_stint 降到 2 就该有方案（证明不是赛程本身有问题）
    ok = rs.plan_race(5, "C5", 31, models=assumed_map(), min_stint=2)
    check("min_stint=2 时 5 圈有方案（说明拒绝是 min_stint 造成的）",
          ok["available"], ok["reason"])


def t09_discrete_vs_integral():
    """逐圈离散求和 vs 积分：同一条掉速曲线上差多少。

    2026-12-12 集成修正：单圈计费从"瞬时斜率 b"改成"到这一圈为止的累计损失
    b·age"。所以正确口径是 Σ_{k=1..L} b·k = b·L(L+1)/2，不是 b·L。
    （上一版把斜率当每圈秒数相加，25 圈的成本被少算约 L/2 倍，会推荐过早进站。）
    """
    modest = lin(0.45, age_range=(1, 60), wear=6.0)
    laps = 20
    disc = rs.stint_cost(modest, laps)
    # 旧公式：把"每圈掉速"再积一次分 → b·L²/2
    old = modest["b"] * laps * laps / 2.0
    per = sum(rs.stint_breakdown(modest, laps)["perLap"])
    check("离散求和 == 逐圈 Σ（同一条曲线）", abs(disc - per) < 1e-9, (disc, per))
    check("离散求和 == b·L(L+1)/2 = %.3f" % (modest["b"] * laps * (laps + 1) / 2.0),
          abs(disc - modest["b"] * laps * (laps + 1) / 2.0) < 1e-9, disc)
    info("20 圈 C5 0.45 s/圈：逐圈离散 %.2f s｜旧公式 b·L²/2 %.2f s｜差 %.2f s"
         % (disc, old, disc - old))
    # 离散与"理想积分 b·L²/2"的差正好是梯形那一块 b·L/2
    check("离散 − 积分 == b·L/2（梯形修正项）",
          abs((disc - old) - modest["b"] * laps / 2.0) < 1e-9, (disc - old))
    # 二次模型：离散 Σ 与连续积分（同一条 θ 曲线）的差应当远小于 1 s
    q = quad(0.05, 0.01)
    disc_q = rs.stint_cost(q, laps)
    # ∫₀^L (α·k + β·k²) dk = α·L²/2 + β·L³/3（旧行把 Δt(L) 当成了积分，差一个 L 倍）
    integral_q = 0.05 * laps * laps / 2.0 + 0.01 * laps ** 3 / 3.0
    info("二次模型 20 圈：离散 %.3f s｜积分 %.3f s｜差 %.3f s"
         % (disc_q, integral_q, disc_q - integral_q))
    check("二次：离散与积分只差端点修正（< 5 s）", abs(disc_q - integral_q) < 5.0,
          (disc_q, integral_q))


def t10_idempotent():
    """幂等：同一输入连调两次，结果完全相同。"""
    mods = vegas_models()
    a = rs.plan_race(25, "C5", 31, models=mods)
    b = rs.plan_race(25, "C5", 31, models=mods)
    check("两次结果 ==（dict 逐键相等）", a == b)
    c = rs.plan_race(50, "C3", 31, models=mods, max_stops=3)
    d = rs.plan_race(50, "C3", 31, models=mods, max_stops=3)
    check("50 圈 C3 起跑两次结果 == ", c == d)
    info("50 圈 C3：best=%d 停 %s｜总成本 %.2f"
         % (c["best"]["stops"], c["best"]["pitLaps"], c["best"]["totalCostS"])
         if c["available"] else "50 圈 C3 不可用：%s" % c["reason"])


def t11_cliff_doubling():
    """过 cliff 的圈按 2 倍计：规则本身可单测（life=5、b=0.2、跑 8 圈）。"""
    m = lin(0.2, wear=15.0)                       # life = 75/15 = 5 圈
    life = rs.life_laps(m)
    check("life_laps 由磨损率算出来", life is not None and abs(life - 5.0) < 1e-9, life)
    bd = rs.stint_breakdown(m, 8, life)
    want = [0.2 * k for k in range(1, 6)] + [0.2 * k * 2 for k in range(6, 9)]
    check("逐圈账：前 5 圈 b·k、后 3 圈 2×b·k",
          all(abs(x - y) < 1e-9 for x, y in zip(bd["perLap"], want)), bd["perLap"])
    check("cliffLaps == 3", bd["cliffLaps"] == 3, bd["cliffLaps"])
    check("段成本 == 0.2·(1+2+3+4+5) + 2·0.2·(6+7+8) = 11.4",
          abs(bd["cost"] - 11.4) < 1e-9, bd["cost"])


def t12_zero_stop_allowed():
    """寿命够长、全程在标定胎龄内 → 零停是合法候选（不许一刀切拒绝）。"""
    m = lin(0.2, age_range=(1, 40), wear=1.0)     # life = 75 圈 ≥ 20
    plan = rs.plan_race(20, "C5", 31, models={"C5": m})
    check("available=True", plan["available"], plan["reason"])
    zero = [c for c in plan["candidates"] if c["stops"] == 0]
    check("有零停候选", bool(zero), [c["stops"] for c in plan["candidates"]])
    check("零停是最优（deg 0.2×20=4 s < 进站 22 s）",
          plan["best"]["stops"] == 0, plan["best"])
    check("零停 window 为 None（没有停站圈可给）", plan["window"] is None, plan["window"])


def t13_default_path_matches_explicit():
    """默认路径（走 get_model / 临时桩）与显式注入同一份模型，结果一致。"""
    plan_default = rs.plan_race(25, "C5", 31)
    if not plan_default["available"]:
        info("默认路径当前不可用（%s），跳过" % plan_default["reason"])
        return
    explicit = vegas_models()
    plan_explicit = rs.plan_race(25, "C5", 31, models=explicit)
    same_best = (plan_default["best"]["stops"] == plan_explicit["best"]["stops"]
                 and plan_default["best"]["pitLaps"] == plan_explicit["best"]["pitLaps"]
                 and abs(plan_default["best"]["totalCostS"]
                         - plan_explicit["best"]["totalCostS"]) < 1e-9)
    check("默认路径与显式 models 的最优方案一致", same_best,
          (plan_default["best"], plan_explicit["best"]))
    info("默认模型来源：%s" % rs.MODEL_SOURCE)


def t14_predict_next_stop():
    """实时口径：可用给数，不可用给 None；数字要对得上手算。"""
    m = lin(0.3, wear=6.0)                        # life = 12.5
    r = rs.predict_next_stop(10, 25, 5, "C5", model=m, pit_loss_s=22.0)
    check("可用时有结果", isinstance(r, dict), r)
    if isinstance(r, dict):
        # 口径 = "从今天这个水平再往后"的**增量**（2026-12-13 统一）：
        # 再跑第 i 圈，比现在多损失 0.3×i；cliff(12.5) 之后（i≥8）×2。
        want = sum(0.3 * i for i in range(1, 8)) \
            + sum(0.6 * i for i in range(8, 16))
        check("projectedLoss 与手算一致（%.2f）" % want,
              abs(r["projectedLossRaw"] - want) < 1e-9, r["projectedLossRaw"])
        check("shouldPitSoon == (多损失 ≥ 80% 进站代价)",
              r["shouldPitSoon"] == (want >= 0.8 * 22.0), r)
        check("lapsLeftPhys == 寿命 − 胎龄", abs(r["lapsLeftPhys"] - 7.5) < 1e-9,
              r["lapsLeftPhys"])
    check("模型不可用 → None",
          rs.predict_next_stop(10, 25, 5, "C5",
                               model={"available": False, "kind": "none"}) is None)
    check("赛程已结束 → None",
          rs.predict_next_stop(25, 25, 5, "C5", model=m) is None)
    check("非法配方 → None",
          rs.predict_next_stop(10, 25, 5, "软", model=m) is None)
    obs = rs.predict_next_stop(10, 25, 5, "C5", observed_loss_s_per_lap=0.4,
                               pit_loss_s=22.0)
    # 口径统一成"增量累计"：每圈多损失 0.4 → 再跑 15 圈 = 0.4×Σ1..15 = 48.0
    # （旧断言 15×0.4=6.0 是把"每圈多损失"当成"每圈固定付"，量级差 8 倍。）
    want_obs = 0.4 * sum(range(1, 16))
    check("给了实测掉速就用实测（0.4×Σ1..15=%.1f）" % want_obs,
          obs and abs(obs["projectedLossRaw"] - want_obs) < 1e-9, obs)


# ---------------------------------------------------------------- 主线
CASES = [t00_negative_is_refused, t01_vegas_25_laps, t02_three_stops, t03_pit_loss_sensitivity,
         t04_uncalibrated_track, t05_negative_degradation, t06_insufficient_samples,
         t07_illegal_compound, t08_short_race, t09_discrete_vs_integral,
         t10_idempotent, t11_cliff_doubling, t12_zero_stop_allowed,
         t13_default_path_matches_explicit, t14_predict_next_stop]


def main():
    print("=" * 72)
    print("  racestrategy 边界用例（模型来源：%s）" % rs.MODEL_SOURCE)
    print("=" * 72)
    for fn in CASES:
        print("\n[%s] %s" % (fn.__name__, (fn.__doc__ or "").strip().splitlines()[0]))
        try:
            fn()
        except Exception as exc:                    # 用例自己炸了也要记成失败
            check("%s 未抛异常" % fn.__name__, False, "%s: %s" % (type(exc).__name__, exc))
    print("\n结果：%d 通过，%d 失败" % (_stat["ok"], _stat["bad"]))
    return 0 if _stat["bad"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
