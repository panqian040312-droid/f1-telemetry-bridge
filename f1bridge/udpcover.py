# -*- coding: utf-8 -*-
"""UDP 字段覆盖率报告：官方规格里有什么、我们解了什么、解了的东西有没有人用。

为什么要自动生成：
    "还有哪些字段没解"这种清单，手写必过期。改一次 packets.py，
    手写的表和代码就对不上了，而它恰恰是判断"还能挖什么"的唯一依据。

怎么对上的（不完美，报告里会标）：
    规格里字段是 m_speed 这种，我们输出的是 speedKph 这种，名字不一样。
    所以按"词根重叠"匹配：m_tyresSurfaceTemperature ↔ tyresSurfaceTempC
    共享 tyres / surface / temp 三个词根 → 算已解。
    会误判，所以表里同时列出"规格字段原名"，你可以自己扫一眼否定。

用法：
    python udpcover.py              生成 udp-coverage.md
    python udpcover.py --print      直接打屏，不写文件
"""
import ast
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = os.path.join(HERE, "references", "规格纯文本-可搜索.txt")
OUT = os.path.join(HERE, "udp-coverage.md")

# pid -> (显示名, 用来在规格里认出这个 struct 的独有字段)
# 规格文本有折行，"struct 名字"不可靠，所以用字段特征认。
PACKETS = [
    (0,  "Motion",                ["m_worldPositionX", "m_worldVelocityX"]),
    (1,  "Session",               ["m_weather", "m_trackTemperature"]),
    (2,  "Lap Data",              ["m_lastLapTimeInMS"]),
    (3,  "Event",                 ["m_eventStringCode"]),
    (4,  "Participants",          ["m_raceNumber", "m_driverId"]),
    (5,  "Car Setups",            ["m_frontWing", "m_rearWing"]),
    (6,  "Car Telemetry",         ["m_throttle", "m_steer"]),
    (7,  "Car Status",            ["m_fuelMix", "m_ersStoreEnergy"]),
    (8,  "Final Classification",  ["m_numLaps", "m_gridPosition"]),
    (9,  "Lobby Info",            ["m_numPlayers"]),
    (10, "Car Damage",            ["m_tyresWear", "m_frontLeftWingDamage"]),
    # Session History 用 m_bestSector1LapNum 认（该 struct 独有）。
    # ⚠️ 别用 m_numTyreStints —— FinalClassificationData 也有同名字段，
    #    pick_struct 会挑中包 8，把 position/points 算成"Session History 没解"（12-26 复核发现）。
    (11, "Session History",       ["m_bestSector1LapNum"]),
    (12, "Tyre Sets",             ["m_fitted"]),
    (13, "Motion Ex",             ["m_suspensionPosition", "m_wheelSlipRatio"]),
    (14, "Time Trial",            ["m_team", "m_carSetups"]),
    (15, "Lap Positions",         ["m_lapStart"]),
]

# pid -> packets.py 里负责解析它的函数
PARSERS = {
    0: ["parse_motion"], 1: ["parse_session"], 2: ["parse_lap_data", "parse_grid_lap"],
    3: ["parse_event"], 4: ["parse_participants"], 5: ["parse_car_setups"],
    6: ["parse_car_telemetry"], 7: ["parse_car_status", "parse_grid_status"],
    8: ["parse_final_classification"], 9: [], 10: ["parse_car_damage", "parse_grid_damage"],
    11: ["parse_session_history"], 12: ["parse_tyre_sets"], 13: ["parse_motion_ex"],
    14: [], 15: ["parse_lap_positions"],
}

# 拆词时丢掉这些没有区分度的
STOP = {"m", "car", "cars", "data", "ms", "c", "pct", "percent", "in", "for",
        "idx", "the", "of", "packet", "header"}
ABBR = {"temp": "temperature", "kph": "speed", "rpm": "revolutions",
        "pos": "position", "num": "number", "max": "maximum", "min": "minimum"}

# 规格文本是从 PDF 抽的，长名字会被折成好几行：
#     float         m_worldPos
#     ition
#     X;           // World space X position
# 所以 struct 名和字段名都允许跨行，拼起来再去空白。按这个写正则才不会漏字段。
STRUCT_RE = re.compile(r"^struct\s+([\w\s]+?)\s*\n\s*\{", re.M)
FIELD_RE = re.compile(
    r"(uint8|int8|uint16|int16|uint32|int32|float)\s+"
    r"(m_[\w\s]*?)\s*(\[\d+\])?\s*;"
    r"(?:[^\n]*?//\s*([^\n]*))?", re.S)


def words(name):
    """把 m_tyresSurfaceTemperature / tyresSurfaceTempC 都拆成词根集合。"""
    s = re.sub(r"^m_", "", name)
    parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", s)
    out = set()
    for p in parts:
        p = p.lower()
        if p in STOP or len(p) < 3:
            continue
        out.add(ABBR.get(p, p))
    return out


def load_spec(path):
    """{struct 名: [(字段名, 注释)]}。名字可能是折行的残片，但字段一定完整。"""
    text = open(path, encoding="utf-8", errors="ignore").read()
    marks = [(m.start(), m.group(1)) for m in STRUCT_RE.finditer(text)]
    marks.append((len(text), ""))
    structs = {}
    for i in range(len(marks) - 1):
        start, name = marks[i]
        body = text[start:marks[i + 1][0]]
        fields = [("".join(m.group(2).split()), (m.group(4) or "").strip())
                  for m in FIELD_RE.finditer(body)]
        if fields:
            structs[name] = fields
    return structs


def pick_struct(structs, feats):
    """按独有字段认出是哪个 struct。"""
    best, score = None, 0
    for name, fields in structs.items():
        names = {f for f, _ in fields}
        hit = sum(1 for x in feats if x in names)
        if hit > score:
            best, score = name, hit
    # 阈值放宽到"命中一个就算"：规格折行会让字段名跟你以为的不一样，
    # 要求命中一半会把整个包判成"一个字段都没解"。
    return best if score >= 1 else None


def code_keys(tree):
    """packets.py 每个 parse 函数会吐出来的 key。

    两种写法都要算（2026-12-26 修）：dict 字面量 `{"a": 1}`，以及
    下标赋值 `out["a"] = 1` —— 以前只扫前者，`out["forecastAccuracy"]`、
    循环填出来的车损键都被误报成"还没解"。
    """
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            keys = set()
            for n in ast.walk(node):
                if isinstance(n, ast.Dict):
                    for k in n.keys:
                        if isinstance(k, ast.Constant) and isinstance(k.value, str):
                            keys.add(k.value)
                elif isinstance(n, (ast.Assign, ast.AnnAssign)):
                    targets = n.targets if isinstance(n, ast.Assign) else [n.target]
                    for t in targets:
                        if (isinstance(t, ast.Subscript)
                                and isinstance(t.slice, ast.Constant)
                                and isinstance(t.slice.value, str)):
                            keys.add(t.slice.value)
            if keys:
                out[node.name] = keys
    return out


def users(key, sources):
    """这个 key 除了 packets.py，还被哪些文件用过。"""
    pat = re.compile(r'["\']%s["\']' % re.escape(key))
    hit = []
    for name, text in sources.items():
        if name == "packets.py":
            continue
        if pat.search(text):
            hit.append(name)
    return hit


def render(report):
    lines = ["# UDP 字段覆盖率（自动生成，别手改）", "",
             "由 `python udpcover.py` 从官方规格 + 源码 AST 生成。"
             "改动 `packets.py` 或换规格后重跑一次。", "",
             "词根匹配不完美，判定存疑时看「规格字段」那一列自己复核。", "",
             "| 包 | ID | 规格字段 | 已解 | 覆盖率 | 没人用的已解字段 |",
             "|---|---|---|---|---|---|"]
    for pid, name, total, solved, unused in report["rows"]:
        pct = ("%.0f%%" % (100.0 * solved / total)) if total else "-"
        lines.append("| %s | %d | %d | %d | %s | %s |"
                     % (name, pid, total, solved, pct,
                        ("、".join(unused) if unused else "-")))
    lines += ["", "## 每个包还没解的字段", ""]
    for pid, name, missing in report["missing"]:
        if not missing:
            lines.append("### %d · %s —— 全部解出" % (pid, name))
            continue
        lines.append("### %d · %s —— 还有 %d 个" % (pid, name, len(missing)))
        for field, comment in missing:
            lines.append("- `%s`%s" % (field, ("  —— " + comment) if comment else ""))
        lines.append("")
    lines += ["", "## 完全没接的包", ""]
    if report["none"]:
        for pid, name in report["none"]:
            lines.append("- **%d · %s**（`packets.py` 里没有对应解析）" % (pid, name))
    else:
        lines.append("- 无")
    return "\n".join(lines) + "\n"


def main():
    if not os.path.exists(SPEC):
        print("找不到规格文本：%s" % SPEC)
        return 1
    structs = load_spec(SPEC)
    tree = ast.parse(open(os.path.join(HERE, "packets.py"), encoding="utf-8").read())
    by_func = code_keys(tree)
    sources = {f: open(os.path.join(HERE, f), encoding="utf-8").read()
               for f in os.listdir(HERE) if f.endswith(".py")}

    rows, missing_all, none_pid = [], [], []
    for pid, name, feats in PACKETS:
        funcs = PARSERS.get(pid) or []
        keys = set()
        for f in funcs:
            keys |= by_func.get(f, set())
        if not keys:
            none_pid.append((pid, name))
            continue
        sn = pick_struct(structs, feats)
        if sn is None:
            rows.append((pid, name, 0, 0, []))
            missing_all.append((pid, name, []))
            continue
        fields = structs[sn]
        solved, missing, unused = 0, [], []
        for fname, comment in fields:
            fw = words(fname)
            if fw:
                hit = next((k for k in keys if fw & words(k)), None)
            else:
                # 拆不出词根（m_carIdx 全是停用词）：退回整名比对，别直接判没解
                raw = re.sub(r"^m_", "", fname).lower()
                hit = next((k for k in keys if k.lower() == raw), None)
            if hit:
                solved += 1
                if not users(hit, sources) and hit not in unused:
                    unused.append(hit)
            else:
                missing.append((fname, comment[:70]))
        rows.append((pid, name, len(fields), solved, unused))
        missing_all.append((pid, name, missing))

    rep = {"rows": rows, "missing": missing_all, "none": none_pid}
    text = render(rep)
    if "--print" in sys.argv:
        print(text)
    else:
        open(OUT, "w", encoding="utf-8").write(text)
        print("已生成 %s" % OUT)
    total = sum(r[2] for r in rows)
    got = sum(r[3] for r in rows)
    print("规格字段合计 %d，已解 %d（%.0f%%），完全没接的包 %d 个"
          % (total, got, 100.0 * got / total if total else 0, len(none_pid)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
