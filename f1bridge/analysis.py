#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把桥收到的实时数据累积成"圈次日志"，并算出策略结论。

设计原则：
* 只做能算清楚的算术，不做预测模型。每个数字都注明来源（游戏直给 / 本地算出）。
* 数据不足时明确说"数据不足"，不硬凑一个数。
"""

import statistics
import time

# 采集门槛：两个量**必须分开**，以前共用一个 60 km/h。
#   · μ = 力 / 载荷，跟速度无关 —— 摩纳哥大酒店弯（Loews）只有 45 km/h 左右，
#     60 km/h 的门槛会把整条赛道最慢的几个弯全部丢掉，一圈下来几乎采不到东西。
#   · 滑移率 = 轮速差 / 车速，车速低时那个除法会把噪声放大，所以门槛要高一点，
#     另外把 |滑移率| ≥ 1.0 的帧丢掉（静止/打滑异常帧会把 95 分位顶上去）。
MU_MIN_SPEED = 15.0
SLIP_MIN_SPEED = 30.0
WEAR_LIMIT = 80.0      # 轮胎用到 80% 视为该进站
MAX_LAPS_KEPT = 200


def _fmt(t):
    return t if t else "-"


def nearby_rivals(state, my_pos, span=2):
    """紧挨着我前后几台车用的是什么胎、跑了多少圈。

    游戏里的虚拟工程师会说"你前面的车在 C3 上跑了 8 圈"，靠的就是
    每台车一份的 SessionHistory（包 11），不是 CarStatus。
    """
    rs = state.get("rivals") or []
    if not my_pos:
        return []
    return [r for r in rs
            if r.get("position") and abs(r["position"] - my_pos) <= span]


class LapLog:
    """累积圈次记录。每次收到新数据调用 update(state)。"""

    def __init__(self):
        self.reset()

    def reset(self):
        self.laps = []              # 已完成圈
        self.last_lap_num = None
        self.fuel_at_line = None    # 上一次跨线时的油量，用来算每圈油耗
        self.last_tyre_age = None   # 上一帧的"轮胎已用圈数"，变小 = 换胎了
        self.stint_start_lap = None
        self.stint_start_wear = None
        self.stint_compound = None
        self.wear_direction = None   # True=数值随磨损增大, False=数值随磨损减小
        self.cache_s1 = None         # 最近一次非空的分段1（跨线前缓存，见 update）
        self.cache_s2 = None         # 最近一次非空的分段2
        # 本圈 ERS 放出量的峰值。游戏在跨线那一帧就把 per-lap 计数清零了，
        # 所以跨线时读到的永远是 0 —— 必须在圈内一直取最大值。
        # 2026-12-10 核实过字节偏移（包 7 的 42/46/50 字节），数值可信：
        # 回收 MGU-K 每圈约 2.0 MJ、MGU-H 约 3.4 MJ、投放 1.4–1.7 MJ。
        self.ers_lap_peak = 0.0
        self.ers_hv_peak = 0.0      # 本圈 (MGU-K + MGU-H) 回收峰值，同上取最大
        # 本圈轮胎滑移率样本。这是唯一不依赖"哪种胎"的客观抓地力指标：
        # 干地 95 分位约 0.07、半雨约 0.11（2026-10-19 实测）。
        # 赛道在变干/变湿时它比圈速更早给出信号（圈速要等一圈才看得出来）。
        self.slip_vals = []
        self._tt_sum = 0.0
        self._tt_n = 0
        self.temp_hist = []      # [(圈号, 胎面均温, 磨损)]，判赛道变湿用
        self.mu_vals = []        # 本圈每帧的峰值摩擦利用率
        self.g_vals = []         # 本圈每帧的横向 G 绝对值
        self.mu_f_vals = []      # 前轴 μ（每帧）
        self.mu_r_vals = []      # 后轴 μ（每帧）
        # 本圈在维修区里待了多久 / 停住多久。这两个数跨线后会被游戏清零，
        # 所以必须圈内取峰值。攒够几次就能定下这条赛道的进站损失 T_pit。
        self.pit_lane_peak = 0
        self.pit_stop_peak = 0
        self.notes = []

    def reset_lap_cache(self):
        """回退（FLBK）之后调用。

        回退会把时间倒回去，但缓存里的分段计时不会自己清 —— 不清的话，
        重跑的那一圈会拿"上一遍的 S1/S2"填进库，看起来像是两个完全不相干
        的分段拼在一起。2026-10-19 实测：第 11 圈重跑 6 遍，S1/S2 一模一样。
        """
        self.cache_s1 = None
        self.cache_s2 = None
        self.ers_lap_peak = 0.0
        self.ers_hv_peak = 0.0
        # ⚠️ fuel_at_line 也**不能**清。它是"上一圈跨线时的油量"，也就是这圈的起点。
        # 倒带会把油量一起恢复到断点，但起点没变；清了它，重跑这圈的 fuelUsedKg 变 None，
        # 油耗数据白丢。
        #
        # ⚠️ 这里**不能**清 last_lap_num。
        # F1 25 的倒带只回几十秒（用户 2026-10-21 确认："倒带只会倒几十秒"），
        # 圈号根本没变。清了它，重跑跨线时 `n - last_lap_num == 1` 不成立，
        # 那一圈就永远记不进去了 —— 撞一次车反而丢一圈数据。
        # 跨圈倒带（圈号真回退）由 update() 里单独的检测处理。

    # ---------------------------------------------------------- 主入口

    def update(self, state):
        lap = state.get("lapData")
        if not lap:
            return
        n = lap.get("currentLapNum")
        if not n:
            return

        status = state.get("carStatus") or {}
        damage = state.get("carDamage") or {}
        wear = damage.get("tyresWearPercent")
        compound = status.get("actualTyreCompoundId")
        age = status.get("tyresAgeLaps")

        # 本圈放电量取峰值：跨线那一帧会被游戏清零，事后读不到
        _dep = status.get("ersDeployedThisLapJ") or 0
        if _dep > self.ers_lap_peak:
            self.ers_lap_peak = _dep
        # 回收同理：跨线秒清零，只能圈内取峰值。分开存 MGU-K / MGU-H 的数
        # 加起来再取最大，是因为两者刷新节奏不同（MGU-H 每帧都在涨）。
        _hv = (status.get("ersHarvestedThisLapMgukJ") or 0) + \
              (status.get("ersHarvestedThisLapMguhJ") or 0)
        if _hv > self.ers_hv_peak:
            self.ers_hv_peak = _hv

        # 遥测里那几个"每帧都要累积"的量：滑移率、横向 G、摩擦利用率、胎面温。
        # 抽成方法纯粹是因为 update() 撞到 120 行上限了，逻辑没动。
        self._accum_telemetry(state, lap)

        # 进站计时：出站后会清零，所以要一直取最大值
        lane = status.get("pitLaneTimeInLaneMs") or 0
        if lane > self.pit_lane_peak:
            self.pit_lane_peak = lane
        stop = status.get("pitStopTimerMs") or 0
        if stop > self.pit_stop_peak:
            self.pit_stop_peak = stop

        # 换新胎的判据：复合胎变了，或者"已用圈数"倒退了
        new_stint = (self.stint_compound is None
                     or (compound and compound != self.stint_compound)
                     or (age is not None and self.last_tyre_age is not None
                         and age < self.last_tyre_age))
        if new_stint:
            self._start_stint(n, damage, compound)
        elif self.stint_start_wear is None and wear:
            # 起步那会儿还没收到损伤包，等拿到了再把这段轮胎的起点补上
            self.stint_start_wear = max(wear)
            self.stint_start_lap = n
        elif wear and self.stint_start_wear is not None and max(wear) < self.stint_start_wear - 5:
            # 换胎那一帧 damage 包还没刷新，起点可能记成旧胎的磨损（比如 34%），
            # 之后拿新胎的 2% 去减，算出来的"每圈退化"会是天文数字，
            # 于是"刚换上这套胎还能跑 2.6 圈"。发现明显倒挂就把起点拉回当前值。
            self.stint_start_wear = max(wear)
            self.stint_start_lap = n
        if age is not None:
            self.last_tyre_age = age

        # 分段计时必须在跨线前缓存：游戏在跨线那一帧就把分段清零了，
        # 等到发现"圈数 +1"再去读，读到的已经是空白。所以每帧都把最近一次
        # 非空的分段存下来，跨线时用缓存值。
        if lap.get("sector1"):
            self.cache_s1 = lap["sector1"]
        if lap.get("sector2"):
            self.cache_s2 = lap["sector2"]

        # 倒带（flashback）：圈号往回退。撞坏车游戏会强制倒带，用户控制不了
        # （2026-10-21 原话）。把重跑掉的那些圈从内存清掉，否则重跑到同一圈号
        # 会再记一遍，中位圈速、胎耗率、ERS 统计全被重复数据污染。
        # 库里那边 garage.add_lap 已经是"同一圈改写"，不会多出一行。
        if self.last_lap_num is not None and n < self.last_lap_num:
            self.laps = [l for l in self.laps if (l.get("lap") or 0) < n]
            self.last_lap_num = n
            self.cache_s1 = self.cache_s2 = self.cache_s3 = None
            return

        # 圈数 +1 说明上一圈跑完了
        if self.last_lap_num is not None and n - self.last_lap_num == 1 and n >= 2:
            self._record_lap(n - 1, lap, status, damage, state)

        # 冲线之后圈数不会再 +1，最后一圈得靠"完赛"状态补记一次。
        # 2026-10-19 实测：12 圈的比赛只写进 11 圈，最后一圈永远缺。
        if lap.get("resultStatus") == "完赛":
            if not self.laps or self.laps[-1].get("lap") != n:
                self._record_lap(n, lap, status, damage, state)

        self.last_lap_num = n

    def _start_stint(self, lap_num, damage, compound):
        self.wear_direction = None      # 新的一套胎，方向重新判断，别继承上一套
        self.stint_start_lap = lap_num
        self.stint_compound = compound
        w = (damage or {}).get("tyresWearPercent")
        self.stint_start_wear = max(w) if w else None

    def _gap_trends(self):
        """前后车差距的每圈变化（毫秒）。前车正=被拉远，后车正=他在追近。"""
        def trend(key):
            v = [x.get(key) for x in self.laps if x.get(key) is not None]
            return (v[-1] - v[-2]) if len(v) >= 2 else None
        return trend("gapAheadMs"), trend("gapBehindMs")

    @staticmethod
    def _gap_behind(lap, state):
        """后车离我多远（毫秒）。

        官方没有"到后车"这个字段，但每个人都有"到领跑者"的差距 ——
        比我大、且差值最小的那台，就是紧跟我后面的车。
        """
        mine = lap.get("deltaToLeaderMs")
        gl = state.get("gridLap") or []
        if mine is None or not gl:
            return None
        best = None
        for x in gl:
            v = x.get("leaderMs")
            if v is None or v <= mine:
                continue
            if best is None or v - mine < best:
                best = v - mine
        return best

    def _is_old_lap_echo(self, lap_num, lap_ms):
        """进站/回车库后游戏会把圈号 +1，但 lastLapTime 还是上一圈的值。

        圈速一模一样到毫秒，现实里不可能，直接判重复、不记。
        只报一次：这行原来每帧都打，一晚上刷几百行，实验日志全被它淹了。
        """
        if not (lap_ms and self.laps and lap_ms == self.laps[-1].get("lapTimeMs")):
            return False
        if not hasattr(self, "_dup_reported"):
            self._dup_reported = set()
        if lap_num not in self._dup_reported:
            self._dup_reported.add(lap_num)
            print("  [圈记录] 第 %d 圈成绩与上一圈完全相同（%.3f），判定为进站后的旧值，跳过"
                  % (lap_num, lap_ms / 1000.0))
        return True

    def _record_lap(self, lap_num, lap, status, damage, state):
        sess = state.get("session") or {}
        wear = (damage or {}).get("tyresWearPercent")
        fuel_now = status.get("fuelInTankKg")
        # 每圈油耗 = 这次跨线的油量 - 上次跨线的油量（不是相邻两个包，60Hz 下那种差值恒为 0）
        fuel_used = None
        if self.fuel_at_line is not None and fuel_now:
            fuel_used = round(self.fuel_at_line - fuel_now, 3)

        s1 = lap.get("sector1") or self.cache_s1
        s2 = lap.get("sector2") or self.cache_s2
        lap_ms = lap.get("lastLapTimeMs")
        # 游戏只给 S1、S2，第三段要自己减出来（2026-10-19：一直是空的，库里全是 NULL）
        s3 = None
        if lap_ms and s1 and s2 and lap_ms > s1 + s2:
            s3 = lap_ms - s1 - s2

        rec = {
            "lap": lap_num,
            "lapTimeMs": lap_ms,
            "lapTime": lap.get("lastLapTime"),
            "sector1Ms": s1,
            "sector2Ms": s2,
            "sector3Ms": s3,
            "invalid": lap.get("currentLapInvalid"),
            "position": lap.get("position"),
            # 跨线瞬间与前车/领跑的差距。存下来才能算"这一圈追了近多少"，
            # 也就是游戏里工程师嘴里那句"他每圈拉你 0.3 秒"。
            "gapAheadMs": lap.get("deltaToCarInFrontMs"),
            "gapLeaderMs": lap.get("deltaToLeaderMs"),
            # 后车离我多远：没有直接字段，用全场"到领跑者差距"反推 ——
            # 比我大、且差值最小的那台就是后车。
            "gapBehindMs": self._gap_behind(lap, state),
            # 这圈有没有黄旗：赛后归因要看这个（掉速到底是被规则压的还是自己慢）
            "yellow": bool((state.get("session") or {}).get("yellowZones")),
            "compound": status.get("actualTyreCompound"),
            "tyreAgeLaps": status.get("tyresAgeLaps"),
            "fuelInTankKg": fuel_now,
            "fuelUsedKg": fuel_used,
            "tyresWearPercent": wear,
            # 胎体损伤和起泡：包 10 一直在解，以前从没存过。
            # 这两个比"磨损百分比"更接近爆胎——磨损到 80% 只是慢，起泡到 60% 就要炸。
            "tyreDamageMax": max((damage or {}).get("tyresDamagePercent") or [0]),
            "blisterMax": max((damage or {}).get("tyreBlistersPercent") or [0]),
            # 车损：包 10 解了 18 个字段，以前一个都没存。按"影响什么"归三类。
            "wingDamage": max((damage or {}).get("frontLeftWingDamage") or 0,
                              (damage or {}).get("frontRightWingDamage") or 0,
                              (damage or {}).get("rearWingDamage") or 0),
            "floorDamage": max((damage or {}).get("floorDamage") or 0,
                               (damage or {}).get("diffuserDamage") or 0,
                               (damage or {}).get("sidepodDamage") or 0),
            "engineDamage": max((damage or {}).get("engineDamage") or 0,
                                (damage or {}).get("gearBoxDamage") or 0),
            "pitStatus": lap.get("pitStatus"),
            # 跨线那一刻的电量：跨线时应该接近 0（2025 车没有 clipping，
            # 用光不额外罚速）。剩得多 = 这一圈的电白留了。
            "ersAtLinePercent": status.get("ersStorePercent"),
            "ersDeployedLapMJ": round(self.ers_lap_peak / 1e6, 2),
            # 本圈回收（MGU-K + MGU-H）与净收支：负值才说明"真的充不上电"。
            # ⚠️ 不能拿「回收 − 投放」去和电池百分比的变化对账：电池满 4 MJ 后
            # 多出来的回收就地丢掉，两边对不上（2026-12-10 实测差 2.6–4.6 MJ）。
            "ersHarvestedLapMJ": round(self.ers_hv_peak / 1e6, 2),
            "ersNetLapMJ": round((self.ers_hv_peak - self.ers_lap_peak) / 1e6, 2),
            # 干湿标签：没有这三个数，赛后没法把干地圈和雨胎圈分开看，
            # "雨胎能撑多少圈"这类问题就永远回答不了。
            "weatherId": sess.get("weatherId"),
            "trackTempC": sess.get("trackTemperatureC"),
            "slipP95": self.slip_p95(),
            "treadTempC": (round(self._tt_sum / self._tt_n, 1) if self._tt_n else None),
            "muPeak": self.mu_p95(),
            "muFrontPeak": self._p95(self.mu_f_vals),
            "muRearPeak": self._p95(self.mu_r_vals),
            "latGPeak": self.g_p95(),
            "pitLaneMs": self.pit_lane_peak or None,
            "pitStopMs": self.pit_stop_peak or None,
            "recordedAt": time.time(),
        }
        self.ers_lap_peak = 0.0
        self.ers_hv_peak = 0.0
        self.slip_vals = []
        if self._tt_n:
            self.temp_hist.append({"lap": lap_num, "temp": round(self._tt_sum / self._tt_n, 1),
                                   "wear": (max(wear) if wear else None)})
            self.temp_hist = self.temp_hist[-8:]
        self._tt_sum = 0.0
        self._tt_n = 0
        self.mu_vals = []
        self.mu_f_vals = []
        self.mu_r_vals = []
        self.g_vals = []
        self.pit_lane_peak = 0
        self.pit_stop_peak = 0

        if fuel_now:
            self.fuel_at_line = fuel_now

        # 判断磨损数值的方向（越跑越大 = 累计磨损；越跑越小 = 剩余寿命）
        if wear and self.stint_start_wear is not None:
            d = max(wear) - self.stint_start_wear
            if abs(d) > 0.5:
                self.wear_direction = d > 0

        # 同一圈号重复跨线（回退后重跑、或跨线时帧号抖动）只留最后一条，
        # 不新增。2026-10-19 实测：一场 12 圈的比赛写了 16 条，第 11 圈写了 6 遍。
        if self.laps and self.laps[-1].get("lap") == lap_num:
            self.laps[-1] = rec
            return
        # 进站/回车库后游戏会把圈号 +1，但 lastLapTime 还是上一圈的值。
        # 照抄就多出一条"假圈"——2026-10-19 Q1 第 3 圈：拉出来跟第 2 圈分毫不差，
        # 可油量从 2.2 kg 变成了 5.0 kg（说明确实过了时间）。圈速一模一样到毫秒，
        # 现实里不可能，直接判重复。
        if self._is_old_lap_echo(lap_num, lap_ms):
            return
        self.laps.append(rec)
        if len(self.laps) > MAX_LAPS_KEPT:
            self.laps.pop(0)

    # ---------------------------------------------------------- 统计

    def clean_laps(self):
        """排除进站圈和无效圈"""
        return [l for l in self.laps
                if l["lapTimeMs"] and not l["invalid"]
                and l["pitStatus"] == "在赛道"]

    def best_lap(self):
        c = self.clean_laps()
        return min(c, key=lambda x: x["lapTimeMs"]) if c else None

    def fuel_per_lap(self, n=5):
        vals = [l["fuelUsedKg"] for l in self.laps[-n - 1:] if l["fuelUsedKg"] and l["fuelUsedKg"] > 0]
        return round(statistics.median(vals), 3) if vals else None

    # 实测磨损率（%/圈，后轴）：拉斯维加斯 15°C，见 stints.json。
    # 当"本段样本不足"或"算出来离谱"时用它兜底 —— 否则红旗换新胎后的头两圈
    # 会用 2 个点算出一个 8%/圈的斜率，直接喊"胎只剩 9 圈"（2026-12-11 正赛实测）。
    WEAR_PER_LAP = {"C5": 6.0, "C4": 4.0, "C3": 2.9}

    def tyre_deg_per_lap(self):
        """当前这段轮胎的每圈磨损速率（按磨损最快的那个轮算）。

        三道护栏：样本 ≥3 圈、算出来在 1–10 %/圈、否则回落到配方实测值。
        """
        if self.stint_start_lap is None or self.stint_start_wear is None:
            return self._wear_fallback()
        cur = [l for l in self.laps if l["lap"] >= self.stint_start_lap and l["tyresWearPercent"]]
        if len(cur) < 3:
            return self._wear_fallback()
        last = cur[-1]["tyresWearPercent"]
        used_laps = cur[-1]["lap"] - self.stint_start_lap
        if used_laps <= 0:
            return self._wear_fallback()
        rate = abs(max(last) - self.stint_start_wear) / used_laps
        if not (1.0 <= rate <= 10.0):      # 离谱 → 用配方基准，别拿它外推
            return self._wear_fallback()
        return round(rate, 3)

    def _wear_fallback(self):
        last = (self.laps[-1].get("compound") if self.laps else "") or ""
        raw = self.stint_compound
        # 2026-12-29 实测：stint_compound 存的是 actualTyreCompoundId（int，如 18），
        # 这里却按字符串相加 → 开赛第一帧没有圈样本时抛 "int + str"，
        # 播报线程整轮跳过（卡塔尔两场都在开赛时报了一次）。统一成 C 号名字再匹配。
        name = raw if isinstance(raw, str) else ""
        if not name and raw is not None:
            try:
                import tyre_labels
                name = tyre_labels.actual_name(raw) or ""
            except Exception:
                name = ""
        comp = (name + " " + str(last)).strip()
        for key, val in self.WEAR_PER_LAP.items():
            if key in comp:
                return val
        return None

    def slip_p95(self):
        """本圈滑移率 95 分位。实测基准：干地 0.07 左右，半雨 0.11 左右。

        用途是判断"赛道干了没"——它比圈速早半圈给信号，而且不受你开得多猛影响。
        """
        if len(self.slip_vals) < 30:
            return None
        v = sorted(self.slip_vals)
        return round(v[min(int(len(v) * 0.95), len(v) - 1)], 3)

    def wet_state(self, state):
        """当前干湿状况 + 换胎提示。

        只讲三件能确定的事：现在下不下雨、你还用什么胎、同套胎的圈速在变快还是变慢。
        "半雨还能撑几圈"这种事库里只有 3 圈样本，不装懂。
        """
        sess = state.get("session") or {}
        status = state.get("carStatus") or {}
        wid = sess.get("weatherId")
        compound = status.get("actualTyreCompound") or ""
        raining = wid is not None and wid >= 3
        on_wet = "雨" in compound
        trend = self._same_compound_trend(compound)
        out = {
            "weather": sess.get("weather"),
            "weatherId": wid,
            "raining": raining,
            "trackTempC": sess.get("trackTemperatureC"),
            "compound": compound or None,
            "onWetTyre": on_wet,
            "slipP95": self.slip_p95(),
            "muPeak": self.mu_p95(),
            "muFrontPeak": self._p95(self.mu_f_vals),
            "muRearPeak": self._p95(self.mu_r_vals),
            "latGPeak": self.g_p95(),        # 抓地力直接度量（同一场内部比趋势）
            "muBase": self.mu_baseline(),   # 本套胎起步时的水平
            "latGPeak": self.g_p95(),       # 横向 G（含下压力，跟他体感对号）
            "muFront": self._p95(self.mu_f_vals),   # 前轴用到多少
            "muRear": self._p95(self.mu_r_vals),    # 后轴用到多少
            "lapTrendSec": trend,
            "rainInMin": None, "rainInLaps": None, "rainAtLap": None,
            "rainEndMin": None, "rainEndLaps": None, "rainStopAtLap": None,
            "advice": None,
        }
        # 赛道在变湿的早期信号：等游戏把 weatherId 改成"小雨"往往已经晚了几圈
        # （2026-10-25 实测：他第 4 圈就滑，游戏第 9 圈才报）。
        out["gripLoss"] = self.grip_loss(compound or None)
        if wid is None:
            return out
        self._rain_eta(sess, raining, out, (state.get("lapData") or {}).get("currentLapNum"))
        if raining and not on_wet and compound:
            out["advice"] = ("正在下雨（%s），你还用干胎：干胎在积水里几乎没抓地，"
                             "尽快进站换半雨。" % sess.get("weather"))
        elif raining and on_wet:
            out["advice"] = "雨还在下（%s），继续用雨胎。" % sess.get("weather")
        elif not raining and on_wet:
            if trend is not None and trend <= -0.4:
                out["advice"] = ("雨停了，同一套胎比前几圈快了 %.1f 秒，赛道在变干："
                                 "可以准备换干胎，但先确认下一圈还在变快。"
                                 % abs(trend))
            else:
                out["advice"] = "雨停了，但圈速还没明显变快：赛道还湿，再等一两圈。"
        if out["rainInLaps"] or out["rainEndLaps"]:
            if out.get("rainAtLap"):
                tail = "第 %d 圈前后开始下雨（约 %d 分钟）" % (out["rainAtLap"], out["rainInMin"])
            elif out.get("rainStopAtLap"):
                tail = "雨大概第 %d 圈停（约 %d 分钟）" % (out["rainStopAtLap"], out["rainEndMin"])
            head = (out["advice"] or "").rstrip("。")
            out["advice"] = (head + "；" + tail) if head else tail
        return out

    def recent_lap_s(self, n=5):
        """最近 n 个干净圈的中位圈速（秒）。把"还有几分钟"换成"还有几圈"全靠它。"""
        c = [l["lapTimeMs"] for l in self.laps
             if l.get("lapTimeMs") and not l.get("invalid")
             and l.get("pitStatus") == "在赛道"]
        return round(statistics.median(c[-n:]) / 1000.0, 3) if c else None

    def _rain_eta(self, sess, raining, out, cur_lap=None):
        """把预报的"多少分钟后"换算成"第几圈前后"。

        游戏给的是 64 个时间点，车手脑子里装的是圈数 —— 一场 20 圈的比赛里，
        "12 分钟后有雨"没法立刻变成行动，"第 8 圈"可以。
        """
        fc = sess.get("weatherForecast") or []
        med = self.recent_lap_s()
        if raining:
            dry_at = [x for x in fc
                      if (x.get("rainPercent") or 0) < 30 and (x.get("inMin") or 0) > 0]
            if dry_at:
                out["rainEndMin"] = dry_at[0]["inMin"]
                if med:
                    out["rainEndLaps"] = round(dry_at[0]["inMin"] * 60.0 / med, 1)
                    # "还有几圈"和"第几圈"是两回事。以前播报直接把前者当后者念，
                    # 第 28 圈时说"雨约第 10 圈停"（其实是还有 10 圈 → 第 38 圈）。
                    if cur_lap:
                        out["rainStopAtLap"] = round(cur_lap + out["rainEndLaps"])
            return
        wet_at = [x for x in fc
                  if (x.get("rainPercent") or 0) >= 40 and (x.get("inMin") or 0) > 0]
        if wet_at:
            out["rainInMin"] = wet_at[0]["inMin"]
            if med:
                out["rainInLaps"] = round(wet_at[0]["inMin"] * 60.0 / med, 1)
                if cur_lap:
                    out["rainAtLap"] = round(cur_lap + out["rainInLaps"])

    def _damage_jump(self, damage):
        """本圈胎体损伤相对**上一圈记录值**涨了多少个百分点。

        拿不到上一圈就返回 None —— 不做猜测，宁可不报。
        """
        if not damage or not self.laps:
            return None
        now = max((damage or {}).get("tyresDamagePercent") or [0] or [0])
        prev = self.laps[-1].get("tyreDamageMax")
        if prev is None:
            return None
        return round(now - prev, 1)

    @staticmethod
    def _p95(vals):
        """给一串数取 95 分位；样本太少就返回 None（不装懂）。"""
        if len(vals) < 30:
            return None
        v = sorted(vals)
        return round(v[min(int(len(v) * 0.95), len(v) - 1)], 2)

    def g_p95(self):
        """本圈横向 G 的 95 分位。

        跟 μ 的区别：**G 含下压力**，所以他会因为开得慢（下压力小）而自然变低，
        分不清"赛道滑了"还是"我慢了"。要判路面用 μ；G 用来跟他自己的体感对号。
        """
        if len(self.g_vals) < 30:
            return None
        v = sorted(self.g_vals)
        return round(v[min(int(len(v) * 0.95), len(v) - 1)], 2)

    def mu_baseline(self):
        """本套胎前 3 圈的 μ95 中位 —— 只做**同一场内部**比较。

        跨赛道比绝对值没有意义：摩纳哥全程低速、下压力起不来，
        μ95 天然比英特拉格斯低，跟抓地好坏没关系。所以情报里给的是
        "从多少降下来的"，不是"离 1.8 还差多少"。
        """
        same = [l for l in self.laps
                if (l.get("lap") or 0) >= (self.stint_start_lap or 0)
                and l.get("muPeak")]
        if len(same) < 2:
            return None
        return round(statistics.median(x["muPeak"] for x in same[:3]), 2)

    def _accum_telemetry(self, state, lap):
        """每帧累积：滑移率 / 横向 G / 摩擦利用率 / 胎面温。"""
        # 滑移率：只在中高速采（低于 60 km/h 时轮速比失真，会把停车/掉头算成打滑）
        #
        # 🔴 2026-10-25 修的 bug：速度以前取 lap.get("speedKph")，可是**包 2 里根本没有
        # speedKph 这个键**（车速在包 6 的 carTelemetry 里）。于是这个 60 km/h 的门
        # 永远不成立，slip_vals 一次都没进过值 → 库里 166 圈 slip_p95 全 NULL。
        # 情报里那行"滑移率 95 分位"一直是空的，等于从来没采过。
        mx = state.get("motionEx") or {}
        sr = mx.get("wheelSlipRatio")
        spd = (state.get("carTelemetry") or {}).get("speedKph") or lap.get("speedKph") or 0
        if sr and spd >= SLIP_MIN_SPEED:
            try:
                v = max(abs(x) for x in sr)
                if v < 1.0:          # ≥1.0 是轮速比失真，不是真打滑
                    self.slip_vals.append(v)
            except TypeError:
                pass

        # 横向 G（全车，包 0）。和 μ 是同一件事的两个层次：
        #   G       = Σ横向力 / (m·g)         → 含下压力，随速度变
        #   μ       = 横向力 / 垂直载荷        → 把下压力除掉了，只反映路面和胎
        # 实测（S28）：Σ横向力/(9.81·G) 反推等效质量 809 kg（就是 F1 车重），
        #             Σ垂直载荷中位 1.89 倍车重（就是下压力）—— 两组数互相印证。
        g_lat = (state.get("motion") or {}).get("gLateral")
        if g_lat is not None and spd >= 20:
            self.g_vals.append(abs(g_lat))

        # 摩擦利用率 μ = 横向力 ÷ 垂直载荷。**这是最接近"抓地力"的原始量**：
        #   方向盘力反馈（FFB）本质就是它经过游戏加工、按你的 Pit House 设置缩放后的版本，
        #   读不到、也不该拿它当基准（换个路感灵敏度曲线就变了）。这里直接算原料。
        # 用 95 分位不用最大值：瞬时载荷转移会让个别帧的 μ 冲到 4 以上，那是噪声。
        lf = mx.get("wheelLatForce")
        vf = mx.get("wheelVertForce")
        # 只看"车真的压在轮子上"：载荷够大 + 不是停着。速度门槛放到 15 km/h，
        # 这样 Loews（45 km/h）、Rascasse、发夹弯这些低速弯都算得进来。
        if lf and vf and spd >= MU_MIN_SPEED and max(vf) >= 1500:
            try:
                mus = [abs(a) / b for a, b in zip(lf, vf) if b and b > 500]
                if mus:
                    self.mu_vals.append(max(mus))
                # 前轴 = 下标 2、3（官方轮序 [左后, 右后, 左前, 右前]）。
                # 前后分开存，才能回答"推头还是甩尾"，而不是只知道"整体到极限了"。
                for idx, box in (((2, 3), self.mu_f_vals), ((0, 1), self.mu_r_vals)):
                    r = [abs(lf[i]) / vf[i] for i in idx if vf[i] and vf[i] > 500]
                    if r:
                        box.append(max(r))
            except TypeError:
                pass

        # 胎面温度逐圈均值：判"赛道在变湿"要靠它。雨一上来胎温会往下掉，
        # 而干地胎磨到后期是往上走（滑得多、发热多）—— 方向相反，很好分。
        tt = (state.get("carTelemetry") or {}).get("tyresSurfaceTempC")
        if tt:
            self._tt_sum += sum(tt)
            self._tt_n += len(tt)

    def mu_p95(self):
        """本圈摩擦利用率的 95 分位 —— 抓地力的直接度量。

        实测（2026-10-25 英特拉格斯，从原始包算的）：
            干地 1.88 → 开始变湿 1.71 → 湿 1.50 → 全湿 1.34
        25% 的下降，而且是单调的。比滑移率可靠得多（滑移率会被"你收手"抵消）。
        """
        if len(self.mu_vals) < 30:
            return None
        v = sorted(self.mu_vals)
        return round(v[min(int(len(v) * 0.95), len(v) - 1)], 2)

    def grip_loss(self, compound=None):
        """赛道在变湿的早期信号 —— **不靠滑移率**。

        为什么不能用滑移率：滑移率 = 抓地上限 × 你敢踩多狠。人一觉得滑，立刻收手，
        滑移率就掉回干地水平。2026-10-25 英特拉格斯就是这样：他第 4 圈开始打滑，
        从第 5 圈起控制着跑，滑移率 95 分位全程趴在 0.047–0.058 没抬头。
        我据此判"没下雨"，判错了。**滑移率只能在同一套胎内部看趋势，不能当晴雨依据。**

        改用两条"越滑反而越明显"的量：

          1. **连续两圈，每圈都比上一圈慢 ≥0.8 秒**，而磨损才 <40%
             —— 干胎磨到 20% 出头，一圈掉不了 0.8 秒；能掉，说明抓地是被外力拿走的。
          2. **同期胎面均温在往下走 ≥1°C**
             —— 这是分水岭：胎磨坏了是"滑得多 → 发热多 → 更热"，
                只有外面（水、气温）在夺走热量，胎温才会跟着掉。

        两条同时成立才开口。用真实数据验算：第 6 圈就会报（游戏第 9 圈才说小雨）。
        """
        same = [l for l in self.laps
                if (compound is None or (l.get("compound") or "") == compound)
                and l.get("lapTimeMs") and not l.get("invalid")
                and l.get("pitStatus") == "在赛道"]
        if len(same) < 5:
            return None
        t = [x["lapTimeMs"] / 1000.0 for x in same[-3:]]
        d1, d2 = t[-1] - t[-2], t[-2] - t[-3]        # 最近两圈各自的环比
        wl = [max(x.get("tyresWearPercent") or [0]) for x in same[-2:]]
        wear = max(wl) if wl else None
        temps = [h["temp"] for h in self.temp_hist if h.get("temp") is not None]
        dtemp = (statistics.median(temps[-2:]) - statistics.median(temps[-4:-2])
                 if len(temps) >= 4 else None)
        if d1 < 0.8 or d2 < 0.8:
            return None
        if wear is None or wear >= 40:
            return None
        if dtemp is None or dtemp > -1.0:
            return None
        return {"perLapSec": round((d1 + d2) / 2.0, 2), "wear": wear,
                "tempDeltaC": round(dtemp, 1), "compound": compound}

    def _same_compound_trend(self, compound):
        """同一套配方最近 3 圈 vs 前 3 圈的中位数差，负值 = 在变快。

        换过胎就不能跨配方比：干胎换半雨那一圈必然慢 10 秒，
        直接混着比会把"换胎"误判成"赛道在变湿"。
        """
        same = [l for l in self.laps
                if (l.get("compound") or "") == compound
                and l.get("lapTimeMs") and not l.get("invalid")]
        if len(same) < 6:
            return None
        recent = statistics.median(x["lapTimeMs"] for x in same[-3:])
        before = statistics.median(x["lapTimeMs"] for x in same[-6:-3])
        return round((recent - before) / 1000.0, 2)

    def pit_loss(self):
        """这条赛道进一次站亏多少秒 —— 实测值，不是经验值。

        = 进站圈圈速 − 本场干净圈中位数。静止和进出减速都已经算在里面了。
        样本少的时候（1 次）别当定论，攒到 3 次再固定。
        """
        c = self.clean_laps()
        pits = [l for l in self.laps
                if l.get("pitStatus") and l["pitStatus"] != "在赛道"
                and l.get("lapTimeMs")]
        if not c or not pits:
            return None
        med = statistics.median(x["lapTimeMs"] for x in c)
        p = pits[-1]
        # 2026-12-29：netSec 只是进站圈比干净圈慢多少（卡塔尔 12-28 正赛实测 7.2 s），
        # 不含出站圈的损失。真正损失要把进站圈 + 下一圈出站圈一起算：
        #   卡塔尔这场 (94.43 + 109.85) − 2×87.24 ≈ 29.8 s。
        # totalNetSec = 两圈合计相对两个干净圈的净损失；找不到出站圈时为 None。
        out_lap = None
        for l in self.laps:
            if l.get("lap") == p["lap"] + 1 and l.get("lapTimeMs"):
                out_lap = l
                break
        total = None
        if out_lap:
            total = round((p["lapTimeMs"] + out_lap["lapTimeMs"] - 2 * med) / 1000.0, 1)
        return {
            "lap": p["lap"],
            "pitLapSec": round(p["lapTimeMs"] / 1000.0, 3),
            "outLapSec": round(out_lap["lapTimeMs"] / 1000.0, 3) if out_lap else None,
            "cleanMedSec": round(med / 1000.0, 3),
            "netSec": round((p["lapTimeMs"] - med) / 1000.0, 1),
            "totalNetSec": total,
            "pitLaneSec": round((p.get("pitLaneMs") or 0) / 1000.0, 1),
            "pitStopSec": round((p.get("pitStopMs") or 0) / 1000.0, 1),
            "samples": len(pits),
        }

    def _tyre_verdict(self, left, laps_left, cur_lap, wear_now):
        """胎寿命那句话。算出来不足 1 圈就不报（新胎前两圈数据没成形）。

        2026-10-20 实测：整场被"这套胎还够约 0.0 圈，建议第 N 圈进站"刷屏，
        N 还等于当前圈，等于每两分钟喊一次"现在就进"。
        """
        if left is None or not laps_left:
            return None
        if left < 1.0:
            return "这套胎已经到极限了，这一两圈必须进站" if (wear_now or 0) >= 70 else None
        if left >= laps_left:
            return "按当前磨损速度，这套胎能跑到终点"
        if left + 1.0 >= laps_left:
            return ("轮胎是临界状态：按当前速度还够 %.1f 圈，还差 %d 圈，"
                    "不换胎就得开始保胎" % (left, laps_left))
        return ("这套胎还够约 %.1f 圈，建议第 %d 圈左右进站"
                % (left, int(cur_lap + left)))

    # ---------------------------------------------------------- 策略

    @staticmethod
    def _laps_left(session, lap, cur_lap, total):
        """剩余圈数 = 没跑的整圈 + 当前圈剩下的部分。冲线后归零。

        2026-12-28 修：原来用 total-cur_lap+1，把当前圈整圈算进去，而油量是
        圈中实时值，中段凭空多算 0.5 圈（约 1 kg）需求，整场误报"燃油不够"。
        """
        if not (total and cur_lap):
            return None
        if lap.get("resultStatus") == "完赛":
            return 0.0
        track_len = session.get("trackLengthM") or 0
        dist = lap.get("lapDistanceM")
        frac = 0.0
        if track_len and dist is not None:
            frac = min(1.0, max(0.0, dist / float(track_len)))
        return round(max(0.0, (total - cur_lap) + (1.0 - frac)), 2)

    def strategy(self, state):
        session = state.get("session") or {}
        lap = state.get("lapData") or {}
        status = state.get("carStatus") or {}
        damage = state.get("carDamage") or {}

        cur_lap = lap.get("currentLapNum") or 0
        total = session.get("totalLaps") or 0
        laps_left = self._laps_left(session, lap, cur_lap, total)

        # ---- 燃油
        fpl = self.fuel_per_lap()
        game_laps = status.get("fuelRemainingLaps")
        fuel_now = status.get("fuelInTankKg")
        fuel_need = round(fpl * laps_left, 2) if (fpl and laps_left) else None
        fuel_delta = round(fuel_now - fuel_need, 2) if (fuel_now and fuel_need) else None

        # ---- 轮胎
        wear = damage.get("tyresWearPercent")
        wear_now = max(wear) if wear else None
        deg = self.tyre_deg_per_lap()
        tyre_laps_left = None
        if deg and wear_now is not None and deg > 0.01:
            # m_tyresWear 是"已磨损百分比"：0 = 新胎，100 = 磨完，只往上涨。
            # 这里原来还留了一条"数值随磨损减小"的反向分支（target = 100 - 80），
            # 靠 wear_direction 自动判断走哪条。问题在换胎那一帧：可能先拿到旧胎的
            # 29%、再拿到新胎的 4%，差值 -25 被判成"反向"，之后每套新胎都按
            # (4 - 20)/deg 算成负数 → 夹到 0 → **刚换上的胎显示"还能跑 0 圈"**，
            # 于是立刻喊 box this lap。2026-10-20 第 25 圈换全雨胎就中了这个。（改为只走正向）
            tyre_laps_left = max(0.0, (WEAR_LIMIT - wear_now) / deg)

        verdict = []
        if laps_left and laps_left > 0.05:
            if fuel_delta is not None:
                if fuel_delta < -0.3:
                    verdict.append("燃油不够：还差 %.1f kg，平均每圈要多省 %.2f kg"
                                   % (-fuel_delta, (-fuel_delta) / max(laps_left, 0.1)))
                elif fuel_delta > 2.0:
                    verdict.append("燃油够了，还剩 %.1f kg 余量" % fuel_delta)
                else:
                    verdict.append("燃油刚好，余量 %.1f kg，别再浪费" % fuel_delta)
            # 算出"还能跑 0.0 圈"时别报 —— 新胎前两圈数据还没成形，
            # 一报就是"这套胎还够约 0.0 圈，建议第 N 圈进站"（N 就是当前圈）。
            tv = self._tyre_verdict(tyre_laps_left, laps_left, cur_lap, wear_now)
            if tv:
                verdict.append(tv)

        trend = None
        # 与前车的距离变化：正=被拉远，负=追近。这就是工程师嘴里那句
        # "他每圈拉你 0.3 秒"，只不过要跨过两圈跨线点才算得出来。
        gap_trend, gap_trend_behind = self._gap_trends()
        c = self.clean_laps()
        if len(c) >= 4:
            last3 = statistics.mean(l["lapTimeMs"] for l in c[-3:])
            prev3 = statistics.mean(l["lapTimeMs"] for l in c[-6:-3]) if len(c) >= 6 else None
            b = self.best_lap()
            if prev3 and abs(last3 - prev3) > 150:
                trend = "掉速：最近 3 圈比之前慢了 %.3f 秒" % ((last3 - prev3) / 1000)
            elif b and (last3 - b["lapTimeMs"]) < 300:
                trend = "稳定：最近 3 圈都在最佳圈 ±0.3 秒内"
            else:
                trend = "还需更长的干净圈来判断趋势"

        return {
            "currentLap": cur_lap,
            "totalLaps": total or None,
            "lapsRemaining": laps_left,
            "position": lap.get("position"),
            "gridPosition": lap.get("gridPosition"),
            "unservedDriveThrough": lap.get("numUnservedDriveThroughPens") or 0,
            "unservedStopGo": lap.get("numUnservedStopGoPens") or 0,
            "gapToCarInFrontMs": lap.get("deltaToCarInFrontMs"),
            "gapToLeaderMs": lap.get("deltaToLeaderMs"),
            "fuel": {
                "inTankKg": fuel_now,
                "avgPerLapKg": fpl,
                "gameEstimateLapsLeft": game_laps,
                "neededKg": fuel_need,
                "deltaKg": fuel_delta,
                "fuelMix": status.get("fuelMix"),
            },
            "tyres": {
                "compound": status.get("actualTyreCompound"),
                "ageLaps": status.get("tyresAgeLaps"),
                "wearNowPercent": wear_now,
                "wearAllWheels": wear,
                "wearDirectionIncreasing": self.wear_direction,
                "degPerLapPercent": deg,
                "lapsLeftAtCurrentRate": round(tyre_laps_left, 1) if tyre_laps_left is not None else None,
                "stintStartLap": self.stint_start_lap,
                "innerTempC": (state.get("carTelemetry") or {}).get("tyresInnerTempC"),
                # 胎体损伤这圈涨了多少。**这个才值得报** —— 它的绝对值只是里程累积
                # （实测 0→51% 全程线性，换胎才清零），一下涨 8% 以上才是压到东西了。
                "damageJumpPerLap": self._damage_jump(damage),
            },
            "pace": {
                "bestLap": (self.best_lap() or {}).get("lapTime"),
                "bestLapNum": (self.best_lap() or {}).get("lap"),
                "lastLap": lap.get("lastLapTime"),
                "trend": trend,
            },
            "ers": {
                "storePercent": status.get("ersStorePercent"),
                "storeJoules": status.get("ersStoreJoules"),
                "deployMode": status.get("ersDeployMode"),
                "deployedThisLapMJ": round((status.get("ersDeployedThisLapJ") or 0) / 1e6, 2),
                "harvestedThisLapMJ": round(
                    ((status.get("ersHarvestedThisLapMgukJ") or 0)
                     + (status.get("ersHarvestedThisLapMguhJ") or 0)) / 1e6, 2),
            },
            # ---- 与前车的距离变化：就是游戏工程师常说的"他这圈拉你多少"
            "gapTrendMs": gap_trend,
            "gapBehindMs": self._gap_behind(lap, state),
            "gapTrendBehindMs": gap_trend_behind,
            # 前后几台车用的什么胎、跑了多少圈 —— 来源是包 11（每车一份历史包）
            "rivals": nearby_rivals(state, lap.get("position")),
            "wet": self.wet_state(state),
            "pitLoss": self.pit_loss(),
            "verdict": verdict,
            "dataSource": "全部由本机从游戏遥测算出；fuelRemainingLaps 是游戏自带的估算值",
        }

    # ---------------------------------------------------------- 播报文本

    def radio(self, state):
        s = self.strategy(state)
        session = state.get("session") or {}
        lap = state.get("lapData") or {}
        lines = []
        head = "第 %s/%s 圈" % (s["currentLap"] or "?", s["totalLaps"] or "?")
        if s["position"]:
            head += "｜位置 P%d" % s["position"]
        lines.append("【" + session.get("sessionType", "?") + "】" + head)
        if session.get("weather"):
            lines.append("【赛道】%s %d°C，气温 %d°C，安全车：%s"
                         % (session["weather"], session.get("trackTemperatureC", 0),
                            session.get("airTemperatureC", 0),
                            state.get("safetyCar", "无")))
        f = s["fuel"]
        lines.append("【燃油】%s kg｜平均 %.3f kg/圈｜游戏估算还剩 %s 圈｜跑完全程需 %s kg → %s"
                     % (f["inTankKg"], f["avgPerLapKg"] or 0, f["gameEstimateLapsLeft"],
                        f["neededKg"], f["deltaKg"]))
        t = s["tyres"]
        lines.append("【轮胎】%s，已用 %s 圈｜当前 %s%%｜速率 %s%%/圈｜预计还能跑 %s 圈"
                     % (t["compound"], t["ageLaps"], t["wearNowPercent"],
                        t["degPerLapPercent"], t["lapsLeftAtCurrentRate"]))
        p = s["pace"]
        lines.append("【圈速】上一圈 %s｜最佳 %s（第 %s 圈）｜%s"
                     % (p["lastLap"], p["bestLap"], p["bestLapNum"], p["trend"]))
        e = s.get("ers") or {}
        if e.get("storePercent") is not None:
            lines.append("【ERS】电量 %.0f%%｜模式 %s｜本圈已放 %.2f MJ、已收 %.2f MJ"
                         % (e["storePercent"], e.get("deployMode") or "?",
                            e.get("deployedThisLapMJ") or 0,
                            e.get("harvestedThisLapMJ") or 0))
        if s["verdict"]:
            lines.append("【结论】" + "；".join(s["verdict"]))
        lines.append("【记录】已记录 %d 圈干净圈" % len(self.clean_laps()))
        return "\n".join(lines)
