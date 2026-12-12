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

    线性 Δt = a + b·age（a 是拟合基准，跨方案互相抵消，这里只用 b·age）；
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


def stint_breakdown(model, laps, life=None):
    """一段 stint 的逐圈账（C 对账用这个，别自己再积一次分）。

    返回 {"compound","laps","lifeLaps","cost","clampedLaps","cliffLaps",
          "missingLaps","perLap"}；perLap 就是每一圈的 charge。
    """
    n = int(laps)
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
    return {"compound": (model or {}).get("compound"),
            "laps": n, "lifeLaps": life, "cost": cost,
            "clampedLaps": clamped, "cliffLaps": cliffed,
            "missingLaps": missing, "perLap": per}


def stint_cost(model, laps, life=None):
    """一段 stint 的累计掉速成本（秒）= Σ_{k=1..L} 单圈计费（离散，不是积分）。"""
    return stint_breakdown(model, laps, life)["cost"]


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
    deg = sum(p["cost"] for p in parts)
    return {"stops": stops, "pitLaps": pit,
            "stints": [{"compound": c, "laps": int(length)}
                       for c, length in zip(seq, lens)],
            "degCostS": deg, "pitCostS": stops * pit_loss_s,
            "totalCostS": deg + stops * pit_loss_s,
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
    start_why = ""
    assume = _as_num(assume_deg_s_per_lap)
    for c in comps:
        m = (models or {}).get(c) if models is not None else \
            get_model(track_id, c, conditions=conditions, fits_dir=fits_dir)
        ok, why = _model_ok(m)
        if not ok:
            missing.append(c)
            if c == start:
                start_why = why
            continue
        if assume and assume > 0 and (_as_num(m.get("b")) or 0) <= 0 \
                and m.get("kind") == "linear":
            m = dict(m)
            m["b"] = assume
            m["_assumed"] = True
        model_map[c] = m
        life_map[c] = life_laps(m)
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

    families, blocked = _enumerate(total, start, usable, model_map, life_map,
                                   ms, mist, pit_loss_s, notes)
    cands = []
    for k in range(ms + 1):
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
    ver = model_map[start].get("modelVersion")
    versions = sorted({str(model_map[c].get("modelVersion")) for c in usable
                       if model_map[c].get("modelVersion")})
    if len(versions) > 1:
        notes.append("各配方模型版本不尽相同：%s" % "、".join(versions))
    if not cands:
        return _unavailable(track_id, total, start, pit_loss_s,
                            "无任何可行方案：%s" % "；".join(blocked or ["圈数不够拆段"]),
                            notes)

    best = cands[0]
    window, marginal = None, None
    if best["feasible"]:
        # 0 停没有停站圈可给区间 → None（不要拿"第 20 圈"这种假窗口糊弄）
        if best["stops"] > 0:
            window = _window(families.get(best["stops"]), best["totalCostS"])
        marginal = _marginal(total, model_map[start], life_map[start], pit_loss_s)
        if marginal is None:
            worst = max([(_lap_charge(model_map[start], lap, life_map[start])[0] or 0.0)
                         for lap in range(1, total)] or [0.0])
            notes.append("边际判据不触发：起跑胎每圈最多多损失 %.2f s（× 剩余圈）始终没超过"
                         "一次进站 %.1f s。该判据只看同一套胎继续跑，不含换配方的收益"
                         % (worst, pit_loss_s))
    notes.extend(_plan_notes(start, best, cands, model_map, life_map, ms, mist))
    return {"available": True, "reason": "",
            "trackId": track_id, "totalLaps": total, "startCompound": start,
            "pitLossS": float(pit_loss_s), "modelVersion": ver,
            "candidates": cands, "best": best, "window": window,
            "marginalPitFrom": marginal, "notes": notes}


def _model_ok(model):
    if not isinstance(model, dict):
        return False, "没有模型 dict"
    if not model.get("available"):
        return False, model.get("reason") or "模型不可用"
    if (model.get("kind") or "none") == "none":
        return False, "模型类型 none（没有可用拟合）"
    return True, ""


def _enumerate(total, start, comps, model_map, life_map, max_stops, min_stint,
               pit_loss_s, notes):
    """枚举 0..max_stops 每种停站次数下的最优方案。返回 (families, blocked)。"""
    families, blocked = {}, []
    cache = {}

    def seg(compound, laps):
        key = (compound, laps)
        if key not in cache:
            cache[key] = stint_breakdown(model_map[compound], laps, life_map[compound])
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


def _plan_notes(start, best, cands, model_map, life_map, max_stops, min_stint):
    """把「必须让人看见」的事写进 notes（钳位、cliff、外推、3 停）。"""
    out = []
    clamped = max([c["clampedLaps"] for c in cands if c["feasible"]] or [0])
    if clamped:
        b = model_map[start].get("b")
        out.append("负退化已钳位：起跑配方 %s 的瞬时掉速 max(0,·)，最优方案里被钳位 %d 圈"
                   "（拟合 b=%s）—— 不许把负退化当免费圈速"
                   % (start, clamped, "%.3f" % b if isinstance(b, (int, float)) else "?"))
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
            raw = float(observed_loss_s_per_lap)
            base = 0.0 if raw < 0 else raw
            clamped += 1 if raw < 0 else 0
            cliff = life is not None and (age_now + i) > life
            proj += base * CLIFF_MULT if cliff else base
            cliffed += 1 if cliff else 0
            continue
        ch, cl, cf = _lap_charge(m, age_now + i, life)
        if ch is None:
            return None
        proj += ch
        clamped += 1 if cl else 0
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
    p = plan_race(25, "C5", 31)
    rows.append(("维加斯 25 圈 C5 起跑能出结果", p["available"], p["reason"]))
    if p["available"]:
        best = p["best"]
        rows.append(("total_laps 严格等于 Σ stints",
                     sum(s["laps"] for s in best["stints"]) == 25, best["stints"]))
        rows.append(("至少 3 条候选", len(p["candidates"]) >= 3, len(p["candidates"])))
        rows.append(("有 3 停候选", any(c["stops"] == 3 for c in p["candidates"]),
                     [c["stops"] for c in p["candidates"]]))
        rows.append(("钳位圈数被记录（不许静默）",
                     all(c["clampedLaps"] > 0 for c in p["candidates"] if c["feasible"]),
                     [(c["stops"], c["clampedLaps"]) for c in p["candidates"]
                      if c["feasible"]]))
        q = plan_race(25, "C5", 31, pit_loss_s=30.0)
        rows.append(("pit_loss 30：停站次数不减",
                     q["best"]["stops"] <= best["stops"], q["best"]["stops"]))
        rows.append(("pit_loss 30：总成本上升",
                     q["best"]["totalCostS"] > best["totalCostS"],
                     (q["best"]["totalCostS"], best["totalCostS"])))
    rows.append(("未标定赛道拒绝出结果", not plan_race(25, "C5", 99)["available"], ""))
    rows.append(("非法配方名拒绝出结果", not plan_race(25, "软", 31)["available"], ""))
    rows.append(("同输入两次结果一致", plan_race(25, "C5", 31) == p, ""))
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
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args(argv)

    if args.learn:
        print(json.dumps(learn_ai_stops(args.learn, args.track),
                         ensure_ascii=False, indent=1))
        return 0
    if args.selftest:
        return selftest()

    kw = {"pit_loss_s": args.pit_loss, "min_stint": args.min_stint,
          "max_stops": args.max_stops}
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
    with open(os.path.join(d, name), "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1)
    print("已写入 plans/%s" % name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
