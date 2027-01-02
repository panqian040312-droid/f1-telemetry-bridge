# -*- coding: utf-8 -*-
"""策略决策：出事的那一刻，该做什么。

以前桥只会念事件本身——"安全车出动，注意燃油和轮胎消耗"。这没用，那是废话。
真工程师说的是"进站"还是"别进站"，以及为什么。

这个文件只做一件事：拿当前遥测 + 策略结论，算出一句**能直接照做**的话。
所有判断都基于真实数据，算不出来就返回 None（宁可不说，也不编）。
"""

import time

# ---- 轮胎分类（packets.py 里 TYRE_COMPOUND 的中文名）
DRY = ("C0", "C1", "C2", "C3", "C4", "C5", "C6", "经典干胎")
INTER = ("半雨胎",)
WET = ("全雨胎", "经典雨胎", "F2 雨胎")


def is_dry(c):
    return bool(c) and (c in DRY or "干" in c)


def is_inter(c):
    return bool(c) and ("半雨" in c)


def is_wet(c):
    return bool(c) and (("全雨" in c) or ("经典雨" in c) or ("F2 雨" in c))


def _parts(st, strat):
    lap = st.get("lapData") or {}
    status = st.get("carStatus") or {}
    sess = st.get("session") or {}
    t = strat.get("tyres") or {}
    return lap, status, sess, t


def _pit_state(lap):
    # 2026-12-29 修：原来取 lap["pitStatus"]，那是中文枚举（"在赛道"/"进站中"/"维修区"），
    # 下面所有 `in (1, 2)` 判断永远为假 —— 加了门禁也拦不住进站后还喊 Box。
    # 数值口径是 pitStatusId。
    v = lap.get("pitStatusId")
    if v is not None:
        return v
    return {"在赛道": 0, "进站中": 1, "维修区": 2}.get(lap.get("pitStatus"), 0)


# ============================================================================
# 【TR 规范】2026-10-21 定。参考红牛 GP（Gianpiero Lambiase）跟维斯塔潘的实际沟通：
#   · 维斯塔潘原话："我不喜欢为了说话而说话、给我额外信息的工程师。简短迅速。"
#   · F1 的现实约束："5G 过弯时车手只有大约五个词的带宽"，工程师只说「指令 + 数字 + 确认」。
# 所以这几条是硬要求，不是风格偏好：
#   1. 一条播报 ≤ 14 个汉字（数字、单位不算）。超了就是没通过。
#   2. 只给指令和数字，**不解释原因**。胎为什么掉、雨为什么来，他自己清楚。
#   3. 不用"建议""可以考虑""注意一下"这类商量口气。要说就说"进""别推""Stay out"。
#   4. 只有红旗、罚时、长停车这种他手停下来的时候，才允许多说两句。
# ============================================================================

def call(radio, text):
    """英文电台术语 + 中文解释。

    车手听到的应该是 Box box、Stay out、Push 这种——真车队就这么喊，
    比"请注意轮胎状况"有用得多。中文跟在后面，听不懂术语也照样明白。
    """
    return "%s。%s" % (radio, text) if radio else text


# ---------------------------------------------------------------- 环节

RACE_SESSIONS = (15, 16, 17)          # 正赛 / 正赛2 / 正赛3
QUALI_SESSIONS = (5, 6, 7, 8, 9, 10, 11, 12, 13, 14)
PRACTICE_SESSIONS = (1, 2, 3, 4)


def _fmt_lap(ms):
    try:
        sec = ms / 1000.0
        return "%d:%04.1f" % (int(sec // 60), sec % 60)
    except Exception:
        return "?"


def lap_note(rec, prev_best_ms=None, avg_ms=None):
    """圈速只在**不对劲**的时候说。返回 (类型, 文本)。

    每圈报一遍是噪音；个人最快、圈被取消都只记录不播（车手会回退，不用提醒）。
    真正值得开口的只剩"明显掉速"。
    """
    t = (rec or {}).get("lapTimeMs")
    if not t:
        return None, None

    if avg_ms and t > avg_ms + 1200:
        return "slow", ("这圈 %s，慢 %.1f 秒。" % (_fmt_lap(t), (t - avg_ms) / 1000.0))
    return None, None


def penalty_plan(st, strat, pen):
    """罚时**已经**被游戏报过了，这里只说"策略要怎么改"。

    不重复"你被罚 5 秒"——游戏自带的工程师会念，我们再念就是叠音。
    2026-12-29 修（卡塔尔站）：先看净领先 = 后车差距 − 罚时，并把位次和后车
    差距一起说出来。P1 领先 24 秒就算罚 10 秒也还净领先 14 秒，此时任何
    "每圈追 X 秒 / 额外进站 / 换软胎赌一把"都是错的。
    """
    if not pen or pen < 2:
        return None
    remain = strat.get("lapsRemaining")
    if not remain:
        return None
    lap = st.get("lapData") or {}
    stops = lap.get("numPitStops") or 0
    pos = strat.get("position") or lap.get("position")
    lead_ms = strat.get("gapBehindMs")
    lead = lead_ms / 1000.0 if lead_ms is not None else None
    who = ("P%d " % pos) if pos else ""
    net = (lead - pen) if lead is not None else None

    if net is not None:
        if net >= 5:
            tail = "按节奏跑，不用追。" if stops > 0 else "到窗口正常进站，不用追。"
            return ("%s领先后车 %.0f 秒，罚 %d 秒后还净领先 %.0f 秒。%s"
                    % (who, lead, pen, net, tail))
        if net > 0:
            tail = "别额外进站，守住位置。" if stops > 0 else "进站窗口别拖，守住位置。"
            return ("%s领先后车 %.0f 秒，罚 %d 秒后只剩 %.1f 秒净领先。%s"
                    % (who, lead, pen, net, tail))

    # 后车差距读不到：不确定就不要求追，只按最坏情况给每圈补多少
    if net is None:
        per_lap = pen / max(float(remain), 0.1)
        return ("那 %d 秒我算进总成绩了：后车差距没读到，按最坏情况算，"
                "剩下 %.0f 圈每圈补 %.2f 秒。" % (pen, remain, per_lap))

    # net <= 0：罚时吃掉了领先，确实要追
    if stops > 0:
        per_lap = -net / max(float(remain), 0.1)
        return ("%s罚 %d 秒后净落后 %.1f 秒。剩下 %.0f 圈每圈追 %.2f 秒。"
                % (who, pen, -net, remain, per_lap))
    if remain >= 8:
        return ("那 %d 秒我算进策略了：等于先落后 %d 秒。"
                "原来的进站节奏不够用，窗口往前挪一圈，靠赛道追回来。"
                % (pen, pen))
    return ("那 %d 秒我算进去了：圈数不多了，纯靠赛道追 %d 秒不现实，"
            "进站时只能用新胎拼一把，或者赌安全车。" % (pen, pen))


def lap_diag(rec, tr, st, strat=None, avg_ms=None, prev_wear=None):
    """圈速慢了，找原因并给建议。

    不看单一指标，按"最可能解释掉速"的顺序排：
      交通（脏空气）→ 胎耗 → 操作（修正/刹车多）→ 天气
    每条都带具体数字，最后给一句能直接照做的建议。
    """
    t = (rec or {}).get("lapTimeMs")
    if not t:
        return None
    tr = tr or {}
    why, advice = [], []

    gap = tr.get("minGapToAheadS")
    if gap is not None and gap < 1.0:
        why.append("被前车挡着（最近 %.1f 秒）" % gap)
        advice.append("别贴着他耗胎，直道前拉开一点再冲，或者干脆提前进站换干净空气")

    wear = rec.get("tyresWearPercent")
    wear_now = max(wear) if wear else None
    if prev_wear is not None and wear_now is not None:
        d = wear_now - prev_wear
        # 2026-12-29 修（审查 P2-01）：原来单圈涨 ≥1.5% 就喊"考虑进站"。
        # 可 C1 稳态 3%/圈、C2 3.5、C3 5.2——1.5% 连半圈都不到，正常磨损也会触发。
        # 改成相对这套胎自己的平均磨损率（degPerLapPercent）看"是不是突然变快"。
        deg_rate = ((strat or {}).get("tyres") or {}).get("degPerLapPercent")
        expected = deg_rate if (deg_rate and deg_rate > 0.2) else 3.0
        if d >= max(1.5, expected * 1.8):
            why.append("这套胎这圈掉了 %.1f%%（现在 %.0f%%）" % (d, wear_now))
            advice.append("这圈磨损比平时快，下一圈收着点")
        elif wear_now >= 70 and d > 0:
            why.append("磨损已经 %.0f%%" % wear_now)
            advice.append("别再硬推这套胎了")

    rev = tr.get("steerReversals") or 0
    bp = tr.get("brakePct") or 0
    if rev >= 45:
        why.append("方向修正 %d 次，这圈不干净" % rev)
        advice.append("先别急，把走线跑顺")
    elif bp >= 26:
        why.append("刹车占了 %.0f%% 的时间" % bp)

    if (tr.get("wetPct") or 0) >= 25:
        why.append("有 %.0f%% 的时间压在水上" % tr["wetPct"])
        advice.append("雨地里本来就慢，别拿干地圈速比自己")

    head = "这圈 %s" % _fmt_lap(t)
    if avg_ms:
        head += "，比平均慢 %.1f 秒" % ((t - avg_ms) / 1000.0)

    if not why:
        return head + "。看不出明显原因——胎温、油量、交通都正常，可能是节奏或风向。"

    text = head + "。原因：" + "；".join(why[:2]) + "。"
    if advice:
        text += advice[0] + "。"
    return text


def session_kind(sess):
    """'race' / 'quali' / 'practice' / 'other'

    为什么要分：进站博弈、轮胎撑不撑得到终点、红旗换什么胎，
    这些**只有正赛才有意义**。练习赛和排位赛没有"还剩几圈"，
    套用正赛逻辑只会说错话。
    """
    sid = (sess or {}).get("sessionTypeId")
    if sid in RACE_SESSIONS:
        return "race"
    if sid in QUALI_SESSIONS:
        return "quali"
    if sid in PRACTICE_SESSIONS:
        return "practice"
    return "other"


def is_race(st):
    return session_kind((st or {}).get("session")) == "race"


# ---------------------------------------------------------------- 安全车

def safety_car(st, strat, vsc=False):
    """安全车/虚拟安全车出来的那一下：进不进站。

    这是整场比赛最值钱的决策点——SC 下进站损失大约是平时的三分之一
    （全场减速，别人也在慢），所以"撑不到终点"的胎必须在这时换掉。
    """
    if not is_race(st):
        return None

    lap, status, sess, t = _parts(st, strat)
    if _pit_state(lap) in (1, 2):
        return None                       # 已经在维修区，别废话

    name = "虚拟安全车" if vsc else "安全车"
    comp = t.get("compound") or status.get("actualTyreCompound") or "这套胎"
    age = t.get("ageLaps")
    left = t.get("lapsLeftAtCurrentRate")
    remain = strat.get("lapsRemaining")

    # 1) 胎撑不到终点 → 一般要进，但"刚换的胎 + 差太多"别急着白烧一套
    # 2026-12-29 修（审查 P1-04）：原来 remain - left > 12 或 age < 5 就一律不喊。
    # SC 是离散机会，差 13 圈也不该直接放弃这次便宜停站；只有"胎很新且缺口很大"
    # （现在停也只是多停一次）才不喊。
    if left is not None and remain and left < remain:
        deficit = remain - left
        if age is not None and age < 5 and deficit > 12:
            return call("Stay out, stay out",
                        "胎才 %d 圈，差 %d 圈，现在停只是多停一次。" % (age, deficit))
        if vsc:
            return call("Box box, box box",
                        "胎剩 %.0f 圈，差 %d 圈。VSC，进。" % (left, remain))
        return call("Box box, box box",
                    "胎剩 %.0f 圈，差 %d 圈。安全车，进。" % (left, remain))

    # 2) 胎够到终点：不再仅因"胎龄 ≥12"就无条件 Box（审查 P1-05）。
    #    只有剩下的圈数短到新胎收益能盖过这次停站，才值得进；否则省一次停站。
    if age is not None and age >= 12 and (remain is None or remain >= 6):
        if remain is not None and remain <= 8:
            return call("Box box, box box",
                        "只剩 %d 圈，这套 %d 圈了。安全车，换新胎冲。" % (remain, age))
        return call("Stay out, stay out",
                    "这套 %d 圈但够到终点。安全车不进，省一次停站。" % age)

    # 3) 刚换过 → 别进
    if age is not None and age <= 5:
        return call("Stay out, stay out", "才 %d 圈，撑得住。" % age)

    # 4) 数据不够硬 → 给条件，别装懂
    if left is not None and remain:
        return ("%s。算一下：这套胎还能跑 %.0f 圈，还差 %d 圈——撑不到就进来。"
                % (name, left, remain))
    return ("%s。如果这套胎撑不到终点，现在就进站。" % name)


# ---------------------------------------------------------------- 下雨

def _rain_turning(sess):
    """预报里下一次干湿状态变化：(几分钟后, 是否变湿, 降雨百分比) 或 None"""
    fc = sorted(sess.get("weatherForecast") or [], key=lambda x: x.get("inMin") or 0)
    if not fc:
        return None
    wet_now = (fc[0].get("rainPercent") or 0) >= 30
    for x in fc:
        if (x.get("inMin") or 0) > 120:
            break
        wet = (x.get("rainPercent") or 0) >= 30
        if wet != wet_now:
            return (x.get("inMin") or 0, wet, x.get("rainPercent") or 0)
    return None


def grip_warning(st, strat):
    """赛道在变湿、但游戏还没报"下雨"—— 只在数据三条件同时成立时开口。

    为什么要这条：F1 25 的 weatherId 是"天气状态"，不是"路面湿度"，它换档比实际
    湿度晚好几圈。2026-10-25 英特拉格斯：他第 4 圈就滑了，游戏第 9 圈才改口说小雨，
    中间五圈全靠自己扛，一圈亏 1.2–1.6 秒。这五圈正是我们能补的位置。
    """
    w = strat.get("wet") or {}
    g = w.get("gripLoss")
    if not g:
        return None
    if w.get("onWetTyre"):
        return None                      # 已经在雨胎上，不用提醒
    # TR 规范：一条 ≤14 个汉字，只给判断和动作。磨损、胎温这些数他 HUD 上看得到。
    return "抓地在掉，不像胎。半雨准备。"


def rain_start(st, strat):
    """刚开始下雨：换不换雨胎、换哪种。"""
    lap, status, sess, t = _parts(st, strat)
    if _pit_state(lap) in (1, 2):
        return None
    comp = t.get("compound") or status.get("actualTyreCompound") or "?"
    remain = strat.get("lapsRemaining")

    # 已经在雨胎上 → 不用动
    if is_inter(comp) or is_wet(comp):
        return call("Stay out, stay out", "已经在雨胎上了。")

    # 只剩几圈 → 不值得换
    if remain is not None and remain <= 3:
        return call("Stay out, stay out", "只剩 %d 圈，别换。" % remain)

    rain = (sess.get("weatherForecast") or [{}])[0].get("rainPercent") or 0
    wid = sess.get("weatherId") or 0
    heavy = wid >= 4 or rain >= 70

    # 雨会不会很快停？如果 10 分钟内转干，撑一下更划算
    turn = _rain_turning(sess)
    if turn and not turn[1] and turn[0] <= 10:
        # 雨停时间游戏会说，这里只给"撑住"这个决定
        return call("Stay out, stay out", "雨很快停，干胎撑。")

    if heavy:
        return call("Box box, box box", "大雨。全雨胎，进。")

    # 温和的雨：先说清代价，再给选择
    # 游戏自带的工程师会报"开始下雨"，这里不重复，只说该做什么
    return call("Box box for inters", "半雨，进。")


def rain_stop(st, strat):
    """雨停了：什么时候换回干胎。"""
    lap, status, sess, t = _parts(st, strat)
    if _pit_state(lap) in (1, 2):
        return None
    comp = t.get("compound") or status.get("actualTyreCompound") or "?"
    remain = strat.get("lapsRemaining")

    if is_inter(comp) or is_wet(comp):
        if remain is not None and remain <= 2:
            return call("Stay out, stay out", "只剩 %d 圈，撑到底。" % remain)
        return call("Box this lap, box this lap", "干胎，进。")
    return call("Stay out, stay out", "干胎继续。")


def rain_eta(st, strat, minutes, weather):
    """预报说 N 分钟后下雨——提前那一下该干什么。"""
    lap, status, sess, t = _parts(st, strat)
    if _pit_state(lap) in (1, 2):
        return None
    comp = t.get("compound") or status.get("actualTyreCompound") or "?"
    if is_inter(comp) or is_wet(comp):
        return None                       # 已经是雨胎了，不用提醒

    # 游戏自带的工程师会报"X 分钟后有雨"。我们不重复时间，
    # 只给它换算出来的**圈数** —— 那个它不给。
    at = (strat.get("wet") or {}).get("rainAtLap")
    # 只给"第几圈"，**不加指令**。以前写"别进，等雨"，几圈后真的下雨又喊"半雨，进"，
    # 用户听到的就是"前面让我别进、后面一直让我进"（2026-10-25）。
    # 预报本身还可能偏差（游戏给的分钟数就不准），所以只报事实。
    if at:
        return "第 %d 圈下雨。" % at
    return "快下雨了。"


# ---------------------------------------------------------------- 轮胎

def tyre_critical(st, strat):
    """胎撑不到终点——在还没进站的时候提醒一次该进站了。"""
    if not is_race(st):
        return None

    lap, status, sess, t = _parts(st, strat)
    if _pit_state(lap) in (1, 2):
        return None
    left = t.get("lapsLeftAtCurrentRate")
    remain = strat.get("lapsRemaining")
    cur = strat.get("currentLap")
    if left is None or not remain or not cur:
        return None
    # 雨胎不按磨损外推。半雨在雨里几乎不磨（实测 14 圈只掉 2.5 秒），
    # 拿它算"还剩几圈"会得出"第 35 圈进站"这种没意义的话 ——
    # 雨天换胎的驱动力是天气，不是胎耗。
    comp_now = t.get("compound") or (st.get("carStatus") or {}).get("actualTyreCompound") or ""
    if "雨" in comp_now:
        return None
    # 保护：算出来"还能跑 0 圈"是新胎数据还没成形（第 1 圈必然如此）。
    # 2026-10-20 第 1 圈就喊了句"这套C3还能跑 0 圈，第 1 圈之前进来最合适"。
    if left < 1 or cur < 3:
        return None
    if plan_blocks_pit(st, strat):
        return None                      # 红旗已定"一套到底"，别自相矛盾
    if left >= remain - 0.5:
        return None
    # 还差十几圈的先不喊。第 4 圈说"胎剩 22 圈，第 26 圈进"没有行动价值 ——
    # 真正该开口是"很快就得进"（差 8 圈以内）。
    # ⚠️ 上一版把这个判断加到了 safety_car 里（改错函数），重放才发现没生效。
    if remain - left > 8:
        return None
    pit_lap = int(cur + left)
    return call("Box this lap, box this lap",
                "胎剩 %.0f 圈，差 %d 圈。第 %d 圈进。" % (left, remain, pit_lap))




# ---------------------------------------------------------------- 全局计划
#
# 为什么要有它：红旗那一下本来已经把话说清楚了 ——「重启换白胎，19 圈一套到底」。
# 但那条结论当时只是一句话，没有变成状态。六分钟后，胎耗判据（用的是红旗前
# 旧胎的斜率）、undercut 判据（各自独立）照样开火，于是同一套胎先听到
# 「够到终点」、40 秒后又听到「Undercut，进」。
# 2026-12-11 拉斯维加斯正赛实测：13:59 红旗→一套到底，14:06 喊进站，14:12 又喊 undercut。
#
# 现在：红旗给出的配方 + 圈数落成一条计划；所有"要不要进站"的判据先问它。
# 计划只在「换了胎 / 重启后圈号回退 / 剩圈不够」时失效。
_PLAN = {}          # uid -> {"compound": "白胎", "set_lap": 6, "at": 时间}


def _uid(st):
    return (st or {}).get("sessionUID") or "default"


def _plan_set(st, compound, lap):
    _PLAN[_uid(st)] = {"compound": compound, "set_lap": lap, "at": time.time()}


def _plan_clear(st):
    _PLAN.pop(_uid(st), None)


def _plan(st):
    """取当前计划，顺手做过期检查：圈号回退（重启/重开）或已经换过胎就作废。"""
    p = _PLAN.get(_uid(st))
    if not p:
        return None
    lap = ((st.get("lapData") or {}).get("currentLapNum") or 0)
    if lap and p.get("set_lap") and lap < p["set_lap"]:
        _PLAN.pop(_uid(st), None)
        return None
    return p


def active_plan(st):
    """公开只读接口：当前会话内计划（红旗后生成）是否仍有效；无效返回 None。

    2027-01-02 加：供 bridge/race_ops 判断“会话内计划是否压过赛前 racePlan”。
    """
    return _plan(st)


def plan_blocks_pit(st, strat):
    """计划说"这套胎跑到终点"，那就别再喊进站。

    只在计划配方与当前绑定的配方一致、且这套胎确实够跑完时才拦。
    爆胎、降雨、安全车这类由别的判据负责（它们有各自的强制入口，不走这里）。
    """
    p = _plan(st)
    if not p:
        return False
    t = (strat or {}).get("tyres") or (strat or {}).get("tyre") or {}
    comp = t.get("compound") or ""
    if p.get("compound") and comp and p["compound"] not in comp:
        return False                     # 已经换成别的了，计划作废
    left = t.get("lapsLeftAtCurrentRate")
    remain = (strat or {}).get("lapsRemaining")
    if left is None or remain is None:
        return False
    return left >= remain - 1.0


# ---------------------------------------------------------------- 红旗

def _next_rain(sess):
    """预报里下一次"要下雨"：(几分钟后, 降雨百分比) 或 None"""
    fc = sorted(sess.get("weatherForecast") or [], key=lambda x: x.get("inMin") or 0)
    for x in fc:
        m = x.get("inMin") or 0
        if m <= 0:
            continue
        if (x.get("rainPercent") or 0) >= 30:
            return (m, x.get("rainPercent") or 0)
    return None


def red_flag(st, strat):
    """红旗：比赛暂停，可以免费换胎 —— 这是重做策略的最好时机。

    真实规则和游戏都是：红旗期间大家停车，换胎不损失时间（相对位置由重启决定）。
    所以这时唯一要算的是"重启后用哪套胎跑完剩下的圈"。
    """
    if not is_race(st):
        return None

    lap, status, sess, t = _parts(st, strat)
    remain = strat.get("lapsRemaining")
    comp = t.get("compound") or status.get("actualTyreCompound") or "这套胎"
    age = t.get("ageLaps")
    wear = t.get("wearNowPercent")

    # ---- 现在就在下雨：按雨量选雨胎
    fc = sorted(sess.get("weatherForecast") or [], key=lambda x: x.get("inMin") or 0)
    wet_now = bool(fc) and (fc[0].get("rainPercent") or 0) >= 30
    if wet_now:
        rain = fc[0].get("rainPercent") or 0
        tyre = "全雨胎" if rain >= 70 else "半雨胎"
        # 游戏会报"在下雨"。我们只给"重启上什么胎"这个决定
        return call("Red flag, red flag", "重启上%s。换胎不丢时间。" % tyre)

    # ---- 马上要下雨：先上雨胎，别等下雨再进站
    nxt = _next_rain(sess)
    if nxt and nxt[0] <= 15:
        tyre = "全雨胎" if nxt[1] >= 70 else "半雨胎"
        return call("Red flag, red flag",
                    "%d 分钟后有雨（%d%%），重启直接上%s——"
                    "换胎不丢时间，别等雨下来再进站。" % (nxt[0], nxt[1], tyre))

    # ---- 干地：按剩下圈数选配方
    if remain is None:
        return call("Red flag, red flag", "换新胎，不丢时间。")

    # 只用颜色说胎（用户明确要求，他记不住 C1–C5）
    if remain <= 8:
        pick, why = "红胎", "剩 %d 圈" % remain
    elif remain <= 16:
        pick, why = "黄胎", "剩 %d 圈，一套到底" % remain
    else:
        pick, why = "白胎", "%d 圈一套到底" % remain

    # lap 是 lapData 字典（见 _parts），计划里存圈号
    _plan_set(st, pick, (lap.get("currentLapNum") or 0))
    head = "Red flag, red flag。"
    if age is not None:
        head += "这套 %d 圈" % age
    return head + "，重启换%s，%s。" % (pick, why)


# ---------------------------------------------------------------- 故障

_FAULT_SEEN = {}          # uid -> 已经报过的故障集合（同一个只报一次）


_PLAN_CACHE = {}


def _track_plan(track_id):
    """读赛前生成的 plans/ers_<trackId>.json（按赛道算的预算，不是通用常数）。"""
    if not track_id:
        return None
    if track_id in _PLAN_CACHE:
        return _PLAN_CACHE[track_id]
    import json
    import os
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "plans", "ers_%s.json" % track_id)
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        d = None
    _PLAN_CACHE[track_id] = d
    return d


def _gap_behind_ms(st):
    """后车离我多远：找名次 = 我+1 的车，它的 gapAheadMs 就是差距。"""
    lap = st.get("lapData") or {}
    me = lap.get("position")
    if not me:
        return None
    for g in st.get("gridLap") or []:
        if g.get("position") == me + 1 and g.get("gapAheadMs"):
            return g["gapAheadMs"]
    return None


def ers_plan(st, strat):
    """你问才答：这场电怎么分。

    数据优先级：赛前按这条赛道算好的 plans/ers_<track>.json > 现场估算。
    有赛道计划时给到"哪一段放多少"，没有就说清楚"这条赛道还没算过"。
    """
    status = st.get("carStatus") or {}
    store = status.get("ersStorePercent")
    if store is None:
        return None
    sess = st.get("session") or {}
    plan = _track_plan(sess.get("trackId"))
    remain = strat.get("lapsRemaining")
    gap_ahead = (strat.get("gapToCarInFrontMs") or 0) / 1000.0
    gap_behind = (_gap_behind_ms(st) or 0) / 1000.0

    if plan and plan.get("zones"):
        zones = sorted(plan["zones"], key=lambda z: -z["shareMJ"])[:2]
        alloc = "；".join("%s %.1f 兆焦" % (z["name"], z["shareMJ"]) for z in zones)
        head = "按这场算好的预算（每圈 %.1f 兆焦）：%s" % (plan.get("budgetMJ") or 0, alloc)
        tail = "，其余段收着跑，跨线不低于 %d%%。" % (plan.get("reservePct") or 20)
        if gap_behind and gap_behind < 1.0:
            tail = "。后车 %.1f 秒，最后一段直道末端留 30%% 等他 DRSE。" % gap_behind
        elif gap_ahead and gap_ahead < 1.0:
            tail = "。前车 %.1f 秒，进最长那段前把电提到 60%% 以上，全放。" % gap_ahead
        return head + tail
    # 没有赛道计划：只说原则，不编位置
    return ("这场还没算过预算（赛前跑一次 ers_plan.py 就有了）。先按老规矩："
            "长直道放，跨线留 20%%，后车 1 秒内留 30%%。")


def battle_plan(st, strat, mode):
    """进攻 / 防守 —— 你主动问才答，带距离和电量。"""
    status = st.get("carStatus") or {}
    store = status.get("ersStorePercent")
    gap_ahead = (strat.get("gapToCarInFrontMs") or 0) / 1000.0
    gap_behind = (_gap_behind_ms(st) or 0) / 1000.0
    if store is None:
        return None
    plan = _track_plan((st.get("session") or {}).get("trackId"))
    long_zone = None
    if plan and plan.get("zones"):
        long_zone = max(plan["zones"], key=lambda z: z["shareMJ"])

    if mode == "attack":
        if not gap_ahead:
            return "前面没人，不用进攻。"
        if gap_ahead > 2.0:
            return "前车 %.1f 秒，还不在攻击范围——先省电，等他掉速。" % gap_ahead
        if store < 40:
            return ("前车 %.1f 秒，但电只剩 %.0f%%：这段先跟住，"
                    "等下一圈充满再动手。" % (gap_ahead, store))
        return ("前车 %.1f 秒、电 %.0f%%：进%s前把电打满，全放，"
                "争取在直道末端进 1 秒。" % (gap_ahead, store,
                                          long_zone["name"] if long_zone else "最长直道"))
    # defend
    if not gap_behind:
        return "后面没人跟，按预算跑就行。"
    if gap_behind > 1.5:
        return "后车 %.1f 秒，暂时安全——按预算放，别提前抽干。" % gap_behind
    if store < 30:
        return ("后车 %.1f 秒、电只剩 %.0f%%：危险，接下来两圈少放，"
                "把电攒到 50%% 以上再谈防守。" % (gap_behind, store))
    return ("后车 %.1f 秒、电 %.0f%%：够用。直道末端留 30%%，"
            "等他 DRSE 那一下再放，别提前打空。" % (gap_behind, store))


def fault_call(st, strat):
    """机械/电子故障：DRS、ERS、爆缸、卡死。

    这几个字段一直在包里（CarDamage 的 m_drsFault / m_ersFault /
    m_engineBlown / m_engineSeized），只是一直没人读。
    比"你自己感觉到没 DRS"早几秒，这几秒够改策略。
    """
    if not is_race(st):
        return None
    d = st.get("carDamage") or {}
    if not d:
        return None
    uid = st.get("sessionUID") or "default"
    seen = _FAULT_SEEN.setdefault(uid, set())
    present = set()
    for key, text in (("engineBlown", "引擎爆了"),
                      ("engineSeized", "引擎卡死"),
                      ("drsFault", "DRS 故障"),
                      ("ersFault", "ERS 故障")):
        if d.get(key):
            present.add(key)
            if key not in seen:
                seen.add(key)
                tail = "，直道防守靠不住了" if key == "drsFault" else ""
                return call("Fault, fault", "%s%s。按故障后的车继续比赛，别硬拼。" % (text, tail))
    # 2026-12-29 修（审查 P2-02）：故障恢复后清掉标记，同场再次发生还能再报一次。
    for key in list(seen):
        if key not in present:
            seen.discard(key)
    return None


# ---------------------------------------------------------------- 温度

COLD_BRAKE = 350      # °C：刹车片低于这个温度基本抓不住（工作区大约 400–1000）
COLD_TYRE = 70        # °C：胎面低于这个就是"没到工作温度"


def temps(st):
    """(最冷的刹车, 最冷的胎面, 最冷的胎体)，缺数据给 None"""
    tel = st.get("carTelemetry") or {}
    def _min(key):
        v = [x for x in (tel.get(key) or []) if x]
        return min(v) if v else None
    return _min("brakesTempC"), _min("tyresSurfaceTempC"), _min("tyresInnerTempC")


def cold_warning(st, sc=False):
    """安全车下/刚换胎那两圈，刹车和轮胎会掉温度——重启那一下最容易锁死、打滑。

    纯中文：这里要说清"哪个温度低、低到多少"，英文缩写反而丢信息。
    """
    bmin, smin, imin = temps(st)
    cold_brake = bmin is not None and bmin < COLD_BRAKE
    cold_tyre = smin is not None and smin < COLD_TYRE
    if not (cold_brake or cold_tyre):
        return None
    # TR 风格：报数值 + 一个动作。不说"太冷了""暖起来"这类解释
    bits = []
    if cold_brake:
        bits.append("刹车 %d 度" % bmin)
    if cold_tyre:
        bits.append("胎 %d 度" % smin)
    if cold_brake and cold_tyre:
        act = "重踩两下，先别推"
    elif cold_brake:
        act = "直道重踩两下"
    else:
        act = "先别推"
    return "%s。%s。" % ("、".join(bits), act)


# ---------------------------------------------------------------- 电量

ERS_MAX_J = 4_000_000     # F1 25 的 ERS 电池容量量级（4 MJ）


_ERS_SILENT = True        # 默认不主动说 ERS（用户 2026-12-12 明确要求）


def ers_warning(st, strat, laps=None):
    """ERS 只在两种情况下主动开口，其余一律闭嘴。

    用户原话："除非亏电亏得很严重、或者浪费得非常严重，否则都不要说；
    基本上只有我主动问的时候才说。" 所以这里把日常的"还剩 X%"全删了。

    开口条件（连续三圈成立才算）：
      · 亏电：跨线电量 < 8%  —— 下一圈没有电可守，出弯扭矩也会掉
      · 浪费：跨线电量 > 88% —— 三圈几乎没放，等于白背着电池跑
    """
    if not laps or not _ERS_SILENT:
        return None
    recent = [l for l in laps[-3:]
              if l.get("ersAtLinePercent") is not None and l.get("lapTimeMs")]
    if len(recent) < 3:
        return None
    vals = [l["ersAtLinePercent"] for l in recent]
    if max(vals) <= 8:
        return ("连着三圈跨线都快没电了（最低 %.0f%%）——先收一收，"
                "把电留给防守那一下，不然出弯也拖不动。" % min(vals))
    if min(vals) >= 88:
        return ("连着三圈跨线还剩 %.0f%% 以上，基本没放 —— "
                "直道上放开，电背在身上不给你任何好处。" % min(vals))
    return None


def tyre_integrity(st, strat=None):
    """胎体损伤 / 起泡 —— 但**不能按绝对值报**。

    🔴 2026-10-25 实测纠正（上一版阈值 40% 是错的）：
    从原始包把 `tyresDamagePercent` 全程拉出来看，它是**随里程线性累积**的：
        开场 0% → 475 秒 4% → 1312 秒（换胎）回到 1% → 结尾 51%
    换胎才清零，中间只涨不跌，跑满一套必然超过 40%。
    结果整场从第 33 圈起每 90 秒念一次「胎体 XX%，要炸。换。」—— 一共 12 遍，
    而他在赛道上什么都做不了，纯粹是噪音（用户 2026-10-25："最后那几圈一直在吵我"）。

    所以改成按"**异常**"判，不按"高"判：
      · 起泡 ≥50%：抓地会突然掉，这个是真事（本场全程 0，没误报）
      · 胎体**单圈涨 ≥8%**：正常累积约 2%/圈，一下涨 8% 说明压到东西/撞了
      · 胎体绝对值 ≥85%：才叫"要炸"（51% 跑完全场都没事，说明 50% 完全正常）
    """
    d = st.get("carDamage") or {}
    dmg = max(d.get("tyresDamagePercent") or [0] or [0])
    blis = max(d.get("tyreBlistersPercent") or [0] or [0])
    jump = ((strat or {}).get("tyres") or {}).get("damageJumpPerLap")
    if blis >= 50:
        return "起泡 %d%%，抓地会掉。准备进。" % blis
    if jump is not None and jump >= 8:
        return "胎体一下掉了 %d%%。可能扎了。" % int(jump)
    if dmg >= 85:
        return "胎体 %d%%，要炸。" % dmg
    return None


# ---------------------------------------------------------------- 黄旗

def yellow_flag(sess, lap):
    """黄旗该怎么报 —— 关键是"你在不在黄旗区里"，不是报一个玩家看不懂的赛段编号。

    规则背景：黄旗按赛段（marshal zone）出，一个赛段黄，整段都要减速、不许超车，
    一直到下一个旗点转绿。所以"离黄旗多远"是唯一有用的信息。
    返回 (文本, 是否紧急)；没有黄旗返回 (None, False)。
    """
    zones = sess.get("marshalZones") or []
    ys = [(i, z) for i, z in enumerate(zones) if z.get("flag") == 3]
    if not ys:
        return None, False

    length = sess.get("trackLengthM") or 0
    here = (lap or {}).get("lapDistanceM")
    if not length or here is None:
        return ("黄旗，前面出事了。这一段不许超车，收着点。", True)

    # 先判"我是不是已经在这段黄旗里"：赛段 i 的范围是 start[i] ~ start[i+1]
    for i, z in ys:
        start = (z.get("startPct") or 0) * length
        end = (zones[i + 1].get("startPct") * length) if i + 1 < len(zones) else length
        if start <= here < end:
            return ("你现在就在黄旗区里。明显减速，不许超车，随时准备避让。", True)

    # 不在里面：按圈绕过去，找最近的一段还有多远
    gap = None
    for i, z in ys:
        d = ((z.get("startPct") or 0) * length - here) % length
        gap = d if gap is None else min(gap, d)
    if gap is not None and gap <= 1500:
        return ("前方约 %d 米黄旗，前面出事了。不许超车，收着点。"
                % (int(round(gap / 50.0)) * 50), True)
    return ("黄旗在赛道另一段，不在你这半圈。注意别在那边超车。", False)


def chase_warning(st, strat, trend):
    """trend：每圈追近多少秒（正数 = 在追近）。"""
    if not trend or trend < 0.2:
        return None
    gap_ms = strat.get("gapToCarInFrontMs")
    if not gap_ms:
        return None
    gap = gap_ms / 1000.0
    t = strat.get("tyres") or {}
    left = t.get("lapsLeftAtCurrentRate")
    remain = strat.get("lapsRemaining")

    # 追得上但胎撑不住 → 先保胎，这是最容易被忽略的一条。
    # 2026-12-29 修（审查 P2-03）：如果已经定好了停站计划（_plan 有值），
    # 胎撑不到终点本来就是计划内的事，不该因此禁止追击。
    if left is not None and remain and left < remain and not _plan(st):
        return call("Don't push", "胎撑不到终点。别追。" )

    if gap <= 1.0:
        return "DRS 范围，%.1f 秒。" % gap
    eta = (gap - 1.0) / trend
    if eta > 12:
        return None                      # 还远，别吵
    return call("Push, push", "每圈 %.1f，差 %.1f。%d 圈进 DRS。"
                % (trend, gap, max(1, eta)))


# ---------------------------------------------------------------- 进站博弈

# 新胎相对旧胎每圈赚多少秒（2026-12-29 修审查 P1-07）。
# 原来写死 1.0 s/圈、undercut 按两圈赚 2 秒算 —— 比实测高 2–10 倍：
#   12-27/28 卢赛尔同油校正：C3 比 C2 快约 0.5–0.6 s/圈，C2 比 C1 快约 0.1–0.25。
# 现在优先问 tyre_model（有该赛道拟合时拿旧胎接下来两圈的掉速），
# 没有模型才退回这张实测配方差表；再没有才用 0.25 的保守值。
FRESH_GAIN_PER_LAP = 0.25
COMPOUND_GAIN_S = {("C3", "C2"): 0.55, ("C2", "C1"): 0.20, ("C3", "C1"): 0.75}


def _pit_loss_s(st, strat, default=None):
    """进站净损失：优先用本场 analysis.pit_loss() 的 totalNetSec（进站圈+出站圈两圈
    相对两个干净圈的净损失，卡塔尔 12-28 正赛实测约 29.8 s），没有才用常数。"""
    p = (strat or {}).get("pitLoss") or {}
    net = p.get("totalNetSec")
    try:
        if net is not None and 10.0 <= float(net) <= 60.0:
            return float(net)
    except (TypeError, ValueError):
        pass
    return float(PIT_LOSS_S if default is None else default)


def _fresh_gain_per_lap(st, strat, rtyre):
    """undercut 时新胎相对前车旧胎每圈赚多少秒，返回 (值, 来源)。"""
    comp_new = (strat.get("tyres") or {}).get("compound")
    comp_old = (rtyre or {}).get("compound")
    age_old = (rtyre or {}).get("ageLaps") or 0
    track = (st.get("session") or {}).get("trackId")
    if track is not None and comp_old and age_old:
        try:
            import tyre_model
            m = tyre_model.get_model(int(track), comp_old)
            if m.get("available"):
                d = tyre_model.predict_loss(m, int(age_old), int(age_old) + 2) / 2.0
                off = 0.0
                if comp_new and comp_new != comp_old:
                    off = COMPOUND_GAIN_S.get((comp_new, comp_old), 0.0)
                if d is not None:
                    return max(0.0, d + off), "胎模+配方差"
        except Exception:
            pass
    if comp_new and comp_old != comp_new:
        off = COMPOUND_GAIN_S.get((comp_new, comp_old))
        if off is not None:
            return off, "实测配方差"
    return FRESH_GAIN_PER_LAP, "保守经验值"


def find_rival(st, strat):
    """按名次找"紧挨着前面那台车"，返回 (他的圈数据, 他的轮胎)。"""
    # 名次以策略结论为准，没有就退回落包里的实时值
    pos = strat.get("position") or (st.get("lapData") or {}).get("position")
    grid = st.get("gridLap") or []
    if not pos or not grid or pos <= 1:
        return None, None
    rival = None
    for c in grid:
        if c.get("position") == pos - 1:
            rival = c
            break
    if not rival:
        return None, None
    tyre = None
    for x in (st.get("gridStatus") or []):
        if x.get("carIdx") == rival.get("carIdx"):
            tyre = x
            break
    return rival, tyre


# ---------------------------------------------------------------- 出站交通
#
# undercut/overcut 只算"两圈赚多少秒"是不够的：赚 2 秒，但出站落在慢车后面
# 被堵 3 圈，等于白进。真实工程师进站前必看三件事：
#   ① 出站会落到谁后面（后车在我进站的 20 秒里会不会超过去）
#   ② 那个人是不是还在用旧胎（旧胎 → 我能咬住；新胎 → 我出站就被拉开）
#   ③ 后面还有几台车会一起掉到我前面（连环堵）
PIT_LOSS_S = 22.0        # 进站净损失（通道 + 限速 + 停站），拉斯维加斯实测 ~21–23 s


def traffic_after_pit(st, loss_s=None):
    """估算进站后的落点与会被谁堵。

    单纯的"gap < loss 就掉位置"不成立：**同圈也进站的车同样损失 20 秒**，
    他不会从我前面过去。真正会过去的是"还在场上跑、且这套胎还能撑"的车。
    所以逐个判断：后车如果 3 圈内就要进站 → 不算；还能跑 >3 圈 → 算他会过去。

    2026-12-29（审查 P1-02）：margin 的含义是「出站时他领先我多少秒」，
    `blocked = margin < 1.5` 专指「出站就贴在他后 1.5 秒内吃脏空气」，
    不是"会不会被超越"。新增语义化字段 exitGapS / closelyBlocked，
    旧键保留兼容；loss_s 不传时用 PIT_LOSS_S。
    """
    if loss_s is None:
        loss_s = PIT_LOSS_S
    gl = st.get("gridLap") or []
    me = (st.get("lapData") or {}).get("position")
    if not gl or not me:
        return None
    mine = next((g for g in gl if g.get("position") == me), None)
    if not mine:
        return None
    my_lead = mine.get("leaderMs")
    if my_lead is None:
        return None

    # 对手"I 还能跑几圈"（来自 TyreSets 的 lifeSpan，或圈速推算）
    est = {e.get("position"): e for e in (st.get("rivalsEst") or [])
           if e.get("position")}
    behind, staying = [], []
    for g in gl:
        lm, pos = g.get("leaderMs"), g.get("position")
        if lm is None or pos is None or pos <= me:
            continue
        gap = (lm - my_lead) / 1000.0
        if gap < 0 or gap > loss_s:
            continue
        e = est.get(pos) or {}
        life = e.get("lapsLeftGuess")
        # 3 圈内要进站的车 → 他也在丢 20 秒，不会超我
        if life is not None and life <= 3:
            continue
        behind.append((gap, pos, life))
    if not behind:
        return {"gapBehind": None, "dropped": 0, "margin": None,
                "exitGapS": None, "blocked": False, "closelyBlocked": False}
    behind.sort()
    gap_b, pos_b, life_b = behind[0]
    # 出站时他领先我多少：我损失 loss_s，他这段时间继续跑
    margin = loss_s - gap_b
    return {"gapBehind": round(gap_b, 1), "dropped": len(behind),
            "margin": round(margin, 1), "exitGapS": round(margin, 1),
            "blocked": margin < 1.5, "closelyBlocked": margin < 1.5,
            "nearestPos": pos_b, "nearestLife": life_b}


def pit_call(st, strat):
    """undercut / overcut 值不值得做。返回一句话或 None。

    undercut（你先进）：靠出站那两圈新胎跑出的时间，抢在他进站之前超过去。
    overcut（他先进）：你留在外面，用干净空气 + 还能用的胎把时间赚回来。

    两个都要靠整张表才知道：他跑第几圈、进没进站、胎有多旧。
    """
    if not is_race(st):
        return None

    lap, status, sess, t = _parts(st, strat)
    if _pit_state(lap) in (1, 2):
        return None
    if plan_blocks_pit(st, strat):
        return None                      # 计划是"一套到底"，别再提 undercut
    rival, rtyre = find_rival(st, strat)
    if not rival:
        return None

    gap = (strat.get("gapToCarInFrontMs") or 0) / 1000.0
    remain = strat.get("lapsRemaining")
    age = t.get("ageLaps")
    left = t.get("lapsLeftAtCurrentRate")
    comp = t.get("compound") or "胎"
    if not gap or not remain or remain < 4:
        return None

    # ---- overcut：他已经进站了
    if rival.get("pit") in (1, 2):
        if left is not None and left < 1.5:
            return None                    # 自己的胎也快没了，没资格谈 overcut
        return call("Overcut, overcut", "他进了。留在外面，胎还有 %s 圈。"
                    % (("%.0f" % left) if left is not None else "几"))

    # ---- undercut：我们离得近，而且我们的胎比他的旧（新胎才有赚）
    if age is None or age < 6:
        return None
    if rtyre and rtyre.get("ageLaps") is not None and rtyre["ageLaps"] < age - 4:
        return None                        # 他的胎比我们还新，undercut 没意义

    loss = _pit_loss_s(st, strat)
    per_lap, _src = _fresh_gain_per_lap(st, strat, rtyre)
    gain = round(per_lap * 2, 2)           # 出站后两圈的收益
    tr = traffic_after_pit(st, loss) or {}
    blocked = tr.get("closelyBlocked")
    behind_txt = ""
    if tr.get("dropped"):
        behind_txt = "，但会掉到 %d 台车后面（最近 %.1f 秒）" % (
            tr["dropped"], tr.get("gapBehind") or 0)

    # 出站就贴人鼻子 → 赚的时间全被脏空气吃掉，不进
    if blocked and gap <= gain:
        return call("Undercut is marginal",
                    "离他 %.1f 秒能赚 %.1f 秒，但出站会贴在第 %s 名后面 %.1f 秒，"
                    "脏空气吃掉收益 —— 这圈别进，等干净窗口。"
                    % (gap, gain, tr.get("nearestPos"), tr.get("margin") or 0))
    if gap <= gain:
        return call("Undercut, undercut", "离他 %.1f 秒。进，两圈赚 %.1f 秒%s。"
                    % (gap, gain, behind_txt))
    if gap <= 3.5:
        return call("Undercut is marginal",
                    "离他 %.1f 秒，只赚 %.1f 秒%s。赌就进。"
                    % (gap, gain, behind_txt))
    return None


def pit_traffic(st, strat):
    """你问"进站会不会被堵"时回答：会落到谁后面、被堵多久。"""
    tr = traffic_after_pit(st, _pit_loss_s(st, strat))
    if not tr:
        return None
    if not tr.get("dropped"):
        return ("出站空着：后面最近的也差 %.1f 秒，进站不会掉位置。"
                % (tr.get("gapBehind") or 0) if tr.get("gapBehind") else "出站空着，不会掉位置。")
    if tr["blocked"]:
        life = tr.get("nearestLife")
        who = ("他那套胎只剩 %s 圈，出站就贴着一台慢车，脏空气会把新胎优势吃掉一半"
               % life) if life is not None and life <= 4 else \
              ("出站就贴着他，脏空气会把新胎优势吃掉一半")
        return ("会掉到第 %s 名后面 %.1f 秒 —— %s，建议等窗口。"
                % (tr.get("nearestPos"), tr.get("margin") or 0, who))
    return ("会掉到第 %s 名后面 %.1f 秒，总共 %d 台车从我前面过去，"
            "但距离还算干净，能接受。"
            % (tr.get("nearestPos"), tr.get("margin") or 0, tr["dropped"]))


def rival_strategy(st, strat, history=None, wear_hist=None):
    """预测前车还要不要停 —— 就是虚拟工程师说的"他会停一站/两站"。

    三样数据拼出来的：
      · history[carIdx]["tyreStints"] —— 他一共换过几套胎（= 已经停过几次）
      · gridDamage —— 他那套胎当前的磨损（包里 22 台车都有）
      · wear_hist[carIdx] —— 每圈线记的磨损，算他的退化率

    没有退化率就不编"还要停几次"，只说已经停过几次。
    """
    if not is_race(st):
        return None

    rival, rtyre = find_rival(st, strat)
    if not rival:
        return None
    ci = rival.get("carIdx")
    remain = strat.get("lapsRemaining")
    if not remain:
        return None

    stints = ((history or {}).get(ci) or {}).get("tyreStints") or []
    stops = max(0, len(stints) - 1)

    wear = None
    for d in (st.get("gridDamage") or []):
        if d.get("carIdx") == ci:
            wear = d.get("wearMax")
            break

    head = "前车" + ("已经停过 %d 次" % stops if stops else "还没进过站")
    if wear is None:
        return None

    rate = None
    h = (wear_hist or {}).get(ci) or []
    if len(h) >= 2:
        (l0, w0), (l1, w1) = h[0], h[-1]
        if l1 > l0 and w1 >= w0:
            rate = (w1 - w0) / float(l1 - l0)

    if not rate or rate <= 0.2:
        # 只有 1 个磨损点，算不出退化率。这时**不说**——
        # 说了会占掉 4 分钟的播报冷却，把后面真正有用的预测挤掉。
        return None

    left = max(0.0, (88.0 - wear) / rate)      # 88% 当"必须换"的线
    if left >= remain:
        # 别报"还能跑 113 圈"这种数，没意义
        if left > remain * 1.5:
            tail = "这套胎够他跑到终点"
        else:
            tail = ("这套胎还能跑 %.0f 圈、还差 %d 圈" % (left, remain))
        return ("%s，%s——我认为他就这一停了，不用再防他进站。"
                % (head, tail))

    extra = int((remain - left) // max(left, 1.0)) + 1
    word = {1: "再停一次", 2: "再停两次"}.get(extra, "再停 %d 次" % extra)
    return ("%s，这套胎还剩 %.0f%%，按他现在的速度只剩 %.0f 圈、还差 %d 圈——"
            "我认为他要%s。" % (head, wear, left, remain, word))


def data_gap_note(st, strat, history=None, wear_hist=None):
    """算不出来的时候，**明确说算不出来、还要等什么**。

    沉默最难受——车手不知道是没问题还是程序哑了。
    但也不能刷屏，所以只列真正缺的那一项，bridge 那边 300 秒冷却。
    """
    if not is_race(st):
        return None

    notes = []

    # 前车的退化率：至少两个磨损点才有斜率
    rival, rtyre = find_rival(st, strat)
    if rival:
        h = (wear_hist or {}).get(rival.get("carIdx")) or []
        if len(h) < 2:
            need = max(1, 2 - len(h))
            notes.append("前车我只记到 %d 个磨损点，再跑 %d 圈才能算出他还要不要停"
                         % (len(h), need))
            if rtyre and rtyre.get("ageLaps") is not None:
                notes.append("他现在是 %s、跑了 %d 圈"
                             % (rtyre.get("compound") or "?", rtyre["ageLaps"]))

    # 自己的退化率：胎太新就没有斜率
    t = strat.get("tyres") or {}
    if t.get("lapsLeftAtCurrentRate") is None:
        age = t.get("ageLaps")
        if age is not None and age < 3:
            notes.append("你这套%s才 %d 圈，再跑两圈才有退化速度"
                         % (t.get("compound") or "胎", age))

    if not notes:
        return None
    return "有些还算不出来：" + "；".join(notes) + "。"


# ---------------------------------------------------------------- 自检

if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")

    def mk(comp="半雨胎", age=12, left=8.3, remain=17, lap=20, pos=7,
           rain=70, wid=3, turning=None, pitted=0):
        st = {
            "lapData": {"currentLapNum": lap, "position": pos, "pitStatus": pitted,
                        "deltaToCarInFrontMs": 1450},
            "carStatus": {"actualTyreCompound": comp, "tyresAgeLaps": age},
            "session": {"sessionTypeId": 15, "totalLaps": 36, "weatherId": wid,
                        "weatherForecast": [{"inMin": 0, "rainPercent": rain,
                                             "weather": "小雨"}]
                        + ([{"inMin": turning[0], "rainPercent": turning[1],
                             "weather": "阴"}] if turning else [])},
        }
        strat = {
            "currentLap": lap, "totalLaps": 36, "lapsRemaining": remain,
            "position": pos,
            "tyres": {"compound": comp, "ageLaps": age,
                      "lapsLeftAtCurrentRate": left},
        }
        return st, strat

    cases = [
        ("安全车·胎撑不到", lambda: safety_car(*mk(left=8.3, remain=17))),
        ("安全车·老胎", lambda: safety_car(*mk(left=30, remain=20, age=14))),
        ("安全车·刚换胎", lambda: safety_car(*mk(left=30, remain=20, age=3))),
        ("安全车·数据不够", lambda: safety_car(*mk(left=None, remain=20))),
        ("VSC·刚换胎", lambda: safety_car(*mk(left=30, remain=20, age=3), vsc=True)),
        ("在维修区", lambda: safety_car(*mk(pitted=1))),
        ("下雨·半雨胎", lambda: rain_start(*mk(comp="半雨胎"))),
        ("下雨·干胎·大雨", lambda: rain_start(*mk(comp="C3", wid=4, rain=85))),
        ("下雨·干胎·小雨", lambda: rain_start(*mk(comp="C3", wid=3, rain=50))),
        ("下雨·干胎·10 分钟后停", lambda: rain_start(*mk(comp="C3", turning=(9, 10)))),
        ("下雨·只剩 2 圈", lambda: rain_start(*mk(comp="C3", remain=2))),
        ("雨停·雨胎", lambda: rain_stop(*mk(comp="半雨胎"))),
        ("雨停·干胎", lambda: rain_stop(*mk(comp="C3"))),
        ("预报 3 分钟后雨", lambda: rain_eta(mk(comp="C3")[0], mk(comp="C3")[1], 3, "小雨")),
        ("预报 10 分钟后雨", lambda: rain_eta(mk(comp="C3")[0], mk(comp="C3")[1], 10, "小雨")),
        ("轮胎临界", lambda: tyre_critical(*mk(left=8.3, remain=17))),
        ("轮胎够用", lambda: tyre_critical(*mk(left=20, remain=17))),
        ("红旗·干地·剩 5 圈", lambda: red_flag(*mk(comp="C3", age=15, remain=5, rain=0, wid=1))),
        ("红旗·干地·剩 12 圈", lambda: red_flag(*mk(comp="C3", age=15, remain=12, rain=0, wid=1))),
        ("红旗·干地·剩 25 圈", lambda: red_flag(*mk(comp="C3", age=15, remain=25, rain=0, wid=1))),
        ("红旗·正在下雨", lambda: red_flag(*mk(comp="C3", age=15, remain=20, rain=75, wid=4))),
        ("红旗·10 分钟后下雨", lambda: red_flag(
            {"lapData": {"currentLapNum": 20, "pitStatus": 0},
             "carStatus": {"actualTyreCompound": "C3", "tyresAgeLaps": 15},
             "session": {"weatherId": 1, "totalLaps": 36,
                         "weatherForecast": [{"inMin": 0, "rainPercent": 5},
                                             {"inMin": 10, "rainPercent": 65}]}},
            {"currentLap": 20, "lapsRemaining": 16, "tyres": {"compound": "C3", "ageLaps": 15}})),
    ]

    # ---- undercut / overcut
    def grid(pos=7, rival_pit=0, rival_age=12, rival_car=5):
        return {
            "lapData": {"currentLapNum": 20, "pitStatus": 0, "position": pos},
            "carStatus": {"actualTyreCompound": "C3", "tyresAgeLaps": 10},
            "session": {"sessionTypeId": 15, "totalLaps": 36},
            "gridLap": [{"carIdx": rival_car, "position": pos - 1, "lap": 20,
                         "pit": rival_pit, "lastLapMs": 73000, "gapAheadMs": 1500}],
            "gridStatus": [{"carIdx": rival_car, "compound": "C3", "ageLaps": rival_age}],
        }

    def strat(gap=1.5, left=8.0, age=10):
        return {"currentLap": 20, "lapsRemaining": 16, "position": 7,
                "gapToCarInFrontMs": int(gap * 1000),
                "tyres": {"compound": "C3", "ageLaps": age,
                          "lapsLeftAtCurrentRate": left}}

    def red_then_undercut():
        st0, st_strat = mk(comp="C3", age=5, left=18.0, remain=16, lap=8, rain=0, wid=1)
        red_flag(st0, st_strat)          # 先落"一套到底"的计划
        return pit_call(grid(), strat(gap=1.5, left=18.0, age=5))

    extra = [
        ("红旗后不再喊 undercut", red_then_undercut),
        ("undercut·差 1.5 秒", lambda: pit_call(grid(), strat(gap=1.5))),
        ("undercut·差 3.0 秒", lambda: pit_call(grid(), strat(gap=3.0))),
        ("undercut·差 6.0 秒", lambda: pit_call(grid(), strat(gap=6.0))),
        ("overcut·他进站了", lambda: pit_call(grid(rival_pit=1), strat(gap=2.0))),
        ("overcut·自己胎快没了", lambda: pit_call(grid(rival_pit=1), strat(gap=2.0, left=1.0))),
        ("我们的胎还新（3 圈）", lambda: pit_call(grid(), strat(age=3))),
        ("他的胎比我们新得多", lambda: pit_call(grid(rival_age=2), strat(age=10))),
        ("我们在维修区", lambda: pit_call(dict(grid(), lapData={"currentLapNum": 20, "pitStatus": 1}),
                                        strat())),
    ]
    cases.extend(extra)
    for name, fn in cases:
        try:
            out = fn()
        except Exception as e:
            out = "!! 异常 %s" % e
        print("  %-22s %s" % (name, out if out else "（不说）"))
