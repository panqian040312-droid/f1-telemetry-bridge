# -*- coding: utf-8 -*-
"""第三轮独立审计（策略数学方向）——可执行反例套件。

只读、可重复、不写库、不写 raw、不改生产代码。默认跑当前 worktree 的代码：

    cd f1bridge
    python tests\\audit_r3_math.py

约定
----
✓ = 行为符合"不会让人做错决定"的预期
✗ = 发现缺陷（预期行为未满足），后面跟实测数值/文件名/行号
退出码：0 = 全 ✓；1 = 至少一条 ✗。

判据一律**手算在前**：每个数字都能在报告 `docs/审计_R3_数学.md` 里找到对应求和式。
"""
import os
import re
import shutil
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import racestrategy as rs      # noqa: E402
import tyre_model as tm        # noqa: E402

OK, BAD = "✓", "✗"
_rows = []


def check(cid, level, name, cond, evidence=""):
    """记一条结果。level 只用于报告排序（P0/P1/P2/OK）。"""
    _rows.append((cid, level, name, bool(cond), evidence))
    print("  %s [%s] %-6s %s" % (OK if cond else BAD, level, cid, name))
    if not cond or evidence:
        print("        · %s" % (evidence,))
    return bool(cond)


def info(text):
    print("        · %s" % text)


# ---------------------------------------------------------------- 造模型
def lin(b, *, a=96.0, age_range=(1, 60), wear=None, life75=None):
    """线性模型（b = 瞬时斜率 s/圈，不钳位）。life75 用来喂"旧标定实测寿命"。"""
    m = {"available": True, "reason": "", "kind": "linear", "a": a, "b": b,
         "alpha": None, "beta": None, "confidence": "audit", "sampleLaps": 12,
         "ageRange": list(age_range), "modelVersion": "audit",
         "source": "synthetic", "commit": None, "legacy": False,
         "wearPctPerLap": wear}
    if life75 is not None:
        m["_life75"] = float(life75)
    return m


def legacy_models():
    """stints.json 那套参数（C5 0.45/life12、C4 0.30/life19、C3 0.05/life25）。

    直接读 stints.json，不硬编码 —— 文件改了这条用例就该跟着变。
    """
    import json
    with open(os.path.join(ROOT, "stints.json"), encoding="utf-8") as f:
        doc = json.load(f)
    out = {}
    for row in doc.get("fits") or []:
        cname = str(row.get("compound") or "").split("_")[-1]
        out[cname] = lin(float(row["degr_s_per_lap"]),
                         age_range=(0, int(row["to_75pct_laps"])),
                         wear=row.get("wear_pct_per_lap_rear"),
                         life75=row.get("to_75pct_laps"))
    return out


def vegas_models():
    """当前 fits/ 里维加斯正赛那份拟合 → 契约 dict（不依赖临时桩）。"""
    import json
    p = os.path.join(ROOT, "fits", "v2_31_race_20261212.json")
    with open(p, encoding="utf-8") as f:
        blob = json.load(f)
    out = {}
    for fit in blob.get("fits") or []:
        la, qu, cl = fit.get("linear") or {}, fit.get("quadratic") or {}, fit.get("cliff") or {}
        out[fit["compoundName"]] = {
            "available": not fit.get("insufficient"),
            "reason": "" if not fit.get("insufficient") else "样本不足",
            "kind": fit.get("chosen") or "none",
            "a": la.get("a"), "b": la.get("b"),
            "alpha": qu.get("alpha"), "beta": qu.get("beta"),
            "confidence": fit.get("confidence"), "sampleLaps": fit.get("nLaps"),
            "ageRange": list(fit.get("ageRange") or []),
            "modelVersion": fit.get("modelVersion"), "legacy": False,
            "wearPctPerLap": cl.get("wearPctPerLap"),
        }
    return out


# ================================================================ 1 单圈计费口径
def t01_hand_sum_25_laps():
    """1. 25 圈 / b=0.45：手算 Σ_{k=1..25} 0.45k == stint_breakdown(25).cost。"""
    b, L = 0.45, 25
    hand = b * L * (L + 1) / 2.0                  # 0.45 × 25×26/2 = 0.45 × 325
    m = lin(b, age_range=(1, L))
    bd = rs.stint_breakdown(m, L)
    check("A1", "P0", "25 圈累计损失 == 手算 b·L(L+1)/2",
          abs(bd["cost"] - hand) < 1e-9 and abs(hand - 146.25) < 1e-9,
          "手算 %.4f s｜实测 %.4f s｜逐圈首项 %.2f 末项 %.2f｜均值 %.3f s/圈"
          % (hand, bd["cost"], bd["perLap"][0], bd["perLap"][-1], hand / L))
    check("A2", "P0", "perLap 与逐圈 Σ 一致（不是只对了总数）",
          abs(sum(bd["perLap"]) - bd["cost"]) < 1e-12
          and [round(x, 9) for x in bd["perLap"]]
          == [round(0.45 * k, 9) for k in range(1, L + 1)],
          "perLap[0:4]=%s" % (bd["perLap"][:4],))
    check("A3", "P0", "不是旧口径「斜率×圈数」b·L=11.25",
          abs(bd["cost"] - b * L) > 1.0,
          "b·L = %.2f s，逐圈 Σ = %.2f s，相差 %.1f 倍（旧口径少算 L/2≈12.5 倍）"
          % (b * L, bd["cost"], bd["cost"] / (b * L)))
    check("A4", "P0", "不是连续积分 b·L²/2=140.6",
          abs(bd["cost"] - b * L * L / 2.0) > 1e-6,
          "b·L²/2 = %.3f，逐圈 Σ = %.3f，差 b·L/2 = %.3f（端点那一圈）"
          % (b * L * L / 2.0, bd["cost"], bd["cost"] - b * L * L / 2.0))
    return bd


def t02_lap_charge_interior():
    """2. 单圈计费必须是 Δt(age)，即"到这一圈为止的累计"，不是这条曲线的斜率。"""
    m = lin(0.45, age_range=(1, 25))
    ch10, cl10, _ = rs._lap_charge(m, 10, None)
    ch11, _, _ = rs._lap_charge(m, 11, None)
    check("A5", "P0", "_lap_charge(age=10) == 4.50（累计）而非 0.45（斜率）",
          abs(ch10 - 4.5) < 1e-9 and abs(ch11 - 4.95) < 1e-9,
          "_lap_charge(10)=%.3f, (11)=%.3f；若是斜率口径将是 0.45/0.45" % (ch10, ch11))
    # 反例：把 25 圈拆成 12+13 与整段 25 圈的相对损失差
    whole = rs.stint_cost(m, 25)
    split = rs.stint_cost(m, 12) + rs.stint_cost(m, 13)
    check("A6", "P0", "进站重置后成本确实下降（拆分 12+13 比整段便宜）",
          split < whole,
          "25 圈整段 %.2f s｜12+13 两段 %.2f s｜省 %.2f s（≈ 一次换胎的真实收益）"
          % (whole, split, whole - split))
    return {"whole": whole, "split": split}


# ================================================================ 2 stints.json 交叉验证
def t03_vs_stints_json():
    """3. 用任务书指定的那个调用去复现 stints.json 的「红 9-10 圈进站 → 白胎」。"""
    st = legacy_models()
    info("stints.json 参数：%s" % {c: (m["b"], m["_life75"]) for c, m in st.items()})
    p = rs.plan_race(25, "C5", 31, assume_deg_s_per_lap=0.45)
    best = p["best"]
    stints = [(s["compound"], s["laps"]) for s in best["stints"]]
    info("plan_race(25,'C5',31,assume_deg_s_per_lap=0.45) → %d 停 %s，%s，总 %.2f s，窗口 %s"
         % (best["stops"], best["pitLaps"], stints, best["totalCostS"], p["window"]))
    check("B1", "OK", "停站圈落在 stints.json 的「9-10 圈」",
          best["stops"] == 1 and best["pitLaps"] and 9 <= best["pitLaps"][0] <= 10,
          "实测首停 %r vs 结论 9-10" % (best["pitLaps"],))
    check("B2", "P0", "第二段是 stints.json 推荐的白胎 C3、总成本 ≈ 42.0 s",
          stints[-1][0] == "C3" and abs(best["totalCostS"] - 42.0) < 5.0,
          "实得第二段 %s、总 %.2f s；stints.json 说白胎 42.0 s、黄胎 80.3 s —— "
          "这里给的是黄胎那条（80.3 一侧），白胎方案根本没被枚举到"
          % (stints[-1][0], best["totalCostS"]))
    # 为什么会这样：C3 走的是 v2 拟合（b=-0.129），assume 又把它整条改成 0.45
    m3 = tm.get_model(31, "C3")
    info("31/C3 的模型来源：%s，b=%.4f（assume 前）→ 被 assume 覆盖成 0.45，"
         "因此比 C4 的 0.30 更差" % (m3["modelVersion"], m3["b"]))
    check("B3", "P1", "assume 只作用于「实测斜率≤0 的那条」，并如实回显被改的配方/取值",
          "assumedDegSPerLap" in p or any("0.45" in n for n in p["notes"]),
          "返回字典里没有 assumedDegSPerLap（docstring racestrategy.py:524 承诺有），"
          "notes 也没有一句提到本次用了假设斜率；改动范围只有代码内部 m['_assumed']")
    # 用真正的 legacy 参数（models 注入）跑同一道题
    p2 = rs.plan_race(25, "C5", 31, models=st)
    b2 = p2["best"]
    info("真 legacy 参数（models 注入）→ %d 停 %s，%s，总 %.2f s，窗口 %s，边际 %s"
         % (b2["stops"], b2["pitLaps"], [(s["compound"], s["laps"]) for s in b2["stints"]],
            b2["totalCostS"], p2["window"], p2["marginalPitFrom"]))
    # stints.json 自己那套公式的 argmin
    def cost_int(x, pit):
        """stints.json 的口径：Σ b·L²/2（连续积分）+ pit。"""
        return 0.45 * x * x / 2.0 + 0.05 * (25 - x) * (25 - x) / 2.0 + pit

    x4, x8, x10 = (cost_int(x, 22.0) for x in (4, 8, 10))
    y8, y10 = cost_int(8, 20.0), cost_int(10, 20.0)
    info("复算 stints.json 的 42.0/48.4：积分+22 s → 红8 %.2f / 红10 %.2f（偏大 1.6–2.1 s）；"
         "积分+20 s → %.2f / %.2f（与 42.0/48.4 只差 0.3–0.4 s）"
         % (x8, x10, y8, y10))
    check("B4", "P0", "stints.json 的「9-10 圈」是它自己成本函数的 argmin",
          abs(min(x4, x8, x10) - min(x8, x10)) < 0.5,
          "用它自己的公式（b·L²/2 积分 + 22 s）：红4→白21 = %.2f s，红8→白17 = %.2f s"
          "（文件写 42.0），红10→白15 = %.2f s（文件写 48.4）→ 数学上 x=4 最便宜；"
          "9-10 圈是「跑到红胎 75%% 寿命 12 圈附近」的经验判断，不是最优解" % (x4, x8, x10))
    return {"spec_call": p, "legacy_call": p2}


# ================================================================ 3 候选完整性
def t04_candidates_complete():
    """4. max_stops=3 下 25/50 圈：档数、Σ圈数、min_stint、相邻配方、pitLaps 自洽。"""
    bad = []
    for total, start in ((25, "C5"), (50, "C3")):
        p = rs.plan_race(total, start, 31, max_stops=3)
        stops = sorted(c["stops"] for c in p["candidates"])
        info("%d 圈：%d 条候选，档位 %s；notes 里被拒档 %s"
             % (total, len(p["candidates"]), stops,
                [n for n in p["notes"] if "停要" in n or "0 停" in n]))
        for c in p["candidates"]:
            if not c["feasible"]:
                continue
            if sum(s["laps"] for s in c["stints"]) != total:
                bad.append((total, c["stops"], "Σ圈数", c["stints"]))
            if any(s["laps"] < 4 for s in c["stints"]):
                bad.append((total, c["stops"], "min_stint", c["stints"]))
            if any(c["stints"][i]["compound"] == c["stints"][i + 1]["compound"]
                   for i in range(len(c["stints"]) - 1)):
                bad.append((total, c["stops"], "相邻同配方", c["stints"]))
            want = [sum(s["laps"] for s in c["stints"][:i + 1])
                    for i in range(len(c["stints"]) - 1)]
            if c["pitLaps"] != want:
                bad.append((total, c["stops"], "pitLaps", (c["pitLaps"], want)))
            if len(c["stints"]) != c["stops"] + 1:
                bad.append((total, c["stops"], "段数", len(c["stints"])))
        check("C1-%d" % total, "OK", "%d 圈：每条可行候选都满足 Σ=laps / ≥4 / 相邻不同 / pitLaps 自洽"
              % total, not [x for x in bad if x[0] == total], bad)
    # 边界：4 段 × 4 圈 = 16，15 圈必须判不可行、16 圈必须可行
    p15 = rs.plan_race(15, "C5", 31, max_stops=3)
    p16 = rs.plan_race(16, "C5", 31, max_stops=3)
    has3_15 = any(c["stops"] == 3 for c in p15["candidates"])
    has3_16 = any(c["stops"] == 3 and c["feasible"] for c in p16["candidates"])
    check("C2", "OK", "3 停的圈数下界正确（15 圈不可行 / 16 圈可行）",
          not has3_15 and has3_16,
          "15 圈：%s｜16 圈：%s｜16 圈 3 停 %r"
          % (has3_15, has3_16, [c["pitLaps"] for c in p16["candidates"] if c["stops"] == 3]))
    # 被判不可行的档，理由要成立
    why = [n for n in p15["notes"] if "停要" in n]
    check("C3", "OK", "被拒的档有具体理由（不是静默消失）", bool(why), why)


def t05_why_infeasible():
    """5. whyInfeasible 分支：所有候选都被拒时，顶层还报 available=True。"""
    good = lin(0.45, age_range=(1, 12), wear=6.0)
    nob = lin(None, age_range=(1, 15), wear=3.0)      # 有 kind 没有 b → 逐圈缺值
    p = rs.plan_race(25, "C5", 31, models={"C5": good, "C3": nob})
    feas = [c for c in p["candidates"] if c["feasible"]]
    check("C4", "P1", "没有任何可行方案时必须 available=False 且 best 为空",
          p["available"] is False and not feas and p["best"] is None,
          "实测 available=%r、best.feasible=%r、best.totalCostS=%r、best.stints=%r"
          % (p["available"], p["best"]["feasible"], p["best"]["totalCostS"],
             p["best"]["stints"]))
    check("C5", "OK", "缺值不静默补 0（理由写明缺几圈）",
          all("缺值" in (c["whyInfeasible"] or "") for c in p["candidates"]),
          [c["whyInfeasible"] for c in p["candidates"]])


# ================================================================ 4 负退化与钳位
def t06_negative_default():
    """6. 维加斯实测两套胎都是负斜率：默认调用（不传 assume）会输出什么。"""
    for c in ("C5", "C3"):
        m = tm.get_model(31, c)
        info("31/%s: b=%.4f, life=%r, 标定胎龄 %s"
             % (c, m["b"], m["lifeLaps"], m["ageRange"]))
    p = rs.plan_race(25, "C5", 31)
    deg = [c["degCostS"] for c in p["candidates"] if c["feasible"]]
    check("D1", "P0", "全部退化成本为 0 时不许给「可用」的确定方案",
          not (p["available"] and deg and max(deg) == 0.0),
          "available=%r, reason=%r, 各档 degCostS=%s, best=%d 停 %s, window=%s"
          % (p["available"], p["reason"], deg, p["best"]["stops"],
             p["best"]["pitLaps"], p["window"]))
    check("D2", "P0", "成本全打平时 window 必须给 None（不许报 18 圈宽的「窗口」）",
          p["window"] is None,
          "window=%s → 覆盖全程 %d 圈的 %.0f%%；这个窗口由「打平后优先均衡」"
          "的次级键决定，不是物理结论"
          % (p["window"], p["totalLaps"],
             100.0 * (p["window"][1] - p["window"][0]) / p["totalLaps"]))
    check("D3", "OK", "钳位圈数被记录在每条候选上（不静默）",
          all(c["clampedLaps"] > 0 for c in p["candidates"] if c["feasible"]),
          [(c["stops"], c["clampedLaps"]) for c in p["candidates"] if c["feasible"]])
    return p


def t07_notes_attribution():
    """7. ⚠ 钳位 notes 把圈数归到「起跑配方」，还说是「最优方案里」的。"""
    mods = {"C5": lin(0.05, age_range=(1, 60), wear=3.0),
            "C3": lin(-0.40, age_range=(1, 60), wear=3.0)}
    p = rs.plan_race(25, "C5", 31, models=mods)
    best_clamped = p["best"]["clampedLaps"]
    note = next((n for n in p["notes"] if "钳位" in n), "")
    info("最优方案：%d 停 %s，该候选 clampedLaps=%d"
         % (p["best"]["stops"], [(s["compound"], s["laps"]) for s in p["best"]["stints"]],
            best_clamped))
    check("D4", "P1", "钳位说明里的圈数属于它点名的那条胎、且出自最优方案",
          best_clamped > 0 and "C3" in note,
          "note 原文：%r" % (note,))
    check("D5", "OK", "负退化不许变成负成本", all(c["degCostS"] >= 0 for c in p["candidates"]
                                                  if c["feasible"]),
          [(c["stops"], c["degCostS"]) for c in p["candidates"] if c["feasible"]])


def t08_assume_changes():
    """8. assume_deg=0.45：窗口应确实收窄、停站圈应前移。"""
    base = rs.plan_race(25, "C5", 31)
    alt = rs.plan_race(25, "C5", 31, assume_deg_s_per_lap=0.45)
    bw = base["window"]
    aw = alt["window"]
    check("D6", "OK", "assume 0.45 后窗口收窄",
          aw is not None and bw is not None and (aw[1] - aw[0]) < (bw[1] - bw[0]),
          "默认窗口 %s（宽 %d）→ 假设 0.45 窗口 %s（宽 %d）"
          % (bw, bw[1] - bw[0], aw, aw[1] - aw[0]))
    check("D7", "P1", "marginalPitFrom 与 best.pitLaps 不矛盾、且不违反 min_stint",
          alt["marginalPitFrom"] is None
          or (alt["marginalPitFrom"] >= 4 and alt["marginalPitFrom"] == alt["best"]["pitLaps"][0]),
          "marginalPitFrom=%r vs best.pitLaps=%r（min_stint=4）：同一份输出给了两个"
          "「第几圈进」的答案，差 %s 圈"
          % (alt["marginalPitFrom"], alt["best"]["pitLaps"],
             (alt["best"]["pitLaps"][0] - (alt["marginalPitFrom"] or 0))
             if alt["marginalPitFrom"] is not None else "?"))
    return alt


def t09_life_gate_asymmetry():
    """9. 寿命闸只关 0 停；正赛 50 圈的 1 停方案能跑到 75% 磨损之外而不被罚。"""
    m3 = tm.get_model(31, "C3")
    strict_life = rs.life_laps(m3)
    loose_life = rs.life_laps(m3, strict=False)
    p = rs.plan_race(50, "C3", 31)
    long_stint = max(s["laps"] for s in p["best"]["stints"])
    cliff_note = [n for n in p["notes"] if "在 cliff 之后" in n]
    info("31/C3 75%% 寿命：strict=%r / strict=False=%r；50 圈最优最长段 %d 圈"
         % (strict_life, loose_life, long_stint))
    check("D8", "P1", "越过 75% 寿命的段必须被 cliff 计费或被判不可行",
          loose_life is None or long_stint <= loose_life or cliff_note,
          "最长段 %d 圈 > 75%% 寿命 %.1f 圈，却没有 cliff 计费：life_map 用的是 "
          "strict=True（=None），cliff ×2 在维加斯两套胎上实际永不生效；"
          "而 0 停那条闸用的是 strict=False 的 %.1f 圈 —— 同一个函数里两个寿命"
          % (long_stint, loose_life or -1, loose_life or -1))
    check("D9", "P0", "50 圈 / 25 圈结论同向，且 50 圈方案不许靠 4 倍外推",
          all(s["laps"] <= 20 for s in p["best"]["stints"]),
          "50 圈最优 %d 停 %s，%s（C5 标定胎龄只到 6 圈、C3 到 15 圈）"
          % (p["best"]["stops"], p["best"]["pitLaps"],
             [(s["compound"], s["laps"]) for s in p["best"]["stints"]]))


# ================================================================ 实时口径
def t10_predict_next_stop_consistency():
    """10. predict_next_stop 的两条分支用了两套口径（累计 vs 每圈常数）。"""
    m = lin(0.3, age_range=(1, 60), wear=5.0)          # life = 15
    by_model = rs.predict_next_stop(10, 25, 5, "C5", model=m, pit_loss_s=22.0)
    by_obs = rs.predict_next_stop(10, 25, 5, "C5",
                                  observed_loss_s_per_lap=0.3, pit_loss_s=22.0)
    info("同一条「0.3 s/圈」：模型分支 projectedLoss=%.1f s，实测分支=%.1f s"
         % (by_model["projectedLossRaw"], by_obs["projectedLossRaw"]))
    check("E1", "P1", "两条分支对同一个 0.3 s/圈 给出同一个剩余损失",
          abs(by_model["projectedLossRaw"] - by_obs["projectedLossRaw"]) < 1e-6,
          "差 %.1f 倍；shouldPitSoon 分别是 %r / %r —— 实测分支（比赛里真正会走的"
          "那条）按 b×剩余圈 计，少算了 Σk 的部分，会一路报「还能撑」"
          % (by_model["projectedLossRaw"] / by_obs["projectedLossRaw"],
             by_model["shouldPitSoon"], by_obs["shouldPitSoon"]))
    # 实测分支的正确量级（同一语义：他的圈速每圈再慢 0.3 s）
    want = sum(0.3 * i for i in range(1, 16))
    info("手算：剩余 15 圈的累计多损失 = Σ_{i=1..15} 0.3i = %.1f s" % want)
    check("E2", "P1", "实测分支的 projectedLoss 量级正确",
          abs(by_obs["projectedLossRaw"] - want) < 1.0,
          "实测分支 %.1f s vs 手算 %.1f s" % (by_obs["projectedLossRaw"], want))


# ================================================================ 5 跨赛道
def t11_cross_track():
    """11. 只有维加斯参数时，巴西（track 16）必须拒绝，且 source 不得串场。"""
    tmp = tempfile.mkdtemp(prefix="audit_r3_cross_")
    try:
        fd = os.path.join(tmp, "fits")
        os.makedirs(fd)
        shutil.copy(os.path.join(ROOT, "fits", "v2_31_race_20261212.json"),
                    os.path.join(fd, "v2_31.json"))
        p = rs.plan_race(25, "C3", 16, fits_dir=fd)
        check("F1", "P0", "只有维加斯标定时，巴西请求 available=False 且无候选",
              p["available"] is False and p["candidates"] == [] and p["best"] is None,
              "available=%r, reason=%r" % (p["available"], p["reason"]))
        m31 = tm.get_model(31, "C3", fits_dir=fd)
        m16 = tm.get_model(16, "C3", fits_dir=fd)
        check("F2", "P0", "31 的模型 source/trackId 真的属于 31，16 拿不到它",
              m31["available"] and m31["trackId"] == 31 and not m16["available"],
              "31/C3 trackId=%r source=%r｜16/C3 available=%r"
              % (m31["trackId"], str(m31["source"])[:48], m16["available"]))
        # 旧标定只对 31 成立：把 stints.json 放到 fits 的父目录
        shutil.copy(os.path.join(ROOT, "stints.json"), os.path.join(tmp, "stints.json"))
        m16b = tm.get_model(16, "C5", fits_dir=fd)
        check("F3", "P0", "旧标定（stints.json）也不许跨到巴西",
              not m16b["available"], "16/C5 available=%r，reason=%r"
              % (m16b["available"], m16b["reason"]))
        # 真实 fits/ 里 16 的模型来源必须是巴西自己那份
        real16 = tm.get_model(16, "C3")
        check("F4", "OK", "真库里 16/C3 的 trackId/source 属于 16（不串到 31）",
              real16["available"] and real16["trackId"] == 16,
              "trackId=%r source=%r ageRange=%r"
              % (real16["trackId"], real16["source"], real16["ageRange"]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def t12_legacy_cache_stale():
    """12. stints.json 换了，常驻进程里的旧标定不会失效（缓存只看 fits/ 的 mtime）。"""
    tmp = tempfile.mkdtemp(prefix="audit_r3_cache_")
    try:
        fd = os.path.join(tmp, "fits")
        os.makedirs(fd)
        shutil.copy(os.path.join(ROOT, "fits", "v2_31_race_20261212.json"),
                    os.path.join(fd, "v2_31.json"))
        before = tm.get_model(31, "C4", fits_dir=fd)["available"]
        shutil.copy(os.path.join(ROOT, "stints.json"), os.path.join(tmp, "stints.json"))
        time.sleep(0.05)
        after = tm.get_model(31, "C4", fits_dir=fd)["available"]
        check("G1", "P2", "新增/更新 stints.json 后，同进程的旧标定应立即可见",
              after is True,
              "放 stints.json 前 %r → 放之后 %r（同进程）；缓存键只有 (fits 目录, mtime)，"
              "legacy 来自兄弟文件 stints.json → 桥不重启就永远读不到新标定"
              % (before, after))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ================================================================ 6 接口兼容
def t13_callers():
    """13. 删掉 predict() 有没有打断旧调用方。"""
    pat = re.compile(r"^\s*(?:import\s+racestrategy|from\s+racestrategy\s+import)"
                     r"|racestrategy\.\w+\s*\(|rs\.predict|predict_next_stop\s*\(")
    hits, files = [], 0
    for base, _dirs, names in os.walk(ROOT):
        if "vendor" in base or os.sep + "tests" in base or "archive" in base:
            continue
        for n in names:
            if not n.endswith(".py"):
                continue
            fp = os.path.join(base, n)
            files += 1
            if n == "racestrategy.py":
                continue
            try:
                with open(fp, encoding="utf-8", errors="ignore") as f:
                    for i, line in enumerate(f, 1):
                        code = line.split("#")[0]
                        if pat.search(code):
                            hits.append((os.path.relpath(fp, ROOT), i, line.strip()[:70]))
            except OSError:
                continue
    check("H1", "P0", "扫描 %d 个 .py：没有任何运行时调用方依赖 racestrategy" % files,
          not hits, hits or "只有注释里提到，没有 import / 调用")
    bad = []
    for mod in ("coach", "sup", "race_report", "rivals", "bridge"):
        try:
            __import__(mod)
        except Exception as exc:               # noqa: BLE001
            bad.append((mod, type(exc).__name__, str(exc)[:60]))
    check("H2", "P0", "coach / sup / race_report / rivals / bridge 仍能导入", not bad, bad)
    check("H3", "OK", "predict() 确已删除（旧签名不再存在）", not hasattr(rs, "predict"),
          "hasattr(racestrategy,'predict')=%r" % hasattr(rs, "predict"))


# ================================================================ 7 性能与幂等
def t14_perf_idem():
    """14. 连调 20 次耗时 + 逐键（含浮点）幂等。"""
    t0 = time.perf_counter()
    outs = [rs.plan_race(25, "C5", 31) for _ in range(20)]
    dt = (time.perf_counter() - t0) / 20.0
    check("I1", "OK", "25 圈 plan_race 单次 < 100 ms（实测 %.1f ms）" % (dt * 1000),
          dt < 0.100, "20 次合计 %.3f s" % (dt * 20))
    same = all(o == outs[0] and repr(o) == repr(outs[0]) for o in outs[1:])
    check("I2", "OK", "同一输入 20 次结果逐键相同（含浮点 repr）", same, "")
    a = rs.plan_race(25, "C5", 31, assume_deg_s_per_lap=0.45)
    b = rs.plan_race(25, "C5", 31, assume_deg_s_per_lap=0.45)
    check("I3", "OK", "assume 模式同样幂等（不含随机/时间依赖）", a == b and repr(a) == repr(b), "")
    # 提交的产物与当前代码一致（防止手改 JSON 掩盖问题）
    import json
    ok = []
    for fn, kw in (("plan_31_25_C5.json", (25, "C5")), ("plan_31_50_C3.json", (50, "C3"))):
        path = os.path.join(ROOT, "plans", fn)
        if not os.path.exists(path):
            ok.append((fn, "missing"))
            continue
        with open(path, encoding="utf-8") as f:
            old = json.load(f)
        ok.append((fn, old == rs.plan_race(kw[0], kw[1], 31)))
    check("I4", "OK", "plans/*.json 产物与当前代码重算结果一致（可复现）",
          all(v is True for _f, v in ok), ok)


# ================================================================ 跨配方基准圈速
def t15_compound_pace_ignored():
    """15. 成本函数丢掉配方基准圈速 a：换配方的方案之间 a 并不抵消。"""
    tot, pit = 25, 22.0
    mods = {}
    for c in ("C2", "C3", "C4"):
        m = tm.get_model(16, c)
        if m["available"]:
            mods[c] = m
    info("巴西 16：%s"
         % {c: ("a=%.2f b=%.3f" % (m["a"], m["b"])) for c, m in mods.items()})

    def abs_time(seq, lens):
        """绝对总时（同一基准）：Σ L·a + Σ 逐圈 Δt + 停站。"""
        return sum(L * mods[c]["a"] + rs.stint_cost(mods[c], L)
                   for c, L in zip(seq, lens)) + pit * (len(seq) - 1)

    best = None
    for n in (2, 3, 4):
        for lens in rs._split_options(tot, n - 1, 4):
            for seq in rs._compound_seqs("C3", list(mods), n):
                t = abs_time(seq, lens)
                if best is None or t < best[0]:
                    best = (t, seq, lens)
    p = rs.plan_race(tot, "C3", 16)
    st = [(s["compound"], s["laps"]) for s in p["best"]["stints"]]
    got = abs_time([c for c, _ in st], [L for _, L in st])
    check("J1", "P0", "成本函数的 argmin 在「含 a 的绝对总时」下也是 argmin",
          p["available"] and got - best[0] < 1.0,
          "plan_race 给 %s（绝对 %.2f s）；含 a 的真最优是 %s（绝对 %.2f s）→ 差 %.2f s，"
          "比一次进站（%.0f s）的一半还多"
          % (st, got, [(c, L) for c, L in zip(best[1], best[2])], best[0],
             got - best[0], pit))
    check("J2", "P1", "配方基准圈速差已被显式处理（要么参与成本，要么禁止跨配方比较）",
          abs(mods["C2"]["a"] - mods["C4"]["a"]) < 0.05,
          "C2 a=%.2f vs C4 a=%.2f → 每圈差 %.2f s，21 圈就是 %.1f s，"
          "而 _delta_t 的注释说「a 跨方案互相抵消」——只在配方组合相同才成立"
          % (mods["C2"]["a"], mods["C4"]["a"],
             abs(mods["C2"]["a"] - mods["C4"]["a"]),
             21 * abs(mods["C2"]["a"] - mods["C4"]["a"])))


# ---------------------------------------------------------------- 主线
CASES = [t01_hand_sum_25_laps, t02_lap_charge_interior, t03_vs_stints_json,
         t04_candidates_complete, t05_why_infeasible, t06_negative_default,
         t07_notes_attribution, t08_assume_changes, t09_life_gate_asymmetry,
         t10_predict_next_stop_consistency, t11_cross_track, t12_legacy_cache_stale,
         t13_callers, t14_perf_idem, t15_compound_pace_ignored]


def main():
    print("=" * 78)
    print("  第三轮审计 · 策略数学（只读；模型入口：%s）" % rs.MODEL_SOURCE)
    print("  worktree: %s" % ROOT)
    print("=" * 78)
    for fn in CASES:
        print("\n[%s] %s" % (fn.__name__, (fn.__doc__ or "").strip().splitlines()[0]))
        try:
            fn()
        except Exception:                       # noqa: BLE001
            _rows.append((fn.__name__, "P0", "用例自身未抛异常", False,
                          traceback.format_exc(limit=3)))
            print("  %s [P0] %s 用例自身抛异常" % (BAD, fn.__name__))
            traceback.print_exc(limit=3)

    print("\n" + "=" * 78)
    bad = [r for r in _rows if not r[3]]
    for lvl in ("P0", "P1", "P2"):
        for cid, level, name, ok_, ev in _rows:
            if level == lvl and not ok_:
                print("  %s %-5s %-5s %s" % (BAD, lvl, cid, name))
    print("\n合计 %d 条：%d ✓ / %d ✗（P0 %d、P1 %d、P2 %d）"
          % (len(_rows), len(_rows) - len(bad), len(bad),
             sum(1 for r in bad if r[1] == "P0"),
             sum(1 for r in bad if r[1] == "P1"),
             sum(1 for r in bad if r[1] == "P2")))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
