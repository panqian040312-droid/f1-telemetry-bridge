# -*- coding: utf-8 -*-
"""轮胎配方与颜色的标签层（纯函数，无 IO、无第三方依赖）。

为什么要有这个模块
------------------
以前 `packets.TYRE_COMPOUND` 把 C 号直接翻译成"硬 C3"，`stint_fit.COMPOUND_CN`
更把它写成 `{18: "硬C3"}` —— 于是 C3 在任何赛道都显示成白胎。实际不是这样：
C 号是**配方**（本周给哪几套化合物），颜色是游戏按这套胎在本周末的**相对软硬**
重新分配的 visual。同一个 C3：

| 场次 | actual | visual | 显示 |
|---|---|---|---|
| 巴西 2026-10-25（raw_20261025_151531_00.bin） | 18 (C3) | 17 (中) | **黄胎** |
| 拉斯维加斯 2026-12-11（raw_20261211_134449_08412_00.bin） | 18 (C3) | 18 (硬) | **白胎** |

（两行都是 raw 实测统计出来的，见 tests/test_tyre_labels.py 的原始分布输出。）

所以这里把两件事**彻底解耦**：
  · `actual_name()` 只看 C 号 → 物理配方。拟合分组、退化表只许用这个。
  · `visual_color()` 只看 visual id → 给人看的颜色。
本模块内**不存在任何"C 号 → 颜色"的表**，也就不可能写出 `C3 = 白` 这种映射。

数值口径（官方规格 F1-25-udp-spec.txt，见 packets.py 的字段注释）：
  actual: 16=C5 17=C4 18=C3 19=C2 20=C1 21=C0 22=C6 7=inter 8=wet
  visual: 16=soft 17=medium 18=hard 7=inter 8=wet

未知一律 None（不是 0、不是 "未知硬胎"）。

自检：
    python tyre_labels.py
"""

# ---------------------------------------------------------------- 常量表
# actual（物理配方）。键集合与下面的 VISUAL_COLOR 故意不完全一样：
# 19/20/21/22 这些 C 号没有独立的 visual 颜色（它们在本周末必然被映射到 16/17/18）。
ACTUAL_NAME = {
    16: "C5", 17: "C4", 18: "C3", 19: "C2", 20: "C1", 21: "C0", 22: "C6",
    7: "半雨胎", 8: "全雨胎",
}

# visual（只用于颜色/展示）。16=soft=红 17=medium=黄 18=hard=白 7=inter=绿 8=wet=蓝
VISUAL_COLOR = {
    16: "红", 17: "黄", 18: "白", 7: "绿", 8: "蓝",
}

# 颜色名 → visual id（只用于把**历史库里的视觉名**还原成 id，例如库里存 "软"）。
# 注意方向：这是 名字→id，不是 id→颜色，不会产生"按 C 号推颜色"的可能。
COLOR_OF_NAME = {"软": 16, "红": 16, "中": 17, "黄": 17,
                 "硬": 18, "白": 18, "半雨": 7, "绿": 7, "全雨": 8, "蓝": 8}

# 配方名 → actual id（历史库/播报里的文字写法还原）
NAME_TO_ACTUAL = {v: k for k, v in ACTUAL_NAME.items()}
NAME_TO_ACTUAL.update({"inter": 7, "wet": 8, "半雨": 7, "全雨": 8})


# ---------------------------------------------------------------- 工具
def as_int_id(v):
    """把 id 规整成 int；拿不到就 None。接受 int / 数字字符串（库里是 TEXT）。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v) if v == int(v) else None
    if isinstance(v, str):
        s = v.strip()
        if s.lstrip("-").isdigit():
            return int(s)
    return None


def actual_name(cid):
    """actual 配方 id → 名字。16->"C5" … 22->"C6", 7->"半雨胎", 8->"全雨胎", 其它/None->None。"""
    return ACTUAL_NAME.get(as_int_id(cid))


def visual_color(vid):
    """visual id → 颜色。16->"红", 17->"黄", 18->"白", 7->"绿", 8->"蓝", 其它/None->None。

    ⚠️ 入参是 **visual** id。传 C 号进来不是"错 1"，而是语义完全不同的另一件事：
    visual_color(18) 永远是白 —— 因为 18 在 visual 里就是 hard；
    巴西那场 C3 之所以是黄胎，是因为它的 visual 是 17。颜色永远读 visual。
    """
    return VISUAL_COLOR.get(as_int_id(vid))


def tyre_label(actual, visual):
    """配方 + 视觉 → 展示用的标签字典。

    返回 {"compoundId", "compoundName", "visualId", "color", "short"}，
    任何一项拿不到都是 None（`short` 尽量给一个，实在没有就 None）。
    """
    a = as_int_id(actual)
    v = as_int_id(visual)
    name = ACTUAL_NAME.get(a)
    color = VISUAL_COLOR.get(v)
    if color and name:
        short = "%s胎(%s)" % (color, name)
    elif color:
        short = "%s胎" % color
    elif name:
        short = name
    else:
        short = None
    return {"compoundId": a, "compoundName": name,
            "visualId": v, "color": color, "short": short}


def actual_id_of(value):
    """把各种写法的**物理配方**还原成 C 号 id；还原不出来 None。

    接受: 18 / "18" / "C3" / "半雨胎" / "inter" …
    不接受: "软"/"中"/"硬" —— 那是视觉名，**推不出 C 号**，返回 None。
    """
    n = as_int_id(value)
    if n is not None:
        return n if n in ACTUAL_NAME else None
    if isinstance(value, str):
        s = value.strip()
        if s in NAME_TO_ACTUAL:
            return NAME_TO_ACTUAL[s]
        if s.upper() in NAME_TO_ACTUAL:
            return NAME_TO_ACTUAL[s.upper()]
    return None


def visual_id_of(value):
    """把各种写法的**视觉**还原成 visual id；还原不出来 None。

    接受: 17 / "17" / "中" / "黄" / "软" / "硬"…
    注意 "C3" 这类写法**不给** visual —— 库里的 "C3" 只知道配方，颜色是那天的，
    那天的信息没存下来，所以只能 None。
    """
    n = as_int_id(value)
    if n is not None:
        return n if n in VISUAL_COLOR else None
    if isinstance(value, str):
        s = value.strip()
        if s in COLOR_OF_NAME:
            return COLOR_OF_NAME[s]
    return None


# ---------------------------------------------------------------- 自检
def _selftest():
    ok = bad = 0

    def check(name, cond, detail=""):
        nonlocal ok, bad
        if cond:
            ok += 1
            print("  ✓ %s" % name)
        else:
            bad += 1
            print("  ✗ %s  %s" % (name, detail))

    # 1) 规格给的 actual 编号
    for cid, nm in ((16, "C5"), (17, "C4"), (18, "C3"), (19, "C2"), (20, "C1"),
                    (21, "C0"), (22, "C6"), (7, "半雨胎"), (8, "全雨胎")):
        check("actual %s -> %s" % (cid, nm), actual_name(cid) == nm,
              repr(actual_name(cid)))
    for junk in (None, 0, 1, 9, 10, 15, 23, "C3", "", "x"):
        check("actual %r -> None" % (junk,), actual_name(junk) is None,
              repr(actual_name(junk)))

    # 2) visual 颜色
    for vid, col in ((16, "红"), (17, "黄"), (18, "白"), (7, "绿"), (8, "蓝")):
        check("visual %s -> %s" % (vid, col), visual_color(vid) == col,
              repr(visual_color(vid)))
    for junk in (None, 0, 19, 20, 21, 22, "黄"):
        check("visual %r -> None" % (junk,), visual_color(junk) is None,
              repr(visual_color(junk)))

    # 3) 同一 C 号两种颜色 —— 这是本模块存在的唯一理由
    br = tyre_label(18, 17)          # 巴西：C3 + visual=中
    lv = tyre_label(18, 18)          # 拉斯维加斯：C3 + visual=硬
    check("巴西 (18,17) -> 黄胎(C3)", br["short"] == "黄胎(C3)", repr(br))
    check("维加斯 (18,18) -> 白胎(C3)", lv["short"] == "白胎(C3)", repr(lv))
    check("同 C 号、颜色不同", br["color"] != lv["color"],
          "%s vs %s" % (br["color"], lv["color"]))
    check("同 C 号、配方相同", br["compoundName"] == lv["compoundName"] == "C3")

    # 4) 只有配方、没有颜色
    nv = tyre_label(18, None)
    check("(18,None) 只有配方没有颜色",
          nv["compoundName"] == "C3" and nv["color"] is None
          and nv["short"] == "C3", repr(nv))
    check("(None,17) 只有颜色没有配方",
          tyre_label(None, 17)["short"] == "黄胎", repr(tyre_label(None, 17)))
    check("(None,None) 全 None",
          tyre_label(None, None)["short"] is None, repr(tyre_label(None, None)))

    # 5) 反推：视觉名推不出 C 号（关键红线）
    check("actual_id_of('软') 为 None（视觉名不许推 C 号）",
          actual_id_of("软") is None, repr(actual_id_of("软")))
    check("actual_id_of('C3') == 18", actual_id_of("C3") == 18, repr(actual_id_of("C3")))
    check("actual_id_of('18') == 18（库里是 TEXT）",
          actual_id_of("18") == 18, repr(actual_id_of("18")))
    check("visual_id_of('硬') == 18", visual_id_of("硬") == 18, repr(visual_id_of("硬")))
    check("visual_id_of('C3') 为 None（配方不知道那天什么颜色）",
          visual_id_of("C3") is None, repr(visual_id_of("C3")))

    # 6) 结构上不许存在 C 号→颜色 的表：VISUAL_COLOR 只含 visual 的 5 个键
    check("VISUAL_COLOR 键集合 == {16,17,18,7,8}",
          set(VISUAL_COLOR) == {16, 17, 18, 7, 8}, repr(sorted(VISUAL_COLOR)))
    check("ACTUAL_NAME 里没有颜色字",
          not any("红" in v or "黄" in v or "白" in v for v in ACTUAL_NAME.values()),
          repr(list(ACTUAL_NAME.values())))

    print("\n结果：%d 通过，%d 失败" % (ok, bad))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(_selftest())
