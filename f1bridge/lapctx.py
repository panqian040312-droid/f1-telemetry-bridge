# -*- coding: utf-8 -*-
"""圈上下文 / 字段台账 / 圈事件状态机（P0-1）。

为什么单独一个模块
------------------
以前圈记录是"跨线那一刻把各包的最新缓存拼成一条"（`analysis.LapLog`）。
实测有两个后果：
  1. 各包频率不同（CarStatus 每帧、CarDamage 每 6 帧 = 100 ms、Session 每 30 帧），
     直接拼会把不同时刻的值当成同一条记录；
  2. 更糟的是语义错位：跨线瞬间 CarStatus 的 `tyresAgeLaps` 已经属于下一圈，
     进站换胎那一刻 compound 已经变成新胎 —— 12-09 那批 raw 解析出来胎龄序列是
     `(3,3) (4,4) (5,5)`，同一圈号重复同一个胎龄，就是这个错位留下的痕迹。
   数据库里"看起来每圈都有数"但磨损错位一圈，比缺数据更危险。

本模块的做法（对应任务书 §3–§4）：
  FieldLedger  —— 每个字段只留"最近一个有效样本 + 它自己的 sessionTime/frameId"，
                  取值时按字段各自的允许滞后判定，超时返回 None + "stale"，绝不拿旧值冒充。
  LapContext   —— 每圈独立上下文：圈首的配方/胎龄/油量、圈内分段缓存、ERS 峰值、
                  圈尾的磨损/油量，以及哪些字段是 stale。
  LapTracker   —— 圈事件状态机：LapClosed / LapFinished / LapInvalidated / SessionChanged，
                  外加"回退超过一圈"的异常保护（不自动覆盖历史）。

设计约束：
  - 只在解析线程里调用（`bridge.on_packet`），不做 I/O、不做 SQL。
  - 每帧只更新台账 + 一次圈号比较，没有循环遍历大列表。
  - 不删任何已封存记录：撤销只是打标记，由持久化层（P0-2）记 revision。

自检：
    python lapctx.py --selftest
"""
import time

import tyre_labels


# 薄包装：to_record() 里直接用，省得每圈重复查表对象
def _actual_name(cid):
    return tyre_labels.actual_name(cid)


def _visual_color(vid):
    return tyre_labels.visual_color(vid)


# ---------------------------------------------------------------- 字段时效
UNSEEN = "unseen"                  # 还没收到
VALID = "valid"
STALE = "stale"                    # 超过允许时效
INVALID = "invalid"                # 数据本身无效
UNINIT = "uninitialized"           # 本圈还没建立基准
FUTURE = "future"                  # 样本晚于圈结束边界：属于下一圈，不许记进这一圈

# 实测步长（bridge.py 注释里的 raw 统计）+ 任务书 §3.4 的初始允许滞后（毫秒）
DEFAULT_LAG_MS = {
    # 60 Hz 下 CarStatus 每帧（16.7 ms）；旧 raw 有 30 Hz 的（33.3 ms），
    # 阈值取 4 帧 = 70 ms，两种采样率都够用，又不至于把"断流"放过去。
    "compound": 70.0,
    "compound_visual": 70.0,   # 和 compound 同一个包（CarStatus），时效必须一致
    "tyre_age": 70.0,
    "fuel": 70.0,
    "ers_mj": 70.0,
    "ers_at_line": 70.0,
    "wear": 300.0,         # CarDamage 每 6 帧：60 Hz = 100 ms、30 Hz = 200 ms
    "tread": 300.0,
    "brake_temp": 300.0,
    "track_temp": 1000.0,  # Session 每 30 帧 500 ms
    "air_temp": 1000.0,
    "weather": 1000.0,
    "position": 34.0,      # LapData 每帧
    "sector": 0.0,         # 分段用圈内缓存，不按时间判新鲜度
}

# 允许"略微早于边界之后"的容忍量（毫秒）。同一帧里各包到达顺序不定，
# LapData 可能先于 CarStatus/CarDamage 到，此时最新样本的时间戳比边界晚一点点 ——
# 那是"跨线那一刻的状态"，不是下一圈的数据。
# 超过这个量就认定样本属于下一圈，整条字段作废（返回 None + future），
# 绝不用它冒充本圈值。取值是"该字段的一个发送周期"：
FUTURE_TOL_MS = {
    "compound": 35.0, "compound_visual": 35.0, "tyre_age": 35.0, "fuel": 35.0,
    "ers_mj": 35.0, "ers_at_line": 35.0, "position": 35.0,
    "wear": 150.0, "tread": 150.0, "brake_temp": 150.0,
    "track_temp": 500.0, "air_temp": 500.0, "weather": 500.0,
    "last_lap_ms": 0.0, "last_lap_invalid": 0.0, "sector": 0.0,
}


class Sample(object):
    """一个字段的最近有效样本。不保留历史，避免每帧每字段建对象。"""
    __slots__ = ("value", "session_time", "frame_id", "received_at", "validity")

    def __init__(self, value, session_time, frame_id, received_at, validity):
        self.value = value
        self.session_time = session_time
        self.frame_id = frame_id
        self.received_at = received_at
        self.validity = validity


class Ledger(object):
    """字段台账：每字段最近样本 + 时效判定。

    `put()` 会挡住"时间倒退的旧样本"，但**不挡 Flashback** ——
    倒带是整场比赛时间往回走，由 `LapTracker` 检测后调用 `reset_after_rewind()` 处理，
    不能让台账自己猜。
    """

    def __init__(self, lag_ms=None, future_tol_ms=None):
        self.f = {}
        self.lag = dict(DEFAULT_LAG_MS)
        if lag_ms:
            self.lag.update(lag_ms)
        self.future_tol = dict(FUTURE_TOL_MS)
        if future_tol_ms:
            self.future_tol.update(future_tol_ms)
        self.writes = 0
        self.rejected = 0          # 被"旧样本"挡掉的次数（可观测）

    def put(self, name, value, session_time=None, frame_id=None,
            now=None, validity=VALID):
        if value is None:
            return
        prev = self.f.get(name)
        if prev is not None and session_time is not None and prev.session_time is not None:
            # 同一帧重复包（实测 23% 重复）或时间倒退的旧包 → 不覆盖
            if session_time < prev.session_time - 1e-6:
                if frame_id is not None and prev.frame_id is not None \
                        and frame_id <= prev.frame_id:
                    self.rejected += 1
                    return
        self.f[name] = Sample(value, session_time, frame_id,
                              now if now is not None else time.time(), validity)
        self.writes += 1

    def get(self, name, boundary_ms=None, now=None, lag_ms=None):
        """取字段值。

        返回 (value, validity, lag_ms)：
          · 没收到过 → (None, unseen, None)
          · 超时效   → (None, stale, lag)
          · 有效     → (value, valid, lag)

        `boundary_ms` 是"本圈结束边界"的 sessionTime（秒）。给了它就按
        「边界时间 − 样本时间」算滞后；没给就按真实时钟算。
        """
        s = self.f.get(name)
        if s is None:
            return None, UNSEEN, None
        if s.validity != VALID:
            return None, s.validity, None
        if boundary_ms is not None and s.session_time is not None:
            lag = (boundary_ms - s.session_time) * 1000.0
            # 负 lag = 样本在边界之后。少许容忍（同帧内包序不定），
            # 超出一个发送周期就判"这是下一圈的数据"，不许记进这一圈。
            if lag < 0:
                tol = self.future_tol.get(name, 0.0)
                if -lag > tol:
                    return None, FUTURE, round(lag, 1)
        elif now is not None:
            lag = (now - s.received_at) * 1000.0
        else:
            lag = 0.0
        limit = self.lag.get(name, 1000.0) if lag_ms is None else lag_ms
        if lag > limit:
            return None, STALE, round(lag, 1)
        return s.value, VALID, round(lag, 1)

    def reset_after_rewind(self):
        """倒带后用：把台账里"比断点新"的样本作废，避免重跑第一圈拿旧值。

        只作废，不重建 —— 紧接着到来的帧会把新值填进来。
        """
        for name, s in self.f.items():
            s.validity = UNINIT


class LapContext(object):
    """一圈的独立上下文。圈首建立，跨线封存，之后不再修改。"""

    def __init__(self, lap_number, start_time, start_frame, uid=None):
        self.lap_number = lap_number
        self.start_time = start_time
        self.start_frame = start_frame
        self.uid = uid
        self.end_time = None
        self.end_frame = None

        # 圈首基准（决定"这圈用的是哪套胎、从哪里出发"）
        self.compound_at_start = None          # 实际配方 id（16/17/18…，C 号）
        self.compound_visual_at_start = None   # 视觉配方 id（16/17/18/7/8），只管颜色
        self.tyre_age_at_start = None
        self.fuel_at_start = None

        # 圈内分段缓存（跨线那一帧游戏会清零，只能圈内攒）
        self.s1 = None
        self.s2 = None

        # 圈尾取样
        self.lap_ms = None
        self.fuel_at_end = None
        self.wear = None                 # [RL, RR, FL, FR]
        self.tread_summary = None    # 圈内平均胎面温度（由 tread_mean() 算）
        self.ers_at_line = None
        self.position = None
        self.pit_status = None
        self.invalid_flag = False
        self.compound_changed = False    # 圈内换胎 → 混合圈，必须标出来

        # 圈内累计
        self._tt_sum = 0.0
        self._tt_n = 0
        self.ers_peak_mj = 0.0
        self.ers_hv_peak_mj = 0.0

        # 归因
        self.stale = []                  # ["wear", "fuel", ...]
        self.lags = {}                   # 字段 → 滞后毫秒
        self.notes = []

    # ---- 圈内累积 -------------------------------------------------
    def add_tread(self, values):
        if not values:
            return
        xs = [v for v in values if v is not None]
        if not xs:
            return
        self._tt_sum += sum(xs) / float(len(xs))
        self._tt_n += 1

    def add_ers(self, deployed_mj=None, harvested_mj=None):
        if deployed_mj is not None and deployed_mj > self.ers_peak_mj:
            self.ers_peak_mj = deployed_mj
        if harvested_mj is not None and harvested_mj > self.ers_hv_peak_mj:
            self.ers_hv_peak_mj = harvested_mj

    def tread_mean(self):
        return round(self._tt_sum / self._tt_n, 1) if self._tt_n else None

    def to_record(self):
        """给持久化层的记录（P0-2 直接用）。字段语义见任务书 §3.3。"""
        rec = {
            "lap": self.lap_number,
            "lapTimeMs": self.lap_ms,
            "sector1Ms": self.s1,
            "sector2Ms": self.s2,
            "sector3Ms": (self.lap_ms - self.s1 - self.s2
                          if self.lap_ms and self.s1 and self.s2
                          and self.lap_ms > self.s1 + self.s2 else None),
            # 配方台账：`compound` 只放**实际**配方 id（C 号），视觉 id 单独一列。
            # 以前这里装的是视觉配方 → 落库后和老的 "C3" 混在一起，颜色被当成配方用。
            "compound": self.compound_at_start,
            "compoundId": self.compound_at_start,
            "compoundVisual": self.compound_visual_at_start,
            "compoundName": _actual_name(self.compound_at_start),
            "visualColor": _visual_color(self.compound_visual_at_start),
            "compoundUnknown": self.compound_at_start is None,
            "tyreAgeLaps": self.tyre_age_at_start,
            "fuelAtStartKg": self.fuel_at_start,
            "fuelInTankKg": self.fuel_at_end,
            "fuelUsedKg": (round(self.fuel_at_start - self.fuel_at_end, 3)
                           if self.fuel_at_start is not None
                           and self.fuel_at_end is not None else None),
            "tyresWearPercent": self.wear,
            "ersAtLinePercent": self.ers_at_line,
            "ersDeployedLapMJ": round(self.ers_peak_mj, 2) if self.ers_peak_mj else None,
            "ersHarvestedLapMJ": round(self.ers_hv_peak_mj, 2) if self.ers_hv_peak_mj else None,
            "treadTempC": self.tread_mean(),
            "position": self.position,
            "pitStatus": self.pit_status,
            "invalid": bool(self.invalid_flag),
            "mixedCompound": self.compound_changed,
            "startedAtSessionTime": self.start_time,
            "endedAtSessionTime": self.end_time,
            "startFrame": self.start_frame,
            "endFrame": self.end_frame,
            "stale": list(self.stale),
            "lags": dict(self.lags),
            "notes": list(self.notes),
            "source": "lapctx",
        }
        return rec


class LapTracker(object):
    """圈事件状态机。每帧调用一次 `on_packet(parsed)`，返回本次产生的事件列表。"""

    def __init__(self, lag_ms=None, stale_report=None):
        self.ledger = Ledger(lag_ms)
        self.uid = None
        self.total_laps = None
        self.session_type = None
        self.lap = None                  # 当前圈号（LapData.currentLapNum）
        self.ctx = None
        self.closed = {}                 # lap_number -> revision（当前场次）
        # 每场各自留一份已封存圈号。为什么不能只留 self.closed：
        # 文件/比赛末尾 sessionUID 会跳变（回车库、换场），一 reset 就把"本场应该有几圈"
        # 抹成 0，落库对账永远显示 expected=0（2026-12-11 实测踩到）。
        self.by_uid = {}
        self.revision = {}               # lap_number -> 当前版本
        self.anomaly = False             # 回退超过一圈 → 保护模式
        self.last_event = None
        self.counts = {"closed": 0, "finished": 0, "invalidated": 0,
                       "sessions": 0, "anomalies": 0}
        self.recent = []                 # 最近 20 个事件（给 /state）
        self.stale_report = stale_report if stale_report is not None else []
        self._pending_close = None
        self._last_closed_ms = None
        self._sticky_invalid = False
        self._prev_age = None            # 上一圈记录的胎龄（推断下一圈用）
        self._prev_compound = None
        self._last_st = None             # 上一包的 sessionTime，用来发现"时间往回跳"
        self._pending_rewind = False     # 游戏发了 FLBK 事件，下一帧重置圈内上下文
        # ---- 2026-12-16 回退判据的三条基准（P1-1 / P1-3）----
        self._last_ofid = None           # overallFrameIdentifier：官方"回退时不后退"的墙钟
        self._max_fid = None             # 本时间线见过的最大 frameIdentifier
        self._last_dist = None           # 上一包的 lapDistanceM（同圈内突然变小 = 位置回退）
        self._rewind_seq = 0             # 回退序号：每次回退 +1，事件带出去给 bridge 去重（不看墙钟）

    # ---- 工具 -----------------------------------------------------
    def _emit(self, ev):
        ev["at"] = time.time()
        self.last_event = ev
        self.recent.append(ev)
        if len(self.recent) > 20:
            del self.recent[0]
        return ev

    def _reset_session(self, uid, total_laps=None, session_type=None):
        self.uid = uid
        self.total_laps = total_laps
        self.session_type = session_type
        self.lap = None
        self.ctx = None
        self.closed = {}
        self.revision = {}
        self.anomaly = False
        self.ledger = Ledger(self.ledger.lag, self.ledger.future_tol)
        self._last_ofid = None
        self._max_fid = None
        self._last_dist = None
        self._pending_rewind = False

    def _open_lap(self, n, st, fid, boundary=None):
        """开一圈新上下文，并抓圈首基准（配方/胎龄/油量）。"""
        self._sticky_invalid = False
        ctx = LapContext(n, st, fid, self.uid)
        b = boundary if boundary is not None else st
        comp, cv, cl = self.ledger.get("compound", boundary_ms=b)
        vis, _, _ = self.ledger.get("compound_visual", boundary_ms=b)
        age, av, al = self.ledger.get("tyre_age", boundary_ms=b)
        fuel, fv, fl = self.ledger.get("fuel", boundary_ms=b)
        ctx.compound_at_start = comp
        ctx.compound_visual_at_start = vis
        ctx.tyre_age_at_start = age
        # 胎龄的一格滞后：跨线瞬间 CarStatus 常常还是上一圈的读数，于是相邻两圈
        # 记成同一个胎龄（正赛实测 2,2 / 10,10），分段拟合会被切碎。
        # 只修"和上一圈相同"这一种；比上一圈小说明真换胎（复位），比上一圈大是游戏已更新。
        if (age is not None and self._prev_age is not None
                and comp == self._prev_compound and age == self._prev_age):
            ctx.tyre_age_at_start = age + 1
        ctx.fuel_at_start = fuel
        if cv != VALID:
            ctx.stale.append("compound_at_start")
            self._note_stale("compound", cv, cl)
        if av != VALID:
            ctx.stale.append("tyre_age_at_start")
            self._note_stale("tyre_age", av, al)
        if fv != VALID:
            ctx.stale.append("fuel_at_start")
            self._note_stale("fuel", fv, fl)
        self.ctx = ctx
        return ctx

    def _fill_baseline(self, ctx, st, fid):
        """圈首基准的延迟填充。

        为什么要它：圈 1 的第一帧只有 LapData，CarStatus 还没到，
        按"开圈那一刻抓基准"会把配方/胎龄/油量记成 None —— 这是"缺数据"，
        但完全可以避免，因为本圈内马上就有有效样本。

        规则：只在基准还是 None 时填，且填完不再改（改了就不是"圈首"了）。
        圈内换胎由 compound_changed 单独标记，不会把新胎当成圈首胎。
        """
        if ctx.compound_at_start is None:
            v, ok, _ = self.ledger.get("compound", boundary_ms=st)
            if ok == VALID:
                ctx.compound_at_start = v
                ctx.notes.append("配方取自本圈首个有效样本")
        if ctx.compound_visual_at_start is None:
            v, ok, _ = self.ledger.get("compound_visual", boundary_ms=st)
            if ok == VALID:
                ctx.compound_visual_at_start = v
        if ctx.tyre_age_at_start is None:
            v, ok, _ = self.ledger.get("tyre_age", boundary_ms=st)
            if ok == VALID:
                ctx.tyre_age_at_start = v
        if ctx.fuel_at_start is None:
            v, ok, _ = self.ledger.get("fuel", boundary_ms=st)
            if ok == VALID:
                ctx.fuel_at_start = v

    def _note_stale(self, field, validity, lag):
        self.stale_report.append({"field": field, "validity": validity, "lag_ms": lag})
        if len(self.stale_report) > 50:
            del self.stale_report[0]

    def _close(self, n, st, fid, kind):
        """封存第 n 圈。所有字段按"圈结束边界"的时效判定。"""
        ctx = self.ctx
        if ctx is None:
            return None
        if ctx.lap_number != n:
            # 上下文和要封存的圈对不上（丢包/换场/异常），不猜，留诊断
            self._emit({"type": "LapContextMismatch", "want": n,
                        "have": ctx.lap_number})
            return None
        ctx.end_time = st
        ctx.end_frame = fid
        if self.uid is not None:
            self.by_uid.setdefault(self.uid, set()).add(n)

        # 圈速：用跨线那一帧的 LapData（就是刚完成那圈）
        ctx.lap_ms = self.ledger.f.get("last_lap_ms").value \
            if "last_lap_ms" in self.ledger.f else None
        pos, pv, pl = self.ledger.get("position", boundary_ms=st)
        ctx.position = pos
        if pv != VALID:
            ctx.stale.append("position")
            self._note_stale("position", pv, pl)

        # 圈速是否无效：以"上一圈成绩"带的 m_currentLapInvalid 为准（跨线样本），
        # 不能用圈内任意一帧 —— 进站、车库、出场圈的帧经常带 invalid=1，
        # 那样会把正常圈全标成无效。
        inv, iv, _il = self.ledger.get("last_lap_invalid", boundary_ms=st)
        if iv == VALID:
            ctx.invalid_flag = bool(inv)
        elif self._sticky_invalid:
            ctx.invalid_flag = True
            ctx.notes.append("invalid 来自圈内观测（跨线样本缺失）")

        # 圈尾油量：最后有效样本
        fuel, fv, fl = self.ledger.get("fuel", boundary_ms=st)
        ctx.fuel_at_end = fuel
        ctx.lags["fuel"] = fl
        if fv != VALID:
            ctx.stale.append("fuel")
            self._note_stale("fuel", fv, fl)

        # 磨损：CarDamage 100 ms 一个样本，允许 200 ms
        wear, wv, wl = self.ledger.get("wear", boundary_ms=st)
        ctx.wear = wear
        ctx.lags["wear"] = wl
        if wv != VALID:
            ctx.stale.append("wear")
            self._note_stale("wear", wv, wl)

        # 配方 / 胎龄：圈尾值只用来发现"圈内换胎"，记录里的配方是圈首值
        c_end, _, _ = self.ledger.get("compound", boundary_ms=st)
        if ctx.compound_at_start is not None and c_end is not None \
                and c_end != ctx.compound_at_start:
            ctx.compound_changed = True
            ctx.notes.append("圈内换胎：首 %s → 尾 %s" % (ctx.compound_at_start, c_end))

        ers, ev_, el = self.ledger.get("ers_at_line", boundary_ms=st)
        ctx.ers_at_line = ers
        if ev_ != VALID:
            ctx.stale.append("ers_at_line")
            self._note_stale("ers_at_line", ev_, el)

        ctx.tread_summary = ctx.tread_mean()

        # stale 必须按**最终值**重算：圈首那一刻还没收到 CarStatus 是常态，
        # 圈内随后就填上了（见 _fill_baseline），把暂态当成结论会误报整圈缺数据。
        ctx.stale = [f for f, cond in (
            ("compound_at_start", ctx.compound_at_start is None),
            ("tyre_age_at_start", ctx.tyre_age_at_start is None),
            ("fuel_at_start", ctx.fuel_at_start is None),
            ("fuel_at_end", ctx.fuel_at_end is None),
            ("wear", ctx.wear is None),
            ("ers_at_line", ctx.ers_at_line is None),
            ("position", ctx.position is None),
        ) if cond]

        # 进站/回车库时游戏会把圈号 +1，但 lastLapTime 还是上一圈的值，而且
        # 磨损/油量都停在进站前的样本上。这种"回声圈"必须标掉，否则它会被
        # 当成一圈真实成绩混进退化拟合（旧链路只是打印一句就跳过，库里不留证据）。
        if (ctx.lap_ms and ctx.lap_ms == self._last_closed_ms
                and (ctx.wear is None or ctx.fuel_at_end is None)):
            ctx.invalid_flag = True
            ctx.notes.append("圈速与上一圈完全相同且关键字段缺失：判为进站/车库回声")
        if ctx.lap_ms:
            self._last_closed_ms = ctx.lap_ms

        self._prev_age = ctx.tyre_age_at_start
        self._prev_compound = ctx.compound_at_start

        rev = self.closed.get(n, 0) + 1
        self.closed[n] = rev
        self.revision[n] = rev
        rec = ctx.to_record()
        rec["revision"] = rev
        self.counts["closed"] += 1 if kind == "LapClosed" else 0
        self.counts["finished"] += 1 if kind == "LapFinished" else 0
        self.ctx = None
        return self._emit({"type": kind, "lap": n, "revision": rev,
                           "record": rec,
                           "stale": list(ctx.stale)})

    def closed_laps(self, uid=None):
        """某场已封存的圈号集合（不随 sessionUID 跳变丢失）。"""
        if uid is None:
            uid = self.uid
        return sorted(self.by_uid.get(uid, set()))

    # ---- 主入口 ---------------------------------------------------
    def on_packet(self, parsed):
        """喂一帧解析结果，返回事件列表（通常为空）。"""
        evs = []
        pid = parsed.get("packetId")
        st = parsed.get("sessionTime")
        fid = parsed.get("frameIdentifier")
        ofid = parsed.get("overallFrameIdentifier")
        uid = parsed.get("sessionUID")

        # 场次切换：UID 变了就收尾旧场子，重新开。
        # ⚠️ uid=0 是"没有场次 id"（菜单、车库、部分帧都会带），不是换场 ——
        # 2026-12-11 拉斯维加斯正赛实测：一场里它出现了 72 次，每次都把圈跟踪
        # 清空，正好落在跨线附近的两圈直接丢了（库里缺第 7、8 圈）。
        if uid == 0:
            uid = self.uid

        # 包头重置（菜单/换场前发 fid=0 & ofid=0、时间不变的 0 帧）：这是新时间线的
        # 开始，不是回退。实测巴西包 3663：fid 597→0、ofid 597→0、st 4.23 不变，
        # 随后换场到新 uid。不清掉旧 max_fid，新时间线从 0 起涨会被误判成"帧号回退"。
        if (ofid is not None and fid is not None and ofid == 0 and fid == 0
                and self._last_ofid not in (None, 0)):
            self._max_fid = None
            self._last_ofid = 0

        if uid is not None and uid != self.uid:
            evs.append(self._emit({"type": "SessionChanged", "uid": uid,
                                   "prev": self.uid}))
            self.counts["sessions"] += 1
            self._reset_session(uid)
            self.ledger = Ledger(self.ledger.lag)
            self.uid = uid

        # ---- 各包 → 台账 -----------------------------------------
        if pid == 1:
            s = parsed.get("session") or {}
            self.ledger.put("track_temp", s.get("trackTemperatureC"), st, fid)
            self.ledger.put("air_temp", s.get("airTemperatureC"), st, fid)
            self.ledger.put("weather", s.get("weatherId"), st, fid)
            if s.get("totalLaps"):
                self.total_laps = s.get("totalLaps")
            if s.get("sessionType"):
                self.session_type = s.get("sessionType")

        elif pid == 2:
            lp = parsed.get("lapData") or {}
            n = lp.get("currentLapNum")
            self.ledger.put("position", lp.get("position"), st, fid)
            if lp.get("lastLapTimeMs"):
                self.ledger.put("last_lap_ms", lp.get("lastLapTimeMs"), st, fid)
                self.ledger.put("last_lap_invalid", lp.get("currentLapInvalid"), st, fid)
            # 分段：跨线后游戏立刻清零，所以只在非空时缓存，跟着圈走
            if self.ctx is not None:
                if lp.get("sector1"):
                    self.ctx.s1 = lp["sector1"]
                if lp.get("sector2"):
                    self.ctx.s2 = lp["sector2"]
                if lp.get("pitStatusId") is not None:
                    self.ctx.pit_status = lp.get("pitStatus")
                if lp.get("currentLapInvalid"):
                    self._sticky_invalid = True

            if n is not None:
                evs.extend(self._on_lap_number(n, st, fid, lp, ofid))
            _d = lp.get("lapDistanceM")
            if _d is not None:
                self._last_dist = _d

        elif pid == 7:
            s = parsed.get("carStatus") or {}
            # 🔴 2026-12-12：这里以前存的是 `visualTyreCompound`（视觉名"中/硬"），
            #    于是圈记录的 `compound` 是**颜色**而不是配方 —— 落库后与老的 "C3"
            #    混在一起，拟合分组被染色。现在 `compound` 只取实际配方 id，
            #    视觉 id 另记 `compound_visual`（只给展示用，永不参与拟合分组）。
            _act = tyre_labels.actual_id_of(s.get("actualTyreCompoundId"))
            if _act is None:
                _act = tyre_labels.actual_id_of(s.get("actualTyreCompound"))
            self.ledger.put("compound", _act, st, fid)
            _vis = tyre_labels.visual_id_of(s.get("visualTyreCompoundId"))
            if _vis is None:
                _vis = tyre_labels.visual_id_of(s.get("visualTyreCompound"))
            self.ledger.put("compound_visual", _vis, st, fid)
            self.ledger.put("tyre_age", s.get("tyresAgeLaps"), st, fid)
            self.ledger.put("fuel", s.get("fuelInTankKg"), st, fid)
            self.ledger.put("ers_at_line", s.get("ersStorePercent"), st, fid)
            # 键名是 ...ThisLapJ（焦耳），不是 ...MJ。以前读错 → 库里 ers_mj 永远空。
            _dep = s.get("ersDeployedThisLapJ")
            self.ledger.put("ers_mj", (round(_dep / 1e6, 3) if _dep is not None else None), st, fid)
            if self.ctx is not None:
                _dep = s.get("ersDeployedThisLapJ")
                _hv = (s.get("ersHarvestedThisLapMgukJ") or 0) + (s.get("ersHarvestedThisLapMguhJ") or 0)
                self.ctx.add_ers((_dep / 1e6) if _dep is not None else None,
                                 (_hv / 1e6) if _hv else None)
                self._fill_baseline(self.ctx, st, fid)

        elif pid == 3:
            # 游戏自己发的倒带事件。圈号可能还没退，靠它会更快一步知道。
            if str(parsed.get("code") or "").strip() == "FLBK":
                self._pending_rewind = True

        elif pid == 10:
            d = parsed.get("carDamage") or {}
            self.ledger.put("wear", d.get("tyresWearPercent"), st, fid)

        elif pid == 6:
            t = parsed.get("carTelemetry") or {}
            self.ledger.put("tread", t.get("tyresSurfaceTemperatureC"), st, fid)
            if self.ctx is not None:
                self.ctx.add_tread(t.get("tyresSurfaceTemperatureC"))

        if st is not None and st > 0:
            self._last_st = st
        if fid is not None and (self._max_fid is None or fid > self._max_fid):
            self._max_fid = fid
        if ofid is not None:
            self._last_ofid = ofid
        return evs

    def _dist_rewound(self, lp, n):
        """同圈 lapDistance 回跳 → 回退（P1-3，FLBK 丢包 + 帧号也拿不到时的第三信号）。

        实测（巴西 501,103 包 + 维加斯 499,258 包）：
          · 同圈距离掉 >50 m 共 10 + 37 次；凡带 FLBK 的（10 + 28）全部对上；
          · 维加斯剩下 9 次：7 次是"st=0/换 uid"的场次开始，**2 次是正常过线**
            （6200→0，圈号晚一包才升）——所以新距离必须 >100 m（排除过线回卷），
            uid 变化由 `_reset_session` 兜住。
        """
        d = lp.get("lapDistanceM")
        if d is None or self._last_dist is None or n != self.lap:
            return False
        return d < self._last_dist - 50 and d > 100

    def _rewound_now(self, n, st, fid, lp, ofid):
        """本帧是否判为回退（同圈倒带或跨圈回退）。四腿：

        只靠圈号判断会漏：F1 25 的倒带常常只回几十秒（甚至只在弯里退一点），
        圈号根本不减。漏掉的后果是圈内累计（分段缓存、ERS 峰值、胎温均值）
        继续沿用上一遍的数据，重跑那圈的 S1/S2 与上一遍一模一样。
        ① FLBK 事件（最准，但会丢包）
        ② fid 回退：fid < max_fid - 5 且 ofid 没减小（官方：ofid 回退时不后退）
        ③ st 回退：st < last_st - 0.5 且 ofid 没减小
        ④ 同圈 lapDistance 回退（见 _dist_rewound）
        ofid 减小（包头重置/换场）时 ②③ 一律不判 —— 否则巴西 14 次 fid 回退里
        那 1 次、维加斯 37 次里 6 次"假回退"（fid/ofid 同归 0）会被当真。
        """
        ofid_ok = (ofid is None or self._last_ofid is None
                   or ofid >= self._last_ofid)
        rewound = bool(self._pending_rewind)
        if not rewound and ofid_ok:
            if (self._max_fid is not None and fid is not None
                    and fid < self._max_fid - 5):
                rewound = True
            elif (st is not None and st > 0 and self._last_st is not None
                  and st < self._last_st - 0.5):
                rewound = True
            elif self._dist_rewound(lp, n):
                rewound = True
        return rewound

    def _on_lap_number(self, n, st, fid, lp, ofid=None):
        """圈号比较 —— 事件状态机的核心。"""
        evs = []

        # 第一次拿到圈号：开一圈，不产生事件
        if self.lap is None:
            self.lap = n
            self._open_lap(n, st, fid)
            return evs

        # 同圈倒带 / 跨圈回退判据（四条腿见 _rewound_now）
        rewound = self._rewound_now(n, st, fid, lp, ofid)
        rseq = None       # 2027-01-02 修：下面 n < self.lap 分支在 rewound=False 时也会用
        if rewound:
            self._pending_rewind = False
            self._rewind_seq += 1
            rseq = self._rewind_seq          # 同一次回退的唯一标识（给 bridge 去重/两阶段）
            self.ledger.reset_after_rewind()
            self._last_st = st
            if fid is not None:
                self._max_fid = fid
            self._last_dist = None
            if n == self.lap:
                self.ctx = None
                self._open_lap(n, st, fid)
                evs.append(self._emit({"type": "LapRewoundInLap", "lap": n,
                                       "at": st, "st": st, "fid": fid,
                                       "rewindSeq": rseq}))
                return evs
            # 圈号也退了：不要在这里 return，交给下面的 Flashback 分支去撤销；
            # 拦在这里会让"跨圈倒带"永远不产生 LapInvalidated（只靠下一帧补救，
            # 撤销会晚一帧，且丢包时可能补不上）。

        # ---- 回退（Flashback）------------------------------------
        if n < self.lap:
            if rseq is None:
                # 圈号倒退但四条腿没判成 rewound（典型：ofid 也倒退/缺失）：
                # 照样给这批撤销事件一个唯一序号，别让 rseq 悬空。
                self._rewind_seq += 1
                rseq = self._rewind_seq
            killed = sorted(k for k in self.closed if k >= n)
            if len(killed) > 1:
                # 回退超过一圈：进入保护模式，不自动覆盖历史（任务书 §4.2 第 5 条）
                self.anomaly = True
                self.counts["anomalies"] += 1
                evs.append(self._emit({"type": "FlashbackAnomaly", "from": self.lap,
                                       "to": n, "affected": killed,
                                       "st": st, "fid": fid, "rewindSeq": rseq}))
            elif killed:
                self.counts["invalidated"] += 1
                evs.append(self._emit({"type": "LapInvalidated", "lap": killed[0],
                                       "reason": "flashback", "to": n,
                                       "st": st, "fid": fid, "rewindSeq": rseq}))
            # 时间和帧都会倒退，台账里旧样本必须作废
            self.ledger.reset_after_rewind()
            self.ctx = None
            self.lap = n
            self._open_lap(n, st, fid)
            return evs

        # ---- 正常跨线：上一圈跑完了 --------------------------------
        if n - self.lap == 1 and n >= 2:
            ev = self._close(self.lap, st, fid, "LapClosed")
            if ev is not None:
                evs.append(ev)
            self.lap = n
            self._open_lap(n, st, fid)
        elif n > self.lap + 1:
            # 跳号。两种成因，处理不同：
            #   a. 跨线附近连续丢包 —— 中间几圈数据真的没有
            #   b. **红旗/暂停**：圈号 7 直接跳到 9，中间的圈游戏不单独发圈完成帧
            # 2026-12-11 实测：跳到 9 的那一帧 lastLapTime=242334（4:02，含红旗暂停），
            # 说明"刚结束的那一圈"时间是可恢复的；更早那圈游戏从未发布。
            # 以前这里只是记一条 LapGap 就换圈，结果库里永远缺这两行 —— 复盘时
            # 看起来像"数据丢了"，其实是我们自己扔的。
            missing = list(range(self.lap, n))
            last_ms = None
            _m, _v, _ = self.ledger.get("last_lap_ms")
            if _v == VALID:
                last_ms = _m
            for k in missing:
                rec = {
                    "lap": k,
                    # 只有"紧挨着新圈"的那一圈能拿到圈速（跳号帧上的 lastLapTime 就是它）
                    "lapTimeMs": last_ms if k == n - 1 else None,
                    "sector1Ms": None, "sector2Ms": None, "sector3Ms": None,
                    "compound": None, "tyreAgeLaps": None,
                    "fuelAtStartKg": None, "fuelInTankKg": None, "fuelUsedKg": None,
                    "tyresWearPercent": None, "invalid": True,
                    "notes": ["圈号 %d→%d 跳变（红旗/暂停或连续丢包）：补一行占位" % (self.lap, n)],
                    "source": "placeholder",
                }
                self.by_uid.setdefault(self.uid, set()).add(k)
                self.closed[k] = self.closed.get(k, 0) + 1
                evs.append(self._emit({"type": "LapPlaceholder", "lap": k,
                                       "from": self.lap, "to": n,
                                       "record": rec,
                                       "hasTime": rec["lapTimeMs"] is not None}))
            self._emit({"type": "LapGap", "from": self.lap, "to": n,
                        "placeholders": len(missing)})
            self.lap = n
            self._open_lap(n, st, fid)

        # ---- 完赛补记最后一圈 --------------------------------------
        if str(lp.get("resultStatus") or "") in ("完赛", "finished", "FINISHED"):
            if self.ctx is not None and self.ctx.lap_number not in self.closed:
                ev = self._close(self.ctx.lap_number, st, fid, "LapFinished")
                if ev is not None:
                    evs.append(ev)
        return evs


# ---------------------------------------------------------------- 自检
# ---------------------------------------------------------------- 合成包（自检/回放用）
SYNTH_UID = 777                 # 合成包固定用这个场次 id；replaytest 必须与它一致


def _synth_pkt(pid, st, fid, **kw):
    d = {"packetId": pid, "sessionTime": st, "frameIdentifier": fid,
         "sessionUID": SYNTH_UID}
    d.update(kw)
    return d

def _pkt_only_lap(t, n, lap_ms=None):
    lp = {"currentLapNum": n, "position": 5, "sector1": 30000, "sector2": 30000,
          "pitStatusId": 0}
    if lap_ms:
        lp["lastLapTimeMs"] = lap_ms
    return [_synth_pkt(2, t, int(t * 60), lapData=lp)]


def _synth_frame(t, n, lap_ms=None, **kw):
    """一帧三种包。注意：真实的 60 Hz 下同一帧里三个包时间几乎相同，
    所以这里用 steps 让每圈跨 1 秒、每 0.5 秒一帧，才能真实检验时效判定。"""
    lp = {"currentLapNum": n, "position": 5, "sector1": 30000,
          "sector2": 30000, "pitStatusId": 0}
    if lap_ms:
        lp["lastLapTimeMs"] = lap_ms
    lp.update(kw.pop("lap", {}))
    skip = set(kw.pop("skip", ()))
    out = []
    for k in range(3):                      # 同一圈内连发 3 帧（0 / 0.5 / 1.0 秒）
        ts = t + k * 0.5
        fid = int(ts * 60)
        if 7 not in skip:
            out.append(_synth_pkt(7, ts, fid,
                           carStatus={"actualTyreCompoundId": 16,
                                      "visualTyreCompound": 16,
                                      "tyresAgeLaps": max(n - 1, 0),
                                      "fuelInTankKg": 50.0 - n - k * 0.01,
                                      "ersStorePercent": 60,
                                      "ersDeployedThisLapMJ": 1.5}))
        if 10 not in skip:
            out.append(_synth_pkt(10, ts, fid,
                           carDamage={"tyresWearPercent": [n * 3.0, n * 3.0,
                                                           n * 1.7, n * 1.7]}))
        if 2 not in skip:
            out.append(_synth_pkt(2, ts, fid, lapData=dict(lp)))
    return out


def _st_future_and_rewind(check):
    """未来样本 + 同圈倒带两条边界用例（从 _selftest 里拆出来，避免超长函数）。"""
    # 3b2) uid=0 不是换场（正赛实测 72 次，会丢圈）
    tr = LapTracker()
    for p in _synth_frame(100.0, 1, lap_ms=0):
        tr.on_packet(p)                    # 第一帧会正常产生"开场次"事件，先吃掉
    evs = []
    for t in (100.5, 101.0, 101.5):
        for p in _synth_frame(t, 1):
            p_uid = dict(p)
            p_uid["sessionUID"] = 0        # 菜单/车库包的 uid
            evs.extend(tr.on_packet(p_uid))
    check("uid=0 不触发换场", not any(e["type"] == "SessionChanged" for e in evs),
          str([e["type"] for e in evs]))

    # 3c) 未来样本：边界之后太远的磨损不许记进本圈
    tr = LapTracker()
    evs = []
    for n in (1, 2, 3):
        for p in _synth_frame(100.0 + n * 90, n, lap_ms=90000):
            evs.extend(tr.on_packet(p))
    # 模拟"下一圈的数据"：样本时间比跨线边界晚 5 秒
    tr.ledger.put("wear", [99.0, 99.0, 99.0, 99.0],
                  session_time=100.0 + 4 * 90 + 5, frame_id=999999)
    for p in _synth_frame(100.0 + 4 * 90, 4, lap_ms=90000, skip=(10,)):
        evs.extend(tr.on_packet(p))
    fut = [e for e in evs if e["type"] == "LapClosed" and e["lap"] == 3]
    check("未来样本被拒（不给下一圈的磨损记进本圈）",
          bool(fut) and fut[0]["record"]["tyresWearPercent"] is None,
          str(fut[0]["record"]["tyresWearPercent"]) if fut else "none")

    # 3d) 同圈倒带：圈号不变、时间往回跳 → 圈内上下文重置
    tr = LapTracker()
    evs = []
    for p in _synth_frame(100.0, 2, lap_ms=0):
        evs.extend(tr.on_packet(p))
    for k in range(3):
        for p in _pkt_only_lap(102.0 + k, 2):
            evs.extend(tr.on_packet(p))
    old_s1 = tr.ctx.s1 if tr.ctx else None
    for p in _pkt_only_lap(70.0, 2):        # 时间倒退 30 秒，圈号仍是 2
        evs.extend(tr.on_packet(p))
    check("同圈倒带被识别并重置上下文",
          any(e["type"] == "LapRewoundInLap" for e in evs)
          and tr.ctx is not None and tr.ctx.s1 is None and old_s1 is not None,
          str([e["type"] for e in evs]))



def _selftest():
    """用合成序列验证四条关键路径。不依赖任何外部数据。"""
    ok = 0
    bad = 0

    def check(name, cond, detail=""):
        nonlocal ok, bad
        if cond:
            ok += 1
            print("  ✓ %s" % name)
        else:
            bad += 1
            print("  ✗ %s  %s" % (name, detail))

    # 1) 正常 5 圈：每圈一个 LapClosed，字段齐全
    tr = LapTracker()
    evs = []
    for n in range(1, 6):
        for p in _synth_frame(100.0 + n * 90, n, lap_ms=(90000 if n > 1 else 0)):
            evs.extend(tr.on_packet(p))
    closed = [e for e in evs if e["type"] == "LapClosed"]
    check("正常跨线：4 个 LapClosed（第 5 圈未完成）", len(closed) == 4,
          "got %d" % len(closed))
    if closed:
        r = closed[0]["record"]
        check("首圈记录带圈速/配方/胎龄", r["lapTimeMs"] == 90000 and r["compound"] == 16
              and r["tyreAgeLaps"] == 0, str(r)[:120])
        check("圈首/圈尾油量都有 → 油耗可算",
              r["fuelAtStartKg"] is not None and r["fuelInTankKg"] is not None
              and r["fuelUsedKg"] is not None, str(r)[:120])

    # 2) 磨损超时 → NULL + stale，不用旧值冒充
    tr = LapTracker()
    evs = []
    for n in range(1, 3):
        for p in _synth_frame(100.0 + n * 90, n, lap_ms=(90000 if n > 1 else 0)):
            evs.extend(tr.on_packet(p))
    # 模拟 CarDamage 断流：第 3 圈全程不发包 10，台账里只剩很早以前那个样本
    tr.ledger.put("wear", [1.0, 1.0, 1.0, 1.0], session_time=100.0, frame_id=1)
    for p in _synth_frame(400.0, 3, lap_ms=90000, skip=(10,)):
        evs.extend(tr.on_packet(p))
    stale_ev = [e for e in evs if e["type"] == "LapClosed" and "wear" in e.get("stale", [])]
    check("磨损超时：写 NULL 并标 stale", bool(stale_ev),
          str([e.get("stale") for e in evs if e["type"] == "LapClosed"]))

    # 3) 完赛：最后一圈补记
    tr = LapTracker()
    evs = []
    for n in range(1, 4):
        for p in _synth_frame(100.0 + n * 90, n, lap_ms=90000):
            evs.extend(tr.on_packet(p))
    for p in _synth_frame(400.0, 3, lap_ms=90000, lap={"resultStatus": "完赛"}):
        evs.extend(tr.on_packet(p))
    fin = [e for e in evs if e["type"] == "LapFinished"]
    check("完赛补记最后一圈", len(fin) == 1 and fin[0]["lap"] == 3, str(len(fin)))

    # 3b) 回声圈：圈速与上一圈相同且磨损缺失 → invalid
    tr = LapTracker()
    evs = []
    for n in range(1, 4):
        for p in _synth_frame(100.0 + n * 90, n, lap_ms=90000):
            evs.extend(tr.on_packet(p))
    for p in _synth_frame(400.0, 4, lap_ms=90000, skip=(10,)):
        evs.extend(tr.on_packet(p))
    echo = [e for e in evs if e["type"] == "LapClosed" and e["lap"] == 3]
    check("回响圈（同圈速+缺磨损）标 invalid",
          bool(echo) and echo[0]["record"]["invalid"] is True,
          str(echo[0]["record"].get("invalid") if echo else "none"))

    _st_future_and_rewind(check)

    # 4) Flashback 回退一圈：撤销刚封存那圈，不删更早的
    tr = LapTracker()
    evs = []
    for n in range(1, 6):
        for p in _synth_frame(100.0 + n * 90, n, lap_ms=90000):
            evs.extend(tr.on_packet(p))
    for p in _synth_frame(300.0, 4, lap_ms=90000):
        evs.extend(tr.on_packet(p))
    inv = [e for e in evs if e["type"] == "LapInvalidated"]
    check("回退一圈：撤销第 4 圈记录", len(inv) == 1 and inv[0]["lap"] == 4, str(len(inv)))
    # 重跑到第 5 圈（第 4 圈重新封存）→ revision 2
    for n in (5,):
        for p in _synth_frame(500.0 + n * 90, n, lap_ms=91000):
            evs.extend(tr.on_packet(p))
    revs = [e["revision"] for e in evs if e["type"] == "LapClosed" and e["lap"] == 4]
    check("重跑同圈 → revision 递增（不新增行）", revs and revs[-1] == 2, str(revs))

    # 5) 回退超过一圈 → 异常保护模式
    tr = LapTracker()
    evs = []
    for n in range(1, 6):
        for p in _synth_frame(100.0 + n * 90, n, lap_ms=90000):
            evs.extend(tr.on_packet(p))
    for p in _synth_frame(200.0, 2, lap_ms=90000):
        evs.extend(tr.on_packet(p))
    an = [e for e in evs if e["type"] == "FlashbackAnomaly"]
    check("回退超过一圈 → FlashbackAnomaly", len(an) == 1 and tr.counts["anomalies"] == 1,
          str(len(an)))

    print("\n结果：%d 通过，%d 失败" % (ok, bad))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        raise SystemExit(_selftest())
    print(__doc__)
