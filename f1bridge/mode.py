# -*- coding: utf-8 -*-
"""播报模式：什么时候该闭嘴。

三种模式，存在 run/speech_mode.txt 里，三个进程（桥 / 语音 / 面板）共用：

    auto  排位赛和练习赛默认不出声，正赛正常播报   ← 默认
    on    一律出声（排位赛被手动打开过就是这个）
    off   一律不出声（车手说了"别烦我"）

为什么要有 auto：
    排位赛里进站策略、对手停几站、轮胎撑不撑到终点这些都无从谈起，
    反复播报只是噪音。所以排位赛默认安静，但**不禁止**——你要听就说"恢复播报"。

兼容旧状态：如果还存在老的 run/mute.flag，就当 off 处理。
"""

import atomicio
import os

HERE = os.path.dirname(os.path.abspath(__file__))
RUNDIR = os.path.join(HERE, "run")
MODE_FILE = os.path.join(RUNDIR, "speech_mode.txt")
LEGACY_MUTE = os.path.join(RUNDIR, "mute.flag")

AUTO, ON, OFF = "auto", "on", "off"
# 官方 Session type（规格附录）：1-4 练习 / 5-9 排位 / 10-14 冲刺排位 / 15-17 正赛 / 18 计时赛
QUALI = (5, 6, 7, 8, 9, 10, 11, 12, 13, 14)     # Q1/Q2/Q3 及各变体
RACE = (15, 16, 17)                              # 正赛 / 正赛2 / 正赛3（冲刺赛也在这三个里）
PRACTICE = (1, 2, 3, 4)

# ---------------------------------------------------------------- 优先级
#
# 播报分三档，"静音"不是一刀切——它挡闲聊，不挡会让你亏时间的事。
#
#   P2 关键：安全车、红旗、天气    ← 什么时候都说（这是"比静音优先级高"的那类）
#   P1 战术：进站、轮胎临界、油不够 ← 静音还说（不说你就错过窗口了）
#   P0 闲聊：圈速、名次、磨损、胎温、电量、追击、对手策略 ← 静音就闭嘴
#
# 各模式放行的最低档：
P_KEY, P_TACTIC, P_CHAT = 2, 1, 0

# 比任何 prio 都大：这一档下一条都不会说。
# 排位赛用它 —— 用户 2026-10-21 明确："排位赛彻底闭嘴，只收集数据。"
# 现实里排位赛也确实是团队最安静的时段：车手在拼单圈，任何一句话都是干扰。
P_SILENT = 99


def get():
    """当前模式。"""
    if os.path.exists(LEGACY_MUTE):
        return OFF
    try:
        with open(MODE_FILE, encoding="utf-8") as f:
            v = f.read().strip()
        if v in (AUTO, ON, OFF):
            return v
    except OSError:
        pass
    return AUTO


def set(mode):
    """切模式，并清掉旧标记文件（两种表示方式不并存）。"""
    if mode not in (AUTO, ON, OFF):
        return False
    try:
        os.makedirs(RUNDIR, exist_ok=True)
        atomicio.write_text_atomic(MODE_FILE, mode)
        if os.path.exists(LEGACY_MUTE):
            os.remove(LEGACY_MUTE)
        print("[播报模式] → %s" % mode)
        return True
    except OSError:
        return False


def is_quali(session_type_id):
    return session_type_id in QUALI


def muted(session_type_id=None):
    """这一刻是不是"全静音"。保留给旧调用方；新代码用 allows()。"""
    return threshold(session_type_id) > P_CHAT


def threshold(session_type_id=None):
    """这一刻放行到哪一档（低于这个档位的不说）。"""
    # **只有正赛说**。练习、排位、冲刺排位、计时赛全部静音，这一判断优先于任何模式。
    # 用户 2026-10-21 两次明确：
    #   "排位赛彻底闭嘴，游戏里排位赛根本不可能出现这种情况，只收集数据。"
    #   "练习赛也不说，只有正赛说，我练习赛有问题会直接问你因为我可以切出来，这套系统是为正赛准备的。"
    # 数据照收（遥测、圈速、胎况全照常落库），只是不开口。
    # 官方 Session type：15 Race / 16 Race 2 / 17 Race 3（冲刺赛也走这三个），18 是计时赛。
    if session_type_id is not None and session_type_id not in (15, 16, 17):
        return P_SILENT
    m = get()
    if m == OFF:
        return P_TACTIC          # 手动静音：别闲聊，但进站/安全车照说
    if m == ON:
        return P_CHAT            # 全开
    if session_type_id in PRACTICE:
        return P_TACTIC
    if session_type_id in RACE:
        # 正赛默认也只说战术（进站/油/胎）和关键（安全车/红旗/雨），
        # 不再全开。2026-10-20 用户跑完 28 圈："这玩意平时也太吵了，从头吵到尾"——
        # 位置、圈速点评、前车策略这些 P0 闲聊默认闭嘴，想听就把模式切 on。
        return P_TACTIC
    return P_KEY                 # 赛段不知道的时候保守：只说关键的


def allows(priority, session_type_id=None):
    """这条播报现在能不能说。priority 见上面的 P_KEY / P_TACTIC / P_CHAT。"""
    return priority >= threshold(session_type_id)


def describe(session_type_id=None):
    """给人看的一句话（面板上用）。"""
    m = get()
    t = threshold(session_type_id)
    if m == OFF:
        return "静音（安全车/红旗/天气仍会播）"
    if m == ON:
        return "全部播报"
    if t == P_KEY:
        return "只播关键（排位赛默认）"
    if t == P_TACTIC:
        return "只播战术以上"
    return "正常播报"
