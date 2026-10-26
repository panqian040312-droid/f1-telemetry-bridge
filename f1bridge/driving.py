# -*- coding: utf-8 -*-
"""一圈的驾驶操作账本：用来回答"这圈为什么慢"。

60Hz 的遥测一帧一帧进来，这里只留几个能说明问题的累计量：
油门开度、刹车占比、方向盘修正次数、DRS 使用率、最高速、
离前车最近的距离、湿地采样占比。

为什么要在这一层做：`coach` 是纯函数，不该自己去攒数据；
`bridge` 每帧调 `add()`，跨线时取 `summary()` 再重置。
"""


class LapTrace:
    def __init__(self):
        self.reset()

    def reset(self):
        self.samples = 0
        self.thr_sum = 0.0
        self.brake_frames = 0
        self.steer_rev = 0          # 方向盘来回修正次数（左右打超过阈值的翻转）
        self.last_steer = 0.0
        self.drs_frames = 0
        self.vmax = 0
        self.min_gap = None         # 本圈离前车最近的秒数
        self.wet_frames = 0

    def add(self, tel, lap):
        """每帧调一次。只在赛道上时调用（P 房里没有意义）。"""
        if not tel:
            return
        self.samples += 1

        thr = tel.get("throttle")
        if thr is not None:
            self.thr_sum += thr

        brk = tel.get("brake") or 0
        if brk > 0.2:               # 20% 以上算"在刹车"
            self.brake_frames += 1

        st = tel.get("steer") or 0.0
        # 修正次数：左右打超过 0.2 才算一次真实修正，避免直道微抖刷数字
        if abs(st) > 0.2:
            if self.last_steer != 0 and (st > 0) != (self.last_steer > 0):
                self.steer_rev += 1
            self.last_steer = st
        elif abs(st) < 0.05:
            self.last_steer = 0.0

        if tel.get("drs"):
            self.drs_frames += 1

        v = tel.get("speedKph") or 0
        if v > self.vmax:
            self.vmax = v

        surf = tel.get("surfaceType") or []
        if any(s and s != 0 for s in surf):     # 不全是干地
            self.wet_frames += 1

        # 前车距离只在赛道上更新；维修区里给的是 0，不能算"贴着他"
        if lap and lap.get("pitStatusId") == 0:
            gap = lap.get("deltaToCarInFrontMs")
            if gap and gap > 0:
                g = gap / 1000.0
                if self.min_gap is None or g < self.min_gap:
                    self.min_gap = g

    def summary(self):
        n = max(1, self.samples)
        return {
            "samples": self.samples,
            "seconds": round(self.samples / 60.0, 1),      # 60Hz 采样，粗略时长
            "throttlePct": round(100.0 * self.thr_sum / n, 1),
            "brakePct": round(100.0 * self.brake_frames / n, 1),
            "steerReversals": self.steer_rev,
            "drsPct": round(100.0 * self.drs_frames / n, 1),
            "vmaxKph": self.vmax,
            "minGapToAheadS": None if self.min_gap is None else round(self.min_gap, 2),
            "wetPct": round(100.0 * self.wet_frames / n, 1),
        }
