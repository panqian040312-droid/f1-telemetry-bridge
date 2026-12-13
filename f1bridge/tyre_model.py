# -*- coding: utf-8 -*-
"""轮胎模型读取接口 —— 全项目唯一的「标定参数」入口。

为什么要有这个模块
------------------
第一轮之前，退化常数散在三个地方：`stints.json`（维加斯实测）、
`rivals.LIFE_75_LAPS / DEGR_S_PER_LAP`（写死 12/19/25 圈、0.45/0.30/0.05 秒）、
`racestrategy` 里各自再抄一份。谁都能改，改完没人知道改了；更要命的是
**找不到标定时会静默套用维加斯的数字**（第一轮审计已点名这个反例）。

所以这里只做三件事：
  1. 按 `(trackId, compoundId)` **精确匹配** `fits/*.json`。匹配不到就
     `available=False`，并说明缺什么 —— **绝不许退回到别的赛道**。
  2. 把「配方（C 号）」「适用赛道」「条件」「模型版本」「置信度」「来源 commit」
     拆成独立字段，下游要哪个拿哪个。
  3. 颜色**不出现、不参与**任何计算 —— 那是 `tyre_labels` + 展示层的事。

单位与口径（B 照这个写 racestrategy）
-------------------------------------
  · `b` / `alpha` / `beta` 都是 **秒/圈**量纲：
        线性  Δt(age) = a + b·age        （a 是拟合基准，不是物理掉速）
        二次  Δt(age) = c + α·age + β·age²
    `predict_loss` 只返回**相对量**，不带 `a`/`c`。
  · 胎龄 `age` = 这套胎已跑的圈数（0 或 1 起算都行，调用方自己统一）。
  · 掉速为正 = 变慢；负 = 变快。**接口层不钳位**，符号可信度交给策略层判断。

高频调用
--------
桥是常驻进程，`rivals` 每圈都会问一次。所以按「fits 目录 mtime + track + compound」
做进程级缓存：目录没变就不会重读 JSON。测试里连调 1000 次应当基本不变慢。

用法
    import tyre_model
    m = tyre_model.get_model(31, 18)          # 拉斯维加斯 C3
    if m["available"]:
        tyre_model.predict_loss(m, 5, 15)      # 5 圈 → 15 圈掉多少秒
        tyre_model.degrade_per_lap(m, 15)      # 第 15 圈时的瞬时斜率
        tyre_model.life_laps(m)                # 75% 磨损大概几圈
    else:
        print(m["reason"])                     # 缺什么，说得清清楚楚

    python tyre_model.py            # 列出当前所有可用模型
"""
import copy
import glob
import json
import os
import threading

import tyre_labels

HERE = os.path.dirname(os.path.abspath(__file__))
FITS_DIR = os.path.join(HERE, "fits")
# 旧标定只对拉斯维加斯成立（stints.json 里写的就是 31）。
# 别的赛道哪怕配方名一样也**不许**借用 —— 第一轮审计的反例就是这么来的。
LEGACY_TRACK_IDS = (31,)
# 不外推：算出来的寿命超过样本覆盖上限的 1.5 倍，就认为"没数"。
LIFE_EXTRAPOLATION_FACTOR = 1.5

_LOCK = threading.RLock()
_DIR_CACHE = {}      # (fits_dir, mtime) -> {"entries": [...], "legacy": {...}|None}
_MODEL_CACHE = {}    # (fits_dir, mtime, track, compound, condkey) -> base model dict


# ---------------------------------------------------------------- 内部工具
def _fits_path(fits_dir):
    return os.path.abspath(fits_dir or FITS_DIR)


def _dir_stamp(path):
    """目录 mtime —— 缓存键。目录不存在给 None（照样进缓存，免得每次 stat）。"""
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def _legacy_mtime(fits_dir):
    """`stints.json` 的 mtime —— 旧标定也进缓存键。

    三轮审计 P2-1：缓存键只看 fits 目录 mtime，改了 stints.json（另一个文件）
    常驻进程里永远读不到新值。桥是常驻进程，这不是理论问题。
    """
    try:
        return os.path.getmtime(
            os.path.join(os.path.dirname(_fits_path(fits_dir)), "stints.json"))
    except OSError:
        return None


def _to_float(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def _age_range(v):
    if not isinstance(v, (list, tuple)) or len(v) != 2:
        return None
    lo, hi = _to_float(v[0]), _to_float(v[1])
    if lo is None or hi is None:
        return None
    return [int(lo), int(hi)]


def _entry_kind(e):
    chosen = e.get("chosen")
    if chosen == "quadratic" and isinstance(e.get("quadratic"), dict):
        return "quadratic"
    if chosen == "linear" and isinstance(e.get("linear"), dict):
        return "linear"
    return "none"


def _entry_wear(e):
    """每圈磨损（%）：优先 cliff.wearPctPerLap，退回扁平键 wear_per_lap。"""
    cliff = e.get("cliff")
    if isinstance(cliff, dict):
        w = _to_float(cliff.get("wearPctPerLap"))
        if w is not None:
            return w
    return _to_float(e.get("wear_per_lap"))


def _entry_stamp(e):
    """排序用的 computedAt：字符串按字典序就是时间序（"YYYY-MM-DD HH:MM:SS"）。"""
    return str(e.get("computedAt") or "")


def _rank(e):
    """同一 (赛道, 配方) 多份时的优先级。

    1) computedAt 最新（这是契约规定的第一判据）；
    2) 同一批算出来的（computedAt 完全相同，比如同一份 JSON 里多个 session）：
       先排除 insufficient / chosen=none，再优先 anomaly=False，
       再比样本圈数、胎龄跨度，最后按文件内的先后（稳定）。
    """
    kind = _entry_kind(e)
    stamp = _entry_stamp(e)
    insuff = 1 if (e.get("insufficient") or kind == "none") else 0
    anomaly = 1 if e.get("anomaly") else 0
    n = int(e.get("nLaps") or e.get("laps") or 0)
    ar = _age_range(e.get("ageRange") or e.get("age_range")) or [0, 0]
    span = ar[1] - ar[0]
    idx = e.get("_index") or 0
    return (stamp, -insuff, -anomaly, n, span, -idx)


def _load_fits(fits_dir):
    """读目录下所有 *.json，返回 (entries, legacy)。

    目录 mtime 没变就直接用缓存 —— 桥每圈都会问，不能每圈重读磁盘。
    """
    path = _fits_path(fits_dir)
    # 缓存键两段：fits 目录 mtime + stints.json mtime（旧标定是另一个文件）
    stamp = (_dir_stamp(path), _legacy_mtime(fits_dir))
    key = (path, stamp)
    with _LOCK:
        hit = _DIR_CACHE.get(key)
        if hit is not None:
            return hit["entries"], hit["legacy"]
        entries = []
        for fp in sorted(glob.glob(os.path.join(path, "*.json"))):
            try:
                with open(fp, encoding="utf-8") as f:
                    doc = json.load(f)
            except (OSError, ValueError):
                continue          # 坏文件不拖垮整个接口：跳过，别的赛道还能用
            if not isinstance(doc, dict):
                continue
            file_track = tyre_labels.as_int_id(doc.get("trackId")
                                               or doc.get("track_id"))
            for i, e in enumerate(doc.get("fits") or []):
                if not isinstance(e, dict):
                    continue
                track = tyre_labels.as_int_id(e.get("trackId")) or file_track
                cid = tyre_labels.as_int_id(e.get("compoundId"))
                if track is None or cid is None:
                    continue      # 没有赛道/配方就没法精确匹配，宁可不认
                row = dict(e)
                row["trackId"] = track
                row["compoundId"] = cid
                row["_file"] = os.path.basename(fp)
                row["_index"] = i
                entries.append(row)
        legacy = _load_legacy(path)
        # 只保留当前版本（目录一改，旧键就废，避免缓存无限长）
        for k in [k for k in _DIR_CACHE if k[0] == path and k != key]:
            _DIR_CACHE.pop(k, None)
        for k in [k for k in _MODEL_CACHE if k[0] == path and k != key]:
            _MODEL_CACHE.pop(k, None)
        _DIR_CACHE[key] = {"entries": entries, "legacy": legacy}
        return entries, legacy


def _load_legacy(fits_dir):
    """stints.json 旧标定 —— 只给 trackId=31 兜底，且必须打 legacy=True。

    路径跟着 fits 目录走（fits/../stints.json），这样测试指个临时目录就不会
    把正式的旧标定漏进来。
    """
    path = os.path.join(os.path.dirname(_fits_path(fits_dir)), "stints.json")
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    tid = tyre_labels.as_int_id((doc.get("track") or {}).get("id"))
    if tid not in LEGACY_TRACK_IDS:
        return None
    out = {}
    for row in doc.get("fits") or []:
        if not isinstance(row, dict):
            continue
        raw = str(row.get("compound") or "")
        # 旧写法 "soft_C5" / "hard_C3"：只取 C 号那一段，颜色部分一律不看
        cid = tyre_labels.actual_id_of(raw.split("_")[-1]) if raw else None
        if cid is None:
            cid = tyre_labels.actual_id_of(raw)
        if cid is None:
            continue
        out[cid] = row
    return {"trackId": tid, "rows": out, "path": os.path.basename(path)} if out else None


def _legacy_model(legacy, cid):
    """把 stints.json 的一行翻译成统一的模型字典（legacy=True）。"""
    row = legacy["rows"][cid]
    degr = _to_float(row.get("degr_s_per_lap"))
    life75 = _to_float(row.get("to_75pct_laps"))
    wear = _to_float(row.get("wear_pct_per_lap_rear")
                     or row.get("wear_pct_per_lap"))
    sample = tyre_labels.as_int_id(row.get("sample_laps"))
    m = _blank_model()
    m.update({
        "available": degr is not None,
        "reason": "" if degr is not None else "旧标定里这条没有掉速参数",
        "trackId": legacy["trackId"],
        "compoundId": cid,
        "compoundName": tyre_labels.actual_name(cid),
        # 旧标定没有模型版本号：显式写成 legacy，别和 stint-fit.v2 混
        "modelVersion": "legacy-stints.v0",
        "kind": "linear" if degr is not None else "none",
        "a": 0.0,
        "b": degr,
        # 旧标定是"按圈退化的经验值"，没有留出验证，置信度一律 low
        "confidence": "low",
        "sampleLaps": sample,
        "ageRange": [0, int(life75)] if life75 else None,
        "source": "%s:%s" % (legacy["path"], row.get("compound") or cid),
        "commit": "",
        "computedAt": str(row.get("measured_at") or ""),
        "legacy": True,
        "wearPctPerLap": wear,
        "_life75": life75,
        "superseded": [],
    })
    return m


def _blank_model():
    """固定字段名（主 Agent 定的契约，B 照这个写，不许改名）。"""
    return {
        "available": False,
        "reason": "",
        "trackId": None,
        "compoundId": None,
        "compoundName": None,
        "modelVersion": "none",
        "kind": "none",
        "a": None,
        "b": None,
        "alpha": None,
        "beta": None,
        "confidence": "none",
        "sampleLaps": None,
        "ageRange": None,
        "source": "",
        "commit": "",
        "computedAt": "",
        "degradeComputedAt": None,
        "legacy": False,
        # 附加字段（只增不改名）：寿命、磨损、条件、被覆盖的旧版本
        "anomaly": False,
        "wearPctPerLap": None,
        "lifeLaps": None,
        "lifeReason": "",
        "conditions": None,
        "conditionsNote": "",
        "superseded": [],
    }


def _from_entry(e):
    """fits JSON 的一条 → 统一模型字典。"""
    kind = _entry_kind(e)
    m = _blank_model()
    m.update({
        "available": kind != "none",
        "trackId": e["trackId"],
        "compoundId": e["compoundId"],
        "compoundName": e.get("compoundName") or tyre_labels.actual_name(e["compoundId"]),
        "modelVersion": str(e.get("modelVersion") or "unknown"),
        "kind": kind,
        "confidence": str(e.get("confidence") or "none"),
        "sampleLaps": tyre_labels.as_int_id(e.get("nLaps") or e.get("laps")),
        "ageRange": _age_range(e.get("ageRange") or e.get("age_range")),
        "source": str(e.get("source") or ""),
        "commit": str(e.get("commit") or ""),
        "computedAt": str(e.get("computedAt") or ""),
        "legacy": False,
        "anomaly": bool(e.get("anomaly")),
        "wearPctPerLap": _entry_wear(e),
        "chosenReason": str(e.get("chosenReason") or ""),
        "_life75": None,
        "_file": e.get("_file"),
    })
    lin = e.get("linear") if isinstance(e.get("linear"), dict) else None
    qua = e.get("quadratic") if isinstance(e.get("quadratic"), dict) else None
    if kind == "linear":
        m["a"] = _to_float(lin.get("a"))
        m["b"] = _to_float(lin.get("b"))
        if m["b"] is None:
            m["available"] = False
            m["kind"] = "none"
            m["reason"] = "拟合文件里的线性斜率缺失"
    elif kind == "quadratic":
        m["alpha"] = _to_float(qua.get("alpha"))
        m["beta"] = _to_float(qua.get("beta"))
        if m["alpha"] is None or m["beta"] is None:
            m["available"] = False
            m["kind"] = "none"
            m["reason"] = "拟合文件里的二次参数缺失"
    else:
        m["reason"] = ("该赛道该配方样本不足（%s），拟合没有产出参数；"
                       "先补数据再跑 stint_fit"
                       % (e.get("chosenReason") or "chosen=none"))
    return m


# ---------------------------------------------------------------- 公开接口
def get_model(track_id, compound, *, conditions=None, fits_dir=None):
    """按 (赛道, 配方) 取模型。**找不到就 available=False，绝不跨赛道借用。**

    `compound` 只认 C 号（16=C5 … 22=C6, 7=半雨胎, 8=全雨胎）或它的写法
    （"C3" / "18" / "半雨胎"）。传视觉名（"软"/"黄"/"白"）会拿到
    available=False —— 颜色推不出 C 号，这是第一轮定死的红线。
    """
    path = _fits_path(fits_dir)
    cid = tyre_labels.actual_id_of(compound)
    tid = tyre_labels.as_int_id(track_id)
    cond = _norm_conditions(conditions)
    condkey = json.dumps(cond, sort_keys=True, ensure_ascii=False) if cond else ""

    entries, legacy = _load_fits(path)
    stamp = _dir_stamp(path)
    key = (path, stamp, tid, cid, condkey, str(compound))
    with _LOCK:
        cached = _MODEL_CACHE.get(key)
        base = copy.copy(cached) if cached is not None else None
    if base is None:
        base = _resolve(tid, cid, entries, legacy, cond, compound)
        with _LOCK:
            _MODEL_CACHE[key] = copy.copy(base)
            cached = _MODEL_CACHE[key]
    # 返回副本：调用方（degrade_per_lap 会写 degradeComputedAt）不许污染缓存
    out = copy.copy(base)
    out["superseded"] = list(base.get("superseded") or [])
    out["ageRange"] = list(base["ageRange"]) if base.get("ageRange") else None
    _fill_life(out)
    return out


def _resolve(tid, cid, entries, legacy, cond, compound=None):
    m = _blank_model()
    if tid is None:
        m["reason"] = "没有赛道 id，无法匹配标定（不许套用别的赛道）"
        m["conditions"] = cond or None
        return m
    if cid is None:
        m.update({"trackId": tid, "compoundId": None,
                  "compoundName": None, "conditions": cond or None})
        m["reason"] = ("配方 %r 不是 C 号（视觉名/颜色不参与计算，推不出物理配方）"
                       % (compound,))
        return m
    m.update({"trackId": tid, "compoundId": cid,
              "compoundName": tyre_labels.actual_name(cid),
              "conditions": cond or None})
    cands = [e for e in entries
             if e["trackId"] == tid and e["compoundId"] == cid]
    if not cands:
        lm = _legacy_model(legacy, cid) if (legacy and legacy["trackId"] == tid
                                            and cid in legacy["rows"]) else None
        if lm is not None:
            lm["conditions"] = cond or None
            if lm["available"]:
                lm["reason"] = ("没有 %d 赛道 %s 的 stint-fit 标定，退到 stints.json 旧标定"
                                "（无留出验证，仅兜底）" % (tid, m["compoundName"]))
            return lm
        m["reason"] = ("赛道 %d 的 %s 没有标定，先跑 stint_fit"
                       "（--track %d 对应 raw/库）再回来" % (tid, m["compoundName"], tid))
        return m
    best = max(cands, key=_rank)
    model = _from_entry(best)
    model["conditions"] = cond or None
    # 同一 (赛道, 配方) 被覆盖的其它版本：记下来，可追溯
    model["superseded"] = [{
        "modelVersion": e.get("modelVersion"), "computedAt": _entry_stamp(e),
        "source": e.get("source"), "kind": _entry_kind(e),
        "confidence": e.get("confidence"), "nLaps": e.get("nLaps"),
        "file": e.get("_file"),
    } for e in cands if e is not best]
    if not model["available"] and not model["reason"]:
        model["reason"] = "该赛道该配方的拟合没有产出可用参数"
    if cond:
        model["conditionsNote"] = _cond_note(best, cond)
        if model["conditionsNote"].startswith("不匹配"):
            model["available"] = False
            model["reason"] = model["conditionsNote"] + "；不许拿别的条件的标定凑"
            model["kind"] = "none"
    return model


def _norm_conditions(conditions):
    if not conditions:
        return {}
    if not isinstance(conditions, dict):
        return {"raw": str(conditions)}
    out = {}
    for k, v in conditions.items():
        if isinstance(v, (int, float, str, bool)) or v is None:
            out[str(k)] = v
        else:
            out[str(k)] = str(v)
    return out


def _cond_note(entry, cond):
    """条件目前只是"标记"，不参与拟合：fits 里没有条件字段时如实说明。"""
    have = entry.get("conditions")
    if not isinstance(have, dict):
        return "拟合文件未记录条件，条件筛选未生效（仅标记，不冒充已校验）"
    for k, v in cond.items():
        if k in have and str(have[k]) != str(v):
            return "不匹配（%s: 标定 %s vs 请求 %s）" % (k, have[k], v)
    return "条件匹配"


def predict_loss(model, age_from, age_to):
    """age_from → age_to 的**相对**圈速损失（秒，正=变慢）。

    线性   b·Δ
    二次   α·Δ + β·(age_to² − age_from²)
    不含拟合基准 `a`（那是"这套胎在第 0 圈该跑多少秒"，不是掉速）。
    age_to < age_from 时返回负值 —— 允许，由调用方决定怎么解释，接口不钳位。
    """
    if not model or not model.get("available"):
        return None
    kind = model.get("kind")
    a0, a1 = _to_float(age_from), _to_float(age_to)
    if a0 is None or a1 is None:
        return None
    if kind == "linear":
        b = _to_float(model.get("b"))
        if b is None:
            return None
        return b * (a1 - a0)
    if kind == "quadratic":
        al, be = _to_float(model.get("alpha")), _to_float(model.get("beta"))
        if al is None or be is None:
            return None
        return al * (a1 - a0) + be * (a1 * a1 - a0 * a0)
    return None


def degrade_per_lap(model, age):
    """该胎龄下的瞬时斜率（秒/圈）。线性就是 b；二次是 α + 2β·age。

    不钳位：β<0 时斜率会随 age 递减甚至变负，那是模型的原话，接口不改符号。
    """
    if not model or not model.get("available"):
        return None
    kind = model.get("kind")
    x = _to_float(age)
    if kind == "linear":
        b = _to_float(model.get("b"))
        if b is not None:
            model["degradeComputedAt"] = x
        return b
    if kind == "quadratic":
        al, be = _to_float(model.get("alpha")), _to_float(model.get("beta"))
        if al is None or be is None or x is None:
            return None
        model["degradeComputedAt"] = x
        return al + 2.0 * be * x
    return None


def life_laps(model, cliff_wear_pct=75.0, strict=True):
    """跑到 cliff_wear_pct% 磨损大约几圈。没有磨损参数/外推太远 → None。

    外推判据：寿命 > 1.5 × ageRange 上限 → None（并在 lifeReason 里说明）。
    这条是防"6 圈样本报出 25 圈寿命"的唯一保险。

    `strict=False`：只跳过"1.5 倍"这道外推闸，**照旧要求有磨损率与胎龄覆盖**。
    给"零停可行性"这类自己另有覆盖判据的调用方用 —— 否则寿命与外推闸会
    互相打架：样本覆盖 40 圈、寿命 75 圈，明明全程在覆盖内，却被判成"没有寿命"。
    """
    if not model:
        return None
    val, reason = _life(model, cliff_wear_pct, strict=strict)
    model["lifeLaps"] = val
    model["lifeReason"] = reason
    return val


def _life(model, cliff_wear_pct, strict=True):
    pct = _to_float(cliff_wear_pct)
    if pct is None:
        return None, "cliff 磨损比例不是数字"
    life75 = _to_float(model.get("_life75"))
    if life75:                       # 旧标定里是实测圈数，不是外推
        return life75, "stints.json 实测：%g%% 磨损约 %g 圈" % (pct, life75)
    wear = _to_float(model.get("wearPctPerLap"))
    if wear is None:
        return None, "没有每圈磨损参数，算不出寿命"
    if wear <= 0:
        return None, "每圈磨损为 %g%%（非正，磨损不增），寿命无定义" % wear
    calc = pct / wear
    ar = model.get("ageRange")
    if not ar or len(ar) != 2:
        return None, "没有胎龄覆盖范围，不敢报寿命"
    upper = _to_float(ar[1])
    if upper is None or upper <= 0:
        return None, "胎龄覆盖上限无效"
    if strict and calc > LIFE_EXTRAPOLATION_FACTOR * upper:
        return None, ("不外推：算出 %g 圈，样本只覆盖到 %g 圈（超过 %.1f 倍）"
                      % (calc, upper, LIFE_EXTRAPOLATION_FACTOR))
    if not strict and calc > LIFE_EXTRAPOLATION_FACTOR * upper:
        return calc, ("按每圈磨损 %g%% 折算 = %g 圈（超出样本覆盖 %g 圈的 %.1f 倍，"
                      "已按调用方要求不做外推闸；调用方须自行确认覆盖）"
                      % (wear, calc, upper, LIFE_EXTRAPOLATION_FACTOR))
    return calc, "按每圈磨损 %g%% 折算（样本覆盖到 %g 圈）" % (wear, upper)


def _fill_life(model):
    """get_model 直接给出默认 75% 的寿命，省得下游自己再算一遍。"""
    if not model.get("available"):
        model["lifeLaps"] = None
        model["lifeReason"] = model.get("reason") or "模型不可用"
        return
    val, reason = _life(model, 75.0)
    model["lifeLaps"] = val
    model["lifeReason"] = reason


def list_models(track_id=None, fits_dir=None):
    """列出当前 fits 目录里的模型（每个 (赛道, 配方) 一条，已按最新版挑选）。"""
    path = _fits_path(fits_dir)
    entries, legacy = _load_fits(path)
    tid = tyre_labels.as_int_id(track_id) if track_id is not None else None
    groups = {}
    for e in entries:
        if tid is not None and e["trackId"] != tid:
            continue
        groups.setdefault((e["trackId"], e["compoundId"]), []).append(e)
    out = []
    for (t, c), rows in sorted(groups.items()):
        best = max(rows, key=_rank)
        m = _from_entry(best)
        _fill_life(m)
        m["superseded"] = [{"computedAt": _entry_stamp(e), "source": e.get("source"),
                            "file": e.get("_file")} for e in rows if e is not best]
        m.pop("_life75", None)
        out.append(m)
    if legacy and (tid is None or tid == legacy["trackId"]):
        legacy_tracks = {(t, c) for (t, c) in groups if t == legacy["trackId"]}
        for cid in sorted(legacy["rows"]):
            if (legacy["trackId"], cid) in legacy_tracks:
                continue          # 已经有正式标定，旧值只做内部兜底，不再列出
            m = _legacy_model(legacy, cid)
            m["reason"] = "旧标定（stints.json 兜底）"
            _fill_life(m)
            m.pop("_life75", None)
            out.append(m)
    return out


# ---------------------------------------------------------------- 自检
def _selftest():
    ok = bad = 0

    def check(name, cond, detail=""):
        nonlocal ok, bad
        if cond:
            ok += 1
            print("  ✓ %s" % name)
        else:
            bad += 1
            print("  ✗ %s  %s" % (name, detail))

    m = get_model(31, 18)
    check("31/C3 可用", m["available"], m["reason"])
    check("31/C3 字段齐全", m["trackId"] == 31 and m["compoundId"] == 18
          and m["modelVersion"] and m["source"], str(m)[:160])
    m2 = get_model(31, "C3")
    check("用名字 C3 与用 18 一致", m2["b"] == m["b"], repr(m2["b"]))
    bad1 = get_model(31, "软")
    check("视觉名「软」不许推 C 号", not bad1["available"] and bad1["reason"], bad1["reason"])
    bad2 = get_model(99, 18)
    check("99/C3 不可用且说明原因", not bad2["available"] and bad2["reason"], bad2["reason"])
    check("返回值里没有颜色字段",
          not any(config in str(m) for config in ("红", "黄", "白")), str(m)[:120])
    for row in list_models():
        print("  · 赛道 %-3s %-6s %-9s %-10s conf=%-4s %s"
              % (row["trackId"], row["compoundName"], row["kind"],
                 ("b=%.4f" % row["b"]) if row["kind"] == "linear"
                 else ("α=%.4f β=%.4f" % (row["alpha"] or 0, row["beta"] or 0)),
                 row["confidence"], "legacy" if row["legacy"] else row["modelVersion"]))
    print("\n结果：%d 通过，%d 失败" % (ok, bad))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(_selftest())
