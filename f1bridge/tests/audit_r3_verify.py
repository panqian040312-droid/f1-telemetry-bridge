# -*- coding: utf-8 -*-
"""第四轮：对 R3 修复（HEAD 0be20c6）的**独立复核**。

只读生产代码；唯一写入是 %TEMP% 下的临时目录（用完自删，用于扭矩缓存键测试）。
不碰 garage.db / raw/ / stints.json（正式文件）。

跑法
    cd f1bridge
    python tests\audit_r3_verify.py

退出码：0 = 全部 ✓；1 = 有 ✗（或环境/回归失败）。
每行 `✓/✗ [编号] 名称  实测`；`✗` 会带实测值，便于直接复现。
"""
from __future__ import print_function

import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # f1bridge
sys.path.insert(0, HERE)

import racestrategy as rs            # noqa: E402
import tyre_model as tm              # noqa: E402

ROWS = []


def chk(tag, name, cond, detail=""):
    ROWS.append((tag, bool(cond), name, detail))


def info(tag, name, detail):
    """只记录实测值，不判定（用于报告里引用）。"""
    ROWS.append((tag + "·", True, name, detail))


def m(c, a, b, *, src="raw:same_session", age=(1, 15), wear=10.0,
      kind="linear", alpha=None, beta=None, ver="stint-fit.v2"):
    """合成模型 dict（与 tyre_model 契约同名字段）。"""
    return {"available": True, "kind": kind, "compound": c, "a": a, "b": b,
            "alpha": alpha, "beta": beta, "trackId": 31, "ageRange": list(age),
            "modelVersion": ver, "source": src, "legacy": False,
            "wearPctPerLap": wear, "_stub": True}


def notes_text(p):
    return "\n".join(p.get("notes") or [])


# ---------------------------------------------------------------- P0-1
def p0_1():
    p = rs.plan_race(25, "C5", 31)
    reason = p.get("reason") or ""
    chk("P0-1", "默认(负斜率) available=False", p["available"] is False, p["available"])
    chk("P0-1", "理由含「负」", "负" in reason, reason)
    chk("P0-1", "理由给 --assume-deg 提示", "--assume-deg" in reason, reason)
    chk("P0-1", "candidates 为空", p["candidates"] == [], p["candidates"])
    chk("P0-1", "best/window 也为空", p["best"] is None and p["window"] is None,
        (p["best"], p["window"]))
    q = rs.plan_race(25, "C5", 31, assume_deg_s_per_lap={"C5": 0.45, "C3": 0.05})
    chk("P0-1", "给定按配方假设后 available=True", q["available"] is True, q["reason"])
    chk("P0-1", "reliability 字段存在", "reliability" in q, sorted(q))
    # —— 声称「新增 reliability/degradedReasons」：假设模式下这两个字段必须说实话
    chk("N1", "按配方假设时 reliability 不得为 ok（应为 assumed）",
        q.get("reliability") != "ok",
        "reliability=%r degradedReasons=%r；本次全部斜率都是假设值，唯一依据是"
        "strategy 里 _reliability 用「替换后」的 b 判断，assumed 分支成了死代码"
        % (q.get("reliability"), q.get("degradedReasons")))
    r = rs.plan_race(25, "C5", 31, assume_deg_s_per_lap=0.45)
    chk("N1", "单个数字 assume 时 reliability 不得为 ok",
        r.get("reliability") != "ok", "reliability=%r" % (r.get("reliability"),))
    chk("N2", "假设模式必须回显 assumedDegSPerLap（dict 形式）",
        q.get("assumedDegSPerLap") is not None,
        "assumedDegSPerLap=%r；产物 plans/*.json 就是这么生成的，字段却是 None"
        % (q.get("assumedDegSPerLap"),))
    chk("N2", "假设模式 notes 里至少有一句说明本次用了假设",
        any(("假设斜率" in n) or ("assumed" in n.lower()) or ("--assume-deg" in n)
            for n in q["notes"]), q["notes"])
    # CLI 生成 plans/*.json 的那条路径：同样把假设藏起来
    proc = subprocess.run([sys.executable, os.path.join(HERE, "racestrategy.py"),
                           "--compound", "C5", "--laps", "25",
                           "--assume-deg", "C5=0.45,C3=0.05"],
                          cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        cli = json.loads(proc.stdout.decode("utf-8", "replace"))
    except ValueError:
        cli = {}
    chk("N2", "CLI --assume-deg（按配方）生成的结果里回显假设",
        cli.get("assumedDegSPerLap") is not None,
        "exit=%d assumedDegSPerLap=%r reliability=%r best=%r —— plans/*.json 就是这么生成的"
        % (proc.returncode, cli.get("assumedDegSPerLap"), cli.get("reliability"),
           cli.get("best") and cli["best"]["stints"]))

    info("P0-1", "reliability 实测值 / assumedDegSPerLap",
         "%r / %r（dict）/ %r / %r（float）"
         % (q.get("reliability"), q.get("assumedDegSPerLap"),
            r.get("reliability"), r.get("assumedDegSPerLap")))
    return q


# ---------------------------------------------------------------- P0-2
def p0_2():
    p = rs.plan_race(25, "C5", 31, assume_deg_s_per_lap={"C5": 0.45, "C3": 0.05})
    chk("P0-2", "维加斯 compoundOffsetUsable=False（C4 无 a）",
        p["compoundOffsetUsable"] is False, p["compoundOffsetUsable"])
    chk("P0-2", "compoundOffsetS 为空（不硬凑 0）", p["compoundOffsetS"] == {},
        p["compoundOffsetS"])
    chk("P0-2", "notes 点明「只含退化差」", "只含退化差" in notes_text(p),
        [n for n in p["notes"] if "基线差" in n])
    chk("P0-2", "notes 点名 C4 缺 a", "C4" in notes_text(p), notes_text(p)[:120])

    # 三套配方都有 a 且同来源 → 基线差可用
    mods = {"C5": m("C5", 100.0, 0.10), "C4": m("C4", 100.6, 0.08),
            "C3": m("C3", 101.5, 0.05)}
    q = rs.plan_race(25, "C5", 31, models=mods, pit_loss_s=22.0)
    chk("P0-2", "三配方有 a 时 compoundOffsetUsable=True",
        q["compoundOffsetUsable"] is True, q["reason"] or q["compoundOffsetUsable"])
    a_ref = mods["C3"]["a"] - q["compoundOffsetS"]["C3"]      # 从输出反推参考 a
    ok_off = True
    det = []
    for c in q["candidates"]:
        if not c["feasible"]:
            continue
        hand_off = sum(s["laps"] * (mods[s["compound"]]["a"] - a_ref)
                       for s in c["stints"])
        det.append("%d 停 off=%.4f 手算=%.4f" % (c["stops"], c["baseOffsetS"], hand_off))
        if abs(c["baseOffsetS"] - hand_off) > 1e-9:
            ok_off = False
    chk("P0-2", "baseOffsetS == Σ L·(a_c − a_ref)（手算）", ok_off, det)
    tot_ok = all(abs(c["totalCostS"] - (c["degCostS"] + c["baseOffsetS"]
                                       + c["pitCostS"])) < 1e-9
                 for c in q["candidates"] if c["feasible"])
    chk("P0-2", "totalCostS 含 baseOffsetS（三项相加）", tot_ok,
        [(c["stops"], c["totalCostS"], c["degCostS"] + c["baseOffsetS"] + c["pitCostS"])
         for c in q["candidates"] if c["feasible"]])
    # 真实数据（巴西 16）：三套干胎都有 a、source 同为 db → 基线差被启用
    b16 = rs.plan_race(25, "C3", 16, pit_loss_s=22.0)
    if b16["available"]:
        own16 = b16["compoundOffsetS"].get("C3")
        chk("P0-2", "实库巴西 16/C3：起跑胎 offset 应为 0",
            own16 is not None and abs(own16) < 1e-9,
            "实测 C3=%+.3f s/圈，notes 却写「相对起跑胎 C3」；参考其实是 C2"
            "（a=%.2f）。最优 %r 的 totalCostS=%.2f 因此被抬高 %.2f s"
            "（= C3 段圈数 × %.3f）"
            % (own16 or 0.0, rs.get_model(16, "C2").get("a") or 0.0,
               b16["best"]["stints"], b16["best"]["totalCostS"],
               (own16 or 0.0) * sum(x["laps"] for x in b16["best"]["stints"]
                                    if x["compound"] == "C3"), own16 or 0.0))

    # 起跑胎自身的基线差应为 0（docstring：相对起跑配方）→ 这里应该失败
    own = q["compoundOffsetS"].get("C5")
    chk("P0-2", "（应为 0）起跑胎 C5 的 offset = a_C5 − a_C5",
        own is not None and abs(own) < 1e-9,
        "实测 C5=%r；反推参考 a=%.2f（= C3 的 a，不是起跑胎 C5=%.2f），"
        "notes 却写「相对起跑胎 C5」" % (own, a_ref, mods["C5"]["a"]))
    return q


# ---------------------------------------------------------------- P0-3
def p0_3():
    mods = {"C5": m("C5", 98.8, -0.2), "C3": m("C3", 99.5, -0.1),
            "C4": m("C4", 99.0, 0.30)}
    p = rs.plan_race(25, "C5", 31, models=mods, assume_deg_s_per_lap=0.45)
    chk("P0-3", "单个 assume 只救起跑胎 → available=True", p["available"] is True,
        p["reason"])
    c3 = [s for cand in p["candidates"] if cand["feasible"]
          for s in cand["stints"] if s["compound"] == "C3"]
    chk("P0-3", "C3(b=-0.1) 未进任何候选", not c3, c3)
    chk("P0-3", "notes 把 C3 归入「不参与枚举」", "C3" in notes_text(p),
        [n for n in p["notes"] if "C3" in n])
    # 真实数据上同样只救起跑胎：C3(实测 -0.129) 必须仍被拒
    q = rs.plan_race(25, "C5", 31, assume_deg_s_per_lap=0.45)
    leak = [s for cand in q["candidates"] if cand["feasible"]
            for s in cand["stints"] if s["compound"] == "C3"]
    chk("P0-3", "实库 float assume=0.45：C3(实测 -0.129) 仍未进候选",
        q["available"] is True and not leak,
        "available=%r C3 段=%r" % (q["available"], leak))

    # C4 自己的 b 不该被 0.45 覆盖：用手算 degCost 对账
    eff = dict(mods)
    eff["C5"] = dict(mods["C5"], b=0.45)          # 只有起跑胎被假设值替换
    for cand in [c for c in p["candidates"] if c["feasible"]]:
        hand = hand_deg(cand, eff)
        chk("P0-3", "%d 停：C4 仍按 b=0.30 计（degCost 手算对账）" % cand["stops"],
            abs(cand["degCostS"] - hand) < 1e-9,
            "code=%.4f hand=%.4f（若 C4 被改成 0.45 会差 %.2f）"
            % (cand["degCostS"], hand, 0.15 * sum(s["laps"] * (s["laps"] + 1) / 2.0
                                                 for s in cand["stints"]
                                                 if s["compound"] == "C4")))
    return p


# ---------------------------------------------------------------- P0-4 / P0-5
def p0_4_5():
    p25 = rs.plan_race(25, "C5", 31)
    p50 = rs.plan_race(50, "C3", 31)
    chk("P0-4", "25 圈默认不再报确定结论", p25["available"] is False, p25["available"])
    chk("P0-5", "50 圈默认不再报确定结论", p50["available"] is False, p50["available"])

    path = os.path.join(HERE, "plans", "plan_31_50_C3.json")
    doc = json.load(open(path, encoding="utf-8"))
    chk("P0-5", "plan_31_50_C3.json 有 reliability 字段", "reliability" in doc,
        sorted(doc))
    chk("P0-5", "plan_31_50_C3.json 有 assumedDegSPerLap 字段",
        "assumedDegSPerLap" in doc, sorted(doc))
    chk("P0-5", "notes 点明外推", "外推" in (doc.get("notes") and "\n".join(doc["notes"]) or ""),
        doc.get("notes"))
    st = doc["best"]["stints"]
    beyond = [s for s in st if s["compound"] == "C3" and s["laps"] > 15]
    chk("P0-5", "外推段仍被推荐（超过标定胎龄 1–15，只写 notes 不拦）",
        bool(beyond), "C3 段 %r（标定 1–15）；reliability=%r"
        % (st, doc.get("reliability")))
    info("P0-5", "产物字段实测",
         "reliability=%r assumedDegSPerLap=%r best=%r cost=%r"
         % (doc.get("reliability"), doc.get("assumedDegSPerLap"), st,
            doc["best"]["totalCostS"]))
    return p25, p50


# ---------------------------------------------------------------- P1
def p1():
    # 全档不可行
    mods = {"C5": m("C5", 100.0, 0.10, wear=20.0)}     # 寿命 3.75 圈
    p = rs.plan_race(5, "C5", 31, models=mods, min_stint=4)
    chk("P1-4", "全档不可行 → available=False", p["available"] is False, p["available"])
    chk("P1-4", "best 为空且 candidates 为空",
        p["best"] is None and p["candidates"] == [], (p["best"], p["candidates"]))
    chk("P1-4", "理由逐档给出（含 0 停寿命/段长）",
        "寿命" in (p["reason"] or "") and "min_stint" not in (p["reason"] or ""),
        p["reason"])

    # 钳位归因：b<0 已不可能进方案；用二次负斜率验证按段归因
    mods = {"C5": m("C5", 100.0, None, kind="quadratic", alpha=-0.05, beta=0.0),
            "C4": m("C4", 100.5, 0.05)}
    p = rs.plan_race(25, "C5", 31, models=mods)
    note = [n for n in p["notes"] if "钳位" in n]
    c5laps = [s["laps"] for s in (p["best"]["stints"] if p["best"] else [])
              if s["compound"] == "C5"]
    chk("P1-1", "钳位说明按最优方案的段归因（点名 C5，圈数=该段长度）",
        bool(note) and c5laps and ("C5 %d 圈" % c5laps[0]) in note[0]
        and "C4" not in note[0],
        "note=%r；最优方案 C5 段圈数=%r" % (note, c5laps))
    chk("P1-1", "b<0 的起跑胎被拒、不会出现「起跑配方被钳位 N 圈」",
        rs.plan_race(25, "C5", 31,
                     models={"C5": m("C5", 100, -0.2),
                             "C3": m("C3", 99, 0.05)})["available"] is False, "")

    # predict_next_stop 两分支同口径
    mod = m("C5", 100.0, 0.30, age=(1, 25), wear=1.0)      # life=75 圈，不触发 cliff
    a = rs.predict_next_stop(5, 20, 5, "C5", model=mod, observed_loss_s_per_lap=0.3)
    b = rs.predict_next_stop(5, 20, 5, "C5", model=mod)
    chk("P1-3", "同一 0.3 s/圈 两分支 == 0.3×Σ1..15 = 36.0",
        a and b and abs(a["projectedLossRaw"] - b["projectedLossRaw"]) <= 0.01
        and abs(a["projectedLossRaw"] - 36.0) <= 0.01,
        (a and a["projectedLossRaw"], b and b["projectedLossRaw"]))
    chk("P1-3", "shouldPitSoon 一致", a and b and a["shouldPitSoon"] == b["shouldPitSoon"],
        (a and a["shouldPitSoon"], b and b["shouldPitSoon"]))
    info("P1-3", "两分支实测值",
         "实测分支 %.2f s / 模型分支 %.2f s（0.3×Σ1..15=36.0）"
         % (a["projectedLossRaw"], b["projectedLossRaw"]))

    # stints.json mtime 进缓存键（临时目录，不碰正式文件）
    d = tempfile.mkdtemp(prefix="audit_r3v_")
    try:
        os.makedirs(os.path.join(d, "fits"))
        shutil.copy(os.path.join(HERE, "fits", "v2_31_race_20261212.json"),
                    os.path.join(d, "fits"))
        shutil.copy(os.path.join(HERE, "stints.json"), os.path.join(d, "stints.json"))
        fits = os.path.join(d, "fits")
        before = tm.get_model(31, "C4", fits_dir=fits)
        doc = json.load(open(os.path.join(d, "stints.json"), encoding="utf-8"))
        for row in doc.get("fits") or []:
            if row.get("compound") == "medium_C4":
                row["degr_s_per_lap"] = 0.99
        with open(os.path.join(d, "stints.json"), "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False)
        st = os.path.getmtime(os.path.join(d, "stints.json"))
        os.utime(os.path.join(d, "stints.json"), (st + 10, st + 10))
        after = tm.get_model(31, "C4", fits_dir=fits)
        chk("P2-1", "stints.json mtime 变化后重读（0.30 → 0.99）",
            before["b"] == 0.30 and after["b"] == 0.99, (before["b"], after["b"]))
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- 残留（原报告已登记，本轮声称未涵盖）
def residues():
    # P0-1 的闸只认 linear：全程负斜率的二次模型照样能出"确定"方案
    mods = {"C5": m("C5", 100.0, None, kind="quadratic", alpha=-0.10, beta=0.001,
                    age=(1, 25), wear=3.0), "C4": m("C4", 100.5, 0.05)}
    p = rs.plan_race(25, "C5", 31, models=mods)
    chk("X1", "负斜率若被拟合成 quadratic 仍被接受（P0-1 闸只认 linear）",
        p["available"] is False,
        "available=%r best=%r reliability=%r"
        % (p["available"], p["best"] and p["best"]["stints"], p.get("reliability")))

    # P1-2 残留：marginalPitFrom 与 best.pitLaps 仍可冲突、且可 < min_stint
    q = rs.plan_race(25, "C5", 31, assume_deg_s_per_lap={"C5": 0.45, "C3": 0.05})
    chk("X2", "marginalPitFrom 与 best.pitLaps 自洽（不得同时给两个数）",
        q["marginalPitFrom"] is None
        or (q["best"] and q["marginalPitFrom"] in (q["best"]["pitLaps"] or [])),
        "marginalPitFrom=%r best.pitLaps=%r（min_stint=4）"
        % (q["marginalPitFrom"], q["best"] and q["best"]["pitLaps"]))


# ---------------------------------------------------------------- 自洽性
def hand_deg(cand, models):
    """独立手算：Σ max(0, b·k)，k > life 的圈 ×2。life 由 75/磨损 手算。"""
    tot = 0.0
    for s in cand["stints"]:
        mm = models[s["compound"]]
        wear = mm.get("wearPctPerLap")
        life = (75.0 / wear) if (wear and wear > 0) else None
        for k in range(1, int(s["laps"]) + 1):
            d = mm["b"] * k
            ch = 0.0 if d < 0 else d
            if life is not None and k > life:
                ch *= 2.0
            tot += ch
    return tot


def _hand_cost(cand, models, life, off_hand):
    tot = 0.0
    for s in cand["stints"]:
        mm = models[s["compound"]]
        for k in range(1, int(s["laps"]) + 1):
            d = mm["b"] * k
            ch = 0.0 if d < 0 else d
            if life.get(s["compound"]) is not None and k > life[s["compound"]]:
                ch *= 2.0
            tot += ch
        tot += s["laps"] * off_hand.get(s["compound"], 0.0)
    return tot + (cand["pitCostS"] or 0.0)


def self_consistency():
    """三组 (总圈数, 起跑胎, assume)：任取两条候选，成本差 == 手算差。"""
    real = {c: rs.get_model(31, c) for c in ("C3", "C4", "C5")}
    real_eff = {}
    for c, mm in real.items():
        real_eff[c] = dict(mm)
    real_eff["C5"]["b"] = 0.45      # assume dict 生效后的有效斜率
    real_eff["C3"]["b"] = 0.05
    real_eff["C4"]["b"] = 0.30
    syn = {"C5": m("C5", 100.0, 0.32, wear=12.0),
           "C4": m("C4", 100.7, 0.18, wear=18.0),
           "C3": m("C3", 101.2, 0.09, wear=30.0)}
    syn2 = {"C5": m("C5", 100.0, 0.30, wear=12.0),
            "C4": m("C4", 100.9, 0.25, wear=18.0),      # 原 b=-0.05，被 assume 改
            "C3": m("C3", 101.4, 0.08, wear=30.0)}

    cases = [
        ("实库维加斯", 25, "C5", {"C5": 0.45, "C3": 0.05}, real_eff, None),
        ("合成含 cliff", 30, "C5", None, syn, syn),
        ("合成 assume 起跑胎", 20, "C4", 0.25,
         {"C5": syn2["C5"], "C4": dict(syn2["C4"], b=0.25), "C3": syn2["C3"]}, syn2),
    ]
    for tag, laps, start, assume, eff, raw in cases:
        kw = {"models": raw} if raw is not None else {}
        p = rs.plan_race(laps, start, 31, assume_deg_s_per_lap=assume, **kw)
        if not p["available"]:
            chk("SCC", "%s 可算" % tag, False, p["reason"])
            continue
        life = {}
        for c, mm in eff.items():
            try:
                life[c] = tm.life_laps(mm, strict=False)
            except Exception:                                    # noqa: BLE001
                life[c] = None
        # 手算基线差：相对起跑胎；不可用时按契约取 0
        if p["compoundOffsetUsable"]:
            off = {c: eff[c]["a"] - eff[start]["a"] for c in eff}
        else:
            off = {}
        cands = [c for c in p["candidates"] if c["feasible"]]
        worst, det = 0.0, []
        for i in range(len(cands)):
            for j in range(i + 1, len(cands)):
                ci, cj = cands[i], cands[j]
                dcode = ci["totalCostS"] - cj["totalCostS"]
                dhand = _hand_cost(ci, eff, life, off) - _hand_cost(cj, eff, life, off)
                worst = max(worst, abs(dcode - dhand))
                det.append("%d/%d 停 code %.4f hand %.4f"
                           % (ci["stops"], cj["stops"], dcode, dhand))
        chk("SCC", "%s：任两候选成本差 == 手算差（cliff 含在内）" % tag,
            worst < 0.01, "max|Δ|=%.6f；%s" % (worst, "；".join(det[:3])))


# ---------------------------------------------------------------- 可复现
def _eq(a, b, tol=1e-9):
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a) == set(b) and all(_eq(a[k], b[k], tol) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_eq(x, y, tol) for x, y in zip(a, b))
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) <= tol
    return a == b


def reproducible():
    pdir = os.path.join(HERE, "plans")
    for name in sorted(os.listdir(pdir)):
        if not name.startswith("plan_") or not name.endswith(".json"):
            continue
        doc = json.load(open(os.path.join(pdir, name), encoding="utf-8"))
        laps = int(name.split("_")[2])
        comp = name.split("_")[3].split(".")[0]
        default = rs.plan_race(laps, comp, 31)
        chk("REPRO", "%s：默认参数重算与产物一致" % name,
            _eq(default, doc), "默认 available=%r，产物 available=%r"
            % (default["available"], doc.get("available")))
        hit = None
        for assume in (None, 0.45, {"C5": 0.45, "C3": 0.05}):
            if _eq(rs.plan_race(laps, comp, 31, assume_deg_s_per_lap=assume), doc):
                hit = assume
                break
        chk("REPRO", "%s：产物可通过「产物自己记录的」假设复现" % name,
            hit in (None,) or doc.get("assumedDegSPerLap") is not None,
            "实际需要 assume=%r，而产物里 assumedDegSPerLap=%r、reliability=%r"
            % (hit, doc.get("assumedDegSPerLap"), doc.get("reliability")))


# ---------------------------------------------------------------- 回归
def regressions():
    cases = [([os.path.join(HERE, "selftest.py")], "selftest.py"),
             ([os.path.join(HERE, "tests", "test_racestrategy.py")],
              "tests/test_racestrategy.py"),
             ([os.path.join(HERE, "tests", "test_tyre_model.py")],
              "tests/test_tyre_model.py"),
             ([os.path.join(HERE, "tests", "test_stint_fit.py")],
              "tests/test_stint_fit.py"),
             ([os.path.join(HERE, "racestrategy.py"), "--selftest"],
              "racestrategy.py --selftest")]
    for args, label in cases:
        try:
            r = subprocess.run([sys.executable] + args, cwd=HERE,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               timeout=600)
            out = r.stdout.decode("utf-8", "replace").strip().splitlines()
            chk("REG", label + " 全绿", r.returncode == 0,
                "exit=%d 末行=%s" % (r.returncode, out[-1] if out else ""))
        except Exception as e:                                   # noqa: BLE001
            chk("REG", label + " 全绿", False, repr(e))


def main():
    print("HEAD: ", end="")
    try:
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=HERE,
                              stdout=subprocess.PIPE).stdout.decode().strip()
        print(head)
    except Exception:                                            # noqa: BLE001
        print("(未知)")

    p0_1()
    p0_2()
    p0_3()
    p0_4_5()
    p1()
    residues()
    self_consistency()
    reproducible()
    regressions()

    bad = 0
    last = None
    for tag, ok, name, detail in ROWS:
        if tag != last:
            print("\n[%s]" % tag.rstrip("·"))
            last = tag
        if ok:
            print("  ✓ %s%s" % (name, "" if not detail else "  ← %s" % (detail,)))
        else:
            bad += 1
            print("  ✗ %s  ← %s" % (name, detail))
    total = sum(1 for r in ROWS if not r[0].endswith("·"))
    print("\n结果：%d 条判定，%d ✓ / %d ✗（另 %d 条只记录实测值）"
          % (total, total - bad, bad, len(ROWS) - total))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
