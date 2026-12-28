# -*- coding: utf-8 -*-
"""电台调度：什么时候该说话，什么时候该闭嘴。

真实比赛里的工程师只在直道上通话——你在刹车区、在弯里，他宁可不吭声。
这套东西就是干这个的：

    AI 想说的话 → 进队列 → 等到"安全窗口"（没在刹车、方向基本正、速度够快）
                 → 才念出来

为什么必须做：
    刹车区里你正忙着重心转移和判断刹车点，一句"轮胎还剩八圈"会把节奏打断，
    代价可能比信息本身大。

兜底原则：
    - 有数据：严格等直道，最多等 10 秒（再晚就没意义了）
    - 紧急播报（安全车、开始下雨、燃油见底）：放宽到"只要没在重刹"就说话
    - 没数据（还在车库/菜单）：立刻说，否则永远播不出来
"""

import json
import threading
import time
import urllib.request

BRIDGE = "http://127.0.0.1:8765"
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# ---- 判定阈值（想调就调这一块）
BRAKE_MAX = 0.10        # 刹车踏板超过 10% 就算在刹车
STEER_AT_100 = 0.45     # 100kph 时允许的方向盘量
SPEED_MIN = 110         # 低于这个速度不认为是直道（出场圈、维修区除外）
STABLE_SEC = 0.35       # 条件要连续满足这么久，避免弯心瞬间的假直道

URGENT_BRAKE_MAX = 0.30  # 紧急播报：只要没在重刹就允许
URGENT_SPEED_MIN = 60
NORMAL_MAX_WAIT = 10.0   # 普通消息最多等 10 秒
URGENT_MAX_WAIT = 4.0
MAX_QUEUE = 6            # 队列上限，超了丢最老的普通消息

_POLL = 0.15             # 轮询间隔（秒）

OFFROAD = (4, 5, 6, 7, 8)


def read_state():
    try:
        with _OPENER.open(BRIDGE + "/state", timeout=2) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def _parts(st):
    """从 /state 里抽出判断要用的三个包"""
    sc = (st or {}).get("scope") or {}
    tel = (sc.get("6") or {}).get("carTelemetry") or {}
    lap = (sc.get("2") or {}).get("lapData") or {}
    sess = sc.get("1") or {}
    return tel, lap, sess


def judge(st, urgent=False):
    """返回 (能不能说, 原因)。st 是 /state 的完整结构。"""
    if not st:
        return True, "读不到桥，直接说"
    tel, lap, sess = _parts(st)
    if not tel or not lap or lap.get("currentLapNum") is None:
        return True, "还没上赛道，直接说"

    # 维修区 / 车库：慢但安全，可以说话（pitStatus 是中文枚举，数值口径是 pitStatusId）
    if lap.get("pitStatusId", {"在赛道": 0, "进站中": 1, "维修区": 2}.get(lap.get("pitStatus"))) in (1, 2):
        return True, "在维修区"

    brake = tel.get("brake") or 0.0
    steer = abs(tel.get("steer") or 0.0)
    speed = tel.get("speedKph") or 0
    surf = tel.get("surfaceType") or []

    if any(s in OFFROAD for s in surf):
        # 冲出赛道时最不该说话——你正忙着救车
        return False, "冲出了赛道"

    brake_cap = URGENT_BRAKE_MAX if urgent else BRAKE_MAX
    speed_floor = URGENT_SPEED_MIN if urgent else SPEED_MIN

    if brake > brake_cap:
        return False, "在刹车"
    if urgent:
        return (speed > speed_floor), ("速度太低" if speed <= speed_floor else "可以说话")
    # 方向盘的容忍度要随速度收窄：车速越高，同样的方向量意味着越急的弯。
    # 300kph 方向 0.2 就已经是 Copse 那种高速弯了，不该在那说话。
    steer_cap = STEER_AT_100 * 100.0 / max(speed, 100.0)
    if steer > steer_cap:
        return False, "在打方向（方向 %.2f > 上限 %.2f）" % (steer, steer_cap)
    if speed < speed_floor:
        return False, "速度太低（要出弯或排队）"
    return True, "直道"


def describe(st):
    """给日志用的一句话，看清现在卡在哪"""
    tel, lap, sess = _parts(st)
    if not tel:
        return "无遥测"
    return "%.0f kph｜刹车 %.0f%%｜方向 %+.2f" % (
        tel.get("speedKph") or 0,
        (tel.get("brake") or 0) * 100,
        tel.get("steer") or 0)


class Radio:
    """排队 + 等窗口 + 播报。

    say    —— 真正发声的函数（bridge 传 VOICE.say，listen 传自己的 TTS）
    on_log —— 想打日志就传 print
    get_state —— 默认从桥读；测试时可以塞一个假的
    """

    def __init__(self, say, on_log=None, get_state=None, enabled=True):
        self.say = say
        self.log = on_log or (lambda s: None)
        self.get_state = get_state or read_state
        self.enabled = enabled
        self._q = []                      # [(queued_at, text, urgent, advice)]
        self._cv = threading.Condition()
        self._running = False
        self._thread = None
        self._stable_since = None
        self._speaking = False
        self._preempt = False             # 紧急消息到了，让正在等的那条先退回去
        self.dropped_advice = 0           # 出队前因过期/前提失效被作废的条数

    # ---------------------------------------------------------- 对外
    def put(self, text, urgent=False, cut=False, advice=None):
        """cut=True：紧急到不等当前那句说完 —— 直接掐断，并清掉排队里的普通消息。

        只有"安全车 + 你快到进站口"这种才配用（见 bridge.py 的 pit_approach）。
        advice：可选的行动建议元数据（2026-12-29）：
          {"ttl": 秒, "check": 无参函数 -> (ok: bool, why: str)}
        出队和真正开口前各校验一次；过期或前提失效就丢掉、不念。
        普通闲聊不传 advice，行为与旧版一致。
        """
        if not text:
            return
        if not self.enabled:
            self.say(text)
            return
        if cut:
            try:
                import speech
                speech.request_cut()        # 跨进程：对面那套 TTS 也停
            except Exception:
                pass
            self.log("[电台] 掐断当前播报，让紧急消息先说")
        with self._cv:
            if cut:
                # 只保留没念完的紧急消息，普通消息全丢掉（它们已经过时了）
                dropped = len([x for x in self._q if not x[2]])
                self._q = [x for x in self._q if x[2]]
                if dropped:
                    self.log("[电台] 清掉 %d 条排队的普通消息" % dropped)
            if len(self._q) >= MAX_QUEUE:
                # 丢最老的普通消息，紧急的不丢
                for i, item in enumerate(self._q):
                    if not item[2]:
                        self.log("[电台] 队列满了，丢掉：%s" % item[1][:24])
                        del self._q[i]
                        break
            self.log("[电台] 收到%s：%s（队列 %d 条）"
                     % ("（紧急）" if urgent else "", text[:26], len(self._q) + 1))
            if urgent:
                # 紧急消息插队到最前面，否则会被前面那条普通消息堵住
                # （普通消息可能正卡在弯里等 10 秒，安全车等不起）
                self._q.insert(0, (time.time(), text, True, advice))
                self._preempt = True
            else:
                self._q.append((time.time(), text, urgent, advice))
            self._cv.notify()

    def purge_advice(self):
        """回退/换场时清掉还没播出的带门禁建议（普通闲聊不动）。返回清掉条数。"""
        with self._cv:
            n = len([x for x in self._q if x[3] is not None])
            if n:
                self._q = [x for x in self._q if x[3] is None]
            return n

    def _advice_ok(self, advice, queued_at):
        """检查一条带门禁的建议现在还能不能念。返回 (ok, why)。"""
        if not advice:
            return True, ""
        ttl = advice.get("ttl")
        if ttl is not None and time.time() - queued_at > ttl:
            return False, "超过 %.0f 秒有效期" % ttl
        fn = advice.get("check")
        if fn is None:
            return True, ""
        try:
            res = fn()
        except Exception as e:            # 校验本身出错 → 宁可不说
            return False, "校验出错：%s" % str(e)[:40]
        if isinstance(res, tuple):
            return bool(res[0]), (res[1] if len(res) > 1 else "")
        return bool(res), ""

    def start(self):
        if not self.enabled or self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def pending(self):
        with self._cv:
            return len(self._q)

    def wait_idle(self, timeout=25.0):
        """等队列说完（--ask 那种问一句就退出的模式必须用它，否则话说一半进程就没了）"""
        t0 = time.time()
        while time.time() - t0 < timeout:
            if not self._q and not self._speaking:
                return True
            time.sleep(0.1)
        return False

    # ---------------------------------------------------------- 内部
    def _worker(self):
        while True:
            item = None
            with self._cv:
                while not self._q:
                    self._cv.wait(timeout=1.0)
                item = self._q[0]

            queued_at, text, urgent, advice = item
            max_wait = URGENT_MAX_WAIT if urgent else NORMAL_MAX_WAIT
            spoken = False
            preempted = False
            dropped_reason = None
            # 2026-12-29：带门禁的建议，出队先校验一次（回退/过期/前提没了就别占位）
            ok_a, why_a = self._advice_ok(advice, queued_at)
            if not ok_a:
                dropped_reason = why_a
            while dropped_reason is None:
                # 有紧急消息插进来了，而手上这条是普通的 → 放回去，先让紧急的说
                if self._preempt and not urgent:
                    self._preempt = False
                    preempted = True
                    self.log("[电台] 让路给紧急消息：%s" % text[:24])
                    break

                # 等窗口期间也要看着点：过期/前提失效立刻作废，不等到 4/10 秒强制播
                good, why_a = self._advice_ok(advice, queued_at)
                if not good:
                    dropped_reason = why_a
                    break

                st = self.get_state()
                ok, why = judge(st, urgent)
                waited = time.time() - queued_at

                if ok:
                    # 普通消息还要求"连续稳定"，避免弯心误判
                    if urgent or self._stable_enough(st):
                        # 真正开口前再校验一次：排队这几秒里可能已经进站/回退/罚时变了
                        good, why_a = self._advice_ok(advice, queued_at)
                        if not good:
                            dropped_reason = why_a
                            break
                        self.log("[电台] %s → 说：%s" % (why, text[:30]))
                        spoken = True
                        break
                else:
                    self._stable_since = None

                if waited >= max_wait:
                    good, why_a = self._advice_ok(advice, queued_at)
                    if not good:
                        dropped_reason = why_a
                        break
                    self.log("[电台] 等了 %.0f 秒（%s），不等了，直接说" % (waited, why))
                    spoken = True
                    break
                time.sleep(_POLL)

            if preempted:
                continue                      # 不删也不说，回到队头重新取

            with self._cv:
                # 按"是不是同一个对象"删，不能按位置删：等待期间可能有紧急消息
                # 插队到前面，把这条挤到了后面
                for i, it in enumerate(self._q):
                    if it is item:
                        del self._q[i]
                        break
            if dropped_reason is not None:
                self.dropped_advice += 1
                self.log("[电台] 建议已失效（%s），丢弃：%s" % (dropped_reason, text[:26]))
                continue
            if spoken:
                self._speaking = True
                try:
                    self.say(text)
                except Exception as e:
                    self.log("[电台] 播报失败：%s" % str(e)[:80])
                finally:
                    self._speaking = False
                # 两句之间留缝。以前只有 0.4 秒，一轮循环里同时 fire 了 5 条
                # （位置＋刹车温度＋box＋天气＋雨停）就变成连珠炮，
                # 用户 2026-10-20 原话"吵吵死了"。普通消息之间至少隔 6 秒。
                time.sleep(1.5 if urgent else 6.0)

    def _stable_enough(self, st):
        """直道条件要连续满足 STABLE_SEC 才算数"""
        now = time.time()
        if self._stable_since is None:
            self._stable_since = now
            return False
        return (now - self._stable_since) >= STABLE_SEC


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    st = read_state()
    if not st:
        print("桥没响应（127.0.0.1:8765）")
        sys.exit(1)
    ok, why = judge(st)
    print("现在 %s" % describe(st))
    print("能说话: %s（%s）" % ("是" if ok else "否", why))
    print()
    print("=== 连续 3 秒观察 ===")
    for _ in range(15):
        st = read_state()
        ok, why = judge(st)
        print("  %-34s %s %s" % (describe(st), "✓" if ok else "✗", why))
        time.sleep(0.2)
