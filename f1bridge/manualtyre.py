# -*- coding: utf-8 -*-
"""对手轮胎手动录入（你能看到，就由你报，我们记）。

为什么需要
----------
F1 25 不给非玩家车的配方（`m_actualTyreCompound=0`，`SessionHistory` 的胎段也是 0），
但游戏 UI 上你自己能看到"某某用红/黄/白"。所以最小成本的办法是：
**你说一句，我记下来，策略和 AI 都用你报的这份**，比排除法推算准得多。

格式（跑在 run/rivals_manual.json，跨进程用）
    {"uid": 123..., "entries": [
        {"car": "诺里斯", "compound": "白", "lap": 9, "at": 1796970000.0}
    ]}

过期规则
    手动记录在第 N 圈记的，到第 N+6 圈就作废 —— 这期间他多半已经换胎了。
    不用手动记录去覆盖"明显换过胎"的情况：那反而会骗自己。

口令（语音，见 listen.py）
    「诺里斯 白胎」            → 记成当前圈
    「记一下 诺里斯 黄胎 第12圈」→ 指定圈号
    「诺里斯换了白胎」
"""
import json
import os
import re
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "run", "rivals_manual.json")
STALE_AFTER_LAPS = 6            # 报了之后 6 圈内有效

COLOR = {
    "红": "软", "红色": "软", "软": "软", "软胎": "软", "soft": "软",
    "黄": "黄", "黄色": "黄", "中": "黄", "中性": "黄", "中性胎": "黄", "medium": "黄",
    "白": "白", "白色": "白", "硬": "白", "硬胎": "白", "hard": "白",
    "半雨": "半雨", "雨胎": "全雨", "全雨": "全雨",
}
TRIGGER = ("记一下", "记录", "登记", "记下", "帮我记", "报一下", "换了", "用的是", "上的")


def _read():
    try:
        with open(PATH, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("entries"), list):
            return d
    except Exception:
        pass
    return {"uid": None, "entries": []}


def _write(d):
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, PATH)


def add(name, compound, lap, uid=None):
    """记一条。同名同场覆盖。返回写入的条目。"""
    d = _read()
    if uid is not None and d.get("uid") != uid:
        d = {"uid": uid, "entries": []}      # 换场清空，别把上一场的情报带过来
    e = {"car": name, "compound": compound, "lap": int(lap or 0), "at": time.time()}
    d["entries"] = [x for x in d["entries"] if x.get("car") != name]
    d["entries"].append(e)
    _write(d)
    return e


def load(uid=None):
    """取本场的手动记录：{车名: 条目}。"""
    d = _read()
    if uid is not None and d.get("uid") not in (None, uid):
        return {}
    return {x.get("car"): x for x in d.get("entries") or [] if x.get("car")}


def lookup(name, lap, uid=None, max_age=STALE_AFTER_LAPS):
    """按当前圈取某车的手动配方。太旧就返回 None（默认 6 圈）。"""
    e = load(uid).get(name)
    if not e:
        return None
    age = int(lap or 0) - int(e.get("lap") or 0)
    if age < 0 or age > max_age:
        return None
    return dict(e, ageLaps=age)


def parse(text, names):
    """从一句中文里抠出 (车名, 配方, 圈号)。

    返回 None 表示"这不是一条轮胎登记"。names 是当前场次的车手名列表，
    用来把"诺里斯"对上；对不上返回 None（不乱记）。
    """
    if not text:
        return None
    s = (text or "").strip()
    if not any(k in s for k in COLOR):
        return None
    # 车名：取最长匹配，避免"汉密尔顿"被"密尔顿"抢先
    hit = None
    for n in sorted(names or [], key=len, reverse=True):
        if n and n in s:
            hit = n
            break
    if not hit:
        return None
    comp = None
    for k in sorted(COLOR, key=len, reverse=True):
        if k in s:
            comp = COLOR[k]
            break
    if not comp:
        return None
    lap = None
    m = re.search(r"第\s*(\d{1,3})\s*圈", s)
    if m:
        lap = int(m.group(1))
    return hit, comp, lap


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        names = ["诺里斯", "维斯塔潘", "汉密尔顿", "皮亚斯特里"]
        cases = [
            ("诺里斯 白胎", ("诺里斯", "白", None)),
            ("记一下 维斯塔潘 黄胎 第12圈", ("维斯塔潘", "黄", 12)),
            ("汉密尔顿换了白胎", ("汉密尔顿", "白", None)),
            ("皮亚斯特里用的是红色软胎", ("皮亚斯特里", "软", None)),
        ]
        bad = 0
        for text, want in cases:
            got = parse(text, names)
            ok = got == want
            print("  %s %-24s → %s" % ("✓" if ok else "✗", text, got))
            bad += 0 if ok else 1
        print("  %s 无关的话不误记" % ("✓" if parse("还剩几圈", names) is None else "✗"))
        print("\n结果：%d 通过，%d 失败" % (len(cases) + 1 - bad, bad))
        raise SystemExit(0 if bad == 0 else 1)
    print(__doc__)
