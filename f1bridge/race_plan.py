# -*- coding: utf-8 -*-
"""正赛策略文件（Q3 后写入，桥只读）。

2027-01-02 用户定的流程：
  · 练习赛 / 排位只积累数据，不预生成策略；
  · 跑完 Q3 后用户说「更新策略」，助手用当时拿到的数据生成并写入本文件；
  · 正赛场次开始时 bridge 只读它（不现场生成）；缺文件/赛道或圈数不符就不用。
  · 若 Q3 窗口没写，bridge 允许在亮灯前自动兜底一次，但会标 source="auto_fallback"。

文件位置：run/race_plan.json
生成方式（Q3 后由助手执行）：
    python race_plan.py build --evidence <evidence.json> [--grid N] [--out <path>]
    python race_plan.py check [--path <path>]
    python race_plan.py show [--path <path>]

evidence.json 最少要有的字段（缺的项写 null/备注，不许写死成旧周末常数）：
{
  "trackId": 32, "trackName": "Losail", "sessionTypeId": 16,
  "totalLaps": 29, "gridPosition": 1, "mandatoryStop": true,
  "pitLossSec": 29.8, "pitLossMeasured": true, "fuelPerLapKg": 1.78,
  "maxStops": 2, "minStint": 3,
  "compounds": {
    "C1": {"offsetSecPerLap": 0.20, "degSecPerLap": 0.03, "lifeLaps": 24,
           "wearPctPerLap": 3.0, "samples": 5, "calibrated": true},
    "C2": {"offsetSecPerLap": 0.00, "degSecPerLap": 0.05, "lifeLaps": 18,
           "wearPctPerLap": 3.5, "samples": 7, "calibrated": true}
  },
  "gridTrafficPenaltyByStopLap": {"7": 1.5},   // 可选：有量化才写
  "sources": ["raw/xxx.bin (FP2)"]、 "notes": [...]
}
"""
import argparse
import datetime
import itertools
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
PLAN_PATH = os.path.join(HERE, "run", "race_plan.json")
PLAN_VERSION = 1


# ---------------------------------------------------------------- 校验 / 读写
def validate(plan):
    """返回错误列表；空列表 = 可被桥使用。"""
    errs = []
    if not isinstance(plan, dict):
        return ["plan 不是 dict"]
    for k in ("planVersion", "trackId", "totalLaps", "compounds", "best"):
        if plan.get(k) is None:
            errs.append("缺少字段 %s" % k)
    if plan.get("planVersion") not in (None, PLAN_VERSION):
        errs.append("planVersion 不认识：%r" % plan.get("planVersion"))
    try:
        if int(plan.get("totalLaps") or 0) < 1:
            errs.append("totalLaps 必须 ≥1")
    except (TypeError, ValueError):
        errs.append("totalLaps 不是整数")
    comps = plan.get("compounds")
    if comps is not None and not isinstance(comps, dict):
        errs.append("compounds 必须是 dict")
    best = plan.get("best")
    if isinstance(best, dict):
        stints = best.get("stints")
        if not isinstance(stints, list) or not stints:
            errs.append("best.stints 缺失")
        else:
            try:
                ssum = sum(int(x.get("laps") or 0) for x in stints)
                if ssum != int(plan.get("totalLaps") or 0):
                    errs.append("best.stints 圈数和 %s != totalLaps %s"
                                % (ssum, plan.get("totalLaps")))
            except (TypeError, ValueError):
                errs.append("stints.laps 非整数")
            for st in stints:
                c = st.get("compound")
                if c and comps is not None and c not in comps:
                    errs.append("配方 %s 不在 compounds 里" % c)
    return errs


def save(plan, path=None):
    path = path or PLAN_PATH
    errs = validate(plan)
    if errs:
        raise ValueError("策略文件校验失败：" + "；".join(errs))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)        # 原子替换，桥不会读到写了一半的 JSON
    return path


def load(path=None):
    """返回 (plan, error)。任何异常都不抛，桥读文件失败只降级不使用。"""
    path = path or PLAN_PATH
    try:
        with open(path, encoding="utf-8") as f:
            plan = json.load(f)
    except FileNotFoundError:
        return None, "没有策略文件 %s" % path
    except Exception as e:
        return None, "读取策略文件失败：%s" % str(e)[:120]
    errs = validate(plan)
    if errs:
        return None, "策略文件无效：" + "；".join(errs[:3])
    return plan, ""


# ---------------------------------------------------------------- 生成
def _comp(comps, name):
    return comps.get(name) or {}


def _stint_cost(comps, name, laps):
    """相对时间成本：offset*L + deg*Σ(k-1)，k 从 1 到 L。缺字段按 0（会标 low confidence）。"""
    c = _comp(comps, name)
    off = float(c.get("offsetSecPerLap") or 0.0)
    deg = float(c.get("degSecPerLap") or 0.0)
    return off * laps + deg * laps * (laps - 1) / 2.0


def _plan_from_lengths(comps, seq, lengths, pit_loss, grid_pen=None):
    stints = []
    lap = 1
    for comp, L in zip(seq, lengths):
        stints.append({"compound": comp, "laps": int(L),
                       "fromLap": int(lap), "toLap": int(lap + L - 1)})
        lap += L
    pit_laps = []
    cur = 0
    for x in stints[:-1]:
        cur += x["laps"]
        pit_laps.append(cur)
    cost = sum(_stint_cost(comps, x["compound"], x["laps"]) for x in stints)
    cost += pit_loss * (len(stints) - 1)
    if grid_pen:
        cost += sum(float(grid_pen.get(str(p), 0.0)) for p in pit_laps)
    return {"startCompound": seq[0], "stopCount": len(stints) - 1,
            "pitLaps": pit_laps, "stints": stints, "costSec": round(cost, 3)}


def _enumerate(comps, total, mandatory, max_stops, min_stint, pit_loss, grid_pen):
    names = [c for c in comps if _comp(comps, c).get("calibrated", True) is not False]
    cands = []
    min_stops = 1 if mandatory else 0
    for n_stops in range(min_stops, max_stops + 1):
        parts = n_stops + 1
        for seq in itertools.product(names, repeat=parts):
            # 枚举每段长度拆分（每段 ≥ min_stint）
            def splits(rem, k, acc):
                if k == 1:
                    if rem >= min_stint:
                        yield acc + [rem]
                    return
                for x in range(min_stint, rem - min_stint * (k - 1) + 1):
                    yield from splits(rem - x, k - 1, acc + [x])
            for lengths in splits(total, parts, []):
                # 寿命护栏：标了 lifeLaps 的配方不许超
                ok = True
                for c, L in zip(seq, lengths):
                    life = _comp(comps, c).get("lifeLaps")
                    if life is not None and L > int(life):
                        ok = False
                        break
                if not ok:
                    continue
                cands.append(_plan_from_lengths(comps, seq, lengths, pit_loss, grid_pen))
    cands.sort(key=lambda x: (x["costSec"], x["stopCount"]))
    return cands


def build_plan(evidence, source="q3_manual", computed_at=None):
    """根据 evidence 生成可写盘、可被桥读取的策略 dict。"""
    ev = dict(evidence or {})
    total = int(ev.get("totalLaps") or 0)
    if total < 1:
        raise ValueError("totalLaps 缺失或非法")
    comps = ev.get("compounds")
    if not isinstance(comps, dict) or not comps:
        raise ValueError("compounds 缺失：没有轮胎数据不能出策略")
    usable = {k: v for k, v in comps.items()
              if isinstance(v, dict) and v.get("calibrated", True) is not False}
    if not usable:
        raise ValueError("没有任何已标定配方（compounds 全部 calibrated=false 或为空）")
    pit_loss = ev.get("pitLossSec")
    if pit_loss is None:
        raise ValueError("pitLossSec 缺失：没有进站损失不能比较方案")
    pit_loss = float(pit_loss)
    mandatory = bool(ev.get("mandatoryStop", True))
    max_stops = int(ev.get("maxStops") or 2)
    min_stint = int(ev.get("minStint") or 3)
    if max_stops < (1 if mandatory else 0):
        max_stops = 1 if mandatory else 0
    grid_pen = ev.get("gridTrafficPenaltyByStopLap") or {}
    cands = _enumerate(usable, total, mandatory, max_stops, min_stint, pit_loss, grid_pen)
    if not cands:
        # 寿命护栏把所有方案都卡死：放宽寿命再枚举一遍，并明确标低置信
        for c in usable.values():
            c.pop("lifeLaps", None) if isinstance(c, dict) else None
        cands = _enumerate(usable, total, mandatory, max_stops, min_stint, pit_loss, grid_pen)
        if not cands:
            raise ValueError("没有可行方案：圈数、寿命与最少段长互相冲突")

    best = cands[0]
    alternatives = []
    for c in cands[1:6]:
        c2 = dict(c)
        c2["deltaToBestSec"] = round(c["costSec"] - best["costSec"], 3)
        alternatives.append(c2)
    next_delta = alternatives[0]["deltaToBestSec"] if alternatives else None

    # 置信度：有样本数/是否实测进站损失/是否多配方标定
    samples = [int((usable[c].get("samples") or 0)) for c in usable]
    min_samples = min(samples) if samples else 0
    missing = []
    for c in comps:
        if c not in usable:
            missing.append("配方 %s 未标定（calibrated=false）" % c)
    if not ev.get("pitLossMeasured"):
        missing.append("进站损失是估算值（非本周末实测）")
    if min_samples < 3:
        missing.append("最少样本配方只有 %d 圈干净圈（建议 ≥3）" % min_samples)
    grid_q = bool(grid_pen)
    if not grid_q:
        missing.append("发车位交通影响未量化（gridPosition=%s 已记录，但不编造惩罚）"
                       % ev.get("gridPosition"))
    if not ev.get("fuelPerLapKg"):
        missing.append("每圈油耗未提供（赛前油量规划不可用）")
    if (min_samples >= 3 and ev.get("pitLossMeasured") and grid_q
            and all(_comp(usable, c).get("lifeLaps") is not None for c in usable)):
        confidence = "high"
    elif min_samples >= 3:
        confidence = "medium"
    else:
        confidence = "low"

    basis = {
        "compounds": {k: dict(v) for k, v in comps.items()},
        "pitLossSec": pit_loss,
        "pitLossMeasured": bool(ev.get("pitLossMeasured")),
        "fuelPerLapKg": ev.get("fuelPerLapKg"),
        "mandatoryStop": mandatory,
        "minStint": min_stint,
        "maxStops": max_stops,
        "gridTrafficQuantified": grid_q,
        "sources": list(ev.get("sources") or []),
        "notes": list(ev.get("notes") or []),
    }
    first_pit = best["pitLaps"][0] if best["pitLaps"] else None
    plan = {
        "planVersion": PLAN_VERSION,
        "trackId": ev.get("trackId"),
        "trackName": ev.get("trackName"),
        "sessionTypeId": ev.get("sessionTypeId"),
        "totalLaps": total,
        "gridPosition": ev.get("gridPosition"),
        "gridPositionSource": ev.get("gridPositionSource") or "evidence",
        "computedAt": computed_at or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": source,
        "confidence": confidence,
        "missing": missing,
        "basis": basis,
        "compounds": {k: dict(v) for k, v in comps.items()},
        "best": dict(best, deltaToNextSec=next_delta),
        "alternatives": alternatives,
        "pitWindow": [first_pit - 1, first_pit + 1] if first_pit else None,
    }
    errs = validate(plan)
    if errs:
        raise ValueError("生成结果未通过校验：" + "；".join(errs))
    return plan


def summary_line(plan):
    """给日志/面板/情报用的一行摘要。"""
    if not plan or not isinstance(plan.get("best"), dict):
        return "无赛前策略"
    best = plan["best"]
    stints = best.get("stints") or []
    seq = "→".join("%s %d圈" % (x.get("compound"), x.get("laps")) for x in stints)
    pits = best.get("pitLaps") or []
    return ("%s；起跑 %s；%d 停%s；%s；格子 P%s；置信度 %s"
            % (plan.get("trackName") or ("track %s" % plan.get("trackId")),
               best.get("startCompound"), best.get("stopCount"),
               ("（第 %s 圈）" % ",".join(str(x) for x in pits)) if pits else "",
               seq, plan.get("gridPosition"), plan.get("confidence")))


# ---------------------------------------------------------------- CLI
def _main(argv=None):
    ap = argparse.ArgumentParser(description="正赛策略文件（Q3 后写入，桥只读）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="从 evidence.json 生成 plan")
    b.add_argument("--evidence", required=True)
    b.add_argument("--grid", type=int, help="覆盖 evidence 里的 gridPosition")
    b.add_argument("--source", default="q3_manual")
    b.add_argument("--out", default=PLAN_PATH)
    c = sub.add_parser("check", help="校验现有 plan")
    c.add_argument("--path", default=PLAN_PATH)
    s = sub.add_parser("show", help="打印摘要")
    s.add_argument("--path", default=PLAN_PATH)
    args = ap.parse_args(argv)
    if args.cmd == "build":
        with open(args.evidence, encoding="utf-8") as f:
            ev = json.load(f)
        if args.grid is not None:
            ev["gridPosition"] = args.grid
        plan = build_plan(ev, source=args.source)
        save(plan, args.out)
        print("已写入 %s" % args.out)
        print(summary_line(plan))
        if plan.get("missing"):
            print("缺/降级：" + "；".join(plan["missing"]))
        return 0
    plan, err = load(args.path)
    if not plan:
        print(err)
        return 1
    print(summary_line(plan))
    if args.cmd == "check":
        print("OK：%s（computedAt %s，source %s）"
              % (args.path, plan.get("computedAt"), plan.get("source")))
    else:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
