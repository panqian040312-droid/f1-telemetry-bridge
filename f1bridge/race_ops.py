# -*- coding: utf-8 -*-
"""赛中计划偏差处理（纯函数，输入 dict 输出结论，不碰 IO）。

2027-01-02 新增：
  · safety_car_decision：有赛前 racePlan 时，安全车/虚拟安全车下结合计划窗口、
    轮胎寿命、当前名次给进站与否；无计划返回 None，由 bridge 退回旧 coach 规则。
  · pit_deviation：实际进站次数增加时，对照计划判“按计划 / 提前 / 延后 / 计划外多停”。
  · replan_remaining：用计划和当前状态给出剩余比赛怎么跑（不重新生成赛前策略）。

约定：plan 是 race_plan.build_plan() 写出的 dict；strat 是 analysis.LapLog.strategy()。
"""
from __future__ import annotations


def _lap(st):
    return ((st or {}).get("lapData") or {})


def _best(plan):
    return ((plan or {}).get("best") or {})


def _comps(plan):
    return ((plan or {}).get("compounds")
            or ((plan or {}).get("basis") or {}).get("compounds") or {})


def _stints(plan):
    return _best(plan).get("stints") or []


def _pit_laps(plan):
    best = _best(plan)
    if best.get("pitLaps") is not None:
        return list(best.get("pitLaps") or [])
    out, acc = [], 0
    for s in _stints(plan)[:-1]:
        acc += int(s.get("laps") or 0)
        out.append(acc)
    return out


def planned_stops(plan):
    return max(0, len(_stints(plan)) - 1)


def _tyre_fresh_life(plan, compound):
    if not compound:
        return None
    c = _comps(plan).get(compound) or {}
    life = c.get("lifeLaps")
    try:
        return float(life) if life is not None else None
    except (TypeError, ValueError):
        return None


def safety_car_decision(st, strat, plan=None):
    """安全车/虚拟安全车下：进还是不进。

    返回 {"action": "box"|"stay_out", "text": str, "reason": str, ...}；
    计划缺失或关键状态缺失返回 None（调用方退回旧规则，不编）。
    """
    if not plan or not isinstance(plan, dict):
        return None
    lap = _lap(st)
    if (lap.get("pitStatusId") or 0) in (1, 2):
        return None
    strat = strat or {}
    t = strat.get("tyres") or {}
    left = t.get("lapsLeftAtCurrentRate")
    remain = strat.get("lapsRemaining")
    age = t.get("ageLaps")
    if left is None or remain is None:
        return None

    cur_lap = int(lap.get("currentLapNum") or 0)
    stops_done = int(lap.get("numPitStops") or 0)
    total_planned = planned_stops(plan)
    pits = _pit_laps(plan)
    stints = _stints(plan)
    pos = strat.get("position") or lap.get("position") or 99

    must_change = float(left) < float(remain)
    deficit = float(remain) - float(left)

    if must_change:
        if age is not None and float(age) < 5 and deficit > 12:
            return {"action": "stay_out", "reason": "tyre_too_new_big_deficit",
                    "text": "Stay out, stay out。胎才 %d 圈，差 %.0f 圈，现在停只是多停一次。"
                            % (int(age), deficit)}
        return {"action": "box", "reason": "tyre_cannot_finish",
                "text": "Box box, box box。胎剩 %.0f 圈，差 %.0f 圈。安全车，进。"
                        % (float(left), float(remain))}

    if stops_done < total_planned and stops_done < len(pits):
        target = int(pits[stops_done])
        next_comp = (stints[stops_done + 1].get("compound")
                     if len(stints) > stops_done + 1 else None)
        fresh_life = _tyre_fresh_life(plan, next_comp)
        in_window = cur_lap >= target - 1
        if fresh_life is not None and fresh_life + 1e-9 < float(remain):
            return {"action": "stay_out", "reason": "fresh_tyre_cannot_finish",
                    "text": "Stay out, stay out。%s 新胎撑不到终点，先不换。"
                            % (next_comp or "新")}
        if in_window:
            return {"action": "box", "reason": "in_plan_window",
                    "text": "Box box, box box。到进站窗口了，安全车，进。",
                    "stopIndex": stops_done, "window": [target - 1, target + 1]}
        if fresh_life is not None and fresh_life >= float(remain) \
                and (age is None or float(age) >= 5) and pos > 1:
            return {"action": "box", "reason": "early_sc_free_stop",
                    "text": "Box box, box box。计划第 %d 圈，安全车先停，新胎够到终点。" % target,
                    "stopIndex": stops_done, "window": [target - 1, target + 1]}
        return {"action": "stay_out", "reason": "before_plan_window",
                "text": "Stay out, stay out。计划第 %d 圈再进，先保住位置。" % target}

    # 计划停站已完成：只按轮胎能不能撑到终点
    return {"action": "stay_out", "reason": "planned_stops_done_tyre_ok",
            "text": "Stay out, stay out。计划停站做完而且胎够到终点，安全车不进。"}


def pit_deviation(st, strat, plan, prev_stops, now_stops=None):
    """numPitStops 增加后调用：对照计划判这次进站。

    返回 None（没进站或没计划），或 dict：
      kind: on_plan / early / late / extra
      text: 需要播报的话（on_plan 为 None，不烦人）
    """
    if not plan:
        return None
    lap = _lap(st)
    now = int(now_stops if now_stops is not None else (lap.get("numPitStops") or 0))
    prev = int(prev_stops or 0)
    if now <= prev:
        return None
    planned = planned_stops(plan)
    pits = _pit_laps(plan)
    cur_lap = int(lap.get("currentLapNum") or 0)
    idx = now - 1                      # 第几次停站（0 基）
    if idx < planned and idx < len(pits):
        exp = int(pits[idx])
        diff = cur_lap - exp
        if abs(diff) <= 1:
            return {"kind": "on_plan", "stopNo": now, "expectedLap": exp,
                    "actualLap": cur_lap, "deltaLaps": diff, "text": None}
        kind = "early" if diff < 0 else "late"
        word = "早" if diff < 0 else "晚"
        return {"kind": kind, "stopNo": now, "expectedLap": exp,
                "actualLap": cur_lap, "deltaLaps": diff,
                "text": "第 %d 次进站比计划%s %d 圈，原计划第 %d 圈。"
                        % (now, word, abs(diff), exp)}
    # 比计划多停
    extra = now - planned
    loss = _measured_pit_loss(strat)
    if loss is None:
        loss = ((plan.get("basis") or {}).get("pitLossSec"))
    if loss is not None:
        text = "计划外进站，多花约 %.0f 秒。" % float(loss)
    else:
        text = "计划外进站。"
    return {"kind": "extra", "stopNo": now, "plannedStops": planned,
            "extraStops": extra, "estLossSec": loss, "text": text}


def _measured_pit_loss(strat):
    p = ((strat or {}).get("pitLoss") or {})
    net = p.get("totalNetSec")
    if net is None:
        return None
    try:
        v = float(net)
        return v if 10.0 <= v <= 60.0 else None
    except (TypeError, ValueError):
        return None


def replan_remaining(st, strat, plan, stops_done=None):
    """剩余比赛怎么跑（只基于 plan + 当前状态，不重新生成赛前计划）。"""
    if not plan:
        return None
    lap = _lap(st)
    strat = strat or {}
    now = int(stops_done if stops_done is not None
              else (lap.get("numPitStops") or 0))
    planned = planned_stops(plan)
    pits = _pit_laps(plan)
    stints = _stints(plan)
    cur_lap = int(lap.get("currentLapNum") or 0)
    t = strat.get("tyres") or {}
    left = t.get("lapsLeftAtCurrentRate")
    remain = strat.get("lapsRemaining")

    out = {"stopsDone": now, "plannedStops": planned,
           "stopsRemaining": max(0, planned - now),
           "computedAt": plan.get("computedAt"), "source": plan.get("source"),
           "nextStopLap": None, "window": None, "nextCompound": None,
           "status": "on_plan", "note": None}
    if now < planned and now < len(pits):
        target = int(pits[now])
        out["nextStopLap"] = target
        out["window"] = [target - 1, target + 1]
        out["nextCompound"] = (stints[now + 1].get("compound")
                               if len(stints) > now + 1 else None)
        if cur_lap > target + 1:
            out["status"] = "overdue"
            out["note"] = "已过计划进站圈 %d 圈。" % target
        return out

    if now == planned:
        if left is not None and remain is not None and float(left) < float(remain):
            out["status"] = "tyre_must_stop"
            out["note"] = "计划停站已完成，但当前胎撑不到终点（约剩 %.0f 圈，差 %.0f 圈）。" \
                          % (float(left), float(remain))
        else:
            out["status"] = "stints_done"
            out["note"] = "计划停站已完成，当前胎够到终点。"
        return out

    out["status"] = "extra_stop"
    out["extraStops"] = now - planned
    out["note"] = "比计划多停了 %d 次。" % out["extraStops"]
    if left is not None and remain is not None and float(left) < float(remain):
        out["status"] = "extra_stop_tyre_short"
        out["note"] += "当前胎还差 %.0f 圈，后面还要找机会进。" % (float(remain) - float(left))
    return out
