# -*- coding: utf-8 -*-
"""确定性策略数学：几停 + 第几圈进（纯函数、离线、可手算复算）。

和第一版（R1 那版）的区别，逐条对着审计缺陷写
--------------------------------------------
1. **掉速成本改成逐圈离散求和**，不再用 `degr × L²/2` 的积分：
   第 k 圈（胎龄 k）的计费 = `max(0, degrade_per_lap(model, k))`，
   整段 = Σ_{k=1..L} 这一项。差值实测见 `tests/test_racestrategy.py` 第 9 例。
2. **进站损失是显式参数** `pit_loss_s`（CLI `--pit-loss`），默认 22.0 只为兼容。
   任何函数体里都不再读模块常量当有效值。
3. **负退化一律钳位到 0**，钳位圈数记进每条候选的 `clampedLaps`（不许静默）。
   背景：R1 报告 §4.3，拉斯维加斯硬胎 C3 拟合 b = −0.129 s/圈（赛道演化 + 油量
   效应大于真实胎耗）。原样用会得出「胎越跑越快、永不进站」，策略层不接受。
4. **3 停已实现**（不是"限制到 2 停"）：`max_stops` 上限 3，k=3 时枚举 4 段，
   相邻两段不许同配方。4 段的组合数只有几百，代价可忽略；而"只到 2 停"会掩盖
   全距离赛（50 圈）下 3 停可能更优这件事。
5. 模型统一走 `tyre_model`（A 的接口）。它还没落地时用**同签名的临时桩**读
   `fits/*.json`（只读；不碰 garage.db、不碰 raw、不写任何拟合参数），
   并在 `notes` 里明说「当前是临时桩」。

成本口径（C 手算时按这个对）
--------------------------
- 单圈计费 `charge(k)`：
  · `d = degrade_per_lap(model, k)`（瞬时斜率，s/圈，**不钳位**）
  · `base = max(0.0, d)`（负值钳到 0，钳位圈数计入 `clampedLaps`）
  · `k > life`（过 cliff）→ `charge = 2 × base`，否则 `charge = base`
- 段成本 `degCostS = Σ charge(k)`，k = 1..L
- `pitCostS = 停站次数 × pit_loss_s`
- `totalCostS = degCostS + pitCostS`
- 0 停只在三条同时成立时才算候选：不短于 `min_stint`、寿命已知且 ≥ 全程、
  全程落在模型标定胎龄内。缺一条就不给 0 停（寿命未知、或要靠外推宣称
  "一套胎免费跑完"，都不算证据）。理由写进 `notes`。
- 约束：每段 ≥ `min_stint`；Σ圈数 == `total_laps`（断言）；相邻两段不同配方
  （`available_compounds` 只有一个配方时例外）；停站数 ≤ `max_stops`。

`predict_next_stop()` 是实时口径：他**当前的**掉速若持续，剩余圈要多损失多少
vs 进站代价；模型不可用时返回 `None`（不猜）。

`learn_ai_stops()` 只做事后对照，**不是预测**。

用法
    python racestrategy.py --compound C5 --laps 25            # 单车手算（维加斯 track 31）
    python racestrategy.py --compound C5 --laps 25 --pit-loss 30
    python racestrategy.py --raw raw/xxx.bin                 # 读起跑胎，出全车方案
    python racestrategy.py --selftest
旧接口 `predict(total_laps, comp, rates)` 已删：`rates` 那套（stints.json 的
旧常数当真理）正是本轮要拆掉的，请改用 `plan_race()`。
"""
import argparse
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import packets as pk            # noqa: E402
import tyre_labels as tl        # noqa: E402

HDR = struct.Struct("<dH")
PLAYER = 4

DEFAULT_PIT_LOSS_S = 22.0       # 只为兼容：真实值必须由调用方/CLI 传
MIN_STINT = 4                   # 一段胎至少跑几圈（否则数学会给出"1 圈就换"）
MAX_STOPS = 3                   # 本轮上限（任务书 §5）
CLIFF_WEAR_PCT = 75.0           # 磨损到 75% 视为该换（交给 tyre_model.life_laps）
CLIFF_MULT = 2.0                # 过 cliff 之后每圈掉速按这个倍数计
WINDOW_TOL_S = 1.5              # 同档停站次数里，成本在最优 +1.5s 内都算合理窗口
PIT_SOON_RATIO = 0.8            # 实时判据：多损失超过进站代价的 80% 就该考虑进

# 合法配方名的规范顺序（也用于把 available_compounds 排序成确定结果）
COMPOUND_ORDER = ["C0", "C1", "C2", "C3", "C4", "C5", "C6", "半雨胎", "全雨胎"]


# ---------------------------------------------------------------- 轮胎模型入口
# A 的接口（任务书 §5 A）：
#   get_model(track_id, compound, *, conditions=None, fits_dir=None) -> dict
#   predict_loss(model, age_from, age_to) -> float|None
#   degrade_per_lap(model, age) -> float|None       # 瞬时斜率，不钳位
#   life_laps(model, cliff_wear_pct=75.0) -> float|None
try:
    import tyre_model as _tm                    # noqa: F401  A 落地后自动优先用
    MODEL_SOURCE = "tyre_model"
except ImportError:                             # pragma: no cover - 过渡期
    _tm = None
    MODEL_SOURCE = "stub(fits/)"


class _Stub:
    """临时桩：签名与契约一致，只读 `fits/*.json`。

    只为让本模块在 A 落地前能开发/测试/自证。它**不写**任何文件，也不读
    stints.json（那是旧标定，本轮明确不许当真理）。
    """

    _cache = {}

    @staticmethod
    def _dir(fits_dir):
        return os.path.abspath(fits_dir or os.path.join(HERE, "fits"))

    @classmethod
    def _load(cls, fits_dir):
        d = cls._dir(fits_dir)
        try:
            names = sorted(n for n in os.listdir(d) if n.endswith(".json"))
            stamp = tuple((n, os.path.getmtime(os.path.join(d, n))) for n in names)
        except OSError:
            return []
        hit = cls._cache.get(d)
        if hit and hit[0] == stamp:
            return hit[1]
        out = []
        for n in names:
            try:
                with open(os.path.join(d, n), encoding="utf-8") as f:
                    out.append(json.load(f))
            except (OSError, ValueError):
                continue
        cls._cache[d] = (stamp, out)
        return out

    @staticmethod
    def get_model(track_id, compound, *, conditions=None, fits_dir=None):
        cid = tl.actual_id_of(compound)
        name = tl.actual_name(cid) if cid is not None else None
        if name is None:
            return {"available": False, "kind": "none", "legacy": False,
                    "reason": "非法配方名 %r（只认 C0–C6 / 半雨胎 / 全雨胎）" % (compound,)}
        for blob in _Stub._load(fits_dir):
            tid = blob.get("trackId", blob.get("track_id"))
            if tid is not None and str(tid) != str(track_id):
                continue
            for fit in blob.get("fits") or []:
                if not isinstance(fit, dict):
                    continue
                fc = fit.get("compoundName") or tl.actual_name(fit.get("compoundId"))
                if fc != name:
                    continue
                return _Stub._as_model(fit, blob, name)
        return {"available": False, "kind": "none", "legacy": False,
                "reason": "%s 在 track %s 没有标定（fits/ 里没有该配方的模型）"
                          % (name, track_id)}

    @staticmethod
    def _as_model(fit, blob, name):
        lin = fit.get("linear") or {}
        quad = fit.get("quadratic") or {}
        chosen = fit.get("chosen")
        kind = chosen if chosen in ("linear", "quadratic") else "none"
        cliff = fit.get("cliff") or {}
        base = {
            "compound": name, "trackId": fit.get("trackId"),
            "kind": kind, "legacy": False, "_stub": True,
            "a": lin.get("a"), "b": lin.get("b"),
            "alpha": quad.get("alpha"), "beta": quad.get("beta"),
            "confidence": fit.get("confidence"),
            "sampleLaps": fit.get("nLaps"),
            "ageRange": list(fit.get("ageRange") or []),
            "modelVersion": fit.get("modelVersion") or blob.get("modelVersion"),
            "source": fit.get("source"), "commit": fit.get("commit"),
            # 桩专用（契约之外）：只用来算 life_laps，不进 notes 之外任何判断
            "wearPctPerLap": cliff.get("wearPctPerLap"),
        }
        if fit.get("insufficient"):
            base.update({"available": False, "reason": "样本不足（insufficient=True）"})
            return base
        if kind == "none":
            base.update({"available": False, "reason": "拟合没有选出线性/二次模型"})
            return base
        if kind == "linear" and base["b"] is None:
            base.update({"available": False, "reason": "线性模型缺 b"})
            return base
        if kind == "quadratic" and base["alpha"] is None:
            base.update({"available": False, "reason": "二次模型缺 alpha"})
            return base
        base.update({"available": True, "reason": ""})
        return base

    @staticmethod
    def degrade_per_lap(model, age):
        kind = (model or {}).get("kind")
        if kind == "linear":
            b = model.get("b")
            return None if b is None else float(b)
        if kind == "quadratic":
            alpha = model.get("alpha")
            if alpha is None:
                return None
            return float(alpha) + 2.0 * float(model.get("beta") or 0.0) * float(age)
        return None

    @staticmethod
    def predict_loss(model, age_from, age_to):
        kind = (model or {}).get("kind")
        a, b = float(age_from), float(age_to)
        if kind == "linear":
            v = model.get("b")
            return None if v is None else float(v) * (b - a)
        if kind == "quadratic":
            alpha = model.get("alpha")
            if alpha is None:
                return None
            beta = float(model.get("beta") or 0.0)
            return float(alpha) * (b - a) + beta * (b * b - a * a)
        return None

    @staticmethod
    def life_laps(model, cliff_wear_pct=75.0):
        """桩：只认拟合里真实存在的磨损率；没有就 None（绝不回头去翻 stints.json）。"""
        if not isinstance(model, dict):
            return None
        wear = model.get("wearPctPerLap")
        if isinstance(wear, (int, float)) and not isinstance(wear, bool) and wear > 0:
            return float(cliff_wear_pct) / float(wear)
        return None


_IMPL = _tm if _tm is not None else _Stub
_MODEL_ERRORS = (TypeError, KeyError, ValueError, AttributeError)


def get_model(track_id, compound, *, conditions=None, fits_dir=None):
    """配方 → 统一模型 dict。真接口优先，缺失时走临时桩。"""
    return _IMPL.get_model(track_id, compound, conditions=conditions,
                           fits_dir=fits_dir)


def degrade_per_lap(model, age):
    """瞬时掉速（s/圈，**不钳位**）。拿不到就 None。"""
    return _IMPL.degrade_per_lap(model, age)


def predict_loss(model, age_from, age_to):
    """相对掉速（不含 a）。可以是负数。拿不到就 None。"""
    return _IMPL.predict_loss(model, age_from, age_to)


def life_laps(model, cliff_wear_pct=CLIFF_WEAR_PCT, strict=True):
    """到 cliff（默认 75% 磨损）的圈数。拿不到就 None —— 不许拿旧常数兜。

    `strict=False` 只给"零停门槛"用：那里另有"全程必须在标定胎龄内"的硬判据，
    不需要再用 1.5 倍外推闸卡一次（两道闸叠在一起会把合法零停也杀掉）。
    """
    try:
        v = _IMPL.life_laps(model, cliff_wear_pct=cliff_wear_pct, strict=strict)
    except _MODEL_ERRORS:
        return None
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


# ---------------------------------------------------------------- 单圈计费
def _slope_from_fields(model, age):
    """契约字段直读，作为真接口缺值时的退路（同一条公式，不是另一套模型）。"""
    kind = (model or {}).get("kind")
    if kind == "linear":
        b = model.get("b")
        return None if b is None else float(b)
    if kind == "quadratic":
        alpha = model.get("alpha")
        if alpha is None:
            return None
        return float(alpha) + 2.0 * float(model.get("beta") or 0.0) * float(age)
    return None


def _raw_slope(model, age):
    """瞬时斜率：真接口优先；它给 None/报错时按契约字段直读（外推）。"""
    try:
        v = degrade_per_lap(model, age)
    except _MODEL_ERRORS:
        v = None
    if v is None:
        v = _slope_from_fields(model, age)
    return None if v is None else float(v)


def _delta_t(model, age):
    """Δ t(age) − Δ t(0)：到这一圈为止，**累计**比新胎慢多少秒。

    线性 Δt = a + b·age。**注意 a 只在"整场用同一套配方"时才抵消**：一旦方案要换
    配方，a 的差就是真实的圈速差（维加斯 C5 与 C3 的 a 差 ≈1.5 s/圈），必须进成本。
    所以这里只算 b·age（纯退化），a 的差由 `_compound_offset()` 单独加，
    这样报价单能把"基线差"和"退化"分开给人看。
    二次 Δt = α·age + β·age²。取不到模型 → None。

    🔴 2026-12-12 集成修正：上一版把 `degrade_per_lap()`（**瞬时斜率**，线性时就是
    常数 b）当成"这一圈要付的秒数"来逐圈相加，于是 25 圈的成本被算成 b×25，
    而真正的时间账是 Σ b·k = b·L(L+1)/2 —— 少了约 L/2 倍。后果很实际：0.45 s/圈
    的红胎被算得"跑 25 圈只亏 11 秒"，于是推荐 6 圈就进站（真正的最优在 10–12 圈）。
    单圈计费必须用 Δt(age)，不是斜率。
    """
    if not isinstance(model, dict):
        return None
    kind = model.get("kind")
    age = float(age)
    b = _as_num(model.get("b"))
    alpha = _as_num(model.get("alpha"))
    beta = _as_num(model.get("beta"))
    if kind == "quadratic" and alpha is not None and beta is not None:
        return alpha * age + beta * age * age
    if b is not None:
        return b * age
    if alpha is not None:                          # 二次但没有 kind
        return alpha * age + (beta or 0.0) * age * age
    d = _raw_slope(model, age)                     # 最后兜底：按斜率当常量
    return None if d is None else d * age


def _effective_slope(model):
    """模型在"新胎阶段"的有效斜率（s/圈）。二次 = α + 2β·1；线性就是 b。

    只看 b 会漏掉"二次但整条曲线都为负"的模型 —— 三轮复核 X1 用例就是这么漏的。
    """
    if not isinstance(model, dict):
        return 0.0
    alpha = _as_num(model.get("alpha"))
    beta = _as_num(model.get("beta"))
    if model.get("kind") == "quadratic" and alpha is not None:
        return alpha + 2.0 * (beta or 0.0)
    return _as_num(model.get("b")) or 0.0


def _compound_offset(model, ref_model):
    """该配方相对起跑配方的基线圈速差（秒/圈）= a_c − a_ref。

    🔴 2026-12-12 三轮审计 P0-2：原实现把 a 当"跨方案互相抵消"直接丢掉，于是
    「C3 4 圈 + C4 21 圈」被算得和「C3 13 + C2 12」同价 —— 而后者在含 a 的真账上
    快 13.9 s。换配方的方案必须带上配方基线差。
    拿不到 a（旧标定 / 桩）→ 0，并把 `offsetAssumed` 记在模型上，由上层写进 notes。
    """
    a_c = _as_num((model or {}).get("a"))
    a_r = _as_num((ref_model or {}).get("a"))
    if a_c is None or a_r is None:
        return 0.0
    return a_c - a_r


def _lap_charge(model, age, life):
    """单圈计时损失。返回 (charge, clamped, cliffed)；模型无值 → (None, False, False)。

    charge = max(0, Δt(age))，age > life 时再 × CLIFF_MULT。负值钳到 0 并打 clamped。
    """
    d = _delta_t(model, age)
    if d is None:
        return None, False, False
    clamped = d < 0
    base = 0.0 if d < 0 else d
    cliffed = life is not None and age > life
    return (base * CLIFF_MULT if cliffed else base), clamped, cliffed


def stint_breakdown(model, laps, life=None, base_offset=0.0):
    """一段 stint 的逐圈账（C 对账用这个，别自己再积一次分）。

    `base_offset` 是"这套配方相对起跑配方的基线差"（秒/圈，见 `_compound_offset`），
    每一圈都要付，所以 `cost = Σ charge + laps × base_offset`；退化部分单独记在
    `degradeCost`，方便报价单把「换配方」和「跑旧了」分开看。

    返回 {"compound","laps","lifeLaps","cost","degradeCost","baseOffsetS",
          "clampedLaps","cliffLaps","missingLaps","perLap"}。
    """
    n = int(laps)
    off = float(base_offset or 0.0)
    per, cost = [], 0.0
    clamped = cliffed = missing = 0
    for age in range(1, n + 1):
        ch, cl, cf = _lap_charge(model, age, life)
        if ch is None:
            missing += 1
            ch = 0.0
        per.append(ch)
        cost += ch
        clamped += 1 if cl else 0
        cliffed += 1 if cf else 0
    degrade = cost
    cost = degrade + n * off
    return {"compound": (model or {}).get("compound"),
            "laps": n, "lifeLaps": life, "cost": cost,
            "degradeCost": degrade, "baseOffsetS": n * off,
            "clampedLaps": clamped, "cliffLaps": cliffed,
            "missingLaps": missing, "perLap": per}


def stint_cost(model, laps, life=None, base_offset=0.0):
    """一段 stint 的累计时间成本（秒）= Σ 单圈计费 + 基线差（离散，不是积分）。"""
    return stint_breakdown(model, laps, life, base_offset)["cost"]


# ---------------------------------------------------------------- 方案枚举
def _rank(compound):
    return COMPOUND_ORDER.index(compound) if compound in COMPOUND_ORDER else 99


def _canon_compound(value):
    """各种写法 → 规范配方名（"C5"）。视觉名（"软"/"黄"）返回 None。"""
    cid = tl.actual_id_of(value)
    return tl.actual_name(cid) if cid is not None else None


def _split_options(total, stops, min_stint):
    """把 total 圈拆成 stops+1 段、每段 ≥ min_stint 的所有长度组合。"""
    n = stops + 1
    if n == 1:
        if total >= min_stint:
            yield (total,)
        return

    def rec(idx, remain, acc):
        left = n - idx
        if left == 1:
            if remain >= min_stint:
                yield tuple(acc + [remain])
            return
        for length in range(min_stint, remain - min_stint * (left - 1) + 1):
            for got in rec(idx + 1, remain - length, acc + [length]):
                yield got

    for got in rec(0, total, []):
        yield got


def _compound_seqs(start, comps, n):
    """n 段、首段 = start、相邻两段不同配方的序列（只有一种配方时允许连续）。"""
    order = sorted(set(list(comps) + [start]), key=_rank)
    if n <= 1:
        return [(start,)]
    if len(order) == 1:
        return [(start,) * n]
    out = []

    def rec(acc):
        if len(acc) == n:
            out.append(tuple(acc))
            return
        for c in order:
            if c != acc[-1]:
                rec(acc + [c])

    rec([start])
    return out


def _plan_quality(lens, seq, life_map):
    """成本打平时的次级排序键：(越过 cliff 的圈数, ΣL²)。

    负退化被钳位后成本会大量打平（维加斯就是），只按成本挑会在"最差的拆分"上
    定住（比如一停只跑 4 圈就换）。所以打平时：先少越过 cliff，再优先均衡分段。
    """
    overrun, balance = 0, 0
    for compound, length in zip(seq, lens):
        balance += length * length
        life = life_map.get(compound)
        if life is not None and length > life:
            overrun += length - int(life)
    return overrun, balance


def _candidate(stops, lens, seq, parts, pit_loss_s):
    pit, acc = [], 0
    for length in lens[:-1]:
        acc += length
        pit.append(acc)
    deg = sum(p["degradeCost"] for p in parts)
    off = sum(p["baseOffsetS"] for p in parts)
    return {"stops": stops, "pitLaps": pit,
            "stints": [{"compound": c, "laps": int(length)}
                       for c, length in zip(seq, lens)],
            "degCostS": deg, "baseOffsetS": off, "pitCostS": stops * pit_loss_s,
            "totalCostS": deg + off + stops * pit_loss_s,
            "clampedLaps": sum(p["clampedLaps"] for p in parts),
            "feasible": True, "whyInfeasible": None}


def _unavailable(track_id, total_laps, compound, pit_loss_s, reason, notes=None):
    return {"available": False, "reason": reason,
            "trackId": track_id, "totalLaps": total_laps,
            "startCompound": compound, "pitLossS": pit_loss_s,
            "modelVersion": None, "candidates": [], "best": None,
            "window": None, "marginalPitFrom": None,
            "notes": list(notes or [])}


def _pick_compounds(start, available_compounds, models, notes):
    """确定这一场真正可用的配方集合（起跑胎必须在里面）。"""
    if available_compounds is not None:
        cands = []
        for raw in available_compounds:
            c = _canon_compound(raw)
            if c is None:
                notes.append("available_compounds 里的 %r 不是合法配方名，已忽略" % (raw,))
            elif c not in cands:
                cands.append(c)
    elif models is not None:
        cands = sorted({c for c in (_canon_compound(k) for k in models) if c}, key=_rank)
    else:
        cands = list(COMPOUND_ORDER)
    if start not in cands:
        cands.append(start)
    return sorted(set(cands), key=_rank)


# ---------------------------------------------------------------- 主入口
def _as_num(v):
    """数字就返回 float，其它（含 bool/None/字符串）返回 None。"""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def comps_of(start, available_compounds, models):
    """本场可用的配方列表（按软硬排序）。"""
    return _pick_compounds(start, available_compounds, models, [])


def _resolve_models(comps, start, track_id, models, conditions, fits_dir,
                    assume_deg_s_per_lap):
    """把每个配方解析成模型 dict。返回 (model_map, life_map, missing, stubbed, start_why)。

    从 `plan_race` 里拆出来的（它原来 130 行，超过 lint 的 120 行闸）。
    `models` 给了就走注入（测试用），否则调 `tyre_model.get_model`。
    """
    model_map, life_map, missing, stubbed = {}, {}, [], []
    neg_why = []
    start_why = ""
    assume = _as_num(assume_deg_s_per_lap)
    assume_map = assume_deg_s_per_lap if isinstance(assume_deg_s_per_lap, dict) else {}
    for c in comps:
        m = (models or {}).get(c) if models is not None else \
            get_model(track_id, c, conditions=conditions, fits_dir=fits_dir)
        ok, why = _model_ok(m)
        if not ok:
            missing.append(c)
            if c == start:
                start_why = why
            continue
        # 三轮审计 P0-3：原来对所有负斜率配方套同一个假设值，等于把白胎也说成 0.45，
        # 直接毁掉「换配方」这条路径。现在：float 只作用于起跑胎；dict 才按配方给。
        per_c = _as_num(assume_map.get(c)) if assume_map else None
        if per_c is None and assume and c == start:
            per_c = assume
        if per_c and per_c > 0 and (_as_num(m.get("b")) or 0) <= 0 \
                and m.get("kind") == "linear":
            m = dict(m)
            m["_bRaw"] = m.get("b")          # 原始（负）斜率：可靠性判定要用它
            m["b"] = per_c
            m["_assumed"] = True
        if not m.get("_assumed") and _effective_slope(m) <= 0:
            # 负斜率不是"胎越跑越快"，是油量/赛道演化没扣干净（第一轮报告）。
            # 把它钳成 0 拿去优化，等于告诉程序"这套胎不要钱" —— 优化器会立刻
            # 把几十圈塞给它。三轮审计实测：钳 0 会推荐「C5 4 圈 + C3 21 圈」。
            # 所以直接判该配方不可用于规划，并说明怎么才可用。
            neg_why.append("%s（实测 %+.3f s/圈）" % (c, _as_num(m.get("b")) or 0))
            missing.append(c)
            if c == start:
                start_why = ("起跑配方 %s 的实测掉速为负（%+.3f s/圈），不是「胎越跑越快」，"
                             "而是油量/赛道演化没扣净。要出策略请给 --assume-deg（或重测）"
                             % (c, _as_num(m.get("b")) or 0))
            continue
        model_map[c] = m
        # 三轮审计 P1-5：0 停用 loose 寿命、候选段用 strict 寿命，两道闸口径不一致，
        # 结果 cliff×2 在维加斯两套胎上永不生效。统一用 loose（覆盖另行检查）。
        life_map[c] = life_laps(m, strict=False)
        if m.get("_stub"):
            stubbed.append(c)
    return model_map, life_map, missing, stubbed, start_why


def plan_race(total_laps, start_compound, track_id, *, pit_loss_s=DEFAULT_PIT_LOSS_S,
              available_compounds=None, max_stops=MAX_STOPS, min_stint=MIN_STINT,
              models=None, fits_dir=None, conditions=None,
              assume_deg_s_per_lap=None):
    """算这一场该怎么停：0..max_stops 每种停站次数的最优方案 + 窗口 + 边际站。

    `models` 是给测试用的注入口（{配方名: 模型 dict}），不走 IO；不给就调
    `get_model(track_id, 配方)`。整个函数除了取模型那一步，不碰文件、不读库。
    `available=False` 一律"拒绝出结果"，不套别的赛道、不套旧标定。

    `assume_deg_s_per_lap`：当实测斜率 ≤0（被油量与赛道演化污染，见第一轮报告）时，
    允许按给定正斜率再算一份对照方案，结果里 `assumedDegSPerLap` 会标出来。
    这是"如果真实胎耗按经验值"的敏感性，**不是实测值**，不许当成预测。
    """
    notes = []
    try:
        total = int(total_laps)
    except (TypeError, ValueError):
        return _unavailable(track_id, total_laps, start_compound, pit_loss_s,
                            "total_laps 不是整数：%r" % (total_laps,))
    if total < 1:
        return _unavailable(track_id, total, start_compound, pit_loss_s,
                            "total_laps=%r 非法" % (total_laps,))
    if not isinstance(pit_loss_s, (int, float)) or isinstance(pit_loss_s, bool) \
            or pit_loss_s < 0:
        return _unavailable(track_id, total, start_compound, pit_loss_s,
                            "pit_loss_s=%r 非法（必须是 ≥0 的秒数）" % (pit_loss_s,))
    try:
        ms = int(max_stops)
        mist = int(min_stint)
    except (TypeError, ValueError):
        return _unavailable(track_id, total, start_compound, pit_loss_s,
                            "max_stops / min_stint 不是整数")
    if mist < 1:
        return _unavailable(track_id, total, start_compound, pit_loss_s,
                            "min_stint=%r 非法（至少 1 圈）" % (min_stint,))
    if ms < 0:
        return _unavailable(track_id, total, start_compound, pit_loss_s,
                            "max_stops=%r 非法（不能为负）" % (max_stops,))
    if ms > MAX_STOPS:
        notes.append("max_stops=%d 超过本轮上限 %d，按 %d 算（任务书 §5）"
                     % (ms, MAX_STOPS, MAX_STOPS))
        ms = MAX_STOPS
    if not isinstance(pit_loss_s, float):
        pit_loss_s = float(pit_loss_s)

    start = _canon_compound(start_compound)
    if start is None:
        return _unavailable(track_id, total, start_compound, pit_loss_s,
                            "非法配方名 %r：只认 %s（'软/中/硬'是视觉名，推不出物理配方）"
                            % (start_compound, "/".join(COMPOUND_ORDER)))

    model_map, life_map, missing, stubbed, start_why = _resolve_models(
        comps_of(start, available_compounds, models), start, track_id, models,
        conditions, fits_dir, assume_deg_s_per_lap)
    comps = comps_of(start, available_compounds, models)

    if start not in model_map:
        return _unavailable(track_id, total, start, pit_loss_s,
                            "起跑配方 %s 无可用模型：%s" % (start, start_why or "未标定"),
                            notes)
    usable = [c for c in comps if c in model_map]
    if missing:
        notes.append("这些配方没有可用模型，不参与枚举：%s" % "/".join(missing))
    if stubbed:
        notes.append("配方 %s 用的是临时桩（tyre_model.py 未落地，只读 fits/），"
                     "不是正式接口" % "/".join(stubbed))
    if len(usable) < len(comps):
        notes.append("本场可用的配方只有 %s" % "/".join(usable))

    offsets, off_ok, off_why = _offsets_usable(model_map, usable, start)
    if off_ok:
        notes.append("成本含配方基线差（相对起跑胎 %s）：%s"
                     % (start, "、".join("%s %+0.2f s/圈" % (c, v)
                                        for c, v in sorted(offsets.items()) if v)))
    else:
        notes.append("换配方方案的成本**只含退化差、不含配方基线差**（%s）。"
                     "要放进基线差，得在同一份练习里同油量下各跑一段再标定。" % off_why)
    families, blocked = _enumerate(total, start, usable, model_map, life_map,
                                   ms, mist, pit_loss_s, notes, offsets)
    cands = _collect(families, ms)
    if not any(c["feasible"] for c in cands):
        # 三轮审计 P1-4：以前会出现 available=True + best.feasible=False + 空 stints，
        # 消费方拿不到任何能用的东西却以为"有结论"。全被拒就是没有结论。
        return _unavailable(track_id, total, start, pit_loss_s,
                            "没有可行方案：%s"
                            % "；".join([c.get("whyInfeasible") or "圈数不够拆段"
                                        for c in cands] or blocked or ["圈数不够拆段"]),
                            notes)
    ver = model_map[start].get("modelVersion")
    versions = sorted({str(model_map[c].get("modelVersion")) for c in usable
                       if model_map[c].get("modelVersion")})
    if len(versions) > 1:
        notes.append("各配方模型版本不尽相同：%s" % "、".join(versions))
    if not cands:
        return _unavailable(track_id, total, start, pit_loss_s,
                            "无任何可行方案：%s" % "；".join(blocked or ["圈数不够拆段"]),
                            notes)

    return _result(track_id, total, start, pit_loss_s, ver, cands, families, notes,
                   model_map, life_map, ms, mist, offsets, off_ok,
                   assume_deg_s_per_lap, usable)


def _result(track_id, total, start, pit_loss_s, ver, cands, families, notes,
            model_map, life_map, ms, mist, offsets, off_ok, assume, usable):
    """收尾：算窗口/边际站、补 notes、拼最终返回体（从 plan_race 拆出来降行数）。"""
    best = cands[0]
    window, marginal = None, None
    if best["feasible"]:
        # 0 停没有停站圈可给区间 → None（不要拿"第 20 圈"这种假窗口糊弄）
        if best["stops"] > 0:
            window = _window(families.get(best["stops"]), best["totalCostS"])
        marginal = _marginal(total, model_map[start], life_map[start], pit_loss_s)
        if marginal is not None and marginal < mist:
            notes.append("边际判据给出的第 %d 圈早于最小段长 %d，与停站方案不自洽 → 不采纳"
                         % (marginal, mist))
            marginal = None
        if marginal is None:
            worst = max([(_lap_charge(model_map[start], lap, life_map[start])[0] or 0.0)
                         for lap in range(1, total)] or [0.0])
            notes.append("边际判据不触发：起跑胎每圈最多多损失 %.2f s（× 剩余圈）始终没超过"
                         "一次进站 %.1f s。该判据只看同一套胎继续跑，不含换配方的收益"
                         % (worst, pit_loss_s))
    notes.extend(_plan_notes(start, best, cands, model_map, life_map, ms, mist))
    reliability, degraded = _reliability(start, usable, model_map, assume)
    if assume:
        notes.append("本次用了假设掉速（%s）：这是敏感性分析，不是实测值"
                     % (", ".join("%s %+.2f s/圈" % (k, v) for k, v in sorted(assume.items()))
                        if isinstance(assume, dict) else "%+.2f s/圈（仅起跑胎）" % assume))
    if degraded:
        notes.insert(0, "⚠ 可靠性 %s：%s" % (reliability, "；".join(degraded)))
    return {"available": True, "reason": "",
            "trackId": track_id, "totalLaps": total, "startCompound": start,
            "pitLossS": float(pit_loss_s), "modelVersion": ver,
            "reliability": reliability, "degradedReasons": degraded,
            "compoundOffsetS": offsets, "compoundOffsetUsable": off_ok,
            "assumedDegSPerLap": (assume if isinstance(assume, dict)
                                  else (_as_num(assume) or None)),
            "candidates": cands, "best": best, "window": window,
            "marginalPitFrom": marginal, "notes": notes}


def _collect(families, max_stops):
    """把各档最优摊平成 candidates（可行在前、按总成本升序）。"""
    cands = []
    for k in range(max_stops + 1):
        fam = families.get(k)
        if fam and fam["best"] is not None:
            cands.append(fam["best"])
        elif fam and fam["rejected"]:
            cands.append({"stops": k, "pitLaps": [], "stints": [],
                          "degCostS": None, "pitCostS": None, "totalCostS": None,
                          "clampedLaps": 0, "feasible": False,
                          "whyInfeasible": fam["rejected"]})
    cands.sort(key=lambda c: (0 if c["feasible"] else 1,
                              c["totalCostS"] if c["feasible"] else 0.0, c["stops"]))
    return cands


def _offsets_usable(model_map, usable, start=None):
    """配方基线差能不能用。返回 (offsets dict, usable: bool, reason)。

    为什么要这么小心（2026-12-13 三轮审计 P0-2 的落地判断）：
    `a` 是各次拟合**自己的**截距，只有在"同一份数据、同样的油量/赛道状态"下才可比。
    实测维加斯：C5 a=98.85（本场 raw）、C3 a=99.59（同一份 raw）→ 差 +0.74 s/圈，
    可信；但 C4 只有 stints.json 的旧标定（没有 a）→ 若强行给 0，就会凭空产生
    −98.85 s/圈的荒谬偏移（实测把 25 圈方案算成 −1967 s）。
    所以判据是「**全部**参战配方都有正的 a，且来源一致」，否则全部按 0 处理并明说。
    """
    if not usable:
        return {}, False, "没有可用配方"
    srcs = set()
    for c in usable:
        m = model_map.get(c) or {}
        a = _as_num(m.get("a"))
        if a is None or a <= 0:
            return {}, False, "配方 %s 没有可用的基准圈速 a（旧标定只给了斜率）" % c
        srcs.add(str(m.get("source") or ""))
    if len(srcs) > 1:
        return {}, False, "各配方标定来源不同（%s），基准圈速不可比" % "、".join(sorted(srcs))
    # 基准必须是**起跑胎**（参考系），不是最软的那套 —— 否则 notes 说"相对起跑胎"、
    # 数字却相对别的胎（三轮复核实测：巴西 C3 起跑时报出自己 +0.575 的荒谬偏移）。
    ref_m = model_map.get(start if start is not None else usable[0]) or {}
    ref = _as_num(ref_m.get("a"))
    if ref is None or ref <= 0:
        return {}, False, "起跑配方 %s 没有基准圈速 a" % (start or usable[0])
    return {c: _compound_offset(model_map.get(c), {"a": ref}) for c in usable}, True, ""


def _model_ok(model):
    if not isinstance(model, dict):
        return False, "没有模型 dict"
    if not model.get("available"):
        return False, model.get("reason") or "模型不可用"
    if (model.get("kind") or "none") == "none":
        return False, "模型类型 none（没有可用拟合）"
    return True, ""


def _enumerate(total, start, comps, model_map, life_map, max_stops, min_stint,
               pit_loss_s, notes, offsets=None):
    """枚举 0..max_stops 每种停站次数下的最优方案。返回 (families, blocked)。"""
    families, blocked = {}, []
    cache = {}

    def seg(compound, laps):
        key = (compound, laps)
        if key not in cache:
            cache[key] = stint_breakdown(
                model_map[compound], laps, life_map[compound],
                (offsets or {}).get(compound, 0.0))
        return cache[key]

    for k in range(max_stops + 1):
        n = k + 1
        if k == 0:
            why = _zero_stop_block(start, total, model_map, life_map, min_stint)
            if why:
                blocked.append(why)
                notes.append(why)
                continue
        if total < n * min_stint:
            why = ("%d 停要 %d 段 × 至少 %d 圈 = %d 圈，赛程只有 %d 圈"
                   % (k, n, min_stint, n * min_stint, total))
            blocked.append(why)
            notes.append(why)
            continue
        seqs = _compound_seqs(start, comps, n)
        if not seqs:
            why = "%d 停找不到合法配方序列（可用配方只有 %s）" % (k, "/".join(comps))
            blocked.append(why)
            notes.append(why)
            continue
        best, firsts, rejected = None, [], None
        for lens in _split_options(total, k, min_stint):
            for seq in seqs:
                parts = [seg(c, length) for c, length in zip(seq, lens)]
                if any(p["missingLaps"] for p in parts):
                    rejected = "模型对某些胎龄没有值（缺值圈数 %d），不静默补 0" % \
                               sum(p["missingLaps"] for p in parts)
                    continue
                cand = _candidate(k, lens, seq, parts, pit_loss_s)
                assert sum(s["laps"] for s in cand["stints"]) == total, \
                    "Σ圈数 %r != %d" % (cand["stints"], total)
                cand["_quality"] = _plan_quality(lens, seq, life_map)
                firsts.append((lens[0], cand["totalCostS"]))
                if best is None or (cand["totalCostS"], cand["_quality"], cand["pitLaps"]) \
                        < (best["totalCostS"], best["_quality"], best["pitLaps"]):
                    best = cand
        if best is not None:
            best.pop("_quality", None)
        families[k] = {"best": best, "firsts": firsts, "rejected": rejected}
    return families, blocked


def _zero_stop_block(start, total, model_map, life_map, min_stint):
    """0 停能不能算候选。返回 None 表示可以，否则返回不可行理由。

    三条都要满足，缺一条就不给 0 停（宁可少给方案，也不给"永不进站"）：
      1. 这一段不短于 min_stint；
      2. 寿命已知且 ≥ 全程（拟合里没有磨损数据 → cliff 无定义 → 无证据）；
      3. 全程落在标定胎龄范围内 —— 拿 15 圈的斜率外推到 25 圈还宣称"免费跑完"，
         是这轮最该防的那种"负退化变免费圈速"。
    """
    life = life_map.get(start)
    if life is None:                 # 严格档判不出，退一步看"不算外推闸"的寿命
        life = life_laps(model_map.get(start) or {}, strict=False)
    if total < min_stint:
        return "0 停的唯一段只有 %d 圈，短于 min_stint=%d" % (total, min_stint)
    if life is None:
        return ("起跑配方 %s 没有寿命信息（拟合里没有磨损数据，cliff 无定义），"
                "不能假设一套胎跑完 %d 圈 → 不给 0 停" % (start, total))
    if life < total:
        return "起跑配方 %s 寿命 %.1f 圈 < 赛程 %d 圈 → 0 停物理不可行" % (start, life, total)
    rng = (model_map.get(start) or {}).get("ageRange") or []
    if len(rng) == 2 and rng[1] is not None and total > rng[1]:
        return ("0 停要把 %s 一路跑到 %d 圈，但模型标定胎龄只到 %s–%s："
                "靠外推宣称零停无依据 → 不给 0 停" % (start, total, rng[0], rng[1]))
    return None


def _window(family, best_total):
    """同档停站次数里 total ≤ best+1.5s 的停站圈区间（首停圈的最小/最大值）。"""
    if not family or not family["firsts"]:
        return None
    good = [f for f, tot in family["firsts"] if tot <= best_total + WINDOW_TOL_S]
    return [min(good), max(good)] if good else None


def _marginal(total, model, life, pit_loss_s):
    """边际站：第 L 圈「多跑一圈的掉速 × 剩余圈数」超过一次进站代价 → 该进了。"""
    for lap in range(1, total):
        charge, _cl, _cf = _lap_charge(model, lap, life)
        if charge is None:
            continue
        if charge * (total - lap) > pit_loss_s:
            return lap
    return None


def _reliability(start, usable, model_map, assume_deg_s_per_lap):
    """这份结论能信到什么程度。返回 (reliability, degradedReasons)。

    `degraded` = 起跑胎实测斜率 ≤0（退化不可信，成本被钳成 0）；
    `unusable` = 参战配方全都没有正斜率 —— 那这份"最优"只是"最少停站"，不能当策略。
    """
    reasons = []
    def raw_b(c):
        m = model_map.get(c) or {}
        v = _as_num(m.get("_bRaw"))
        return _effective_slope(m) if v is None else v

    negs = [c for c in usable if raw_b(c) <= 0]
    start_b = raw_b(start)
    # 假设值可以是 float（只给起跑胎）或 dict（按配方给）；判定时保留原样
    assumed = assume_deg_s_per_lap
    if not isinstance(assumed, dict):
        assumed = _as_num(assumed) or 0.0
    if negs and all((model_map.get(c) or {}).get("_assumed") for c in negs) \
            and assumed:
        return "assumed", ["参战配方的实测斜率都 ≤0，本次全部按假设值算：%s；"
                           "这是敏感性，不是实测"
                           % (", ".join("%s %+.2f" % (k, v) for k, v in sorted(assumed.items()))
                              if isinstance(assumed, dict) else "%+.2f" % assumed)
                           if isinstance(assumed, (dict, int, float)) else "见 assumedDegSPerLap"]
    if start_b <= 0 and isinstance(assumed, (int, float)) and assumed > 0:
        return "assumed", ["起跑胎实测斜率 %+.3f s/圈不可用，本次按假设 %+.2f s/圈算；"
                           "这是敏感性，不是实测" % (start_b, assumed)]
    if negs and len(negs) == len(usable):
        return "unusable", ["全部参战配方的实测斜率都 ≤0（%s）：成本里全是 0，"
                            "这份结论只代表「最少停站」，不代表真实最优。"
                            "要可用需同条件重测，或给 --assume-deg"
                            % "、".join("%s %+.3f" % (c, _as_num((model_map.get(c) or {}).get("b")) or 0)
                                       for c in negs)]
    if negs:
        reasons.append("配方 %s 实测斜率 ≤0，已把退化钳成 0（只影响这些段）" % "、".join(negs))
        return "degraded", reasons
    return "ok", reasons


def _plan_notes(start, best, cands, model_map, life_map, max_stops, min_stint):
    """把「必须让人看见」的事写进 notes（钳位、cliff、外推、3 停）。"""
    out = []
    if best and best["feasible"] and best["clampedLaps"]:
        # 三轮审计 P1-1：原来把总钳位数按"起跑配方"归因，实际可能来自别的配方那几段。
        per = []
        for st in best["stints"]:
            bd = stint_breakdown(model_map[st["compound"]], st["laps"],
                                 life_map.get(st["compound"]))
            if bd["clampedLaps"]:
                per.append("%s %d 圈（b=%+.3f）"
                           % (st["compound"], bd["clampedLaps"],
                              _as_num(model_map[st["compound"]].get("b")) or 0.0))
        out.append("负退化已钳位（仅统计最优方案）：%s —— 不许把负退化当免费圈速"
                   % "、".join(per))
    for c, m in model_map.items():
        rng = m.get("ageRange") or []
        if len(rng) == 2 and rng[1] is not None and best and best["feasible"]:
            used = max(s["laps"] for s in best["stints"] if s["compound"] == c) \
                if any(s["compound"] == c for s in best["stints"]) else 0
            if used > rng[1]:
                out.append("配方 %s 在最优方案里跑到第 %d 圈，超出标定胎龄 %s–%s → 属外推"
                           % (c, used, rng[0], rng[1]))
    cliffed = 0
    if best and best["feasible"]:
        for s in best["stints"]:
            bd = stint_breakdown(model_map[s["compound"]], s["laps"],
                                 life_map.get(s["compound"]))
            cliffed += bd["cliffLaps"]
    if cliffed:
        out.append("最优方案有 %d 圈在 cliff 之后，按 %.0f 倍掉速计" % (cliffed, CLIFF_MULT))
    if max_stops >= 3:
        has3 = any(c["feasible"] and c["stops"] == 3 for c in cands)
        out.append("3 停已实现（%s）：max_stops≤3，4 段且相邻配方不同，最小段长 %d 圈"
                   % ("有候选" if has3 else "本赛程不可行", min_stint))
    out.append("成本口径：逐圈离散求和；pitCostS = 停站次数 × pit_loss_s；"
               "过 cliff 的圈 ×%.0f" % CLIFF_MULT)
    return out


# ---------------------------------------------------------------- 实时口径
def predict_next_stop(current_lap, total_laps, age_now, compound, *,
                      pit_loss_s=DEFAULT_PIT_LOSS_S, observed_loss_s_per_lap=None,
                      model=None, track_id=None, models=None, fits_dir=None):
    """他还撑得住吗：当前掉速若持续，剩余圈多损失多少 vs 进站代价。

    用**他自己的**掉速（`observed_loss_s_per_lap`，实测值）优先；没给就用模型
    的瞬时斜率。模型不可用 → 返回 None（不猜，也不套别的赛道）。
    """
    comp = _canon_compound(compound)
    if comp is None:
        return None
    m = model if model is not None else (
        (models or {}).get(comp) if models is not None
        else get_model(track_id, comp, fits_dir=fits_dir))
    ok, _why = _model_ok(m)
    if not ok and observed_loss_s_per_lap is None:
        return None
    try:
        remain = int(total_laps) - int(current_lap)
    except (TypeError, ValueError):
        return None
    if remain <= 0:
        return None
    life = life_laps(m) if isinstance(m, dict) else None
    proj, clamped, cliffed = 0.0, 0, 0
    for i in range(1, remain + 1):
        if observed_loss_s_per_lap is not None:
            # 实测"每圈多损失 raw 秒" → 再跑 i 圈后累计多损失 raw×i（不是 raw）。
            # 三轮审计 P1-3：原来两条分支两套口径，同一个 0.3 s/圈 给出 4.5 s 与 85.5 s。
            raw = float(observed_loss_s_per_lap)
            base = 0.0 if raw < 0 else raw
            clamped += 1 if raw < 0 else 0
            cliff = life is not None and (age_now + i) > life
            proj += (base * i) * CLIFF_MULT if cliff else base * i
            cliffed += 1 if cliff else 0
            continue
        # 与实测分支同口径：算"从今天这个水平再往后"的**增量**，不是从新胎算的绝对值。
        # （三轮审计 P1-3：两条分支一个从 0 算、一个从当前算，同一个 0.3 s/圈差 19 倍。）
        d_now = _delta_t(m, age_now)
        d_fut = _delta_t(m, age_now + i)
        if d_now is None or d_fut is None:
            return None
        raw = d_fut - d_now
        clamped += 1 if raw < 0 else 0
        base = 0.0 if raw < 0 else raw
        cf = life is not None and (age_now + i) > life
        proj += base * CLIFF_MULT if cf else base
        cliffed += 1 if cf else 0
    left = None if life is None else max(0.0, life - float(age_now))
    need = proj >= PIT_SOON_RATIO * float(pit_loss_s)
    return {"compound": comp, "ageNow": age_now, "lapsLeft": remain,
            "lapsLeftPhys": None if left is None else round(left, 1),
            "projectedLoss": round(proj, 1), "projectedLossRaw": proj,
            "pitLossS": float(pit_loss_s), "shouldPitSoon": need,
            "clampedLaps": clamped, "cliffLaps": cliffed,
            "note": ("按他当前掉速，剩余 %d 圈要多损失 %.1f 秒，进站代价 %.1f 秒 → %s"
                     % (remain, proj, pit_loss_s,
                        "该进了" if need else "还能撑"))}


# ---------------------------------------------------------------- 事后对照
def learn_ai_stops(path, track_id):
    """学 AI 的*策略*停站 —— **这是赛后对照，不是预测**。

    必须把红旗/安全车的免费停站排除掉（2026-12-12 纠正：上一版把"第 8 圈 18 台车
    同时进站"当成了 AI 习惯，那其实是红旗 —— 全场免费换胎）。
    判据：某圈圈速 > 该车中位圈速的 1.8 倍（或 +60 s）→ 暂停/红旗/长时间停站。
    ⚠️ 这是对照，不是预测：样本来自已经发生的事，不能拿来推下一场该怎么停。
    """
    import rivals
    tr = rivals.RivalTracker()
    with open(path, "rb") as fh:
        while True:
            h = fh.read(10)
            if len(h) < 10:
                break
            _t, ln = HDR.unpack(h)
            d = fh.read(ln)
            if len(d) < ln or len(d) < 7:
                break
            if d[6] == 11:
                tr.ingest_history(pk.parse_session_history(d), player_idx=PLAYER)

    def median(xs):
        xs = sorted(xs)
        return xs[len(xs) // 2] if xs else None

    first, second, free = [], [], []
    for idx, c in tr.cars.items():
        laps = dict(c.get("laps") or [])
        med = median([t for t in laps.values() if t])
        if not med:
            continue
        real = []
        for lap in c.get("stops") or []:
            t = laps.get(lap) or laps.get(lap - 1)
            if t and (t > med * 1.8 or t > med + 60000):
                free.append(lap)                 # 红旗/暂停造成的"免费停站"
            else:
                real.append(lap)
        if real:
            first.append(real[0])
        if len(real) > 1:
            second.append(real[1])

    if not first and not second and not free:
        return None
    out = {"trackId": track_id, "sample": len(first),
           "firstStop": sorted(first), "secondStop": sorted(second),
           "freeStopsExcluded": sorted(set(free)),
           "note": "已剔除红旗/暂停造成的免费停站；这是赛后对照，不是预测"}
    os.makedirs(os.path.join(HERE, "plans"), exist_ok=True)
    with open(os.path.join(HERE, "plans", "ai_stops_%d.json" % track_id), "w",
              encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return out


def read_start_compounds(path, at_lap=3):
    """从 TyreSets（包 12）读每车在开赛几圈时装的是什么胎。"""
    out = {}
    lap = 0
    with open(path, "rb") as fh:
        while True:
            h = fh.read(10)
            if len(h) < 10:
                break
            _t, ln = HDR.unpack(h)
            d = fh.read(ln)
            if len(d) < ln or len(d) < 7:
                continue
            if d[6] == 2:
                ld = pk.parse_lap_data(d, PLAYER)
                if ld:
                    lap = ld.get("currentLapNum") or lap
            elif d[6] == 12:
                ts = pk.parse_tyre_sets(d)
                if not ts:
                    continue
                for x in ts.get("sets") or []:
                    if x.get("fitted") and x.get("actual"):
                        out.setdefault(ts["carIdx"], x["actual"])
            if lap > at_lap + 2 and len(out) >= 18:
                break
    return out


# ---------------------------------------------------------------- 自检
def _selftest_report(rows):
    bad = 0
    for name, cond, detail in rows:
        print("  %s %s%s" % ("✓" if cond else "✗", name,
                             "" if cond else "  " + str(detail)))
        bad += 0 if cond else 1
    print("\n结果：%d 通过，%d 失败" % (len(rows) - bad, bad))
    return 0 if bad == 0 else 1


def selftest():
    rows = []
    # 维加斯实测两套胎斜率都是负的 → 默认必须拒绝（三轮审计 P0-1）。
    # 要出方案得显式给正斜率假设；自检就用旧标定 0.45/0.05 当假设。
    refused = plan_race(25, "C5", 31)
    rows.append(("维加斯实测负斜率时拒绝出结果", not refused["available"],
                 refused.get("reason")))
    p = plan_race(25, "C5", 31, assume_deg_s_per_lap={"C5": 0.45, "C3": 0.05})
    rows.append(("给了假设斜率后 25 圈 C5 起跑能出结果", p["available"], p.get("reason")))
    if p["available"]:
        best = p["best"]
        rows.append(("total_laps 严格等于 Σ stints",
                     sum(s["laps"] for s in best["stints"]) == 25, best["stints"]))
        rows.append(("至少 3 条候选", len(p["candidates"]) >= 3, len(p["candidates"])))
        rows.append(("有 3 停候选", any(c["stops"] == 3 for c in p["candidates"]),
                     [c["stops"] for c in p["candidates"]]))
        rows.append(("钳位圈数为 0（假设斜率全正，本就不该有钳位）",
                     all(c["clampedLaps"] == 0 for c in p["candidates"] if c["feasible"]),
                     [(c["stops"], c["clampedLaps"]) for c in p["candidates"]
                      if c["feasible"]]))
        q = plan_race(25, "C5", 31, pit_loss_s=30.0,
                      assume_deg_s_per_lap={"C5": 0.45, "C3": 0.05})
        rows.append(("pit_loss 30：停站次数不减",
                     q["best"]["stops"] <= best["stops"], q["best"]["stops"]))
        rows.append(("pit_loss 30：总成本上升",
                     q["best"]["totalCostS"] > best["totalCostS"],
                     (q["best"]["totalCostS"], best["totalCostS"])))
    rows.append(("未标定赛道拒绝出结果", not plan_race(25, "C5", 99)["available"], ""))
    rows.append(("非法配方名拒绝出结果", not plan_race(25, "软", 31)["available"], ""))
    rows.append(("同输入两次结果一致",
                 plan_race(25, "C5", 31,
                           assume_deg_s_per_lap={"C5": 0.45, "C3": 0.05}) == p, ""))
    m = {"available": True, "kind": "linear", "b": 0.05, "a": 96.0,
         "modelVersion": "selftest", "ageRange": [0, 25], "_stub": True,
         "wearPctPerLap": 3.0}
    # 逐圈损失 = b·age（Δ t 到该圈为止），所以 20 圈成本 = b·Σk = b·210
    want = 0.05 * 20 * 21 / 2.0
    old = 0.05 * 20 * 20 / 2.0            # 连续积分 b·L²/2：少算端点那半圈
    print("  同一条掉速曲线 20 圈：逐圈 Σ %.3f s vs 连续积分 %.3f s（差 b·L/2）"
          % (want, old))
    rows.append(("stint_cost 是逐圈 Σ Δt(age)，不是斜率×圈数",
                 abs(stint_cost(m, 20) - want) < 1e-9,
                 (stint_cost(m, 20), want)))
    return _selftest_report(rows)


def _parse_assume(text):
    """`--assume-deg` 的解析：'0.45' → 0.45（只给起跑胎）；'C5=0.45,C3=0.05' → dict。"""
    if not text:
        return None
    text = str(text).strip()
    if "=" not in text:
        try:
            num = float(text)
        except (TypeError, ValueError):
            return None
        return num if num > 0 else None
    out = {}
    for part in text.split(","):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        try:
            num = float(v.strip())
        except (TypeError, ValueError):
            continue
        k = _canon_compound(k.strip().upper())
        if k and num > 0:
            out[k] = num
    return out or None


def main(argv=None):
    ap = argparse.ArgumentParser(description="确定性策略数学（离线；不接语音、不写库）")
    ap.add_argument("--raw", help="从这份 raw 读各车起跑胎，再逐个出方案（只读）")
    ap.add_argument("--compound", help="起跑配方，如 C5")
    ap.add_argument("--laps", type=int, default=25)
    ap.add_argument("--track", type=int, default=31)
    ap.add_argument("--pit-loss", type=float, default=DEFAULT_PIT_LOSS_S,
                    help="进站净损失（秒），默认 22.0 只为兼容")
    ap.add_argument("--min-stint", type=int, default=MIN_STINT)
    ap.add_argument("--max-stops", type=int, default=MAX_STOPS)
    ap.add_argument("--save", action="store_true", help="结果写进 plans/（只写产物）")
    ap.add_argument("--learn", metavar="RAW", help="从这场比赛 raw 学 AI 停站（赛后对照）")
    ap.add_argument("--assume-deg", metavar="0.45 或 C5=0.45,C3=0.05",
                    help="实测斜率为负时的假设掉速（s/圈）。单个数字只作用于起跑胎，"
                         "逗号列表按配方给。**这是敏感性，不是实测值**")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args(argv)

    if args.learn:
        print(json.dumps(learn_ai_stops(args.learn, args.track),
                         ensure_ascii=False, indent=1))
        return 0
    if args.selftest:
        return selftest()
    assume = _parse_assume(args.assume_deg)

    kw = {"pit_loss_s": args.pit_loss, "min_stint": args.min_stint,
          "max_stops": args.max_stops, "assume_deg_s_per_lap": assume}
    if args.compound:
        plan = plan_race(args.laps, args.compound, args.track, **kw)
        print(json.dumps(plan, ensure_ascii=False, indent=1))
        if args.save and plan["available"]:
            return _save(plan, args)
        return 0 if plan["available"] else 1
    if not args.raw:
        print(__doc__)
        return 0

    comps = read_start_compounds(args.raw)
    if not comps:
        print("没读到起跑胎（包 12 还没轮到）")
        return 1
    print("总圈数 %d｜进站损失 %.1f s｜每车起跑胎：%s"
          % (args.laps, args.pit_loss, {k: _canon_compound(v) for k, v in comps.items()}))
    print("%-6s %-6s %-8s %-10s %-9s %s" % ("车号", "起跑", "寿命", "最优停站",
                                            "成本 s", "窗口"))
    for idx in sorted(comps):
        if idx == PLAYER:
            continue
        plan = plan_race(args.laps, comps[idx], args.track, **kw)
        if not plan["available"]:
            print("%-6d %-6s  %s" % (idx, _canon_compound(comps[idx]) or comps[idx],
                                     plan["reason"]))
            continue
        b = plan["best"]
        life = life_laps(get_model(args.track, b["stints"][0]["compound"]))
        print("%-6d %-6s %-8s %-10s %-9.1f %s"
              % (idx, b["stints"][0]["compound"], "—" if life is None else "%.0f" % life,
                 "%d 停 %s" % (b["stops"], b["pitLaps"] or "—"),
                 b["totalCostS"], plan["window"] or "—"))
    return 0


def _save(plan, args):
    d = os.path.join(HERE, "plans")
    os.makedirs(d, exist_ok=True)
    name = "plan_%d_%d_%s.json" % (args.track, args.laps, plan["startCompound"])
    # 产物必须自带「怎么算出来的」：默认参数下这些赛道会被拒（实测负斜率），
    # 这两份是**带假设**生成的。不写清楚，下一个人会拿它当实测结论。
    plan = dict(plan)
    plan["generatedWith"] = {
        "argv_assume_deg": getattr(args, "assume_deg", None),
        "pitLossS": plan.get("pitLossS"),
        "minStint": getattr(args, "min_stint", None),
        "maxStops": getattr(args, "max_stops", None),
        "note": "带 assume-deg 生成；默认参数下本赛道会被拒绝（实测掉速为负）",
    }
    with open(os.path.join(d, name), "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1)
    print("已写入 plans/%s" % name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
