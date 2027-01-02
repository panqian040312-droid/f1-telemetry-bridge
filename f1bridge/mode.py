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
# 手动指定的赛段（自动识别不出来时的兜底）。内容是数字或 auto。
# 放 run/ 是因为它和 speech_mode.txt 一样是跨进程临时状态，不是用户数据。
SESSION_FILE = os.path.join(RUNDIR, "session_type.txt")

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


# ---------------------------------------------------------------- 手动赛段兜底
#
# 为什么需要它：
#   threshold() 的"只播正赛"和 bridge.fire() 的"发车三圈静音"，两处判据都靠
#   sessionTypeId。这个字段只在包 1（Session）里，刚进赛道还没收到 Session 包
#   的那几秒它是 None —— 于是两道闸门同时失效：练习赛能开口，前三圈也能开口。
#
#   与其在赛段未知时一律闭嘴（那样连安全车都不说，代价太大），
#   不如让车手自己说"我现在是正赛" —— 他现在就在车里，比任何判据都清楚。
#
# 优先级：**自动优先，手动只兜底**。自动读得到就用自动的，手动值不参与判断，
# 所以忘了取消也不会盖掉真实赛段（练习赛照样闭嘴）。

def session_override():
    """手动指定的赛段 id；没设或设成 auto 就返回 None。非法值当没设。"""
    try:
        with open(SESSION_FILE, encoding="utf-8") as f:
            v = f.read().strip()
        if not v or v == "auto":
            return None
        n = int(v)
        return n if 1 <= n <= 18 else None       # 官方 Session type 就 1-18
    except (OSError, ValueError):
        return None


def set_session_override(session_type_id):
    """手动指定赛段；传 None 表示交回自动识别。"""
    try:
        os.makedirs(RUNDIR, exist_ok=True)
        atomicio.write_text_atomic(
            SESSION_FILE, "auto" if session_type_id is None else str(int(session_type_id)))
        print("[播报模式] 赛段 %s" % ("交回自动" if session_type_id is None
                                     else str(session_type_id)))
        return True
    except (OSError, ValueError):
        return False


def effective(session_type_id=None):
    """这一刻按哪个赛段判断，以及这个值是哪儿来的。

    返回 (赛段 id 或 None, 来源)，来源是 "auto" / "manual" / "unknown"。
    控制台靠第二个值显示"现在是自动读到的还是你在手动兜底"——
    这行字很重要，它等于告诉车手"播报闸门现在到底有没有在工作"。
    """
    if session_type_id is not None:
        return session_type_id, "auto"
    m = session_override()
    if m is not None:
        return m, "manual"
    return None, "unknown"


def threshold(session_type_id=None):
    """这一刻放行到哪一档（低于这个档位的不说）。"""
    # 先定"按哪个赛段算"：自动读得到就用自动的，读不到才看手动指定的。
    # 为什么要这层兜底见 effective() 的说明 —— 赛段读不到的瞬间，
    # 下面这道"只播正赛"和 fire() 的"前三圈静音"都不生效。
    sid, _src = effective(session_type_id)
    # **只有正赛说**。练习、排位、冲刺排位、计时赛全部静音，这一判断优先于任何模式。
    # 用户 2026-10-21 两次明确：
    #   "排位赛彻底闭嘴，游戏里排位赛根本不可能出现这种情况，只收集数据。"
    #   "练习赛也不说，只有正赛说，我练习赛有问题会直接问你因为我可以切出来，这套系统是为正赛准备的。"
    # 数据照收（遥测、圈速、胎况全照常落库），只是不开口。
    # 官方 Session type：15 Race / 16 Race 2 / 17 Race 3（冲刺赛也走这三个），18 是计时赛。
    if sid is not None and sid not in (15, 16, 17):
        return P_SILENT
    m = get()
    if m == OFF:
        return P_TACTIC          # 手动静音：别闲聊，但进站/安全车照说
    if m == ON:
        return P_CHAT            # 全开
    if sid in PRACTICE:
        return P_TACTIC
    if sid in RACE:
        # 正赛默认也只说战术（进站/油/胎）和关键（安全车/红旗/雨），
        # 不再全开。2026-10-20 用户跑完 28 圈："这玩意平时也太吵了，从头吵到尾"——
        # 位置、圈速点评、前车策略这些 P0 闲聊默认闭嘴，想听就把模式切 on。
        return P_TACTIC
    return P_KEY                 # 赛段不知道的时候保守：只说关键的


def allows(priority, session_type_id=None):
    """这条播报现在能不能说。priority 见上面的 P_KEY / P_TACTIC / P_CHAT。"""
    return priority >= threshold(session_type_id)


def early_lap_muted(lap_num, priority, session_type_id=None):
    """正赛前 3 圈要不要把这条按住。

    2027-01-02 冲突 C-01 用户裁决：**前 3 圈紧急事态（P2 关键：安全车/红旗/雨/故障）
    仍然播报不静音**；只静音 P0/P1（闲聊、战术/进站提醒）。
    非正赛仍由 threshold() 一刀切静音，不归这条管。
    """
    sid, _src = effective(session_type_id)
    if sid is None or sid not in RACE:
        return False
    try:
        n = int(lap_num or 0)
        pr = int(priority or 0)
    except (TypeError, ValueError):
        return False
    return 0 < n <= 3 and pr < P_KEY


def describe(session_type_id=None):
    """给人看的一句话（面板上用）。

    按 threshold() **实际**放行到哪一档说，不再按模式猜。原来的文案写着
    "只播战术以上（排位赛默认）"，可实际逻辑是非正赛一律 P_SILENT 一条不说 ——
    文案和实现早就对不上了，面板上那句话等于在误导。
    """
    _sid, src = effective(session_type_id)
    t = threshold(session_type_id)
    tail = "（手动指定赛段）" if src == "manual" else ""
    if t >= P_SILENT:
        return "不说话，只收数据%s" % tail
    if t == P_KEY:
        return "只播关键：安全车 / 红旗 / 天气%s" % tail
    if t == P_TACTIC:
        return "只播战术以上：进站 / 轮胎 / 油%s" % tail
    return "全部播报%s" % tail
