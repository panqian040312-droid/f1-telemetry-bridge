# -*- coding: utf-8 -*-
"""给 AI 工程师喂的"情报简报"。

为什么单独一个文件：chat.py（打字）和 listen.py（语音）都要用，两边
各写一份必然走样。这里只负责一件事——把桥里的实时数据压成一段紧凑、
信息密度高的中文，让模型"看一眼就知道场上什么情况"。

设计原则：
1. 只放遥测里真有的数，缺的字段直接不写（不给模型编的机会）。
2. 顺序按"车手最关心"排：天气/雨 → 位置/差距 → 油 → 胎 → 圈速 → 事件 → 规则。
3. 每行都带单位，模型不用猜。
"""

import json
import time
import os
import urllib.request

BRIDGE = "http://127.0.0.1:8765"
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _get(path, timeout=4):
    try:
        with _OPENER.open(BRIDGE + path, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def _sec(ms):
    try:
        return float(ms) / 1000.0
    except (TypeError, ValueError):
        return None


def _rain_outlook(fc, now_min=None):
    """从 64 条滚动预报里挑出"雨什么时候来/停"的关键节点。

    游戏给的是相对分钟数，第一条通常就是"现在"。返回 (当前雨况, 转折点列表)。
    """
    if not fc:
        return None, []
    fc = sorted(fc, key=lambda x: x.get("inMin") or 0)
    cur = fc[0]
    turning = []
    prev_wet = (cur.get("rainPercent") or 0) >= 30
    for x in fc:
        if x.get("inMin", 0) > 120:
            break
        wet = (x.get("rainPercent") or 0) >= 30
        if wet != prev_wet:
            turning.append(x)
            prev_wet = wet
    return cur, turning


_LAST = {"st": None, "strat": None, "at": 0.0}


def build():
    """返回给 AI 的情报文本。桥不通时返回一句说明，不抛异常。

    2026-12-11 正赛实测：问"其他人还停不停"时 AI 收到的是"情报是空的"，
    它只能回"没听清"。原因是 `/state` 那一下超时（桥正在落库/写 raw），
    而旧代码直接把空情报发出去 —— 宁可让 AI 说"我不知道"，也不能让它拿到空白还硬答。
    现在：先重试一次，再退回 45 秒内的上一份快照并标明快照时间。
    """
    stale_note = ""
    st = None
    strat = None
    # 2026-12-29：优先走 /briefing_snapshot —— 桥在同一把锁里取一份 LIVE/STATE，
    # state 与 strategy 共用一个 snapshotId，不再各请求一次拼两个时刻。
    combo = _get("/briefing_snapshot")
    if isinstance(combo, dict) and isinstance(combo.get("state"), dict):
        st = combo["state"]
        strat = combo.get("strategy") or {}
        _LAST.update({"st": st, "strat": strat, "at": time.time()})
        cap = (combo.get("snapshot") or {}).get("capturedAt")
        if cap:
            age = time.time() - float(cap)
            if age > 5:
                stale_note = ("（注意：这份快照已经 %.0f 秒没更新，"
                              "涉及位置/圈数的判断要说清是旧快照）" % age)
    if not st:
        st = _get("/state")
    if not st:
        time.sleep(0.3)                      # 桥在忙时给一拍缓冲
        st = _get("/state", timeout=4)
    if not st:
        age = time.time() - (_LAST["at"] or 0)
        if _LAST["st"] is not None and age <= 45:
            st, strat = _LAST["st"], _LAST["strat"] or {}
            stale_note = "（注意：这是 %.0f 秒前的快照，桥刚才没响应；涉及位置/圈数的判断要说清是快照）" % age
        else:
            return "（遥测桥没响应：游戏可能在菜单里，或桥没启动。别猜任何数字）"
    elif strat is None:
        strat = _get("/strategy") or {}
        _LAST.update({"st": st, "strat": strat, "at": time.time()})

    sc = st.get("scope") or {}
    sess = sc.get("1") or {}
    lap = sc.get("2", {}).get("lapData") or {}
    status = sc.get("7", {}).get("carStatus") or {}

    L = []
    if stale_note:
        L.append(stale_note)

    # ---- 场次 / 天气
    if sess:
        # 赛道名一定要给。只给 trackId 的话，模型不知道这是英特拉格斯还是斯帕，
        # 也就答不出"这个弯怎么走""哪几个是超车点"。
        tid = sess.get("trackId")
        tname = ""
        if tid is not None:
            try:
                import garage
                tname = garage.track_name(tid)
            except Exception:
                tname = "赛道%d" % tid
        L.append("【场次】%s%s｜天气 %s｜赛道 %s°C｜气温 %s°C｜总圈数 %s"
                 % (tname, ("（%s）" % (sess.get("sessionType") or "?")) if tname else "",
                    sess.get("weather") or "?",
                    sess.get("trackTemperatureC"), sess.get("airTemperatureC"),
                    sess.get("totalLaps") or "?"))
        # 环节不同，能算的东西完全不同。写清楚，免得 AI 拿正赛逻辑套排位赛。
        sid = sess.get("sessionTypeId")
        if sid in (15, 16, 17):
            pass                                  # 正赛：上面"总圈数"就是可用信息
        elif sid in (5, 6, 7, 8, 9, 10, 11, 12, 13, 14):
            L.append("【环节】排位赛 —— 没有\"还剩几圈\"这回事，别算进站策略；"
                     "只谈圈速、胎温、电量、赛道状态")
        elif sid in (1, 2, 3, 4):
            L.append("【环节】练习赛 —— 没有\"还剩几圈\"这回事，别算进站策略；"
                     "只谈圈速、胎温、电量、赛道状态")
        elif sess.get("totalLaps") in (0, None):
            L.append("【环节】未知或车库 —— 没有比赛距离，别编剩余圈数")

    # ---- 游戏自己给的轮胎余量（包 12，比我们拟合的准）+ AI 难度
    ot = st.get("ourTyres") or {}
    if ot.get("lifeSpan") is not None:
        L.append("【轮胎·游戏估值】这套还剩 %s 圈（磨损 %s%%）—— 比我拟合的可信，"
                 "拿它和剩余圈数比就知道要不要再停"
                 % (ot.get("lifeSpan"), ot.get("wear")))
    if sess.get("aiDifficulty"):
        L.append("【AI 难度】%s/110 —— 赛前推演对手圈速要用同一档" % sess.get("aiDifficulty"))

    # ---- 对手推算：配方读不到，用圈速和进站反推，必须标"推算"
    est = st.get("rivalsEst") or []
    if est:
        me = lap.get("position") or 0
        # 只报离我最近的两台（前一台、后一台）—— 工程师不会给你念全场
        ordered = sorted([e for e in est if e.get("position")],
                         key=lambda e: abs((e["position"] or 99) - me))
        parts = []
        for e in ordered[:2]:
            parts.append("%s 第%d圈停%d次，这套%d圈、掉速%.2f，像%s胎（%s置信度）%s"
                         % (e["name"], e.get("lastStopLap") or 0, e.get("stops") or 0,
                            e.get("lapsUsed") or 0, e.get("paceLossSPerLap") or 0,
                            e.get("compoundGuess") or "?",
                            e.get("confidence") or "?",
                            "→ 还要再停" if e.get("needsAnotherStop") else "→ 撑得完"))
        L.append("【对手（推算，配方不是读出来的）】" + "；".join(parts))

    # ---- 雨：这是混合天气里最重要的一行
    fc = sess.get("weatherForecast") or []
    cur, turning = _rain_outlook(fc)
    if cur is not None:
        wet_now = (cur.get("rainPercent") or 0) >= 30
        if not turning:
            L.append("【降雨预报】接下来两小时没有变化，当前降雨 %d%%（%s）"
                     % (cur.get("rainPercent") or 0, cur.get("weather") or "?"))
        else:
            # 说清楚"变成什么"，别只写天气名——模型看到"转阴"不一定懂那是雨停
            segs = []
            prev_rain = cur.get("rainPercent") or 0
            for x in turning[:3]:
                rain = x.get("rainPercent") or 0
                if prev_rain < 30 <= rain:
                    verb = "开始下雨"
                elif rain < 30 <= prev_rain:
                    verb = "雨停"
                elif rain > prev_rain:
                    verb = "雨变大"
                else:
                    verb = "雨变小"
                segs.append("%d 分钟后%s（降雨 %d%%）"
                            % (x.get("inMin") or 0, verb, rain))
                prev_rain = rain
            L.append("【降雨预报】现在%s，%s"
                     % ("在下雨" if wet_now else "没下雨", "；".join(segs)))

    # ---- 位置 / 差距（超车要的就是这两个数）
    pos = lap.get("position") or strat.get("position")
    if pos:
        gap_a = _sec(lap.get("deltaToCarInFrontMs") if lap else strat.get("gapToCarInFrontMs"))
        gap_l = _sec(lap.get("deltaToLeaderMs") if lap else strat.get("gapToLeaderMs"))
        bits = ["【位置】第 %s 圈（共 %s 圈）｜P%s"
                % (lap.get("currentLapNum") or strat.get("currentLap") or "?",
                   sess.get("totalLaps") or strat.get("totalLaps") or "?",
                   pos)]
        tail = []
        if gap_a is not None:
            tail.append("离前车 %.2f 秒" % gap_a)
        if gap_l is not None:
            tail.append("离领跑 %.2f 秒" % gap_l)
        if tail:
            bits.append("｜".join(tail))
        L.append("｜".join(bits))

    # ---- 前车（undercut / overcut 要用）
    pos = lap.get("position") or strat.get("position")
    grid = (sc.get("2") or {}).get("gridLap") or []
    if pos and pos > 1 and grid:
        rv = None
        for c in grid:
            if c.get("position") == pos - 1:
                rv = c
                break
        if rv:
            # 22 台车的名字在包 4 里；没有就只能叫"P几那台车"
            names = {}
            for d in (((sc.get("4") or {}).get("participants") or {}).get("drivers") or []):
                if d.get("name"):
                    names[d["carIdx"]] = d["name"]
            rtyre = {}
            for x in ((sc.get("7") or {}).get("gridStatus") or []):
                if x.get("carIdx") == rv.get("carIdx"):
                    rtyre = x
                    break
            who = names.get(rv.get("carIdx"))
            bits = ["【前车】P%d%s" % (rv.get("position"), (" " + who) if who else "")]
            if strat.get("gapToCarInFrontMs") is not None:
                bits.append("差 %.1f 秒" % (strat["gapToCarInFrontMs"] / 1000.0))
            if rtyre.get("compound"):
                bits.append("他的胎 %s %s 圈" % (rtyre.get("compound"),
                                              rtyre.get("ageLaps")))
            if rv.get("pit") in (1, 2):
                bits.append("他正在进站")
            L.append("｜".join(bits))

    # ---- 燃油
    f = strat.get("fuel") or {}
    if f.get("inTankKg") is not None:
        line = "【燃油】箱里 %.1f kg｜平均 %.2f kg/圈" % (f["inTankKg"], f.get("avgPerLapKg") or 0)
        if f.get("gameEstimateLapsLeft") is not None:
            line += "｜游戏估算还能跑 %s 圈" % f["gameEstimateLapsLeft"]
        if f.get("deltaKg") is not None:
            line += "｜到终点%s %.1f kg" % ("富余" if f["deltaKg"] >= 0 else "还差",
                                          abs(f["deltaKg"]))
        L.append(line)

    # ---- 轮胎
    t = strat.get("tyres") or {}
    if t.get("compound"):
        line = "【轮胎】%s｜已用 %s 圈｜最差一轮磨损 %.0f%%" % (
            t["compound"], t.get("ageLaps"), t.get("wearNowPercent") or 0)
        if t.get("degPerLapPercent") is not None:
            line += "｜退化 %.2f%%/圈" % t["degPerLapPercent"]
        if t.get("lapsLeftAtCurrentRate") is not None:
            line += "｜按当前速度还能跑 %.1f 圈" % t["lapsLeftAtCurrentRate"]
        L.append(line)
        its = t.get("innerTempC")
        if isinstance(its, list) and its:
            L.append("【胎温】内温 %s°C" % "/".join("%.0f" % x for x in its))
        # 胎体损伤和起泡才是爆胎前兆，磨损百分比不会爆
        dmgd = (sc.get("10") or {}).get("carDamage") or {}
        dm = max(dmgd.get("tyresDamagePercent") or [0] or [0])
        bl = max(dmgd.get("tyreBlistersPercent") or [0] or [0])
        if dm >= 5 or bl >= 10:
            L.append("【胎体】损伤 %d%%｜起泡 %d%%" % (dm, bl))
        # 车损：翼片影响下压力、地板影响底部气流、引擎影响直线速度。
        # 以前包 10 解了但一个都没进情报，问"我前翼伤了没"答不出来。
        wing = max(dmgd.get("frontLeftWingDamage") or 0,
                   dmgd.get("frontRightWingDamage") or 0,
                   dmgd.get("rearWingDamage") or 0)
        floor = max(dmgd.get("floorDamage") or 0, dmgd.get("diffuserDamage") or 0)
        eng = max(dmgd.get("engineDamage") or 0, dmgd.get("gearBoxDamage") or 0)
        if wing >= 5 or floor >= 5 or eng >= 5:
            L.append("【车损】翼 %d%%｜地板 %d%%｜引擎 %d%%" % (wing, floor, eng))

    # ---- 回退：这行是给"别拿旧时间线的数据当真"用的
    # 用户 2026-10-25 场景：按键说话分心被超 → 强制回退。回退之后游戏状态回到断点，
    # 但**对话里还留着回退前十来秒说的话**（"跟住汉密尔顿""只剩 13 圈"）。
    # 不提醒的话，模型会顺着旧说法往下推。
    # 2026-12-26 修：原代码这里写的是 `full`，但 build() 里从来没有这个变量
    # （快照叫 `st`），导致每次拼情报都在这里 NameError，语音 AI 收到的是
    # "取不到遥测：name 'full' is not defined" —— 相当于一直没喂遥测。
    _fb = st.get("flashbacks")
    _at = st.get("lastFlashbackAt")
    if _fb:
        _ago = None
        if _at:
            try:
                import time as _t
                _ago = int(_t.time() - float(_at))
            except Exception:
                _ago = None
        _tail = ("，最近一次 %d 秒前（刚回退过，之前的位置/差距/剩余圈数全部作废）" % _ago
                 if _ago is not None and _ago <= 60 else "")
        L.append("【回退】本场已回退 %d 次%s" % (_fb, _tail))

    # ---- 干湿：混合天气里，这一行决定换不换胎
    w = strat.get("wet") or {}
    if w.get("weatherId") is not None:
        bits = ["【干湿】%s" % (w.get("weather") or "?"),
                "你用的是%s" % (w.get("compound") or "未知")]
        if w.get("slipP95") is not None:
            # ⚠️ 必须带这句限定。滑移率 = 抓地上限 × 你敢踩多狠，人一收手它就掉回干地水平。
            # 2026-10-25 我用"滑坡没升高"判"没下雨"，判错了：他第 4 圈就在滑，
            # 但立刻收手控制，滑移率全程 0.047–0.058。别让模型也犯这个错。
            bits.append("滑移率 95 分位 %.3f（只能在同套胎内部看趋势，不能当晴雨依据）"
                        % w["slipP95"])
        if w.get("muPeak") is not None:
            # 两个数各管一摊，别混：
            #   G（横向 g）含下压力 → 开慢了它就低，跟他体感对号，但分不清"滑了"还是"慢了"
            #   μ（力/载荷）把下压力除掉了 → 判路面只看这个
            gtxt = ("%.2fg" % w["latGPeak"]) if w.get("latGPeak") is not None else "?"
            # 只给"从多少降下来"，不给跨赛道的绝对值 —— 摩纳哥全程低速、下压力起不来，
            # μ95 天生比英特拉格斯低，拿 1.8 当标准会误判（2026-10-25 用户问大酒店弯时想到的）。
            base = w.get("muBase")
            if base and abs(base - w["muPeak"]) >= 0.05:
                tail = "起步 %.2f，降了 %.2f" % (base, base - w["muPeak"])
            else:
                tail = "同一场内部比趋势，跨赛道不可比"
            bits.append("抓地 %s／利用率 %.2f（%s）" % (gtxt, w["muPeak"], tail))
        # 前后轴分开看：哪一轴先顶到极限，就是推头还是甩尾。
        # 注意这是**整圈 95 分位**的对比，不是同一时刻的对比 —— 所以说"用到多少"，
        # 不说"那一瞬间谁先滑"。
        mf, mr = w.get("muFront"), w.get("muRear")
        if mf is not None and mr is not None and abs(mf - mr) >= 0.12:
            L.append("【平衡】前轴最多用到 %.2f、后轴 %.2f → %s"
                      % (mf, mr, "前轮先到极限（推头）" if mf > mr
                         else "后轮先到极限（甩尾）"))
        if w.get("gripLoss"):
            g = w["gripLoss"]
            bits.append("抓地在掉：每圈慢 %.1f 秒，磨损才 %d%%，胎温同期降 %.0f°C"
                        "（不像胎耗，像赛道在变湿）"
                        % (g["perLapSec"], g["wear"], abs(g["tempDeltaC"])))
        if w.get("lapTrendSec") is not None:
            tr = w["lapTrendSec"]
            bits.append("同套胎最近 3 圈比前 3 圈%s %.1f 秒"
                        % ("快" if tr < 0 else "慢", abs(tr)))
        # 圈数比分钟好使：车手决定进站靠"还有几圈"，不靠"还有几分钟"
        if w.get("rainAtLap"):
            bits.append("约第 %d 圈开始下雨（%d 分钟后）" % (w["rainAtLap"], w["rainInMin"]))
        elif w.get("rainStopAtLap"):
            bits.append("雨约第 %d 圈停（%d 分钟后）" % (w["rainStopAtLap"], w["rainEndMin"]))
        L.append("｜".join(bits))
        if w.get("advice"):
            L.append("【换胎】" + w["advice"])

    # ---- 进站损失：优先两圈实测 totalNetSec（进站圈+出站圈 − 2×干净圈）；
    #      旧字段 netSec 只是进站圈差（卡塔尔 7.2 vs 实际 29.8），不能单用。
    pl = strat.get("pitLoss") or {}
    if pl.get("totalNetSec") is not None:
        L.append("【进站】实测这条赛道一次 %.1f 秒（进站圈 %.3f + 出站圈 %.3f − 2×干净圈 %.3f；"
                 "样本 %d 次）"
                 % (pl["totalNetSec"], pl["pitLapSec"], pl.get("outLapSec") or 0.0,
                    pl["cleanMedSec"], pl["samples"]))
    elif pl.get("netSec") is not None:
        L.append("【进站】只有进站圈比干净圈慢 %.1f 秒（缺出站圈，总损失按 20–24 秒估）"
                 % pl["netSec"])

    # ---- ERS 电量（问"电还剩多少/怎么分"必须有这个数，之前整条漏了）
    e = strat.get("ers") or {}
    if e.get("storePercent") is not None:
        line = "【ERS】电量 %.0f%%｜模式 %s｜本圈已放 %.2f MJ、已收 %.2f MJ" % (
            e["storePercent"], e.get("deployMode") or "?",
            e.get("deployedThisLapMJ") or 0, e.get("harvestedThisLapMJ") or 0)
        left = strat.get("lapsRemaining")
        if left:
            line += "｜还剩 %d 圈，平摊每圈 %.0f%%" % (left, e["storePercent"] / left)
        L.append(line)

    # ---- 备胎：只在"还可能进站"的时候写，否则是噪音
    ts = (sc.get("12") or {}).get("tyreSets") or {}
    avail = [x for x in (ts.get("sets") or [])
             if x.get("available") and not x.get("fitted")]
    if avail and (strat.get("lapsRemaining") or 0) >= 3:
        parts = []
        for x in avail[:6]:
            tag = "新" if (x.get("wear") or 0) < 5 else "磨%d%%" % (x.get("wear") or 0)
            extra = ""
            if x.get("lifeSpanLaps"):
                extra = "，寿命剩 %d 圈" % x["lifeSpanLaps"]
            elif x.get("lapDeltaMs"):
                extra = "，比现胎慢 %.1f 秒" % (x["lapDeltaMs"] / 1000.0)
            parts.append("%s(%s%s)" % (x.get("actual"), tag, extra))
        L.append("【备胎】库里还有 %d 套可用：%s" % (len(avail), "、".join(parts)))

    # ---- 圈速
    p = strat.get("pace") or {}
    if p.get("bestLap"):
        line = "【圈速】上一圈 %s｜最佳 %s（第 %s 圈）" % (
            p.get("lastLap"), p.get("bestLap"), p.get("bestLapNum"))
        if p.get("trend"):
            line += "｜%s" % p["trend"]
        L.append(line)

    # ---- 黄旗：不播报（游戏自己会说），但 AI 必须知道，
    #      否则会把"被旗压慢的一圈"解释成"你驾驶失误"。
    try:
        import coach as coach_mod
        ycall, _urgent = coach_mod.yellow_flag(sess, lap)
    except Exception:
        ycall = None
    if ycall:
        L.append("【黄旗】" + ycall)

    # ---- 前后车的胎：来源是包 11（每车一份历史包），不是 CarStatus
    rs = st.get("rivals") or []
    me = ((sc.get("2") or {}).get("lapData") or {}).get("position")
    if rs and me:
        near = [r for r in rs if r.get("position") and abs(r["position"] - me) <= 2]
        bits = []
        for r in near:
            if not r.get("compound"):
                continue
            who = r.get("name") or "?"
            if r.get("team"):
                who += "（%s）" % r["team"]
            bit = ("%s P%d %s 跑了 %s 圈"
                   % (who, r.get("position"),
                      r.get("compound"), r.get("ageLaps")))
            # 上圈时间来自包 2 的 m_lastLapTimeInMS（22 台车都有这个字段）。
            # 以前没喂给模型，问"前车快不快"它只能猜。
            lm = r.get("lastLapMs")
            if lm:
                bit += "，上圈 %.3f" % (lm / 1000.0)
            bits.append(bit)
        if bits:
            L.append("【对手胎】" + "；".join(bits))

    # ---- 调校与成绩单（包 5 / 包 8）。调校只在改车时出现，成绩单整场只有一次，
    #      两者都不该每帧刷，有就写一行，没有就不写。
    cs = (sc.get("5") or {}).get("carSetups") or {}
    idx = cs.get("playerIdx")
    for c in cs.get("cars") or []:
        if c.get("carIdx") == idx:
            L.append("【调校】前翼 %s / 后翼 %s｜胎压 %s｜刹车偏置 %s%%｜油量 %.1f kg"
                     % (c.get("frontWing"), c.get("rearWing"),
                        "/".join("%.1f" % p for p in (c.get("tyrePressurePsi") or [])),
                        c.get("brakeBias"), c.get("fuelLoadKg") or 0))
            break
    fc = (sc.get("8") or {}).get("finalClassification") or {}
    if fc.get("cars"):
        for c in fc["cars"]:
            if c.get("carIdx") == fc.get("playerIdx"):
                L.append("【成绩】P%s｜%s｜最快圈 %s｜总用时 %.3f 秒｜停站 %s 次"
                         % (c.get("position"), c.get("resultStatus"), c.get("bestLap"),
                            c.get("totalRaceTimeSec") or 0, c.get("numPitStops")))
                break

    # ---- 最近 15 秒的失误（锁死/打滑/压草）
    inc = st.get("incidents") or []
    if inc:
        names = {"lock": "锁死", "spin": "出弯打滑", "off": "压出赛道"}
        parts = []
        for e in inc[-4:]:
            parts.append("%s（%s轮）" % (names.get(e.get("kind"), "异常"),
                                        e.get("wheel") or "?"))
        L.append("【最近15秒失误】%s" % "、".join(parts))

    # ---- 比赛规则（进站窗口、倒带次数这些会影响策略）
    rules = []
    if sess.get("sessionLength"):
        rules.append("比赛长度 %s" % sess["sessionLength"])
    if sess.get("pitStopWindowIdealLap"):
        rules.append("游戏建议第 %s 圈进站（最晚 %s 圈）"
                     % (sess["pitStopWindowIdealLap"], sess.get("pitStopWindowLatestLap")))
    if sess.get("recoveryMode"):
        rules.append("倒带 %s（上限 %s 次）" % (sess["recoveryMode"], sess.get("flashbackLimit")))
    if sess.get("carDamageLevel"):
        rules.append("车损 %s" % sess["carDamageLevel"])
    if rules:
        L.append("【规则】" + "｜".join(rules))

    # ---- 赛前策略（Q3 后写入的 run/race_plan.json）与实时偏差
    rp = st.get("racePlan")
    if isinstance(rp, dict) and rp.get("best"):
        best = rp.get("best") or {}
        stints = best.get("stints") or []
        seq = " → ".join("%s %d 圈" % (x.get("compound"), x.get("laps") or 0)
                         for x in stints)
        pits = best.get("pitLaps") or []
        L.append("【赛前策略】%s；起跑 %s；%d 停%s；%s；发车格 P%s；置信度 %s（%s，%s）"
                 % (rp.get("trackName") or ("赛道 %s" % rp.get("trackId")),
                    best.get("startCompound"), best.get("stopCount"),
                    ("（第 %s 圈）" % ",".join(str(x) for x in pits)) if pits else "",
                    seq, rp.get("gridPosition"), rp.get("confidence"),
                    rp.get("source"), rp.get("computedAt")))
        if rp.get("missing"):
            L.append("【赛前策略缺项】" + "；".join(str(x) for x in rp["missing"][:4]))
        lv = st.get("racePlanLive")
        if isinstance(lv, dict):
            bit = "已停 %s/%s 次" % (lv.get("stopsDone"), lv.get("plannedStops"))
            if lv.get("nextStopLap"):
                bit += "；下一停计划第 %s 圈（窗口 %s）换 %s" % (
                    lv.get("nextStopLap"), lv.get("window"), lv.get("nextCompound"))
            if lv.get("note"):
                bit += "；" + lv["note"]
            if lv.get("supersededBy"):
                bit += "；已被 %s 取代（窗口是赛前静态计划值）" % lv["supersededBy"]
            L.append("【策略偏差】" + bit)
    else:
        err = st.get("racePlanError")
        if err:
            fa = st.get("racePlanAuto") or {}
            tail = ""
            if fa.get("status"):
                tail = "；自动兜底：%s%s" % (
                    fa.get("status"), ("（%s）" % fa["error"]) if fa.get("error") else "")
            L.append("【赛前策略】没有生效：%s（不要编造赛前计划）%s" % (err, tail))

    # ---- 行动口径（2027-01-02 P0 冲突审计 C-04）：AI 不拥有行动决定权
    L.append("【行动口径】进站/Box/Stay out 以本地规则与赛前计划为唯一最终结论；"
             "你只负责解释和回答，不得给出与上面结论相反的行动指令；"
             "若你认为有矛盾，指出分歧和依据，不要另下相反的指令。")

    # ---- 程序自己的判断
    for v in (strat.get("verdict") or [])[:4]:
        L.append("【已有判断】%s" % v)

    if len(L) <= 1:
        L.append("（桥收到了包，但还没有场次/圈数据：可能还在车库或出场圈）")
    return "\n".join(L)


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    print(build())
