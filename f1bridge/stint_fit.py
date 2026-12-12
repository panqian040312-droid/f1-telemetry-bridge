# -*- coding: utf-8 -*-
"""轮胎退化拟合 v2（P1，赛后历史分析）。

为什么要有
----------
12-09 那晚实测过的三套胎数据，当时是临时脚本 + 中文笔记，机器读不到；
下次再问"黄胎掉多少"就得重扫 4 GB raw 重算。这个脚本把它固化成一条命令：
算一次 → 写进 garage.db 的 stint_fits + 版本化 JSON → 以后直接查。

输入
    --db <车库>   从库里取圈（默认 garage.db）
    --raw <文件>  直接从 raw 现算（走 lapctx 的圈事件，不写库、不写 raw）
输出
    终端表；--write 时写 stint_fits（列名不变）；每次出数都写一份
    fits/v2_<trackId>_<YYYYMMDD>.json（版本化，绝不覆盖旧文件）

取数
    走 A 的 `lapdata.load_laps(db_path, raw, track_id)`（契约见 G0 §7）。
    该模块还没合并进来时用本文件末尾的临时适配器，签名与字段完全一致，
    合并后 `from lapdata import load_laps` 直接生效。

模型
    · 线性 baseline：t = a + b·age，b = s/圈（必保留，racestrategy 靠它）
    · 二次候选：      t = c + α·age + β·age²，Δt(age) = α·age + β·age²
    · 油量：t_corr = t_obs + k_fuel·(fuel_ref − fuel_at_lap)
            k_fuel = 0.03 s/kg；fuel_ref = 该段首圈圈尾油量（fuelKg）。
            符号理由：油越轻车越快，轻油那圈被"白送"了时间，所以要加回去。
            同一段只扣一次：见 fit_stint 里 `lin["_y"] is y is quad["_y"]` 断言。
    · cliff 只做可行性评估：样本覆盖不到磨损拐点就报 false / null，不外推。

模型选择（只用留出误差，训练 R² 仅供对照）
    留出方式：按圈号顺序留最后 30%（HOLDOUT_FRAC），不用 leave-one-out。
    理由：赛中的用法就是"拿前几圈去预测后面几圈"，所以验证集必须是时间上更靠后
    的圈；LOO 在 6–10 圈的样本里每次只留 1 圈，误差几乎全是单圈噪声，还会让
    训练集包含"未来"的圈。二次候选必须同时满足 n≥10、β>0、留出 MAE 比线性
    至少好 15%（且绝对差 >0.02 s）才会被选中，否则保守用线性。

剔除（任务书 §6.2）
    · invalid 圈 / 进站圈 / 相对该段中位圈速 > 8% 的失误圈
    · 胎龄回退或不连续（换胎了）→ 断开，绝不跨段拼
    · 同 (session, lap) 重复（Flashback 重录）→ 只留最后一版
    · 不同 compound 一律不拼（视觉名只用于切段，不参与归因）

为什么用中位数而不是均值判失误圈：一段 6–8 圈里只要有 1 圈被挡 15 s，
均值就被抬上去，接着"偏离均值 >8%"会把旁边几圈正常圈一起判成离群；
中位只由排序中间那圈决定，单个离群值动不了它。

用法
    python stint_fit.py --raw raw/xxx.bin
    python stint_fit.py --db garage.db --track 31 --write
    python stint_fit.py --db garage.db --track 16 --session 22,28 --max-lap 9
    python stint_fit.py --selftest
"""
import argparse
import json
import os
import struct
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

MODEL_VERSION = "stint-fit.v2"
K_FUEL_SPER_KG = 0.03          # s/kg，英特拉格斯实测 0.029–0.032
MIN_FIT_LAPS = 6               # 少于此不起拟合（2–3 个点能"拟合"任何东西）
MIN_AGE_SPAN = 4               # 胎龄覆盖 < 4 圈时斜率被单圈噪声主导
OUTLIER_PCT = 0.08             # 相对该段中位圈速的偏差上限
HOLDOUT_FRAC = 0.30            # 按圈号顺序留最后 30% 做验证
CLIFF_WEAR_PCT = 85.0          # 磨损到这个百分比就当"拐点"（stints.json 用 75/100 口径）
HDR = struct.Struct("<dH")

# C 号 → 名字。**只给配方，不给颜色**：C3 在巴西是黄胎、在维加斯是白胎。
COMPOUND_NAME = {16: "C5", 17: "C4", 18: "C3", 19: "C2", 20: "C1",
                 21: "C0", 22: "C6", 7: "半雨胎", 8: "全雨胎"}
# 视觉配方（16 软 / 17 中 / 18 硬 / 7 半雨 / 8 全雨）。只用来"别把两种胎拼成一段"，
# 永远不参与物理分组归因 —— 契约 §7。
VISUAL_NAME = {16: "软", 17: "中", 18: "硬", 7: "半雨", 8: "全雨"}

try:                                   # A 的适配层（合并后自动生效）
    from lapdata import load_laps      # noqa: F401
except ImportError:                    # 还没合并：用本文件末尾的临时适配器
    load_laps = None

try:                                   # A 的标签模块（可选）：取不到就用 C 号
    import tyre_labels                 # noqa: F401
except ImportError:
    tyre_labels = None


# ---------------------------------------------------------------- 小工具
def _median(xs):
    s = sorted(xs)
    n = len(s)
    if n == 0:
        return None
    return float(s[n // 2]) if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2])


def _mean(xs):
    return sum(xs) / float(len(xs)) if xs else 0.0


def compound_id_from_name(name):
    """'C3'/'半雨胎' → C 号；'软'/'硬'（视觉名）→ None（未知，不许猜）。"""
    if name is None or isinstance(name, bool):
        return None
    if isinstance(name, int):
        return name if name in (7, 8) else None      # 16/17/18 两套写法同号，不能当 C 号
    s = str(name).strip()
    if not s:
        return None
    up = s.upper().replace(" ", "")
    if up.startswith("C") and up[1:].isdigit():
        n = int(up[1:])
        return 21 - n if 0 <= n <= 6 else None
    for cid, cn in COMPOUND_NAME.items():
        if s == cn:
            return cid
    return None


def visual_id_from_name(name):
    """视觉配方：数字或 '软/中/硬/半雨/全雨'；C 号不算视觉，返回 None。"""
    if name is None or isinstance(name, bool):
        return None
    if isinstance(name, int):
        return name if name in VISUAL_NAME else None
    s = str(name).strip()
    for vid, vn in VISUAL_NAME.items():
        if s in (vn, vn + "胎"):
            return vid
    return None


def compound_label(cid, vid=None):
    """给出 C 号。**不给颜色**：先问 A 的 tyre_labels，问不到就退回 C 号本身。"""
    if cid is not None and tyre_labels is not None:
        for attr in ("compound_name", "name_of_compound", "compound_cn", "tyre_name"):
            fn = getattr(tyre_labels, attr, None)
            if not callable(fn):
                continue
            try:
                got = fn(cid)
            except Exception:
                continue
            if isinstance(got, str) and got:
                return got
    if cid is not None:
        return COMPOUND_NAME.get(cid, str(cid))
    if vid is not None:
        return "未知(视觉%s)" % VISUAL_NAME.get(vid, str(vid))
    return "未知"


# ---------------------------------------------------------------- 取数
def read_laps(db_path=None, raw=None, track_id=None):
    """走 A 的适配层；未合并时退回临时适配器（签名/字段一致）。"""
    fn = load_laps if load_laps is not None else _fallback_load_laps
    return fn(db_path=db_path, raw=raw, track_id=track_id)


def read_raw_files(paths):
    """一份比赛常被切成几个 raw 文件：圈号接得上就并成同一场，接不上就整体偏移。"""
    out, off, prev_last = [], 0, None
    for path in paths:
        got = read_laps(raw=path)
        if not got:
            continue
        base = min(l["session"] for l in got)
        laps0 = [l["lap"] for l in got if l["session"] == base and l["lap"]]
        if prev_last is not None and laps0 and min(laps0) <= prev_last:
            off += 1
        for l in got:
            l["session"] = off + (l["session"] - base)
        out.extend(got)
        prev_last = max([l["lap"] for l in got if l["lap"]] or [prev_last or 0])
    return out


def _fallback_load_laps(db_path=None, raw=None, track_id=None):
    """临时适配器：签名字段与 lapdata.load_laps 完全一致，合并后整段作废。"""
    if raw:
        return _fallback_raw_laps(raw)
    return _fallback_db_laps(db_path, track_id)


def _fallback_db_laps(db_path, track_id):
    """临时：库里的圈（只读打开）。带 fuel_kg 与 sessions.track_id。"""
    import sqlite3
    uri = "file:%s?mode=ro" % str(db_path).replace("\\", "/")
    con = sqlite3.connect(uri, uri=True, timeout=5)
    sql = ("SELECT l.session_id,l.lap,l.lap_ms,l.compound,l.tyre_age,l.fuel_kg,"
           "l.pit_status,l.invalid,l.wear_rl,l.wear_rr,l.wear_fl,l.wear_fr,s.track_id "
           "FROM laps l JOIN sessions s ON s.id=l.session_id")
    args = []
    if track_id is not None:
        sql += " WHERE s.track_id=?"
        args.append(track_id)
    sql += " ORDER BY l.session_id, l.lap"
    out = []
    for r in con.execute(sql, args):
        cid = compound_id_from_name(r[3])
        out.append({
            "session": r[0], "sessionUID": None, "lap": r[1], "lapTimeMs": r[2],
            "compoundId": cid, "compoundName": COMPOUND_NAME.get(cid),
            "visualId": visual_id_from_name(r[3]), "visualColor": None,
            "tyreAgeLaps": r[4], "fuelKg": r[5], "pitStatus": r[6],
            "invalid": bool(r[7]),
            "wearRL": r[8], "wearRR": r[9], "wearFL": r[10], "wearFR": r[11],
            "trackId": r[12],
        })
    con.close()
    return out


def _fallback_raw_laps(path):
    """临时：直接扫 raw（只读），按"圈尾快照"重建每圈（契约 §7 的字段语义）。

    为什么不用 lapctx：它的台账按"边界时效"给值，跨线那一帧的 CarStatus 常被判
    滞后，于是 fuelKg/tyreAgeLaps 大面积为 None（实测一份 537 MB 的一练只有 6/32
    圈有油量）。契约要的是圈尾读数，这里就取"本圈最后一个有效样本"：
    油量/磨损/C 号取最后、胎龄取本圈最小（胎只会变老）。
    """
    import packets as pk
    out = []
    st = {"uid": None, "seq": -1, "track": None, "lap": None, "ms": 0,
          "age": None, "fuel": None, "cmp": None, "vis": None, "wear": None,
          "pit": False, "inv": False, "skip": False}
    for data in _frames(path):
        pid, parsed = pk.parse_packet(data)
        if not parsed:
            continue
        uid = parsed.get("sessionUID")
        if uid and st["uid"] and uid != st["uid"]:
            st.update(uid=uid, seq=st["seq"] + 1, lap=None, ms=0, age=None, skip=False,
                      fuel=None, cmp=None, vis=None, wear=None, pit=False, inv=False)
        elif st["uid"] is None and uid:
            st.update(uid=uid, seq=st["seq"] + 1)
        if pid == 1:
            st["track"] = parsed.get("trackId", st["track"])
        elif pid == 2:
            ld = parsed.get("lapData") or {}
            n = ld.get("currentLapNum")
            if not n:
                continue
            if st["lap"] is None or n < st["lap"]:
                # 圈号回退 = Flashback 重开这一段，重开的那圈不是真实的一圈
                st.update(lap=n, ms=0, age=None, fuel=None, cmp=None, vis=None,
                          wear=None, pit=False, inv=False,
                          skip=st["lap"] is not None)
            elif n > st["lap"]:
                if not st["skip"] and st["age"] is not None:
                    out.append(_lap_record(st))
                st.update(lap=n, ms=ld.get("lastLapTimeMs") or 0, age=None,
                          fuel=None, cmp=None, vis=None, wear=None,
                          pit=False, inv=False, skip=False)
            else:
                st["ms"] = ld.get("lastLapTimeMs") or st["ms"]
            if ld.get("pitStatus") not in (None, "在赛道"):
                st["pit"] = True
            st["inv"] = st["inv"] or bool(ld.get("currentLapInvalid"))
        elif pid == 7:
            cs = parsed.get("carStatus") or {}
            a = cs.get("tyresAgeLaps")
            if a is not None and (st["age"] is None or a < st["age"]):
                st["age"] = a
            if cs.get("fuelInTankKg") is not None:
                st["fuel"] = cs.get("fuelInTankKg")
            if cs.get("actualTyreCompoundId") is not None:
                st["cmp"] = cs.get("actualTyreCompoundId")
            if cs.get("visualTyreCompoundId") is not None:
                st["vis"] = cs.get("visualTyreCompoundId")
        elif pid == 10:
            dm = parsed.get("carDamage") or {}
            if dm.get("tyresWearPercent"):
                st["wear"] = dm["tyresWearPercent"]
    out = [x for x in out if x["lapTimeMs"]]
    return out


def _lap_record(st):
    w = st["wear"] or []
    cid = st["cmp"]
    return {
        "session": max(st["seq"], 0), "sessionUID": st["uid"], "lap": st["lap"],
        "lapTimeMs": st["ms"],
        "compoundId": cid, "compoundName": COMPOUND_NAME.get(cid),
        "visualId": st["vis"], "visualColor": None,
        "tyreAgeLaps": st["age"], "fuelKg": st["fuel"],
        "pitStatus": "进站中" if st["pit"] else "在赛道",
        "invalid": st["inv"],
        "wearRL": w[0] if len(w) > 0 else None,
        "wearRR": w[1] if len(w) > 1 else None,
        "wearFL": w[2] if len(w) > 2 else None,
        "wearFR": w[3] if len(w) > 3 else None,
        "trackId": st["track"],
    }


def _frames(path):
    with open(path, "rb") as f:
        while True:
            head = f.read(10)
            if len(head) < 10:
                break
            _t, ln = HDR.unpack(head)
            data = f.read(ln)
            if len(data) < ln:
                break
            yield data


# ---------------------------------------------------------------- 归一 + 剔除
def _norm_lap(r):
    """契约 dict（§7）或旧字段（ms/age/compound/fuel/pit）→ 内部统一视图。"""
    ms = r.get("lapTimeMs")
    if ms is None:
        ms = r.get("ms")
    age = r.get("tyreAgeLaps")
    if age is None:
        age = r.get("age")
    cid = r.get("compoundId")
    if cid is None:
        cid = compound_id_from_name(r.get("compound"))
    vid = r.get("visualId")
    if vid is None:
        vid = visual_id_from_name(r.get("compound"))
    fuel = r.get("fuelKg")
    if fuel is None:
        fuel = r.get("fuel")
    pit_raw = r.get("pitStatus")
    if pit_raw is None:
        pit = bool(r.get("pit"))
    else:
        pit = pit_raw not in ("在赛道", "", None)
    w = r.get("tyresWearPercent") or []
    rear = r.get("wearRear")
    if rear is None and len(w) >= 2:
        rear = max([x for x in w[:2] if x is not None], default=None)
    if rear is None:
        rear = max([x for x in (r.get("wearRL"), r.get("wearRR")) if x is not None],
                   default=None)
    return {
        "session": r.get("session"), "lap": r.get("lap"),
        "ms": None if ms is None or ms <= 0 else float(ms),
        "age": None if age is None else int(age),
        "cid": cid, "vid": vid,
        "fuel": None if fuel is None else float(fuel),
        "pit": pit, "invalid": bool(r.get("invalid")),
        "wear": None if rear is None else float(rear),
        "track": r.get("trackId"), "_drop": None,
    }


def _prepare(laps):
    """归一 → 去重（同圈只留最后一版）→ 标 invalid/pit。"""
    rows = [_norm_lap(x) for x in laps]
    rows.sort(key=lambda x: ((x["session"] if x["session"] is not None else -1),
                             (x["lap"] if x["lap"] is not None else 0)))
    dup = 0
    seen = {}
    for i, l in enumerate(rows):
        key = (l["session"], l["lap"])
        if key in seen:
            rows[seen[key]]["_drop"] = "dup"      # 前一版已被 Flashback 撤销
            dup += 1
        seen[key] = i
    for l in rows:
        if l["_drop"]:
            continue
        if l["invalid"]:
            l["_drop"] = "invalid"
        elif l["pit"]:
            l["_drop"] = "pit"
    return rows, dup


def _segment(rows):
    """按"同一套胎"切段。返回 (段区间列表, 剔除计数)。

    断开条件：换场次 / 换配方（视觉名也区分）/ 胎龄不连续 / 进站圈。
    invalid 与离群圈只是不参与拟合，不改变胎龄连续性，所以不断段。
    """
    segs, drop = [], {"invalid": 0, "pit": 0, "outlier": 0, "ageGap": 0,
                      "ageJump": 0, "dup": 0}
    cur, prev = None, None
    for i, l in enumerate(rows):
        if l["_drop"] == "dup":          # 重录的旧版：不是一圈，不参与任何判断
            drop["dup"] += 1
            continue
        if l["_drop"]:
            drop[l["_drop"]] = drop.get(l["_drop"], 0) + 1
        brk = None
        if prev is not None:
            if l["session"] != prev["session"]:
                brk = "session"
            elif (l["cid"], l["vid"]) != (prev["cid"], prev["vid"]):
                brk = "compound"
            elif l["age"] is None or prev["age"] is None:
                brk = "ageUnknown"
            elif l["age"] <= prev["age"]:
                brk = "ageGap"           # 回退/不动：换胎或重开，必须断开
            elif l["age"] > prev["age"] + 1:
                drop["ageJump"] += 1     # 记录缺圈，胎没换：不断段，年龄就是回归的 x
            elif prev["_drop"] == "pit":
                brk = "pit"
        if brk and cur:
            segs.append(cur)
            cur = None
            if brk == "ageGap":
                drop["ageGap"] += 1
        if l["_drop"] is None:
            if cur is None:
                cur = {"i0": i, "i1": i, "open": brk}
            else:
                cur["i1"] = i
        elif l["_drop"] == "pit" and cur:
            segs.append(cur)
            cur = None
        prev = l
    if cur:
        segs.append(cur)
    return segs, drop


def _drop_outliers(seg):
    """段内离群：偏离该段圈速中位 > 8% 的圈（失误/交通），返回 (保留, 去掉几圈)。"""
    med = _median([x["ms"] for x in seg])
    if not med:
        return seg, 0
    kept = [x for x in seg if abs(x["ms"] - med) / med <= OUTLIER_PCT]
    return kept, len(seg) - len(kept)


# ---------------------------------------------------------------- 拟合数学
def _solve3(mat, vec):
    """3 阶高斯消元（列主元），奇异返回 None。"""
    a = [list(mat[i]) + [vec[i]] for i in range(3)]
    for c in range(3):
        p = max(range(c, 3), key=lambda r: abs(a[r][c]))
        if abs(a[p][c]) < 1e-12:
            return None
        a[c], a[p] = a[p], a[c]
        for r in range(3):
            if r == c:
                continue
            f = a[r][c] / a[c][c]
            if not f:
                continue
            for k in range(c, 4):
                a[r][k] -= f * a[c][k]
    return [a[i][3] / a[i][i] for i in range(3)]


def _fit_linear(xs, ys, idx):
    """y = a + b·x。ys 是共享的修正后序列（油量只扣一次，见 fit_stint）。"""
    if len(idx) < 2:
        return None
    mx = _mean([xs[i] for i in idx])
    my = _mean([ys[i] for i in idx])
    sxx = sum((xs[i] - mx) ** 2 for i in idx)
    if sxx <= 0:
        return None
    sxy = sum((xs[i] - mx) * (ys[i] - my) for i in idx)
    b = sxy / sxx
    return {"a": my - b * mx, "b": b, "_y": ys}


def _fit_quadratic(xs, ys, idx):
    """y = c + α·x + β·x²；Δt(age) = α·age + β·age²。"""
    if len(idx) < 3 or len({xs[i] for i in idx}) < 3:
        return None
    s = [sum(xs[i] ** k for i in idx) for k in range(5)]
    t = [sum(ys[i] * xs[i] ** k for i in idx) for k in range(3)]
    r = _solve3([[s[0], s[1], s[2]], [s[1], s[2], s[3]], [s[2], s[3], s[4]]], t)
    if r is None:
        return None
    return {"c": r[0], "alpha": r[1], "beta": r[2], "_y": ys}


def _predict(kind, fit, x):
    if kind == "linear":
        return fit["a"] + fit["b"] * x
    return fit["c"] + fit["alpha"] * x + fit["beta"] * x * x


def _r2(kind, fit, xs, ys, idx):
    my = _mean([ys[i] for i in idx])
    ss_tot = sum((ys[i] - my) ** 2 for i in idx)
    ss_res = sum((ys[i] - _predict(kind, fit, xs[i])) ** 2 for i in idx)
    return 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0


def _holdout_err(kind, fit, xs, ys, idx):
    errs = [ys[i] - _predict(kind, fit, xs[i]) for i in idx]
    if not errs:
        return None, None
    return _mean([abs(e) for e in errs]), (_mean([e * e for e in errs])) ** 0.5


# ---------------------------------------------------------------- 油量
def _fuel_series(seg):
    """返回 (fuel_ref, 逐圈油量, info)。缺油量按段内线性插值补；补不了给 None。"""
    fuels = [x.get("fuel") for x in seg]
    known = [i for i, f in enumerate(fuels) if f is not None]
    info = {"mode": "none", "lapsKnown": len(known), "imputed": 0}
    if not known:
        return None, fuels, info
    ref = fuels[known[0]]
    if len(known) < 2:
        return ref, fuels, info                 # 只有 1 个点：给参考值，但不补、不扣
    fill = list(fuels)
    for i, f in enumerate(fuels):
        if f is not None:
            continue
        lo = max([k for k in known if k < i], default=None)
        hi = min([k for k in known if k > i], default=None)
        if lo is not None and hi is not None:
            fill[i] = fuels[lo] + (fuels[hi] - fuels[lo]) * (i - lo) / float(hi - lo)
        else:
            fill[i] = fuels[lo] if lo is not None else fuels[hi]
        info["imputed"] += 1
    info["mode"] = "partial" if info["imputed"] else "full"
    return ref, fill, info


def _fuel_correct(times, fuels, fuel_ref):
    """t_corr = t_obs + k_fuel·(fuel_ref − fuel_at_lap)，单位 s（k: s/kg，fuel: kg）。

    只在 fit_stint 里调用一次；返回的列表同时喂给线性与二次，绝不重复扣。
    """
    if fuel_ref is None or any(f is None for f in fuels):
        return None
    return [t + K_FUEL_SPER_KG * (fuel_ref - f) for t, f in zip(times, fuels)]


# ---------------------------------------------------------------- 置信度
def _confidence(n, span, mae, res_std, fuel_mode, anomaly):
    """置信度规则（明文）：

    high  : n≥10 且 胎龄跨度≥6 且 留出 MAE≤0.15 s 且 残差 std≤0.20 s
    mid   : n≥6 且 跨度≥4 且 留出 MAE≤0.35 s 且 残差 std≤0.50 s
    low   : 够最低样本，但误差比上面两条差
    none  : 样本不足（n<6 或 跨度<4），不出参数
    上限：无油量（fuel_mode=none）→ 最多 low（油烧掉的 1–2 s/段没法扣）；
          部分缺油（partial）→ 最多 mid；出现 β<0 或 b<0 异常 → 最多 low。
    """
    if n < MIN_FIT_LAPS or span < MIN_AGE_SPAN or mae is None:
        return "none"
    if n >= 10 and span >= 6 and mae <= 0.15 and res_std <= 0.20:
        conf = "high"
    elif mae <= 0.35 and res_std <= 0.50:
        conf = "mid"
    else:
        conf = "low"
    if fuel_mode == "none":
        conf = "low"
    elif fuel_mode == "partial" and conf == "high":
        conf = "mid"
    if anomaly:
        conf = "low"
    return conf


# ---------------------------------------------------------------- 单段拟合
def fit_stint(seg, track_id=None, source="db", commit=None, outlier_n=0, age_gap_n=0):
    """一段（同一套胎）→ 一个结果 dict。

    参数
        seg        该段保留下来的圈（已剔除 invalid/进站/离群）
        outlier_n / age_gap_n  这一段摊到的剔除数（写进 exclusions）
    返回
        dict，含新字段（linear/quadratic/chosen/confidence/residual/cliff…）
        与兼容旧调用方的扁平键（compound_cn/wear_per_lap/degr_s_per_lap…）

    油量只扣一次：`_fuel_correct` 在这里唯一调用，同一个 y 列表同时传给
    线性与二次拟合，并用 `lin["_y"] is y is quad["_y"]` 断言 —— 二次拟合
    拿不到第二份被再次修正的数据。
    """
    ages = [x["age"] for x in seg]
    times = [x["ms"] / 1000.0 for x in seg]
    n = len(seg)
    span = max(ages) - min(ages)
    fuel_ref, fuels, fuel_info = _fuel_series(seg)
    y = _fuel_correct(times, fuels, fuel_ref)
    corrected = y is not None
    if y is None:
        y = list(times)
    fuel_mode = fuel_info["mode"] if corrected else "none"

    entry = {
        "modelVersion": MODEL_VERSION, "source": source, "commit": commit,
        "trackId": track_id if track_id is not None else seg[0].get("track"),
        "compoundId": seg[0]["cid"],
        "compoundUnknown": seg[0]["cid"] is None,
        "compoundName": compound_label(seg[0]["cid"], seg[0]["vid"]),
        "visualId": seg[0]["vid"],
        "sessions": sorted({s["session"] for s in seg}),
        "nLaps": n, "ageRange": [min(ages), max(ages)],
        "fuelRefKg": fuel_ref, "kFuelSPerKg": K_FUEL_SPER_KG,
        "fuelMode": fuel_mode, "fuelLapsKnown": fuel_info["lapsKnown"],
        "fuelLapsImputed": fuel_info["imputed"], "fuelCorrected": corrected,
        "insufficient": False, "linear": None, "quadratic": None,
        "chosen": "none", "chosenReason": "", "confidence": "none",
        "residual": None, "cliffDetected": None, "cliff": {},
        "exclusions": {"invalid": 0, "pit": 0, "outlier": outlier_n,
                       "ageGap": age_gap_n, "dup": 0},
        "computedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if n < MIN_FIT_LAPS or span < MIN_AGE_SPAN:
        entry["insufficient"] = True
        entry["shortfall"] = {"laps": max(0, MIN_FIT_LAPS - n),
                              "ageSpan": max(0, MIN_AGE_SPAN - span),
                              "needLaps": MIN_FIT_LAPS, "needAgeSpan": MIN_AGE_SPAN}
        entry["chosenReason"] = (
            "样本不足（%d 圈/跨度 %d，需 %d 圈且跨度 %d），不出参数"
            % (n, span, MIN_FIT_LAPS, MIN_AGE_SPAN))
        return _with_legacy(entry, "none", None, seg, fuel_ref)

    n_hold = min(max(1, int(round(n * HOLDOUT_FRAC))), n - 3)   # 训练集至少 3 圈
    tr = list(range(0, n - n_hold))
    te = list(range(n - n_hold, n))

    lin = _fit_linear(ages, y, tr)
    quad = _fit_quadratic(ages, y, tr)
    if quad is not None and (lin["_y"] is not y or quad["_y"] is not y):
        raise AssertionError("二次拟合拿到另一份序列：油量修正可能被扣了两次")
    lin_mae, lin_rmse = _holdout_err("linear", lin, ages, y, te) if lin else (None, None)
    quad_mae, quad_rmse = _holdout_err("quadratic", quad, ages, y, te) \
        if quad else (None, None)
    entry["linear"] = {
        "a": lin["a"], "b": lin["b"],
        "holdoutMAE": lin_mae, "holdoutRMSE": lin_rmse,
        "r2Train": _r2("linear", lin, ages, y, tr),
        "r2All": _r2("linear", lin, ages, y, list(range(n))),
        "trainLaps": len(tr), "holdoutLaps": len(te),
    }
    entry["quadratic"] = None if quad is None else {
        "alpha": quad["alpha"], "beta": quad["beta"], "c": quad["c"],
        "holdoutMAE": quad_mae, "holdoutRMSE": quad_rmse,
        "r2Train": _r2("quadratic", quad, ages, y, tr),
        "r2All": _r2("quadratic", quad, ages, y, list(range(n))),
        "betaNegative": quad["beta"] < 0,
        "trainLaps": len(tr), "holdoutLaps": len(te),
    }

    chosen, reason = _choose(n, span, entry["linear"], entry["quadratic"])
    entry["chosen"], entry["chosenReason"] = chosen, reason
    kind = "quadratic" if chosen == "quadratic" else "linear"
    model = quad if kind == "quadratic" else lin
    resid = [y[i] - _predict(kind, model, ages[i]) for i in range(n)]
    entry["residual"] = {"mean": _mean(resid),
                         "std": (_mean([r * r for r in resid])) ** 0.5,
                         "max": max(abs(r) for r in resid)}
    anomaly = bool(entry["linear"]["b"] < 0
                   or (entry["quadratic"] and entry["quadratic"]["beta"] < 0))
    entry["anomaly"] = anomaly
    entry["confidence"] = _confidence(n, span, entry[kind]["holdoutMAE"],
                                      entry["residual"]["std"], fuel_mode, anomaly)
    entry["cliffDetected"], entry["cliff"] = _cliff(seg, n, span)
    return _with_legacy(entry, chosen, model, seg, fuel_ref)


def _choose(n, span, lin, quad):
    """线性 vs 二次：只用留出 MAE 决定，训练 R² 不作依据。

    二次必须同时满足：n≥10（3 个参数 + 留出，样本少时 β 不可信）、
    β>0（β<0 是"越跑越快"，先当异常）、留出 MAE 比线性至少好 15% 且绝对差 >0.02 s。
    """
    if not lin or lin.get("holdoutMAE") is None:
        return "none", "线性拟合失败（胎龄无变化或点太少）"
    if not quad or quad.get("holdoutMAE") is None:
        return "linear", "二次候选不可用（训练集胎龄不足 3 个取值），用线性"
    gain = lin["holdoutMAE"] - quad["holdoutMAE"]
    if quad["beta"] < 0:
        return "linear", ("二次 β=%.4f < 0（越跑越快），按异常处理不用；"
                          "留出 MAE 线性 %.3f vs 二次 %.3f"
                          % (quad["beta"], lin["holdoutMAE"], quad["holdoutMAE"]))
    if n < 10:
        return "linear", ("样本 %d 圈 <10，二次三参数不可信；留出 MAE 线性 %.3f "
                          "vs 二次 %.3f" % (n, lin["holdoutMAE"], quad["holdoutMAE"]))
    if gain > 0.02 and quad["holdoutMAE"] <= 0.85 * lin["holdoutMAE"]:
        return "quadratic", ("留出 MAE 二次 %.3f 优于线性 %.3f（好 %.0f%%，β=%.4f>0）"
                             % (quad["holdoutMAE"], lin["holdoutMAE"],
                                100 * gain / lin["holdoutMAE"], quad["beta"]))
    return "linear", ("留出 MAE 线性 %.3f ≈ 二次 %.3f（差 %.3f s，不够 15%%），保守用线性"
                      % (lin["holdoutMAE"], quad["holdoutMAE"], gain))


def _cliff(seg, n, span):
    """cliff 可行性评估：只有样本真覆盖到磨损拐点才报，否则 false / null。

    拐点年龄 = 后轮磨损线性外推到 CLIFF_WEAR_PCT 时的胎龄。
    没有磨损数据 → 不评估（null）；样本最大胎龄到不了拐点 → false（不外推）。
    """
    ages = [x["age"] for x in seg]
    wear = [x["wear"] for x in seg]
    if any(w is None for w in wear) or span <= 0:
        return None, {"detected": None, "reason": "无四轮磨损数据，不做 cliff 评估"}
    wf = _fit_linear(ages, wear, list(range(len(ages))))
    if not wf or wf["b"] <= 0:
        return None, {"detected": None, "reason": "磨损不增，cliff 无定义"}
    age_at = (CLIFF_WEAR_PCT - wf["a"]) / wf["b"]
    if max(ages) < age_at:
        return False, {"detected": False, "age": None, "wearPctPerLap": wf["b"],
                       "estimatedCliffAge": age_at,
                       "reason": "样本最大胎龄 %.1f 未到拐点 %.1f，不外推"
                                 % (max(ages), age_at)}
    return True, {"detected": True, "age": age_at, "wearPctPerLap": wf["b"],
                  "reason": "样本覆盖到 %.0f%% 磨损" % CLIFF_WEAR_PCT}


def _with_legacy(entry, chosen, model, seg, fuel_ref):
    """补上旧调用方（race_report / stint_fits 表）要的扁平键。"""
    ages = [x["age"] for x in seg]
    wears = [x["wear"] for x in seg]
    idx = list(range(len(ages)))
    wf = _fit_linear(ages, wears, idx) if all(w is not None for w in wears) else None
    entry["compound"] = entry["compoundId"]
    entry["compound_cn"] = entry["compoundName"]
    entry["laps"] = entry["nLaps"]
    entry["age_range"] = entry["ageRange"]
    entry["wear_per_lap"] = round(wf["b"], 2) if wf else None
    entry["wear_r2"] = round(_r2("linear", wf, ages, wears, idx), 3) if wf else None
    entry["lap_ms_range"] = [min(x["ms"] for x in seg), max(x["ms"] for x in seg)]
    entry["fuel_ref_kg"] = fuel_ref
    if chosen == "none" or model is None:
        entry["degr_s_per_lap"] = None
        entry["degr_r2"] = None
    elif chosen == "linear":
        entry["degr_s_per_lap"] = round(model["b"], 4)
        entry["degr_r2"] = round(entry["linear"]["r2All"], 3)
    else:
        # 二次：degr 用胎龄覆盖区间的平均斜率，和老口径（s/圈）可比
        lo, hi = min(ages), max(ages)
        entry["degr_s_per_lap"] = round(model["alpha"] + model["beta"] * (lo + hi), 4)
        entry["degr_r2"] = round(entry["quadratic"]["r2All"], 3)
    return entry


# ---------------------------------------------------------------- 汇总
def analyse(laps, min_laps=3, track_id=None, source="db", commit=None):
    """输入契约 dict（或旧的 ms/age/compound 写法），返回 (结果列表, 剔除计数)。"""
    rows, _dup = _prepare(laps)
    segs, drop = _segment(rows)
    results = []
    for seg in segs:
        idx = range(seg["i0"], seg["i1"] + 1)
        sub = [rows[i] for i in idx if rows[i]["_drop"] is None]
        if len(sub) < min_laps:
            continue
        kept, out_n = _drop_outliers(sub)
        drop["outlier"] += out_n
        if len(kept) < min_laps:
            continue
        excl = {"invalid": 0, "pit": 0, "dup": 0}
        for i in idx:
            if rows[i]["_drop"] in excl:
                excl[rows[i]["_drop"]] += 1
        ent = fit_stint(kept, track_id=track_id, source=source, commit=commit,
                        outlier_n=out_n,
                        age_gap_n=1 if seg.get("open") == "ageGap" else 0)
        for k, v in excl.items():
            ent["exclusions"][k] = v
        results.append(ent)
    return results, drop


def _commit_sha():
    try:
        import subprocess
        r = subprocess.run(["git", "-C", HERE, "rev-parse", "--short", "HEAD"],
                           capture_output=True, text=True, timeout=5)
        return (r.stdout or "").strip() or "unknown"
    except Exception:
        return "unknown"


def write_fits_json(entries, track_id, out_dir):
    """版本化落盘：v2_<trackId>_<YYYYMMDD>.json；同名已存在就加时分秒，绝不覆盖。"""
    if not entries:
        return None
    os.makedirs(out_dir, exist_ok=True)
    tid = track_id if track_id is not None else "unknown"
    base = "v2_%s_%s" % (tid, time.strftime("%Y%m%d"))
    path = os.path.join(out_dir, base + ".json")
    if os.path.exists(path):
        path = os.path.join(out_dir, "%s_%s.json" % (base, time.strftime("%H%M%S")))
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"modelVersion": MODEL_VERSION, "trackId": track_id,
                   "fits": entries}, f, ensure_ascii=False, indent=2)
    return path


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
            print("  ✗ %s %s" % (name, detail))

    # 已知斜率：磨损 6.0%/圈、掉速 0.4 s/圈（8 圈过最低样本门槛）
    laps = []
    for i in range(8):
        laps.append({"lap": i + 2, "ms": 96500 + int(400 * i), "compound": "C3",
                     "age": i, "invalid": False, "pit": False,
                     "wearRear": 3.0 + 6.0 * i})
    res, drop = analyse(laps, min_laps=3)
    check("拟合出 1 段", len(res) == 1, str(len(res)))
    if res:
        r = res[0]
        check("磨损率 6.0%/圈", r["wear_per_lap"] is not None
              and abs(r["wear_per_lap"] - 6.0) < 0.05, str(r["wear_per_lap"]))
        check("掉速 0.40 s/圈", r["degr_s_per_lap"] is not None
              and abs(r["degr_s_per_lap"] - 0.40) < 0.01, str(r["degr_s_per_lap"]))
        check("纯线性数据不选二次", r["chosen"] == "linear", r["chosenReason"])
        check("缺油量时 fuelRef 为 None", r["fuelRefKg"] is None, str(r["fuelRefKg"]))
        check("配方只给 C 号不给颜色", r["compound_cn"] == "C3", r["compound_cn"])
        check("视觉号 18 不当 C3（同一 C 号两种颜色）",
              compound_label(None, 18) == "未知(视觉硬)", compound_label(None, 18))

    # 进站圈必须剔除，并且把段断开
    laps2 = [dict(x) for x in laps]
    laps2[4]["pit"] = True
    res2, drop2 = analyse(laps2, min_laps=3)
    check("进站圈被剔除", drop2["pit"] == 1, str(drop2))
    check("进站圈断开分段", len(res2) == 2, str([x["nLaps"] for x in res2]))

    # 胎龄回退：5,6,5 → 必须断开，不能拼
    laps3 = []
    for i in range(12):
        age = i if i < 6 else (i - 7) % 6
        laps3.append({"lap": i + 2, "ms": 96500 + 300 * i, "compound": 18,
                      "age": age, "invalid": False, "pit": False, "wearRear": None})
    res3, _ = analyse(laps3, min_laps=3)
    check("胎龄回退必须分段", len(res3) >= 2, str([x["ageRange"] for x in res3]))

    print("\n结果：%d 通过，%d 失败" % (ok, bad))
    return 0 if bad == 0 else 1


# ---------------------------------------------------------------- 命令行
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(HERE, "garage.db"))
    ap.add_argument("--track", type=int, help="赛道 id（31 = 拉斯维加斯）")
    ap.add_argument("--raw", help="直接从 raw 算（不写库）；多份用逗号分隔")
    ap.add_argument("--min-laps", type=int, default=3)
    ap.add_argument("--session", help="只看这些库 session（逗号分隔，新增）")
    ap.add_argument("--max-lap", type=int, help="只看圈号 ≤ N 的圈（新增）")
    ap.add_argument("--min-lap", type=int, help="只看圈号 ≥ N 的圈（新增）")
    ap.add_argument("--write", action="store_true", help="写进 stint_fits")
    ap.add_argument("--json", metavar="路径", help="同时导出 JSON")
    ap.add_argument("--fits-dir", default=os.path.join(HERE, "fits"),
                    help="版本化 JSON 落盘目录（默认 fits/）")
    ap.add_argument("--no-fits", action="store_true", help="不写版本化 JSON")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args(argv)

    if args.selftest:
        return _selftest()

    if args.raw:
        paths = [p for p in args.raw.split(",") if p.strip()]
        laps = read_raw_files(paths)
        src = "raw:%s" % "+".join(os.path.basename(p) for p in paths)
        track_id = args.track
        print("来源：%s（%d 圈记录）" % (src[4:], len(laps)))
    else:
        laps = read_laps(db_path=args.db, track_id=args.track)
        src = "db"
        track_id = args.track
        print("来源：%s（%d 圈）" % (os.path.basename(args.db), len(laps)))
        if args.session:
            keep = {int(x) for x in args.session.split(",") if x.strip()}
            laps = [l for l in laps if l.get("session") in keep]
        if args.max_lap:
            laps = [l for l in laps if (l.get("lap") or 0) <= args.max_lap]
        if args.min_lap:
            laps = [l for l in laps if (l.get("lap") or 0) >= args.min_lap]

    res, drop = analyse(laps, args.min_laps, track_id=track_id, source=src,
                        commit=_commit_sha())
    print("剔除：出线 %d｜进站 %d｜离群 %d｜胎龄断 %d｜重录 %d" % (
        drop["invalid"], drop["pit"], drop["outlier"], drop["ageGap"], drop["dup"]))
    if not res:
        print("样本不足（每段至少 %d 圈），不出数。" % args.min_laps)
        return 1

    print("\n%-9s %-4s %-8s %-8s %-10s %-9s %-9s %-5s %-13s %-7s" % (
        "配方", "圈数", "胎龄", "磨损/圈", "掉速 s/圈", "留出MAE", "选中", "置信",
        "圈速区间", "R²参考"))
    for r in res:
        ar = r["ageRange"]
        mae = None
        if r.get("linear"):
            key = "quadratic" if r["chosen"] == "quadratic" else "linear"
            mae = r[key]["holdoutMAE"]
        print("%-9s %-4d %-8s %-8s %-10s %-9s %-9s %-5s %-13s %-7s" % (
            r["compound_cn"], r["nLaps"], "%d–%d" % (ar[0], ar[1]),
            "-" if r["wear_per_lap"] is None else "%.2f%%" % r["wear_per_lap"],
            "-" if r["degr_s_per_lap"] is None else "%+.3f" % r["degr_s_per_lap"],
            "-" if mae is None else "%.3f" % mae,
            r["chosen"], r["confidence"][:4],
            "%.1f–%.1f" % (r["lap_ms_range"][0] / 1000.0, r["lap_ms_range"][1] / 1000.0),
            "-" if r["degr_r2"] is None else "%.2f" % r["degr_r2"]))
    for r in res:
        if r.get("insufficient"):
            print("  · %s：%s" % (r["compound_cn"], r["chosenReason"]))
        elif r["fuelMode"] == "none" and r["linear"]:
            print("  · %s：无油量数据，未做油量修正（掉速含燃油效应）" % r["compound_cn"])

    if not args.no_fits:
        path = write_fits_json(res, track_id, args.fits_dir)
        if path:
            print("\n已写版本化参数：%s" % path)

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"source": src, "track_id": track_id, "fits": res,
                       "dropped": drop, "modelVersion": MODEL_VERSION},
                      f, ensure_ascii=False, indent=2)
        print("已导出 %s" % args.json)

    if args.write:
        _write_db(args.db, res, src, drop, track_id)
    return 0


def _write_db(db_path, res, src, drop, track_id):
    """写 stint_fits：列名与 garage.add_stint_fit 完全一致，不增不减。"""
    import garage
    g = garage.Garage(db_path)
    wrote = 0
    for r in res:
        if r.get("insufficient") or r["degr_s_per_lap"] is None:
            continue
        out = g.add_stint_fit({
            "track_id": track_id, "track_name": None, "compound": r["compound"],
            "compound_cn": r["compound_cn"],
            "wear_rear_pct_per_lap": r["wear_per_lap"],
            "wear_front_pct_per_lap": None,
            "degr_s_per_lap": r["degr_s_per_lap"], "deg_r2": r["degr_r2"],
            "laps_used": r["laps"], "tyre_age_min": r["age_range"][0],
            "tyre_age_max": r["age_range"][1], "fuel_kg_min": None,
            "fuel_kg_max": None, "track_temp": None, "session_length": None,
            "source_raw": src, "computed_at": r["computedAt"],
            "note": "stint_fit v2 拟合；%s/%s；油量 %s；剔除出线%d/进站%d/离群%d" % (
                r["chosen"], r["confidence"], r["fuelMode"],
                drop["invalid"], drop["pit"], drop["outlier"]),
        })
        wrote += 1 if out.get("success") else 0
    g.close()
    uniq = len({(track_id, r["compound"], src) for r in res
                if not r.get("insufficient") and r["degr_s_per_lap"] is not None})
    print("已写入 stint_fits：%d 条（同 (赛道,配方,来源) 覆盖写，实存 %d 行）"
          % (wrote, uniq))


if __name__ == "__main__":
    raise SystemExit(main())
