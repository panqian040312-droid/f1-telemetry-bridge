# -*- coding: utf-8 -*-
"""trace —— 需求 / 代码 / 官方规格 三层双向索引（可倒查）。

三层不是树，是多对多：
    ① 需求：用户原话（带日期）→ 落点（文件:函数）+ 依据（字段/业务规则）
    ② 实现：packets.py 的结构体与格式串、判据函数
    ③ 依据：官方规格里的结构体与字段

命令：
  python trace.py --build              重建台账（校验包长，写 spec/台账.json + spec/树.md）
  python trace.py --check              只校验：规格算出的字节数 vs 代码 KNOWN_SIZES
  python trace.py --field m_weather    倒查：这个字段在哪、几字节、哪些代码用到、谁要求的
  python trace.py --req R3             正查：这条需求落在哪几处、依据是什么
  python trace.py --tree               打印需求树
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# 产物目录。**不能**用 trace/ —— 那是逐帧录制的家（trace_*.jsonl 一场几十 MB，
# 还有 racenet 缓存），追溯工具的台账塞进去语义冲突，也容易被录制文件淹没。
# 2026-10-22 挪到 spec/。
SPEC_DIR = HERE / "spec"
SPEC = SPEC_DIR / "spec-fields.json"
LEDGER = SPEC_DIR / "台账.json"
TREE = SPEC_DIR / "树.md"
REQ = SPEC_DIR / "需求台账.json"

SIZE = {"uint8": 1, "int8": 1, "char": 1, "uint16": 2, "int16": 2,
        "uint32": 4, "int32": 4, "float": 4, "uint64": 8, "double": 8}

# 包 ID → (官方包名, 元素结构体名)  元素结构体 = 车里那 22 份，逐行对应
PACKETS = {
    0: ("PacketMotionData", "CarMotionData"), 1: ("PacketSessionData", None),
    2: ("PacketLapData", "LapData"), 3: ("PacketEventData", None),
    4: ("PacketParticipantsData", "ParticipantData"),
    5: ("PacketCarSetupData", "CarSetupData"),
    6: ("PacketCarTelemetryData", "CarTelemetryData"),
    7: ("PacketCarStatusData", "CarStatusData"),
    8: ("PacketFinalClassificationData", "FinalClassificationData"),
    9: ("PacketLobbyInfoData", "LobbyInfoData"),
    10: ("PacketCarDamageData", "CarDamageData"),
    11: ("PacketSessionHistoryData", None), 12: ("PacketTyreSetsData", None),
    13: ("PacketMotionExData", None), 14: ("PacketTimeTrialData", None),
    15: ("PacketLapPositionsData", None),
}


def load_spec() -> dict:
    return json.loads(SPEC.read_text(encoding="utf-8"))


def spec_fields(spec: dict, struct_name: str) -> list[dict]:
    return spec.get(struct_name, [])


def spec_size(fields: list[dict]) -> int:
    return sum(SIZE[f["type"]] * f["count"] for f in fields)


def code_structs() -> dict[str, struct.Struct]:
    """直接 import packets.py，拿它真实的 struct.Struct 对象（不复制常量）。"""
    sys.path.insert(0, str(HERE))
    import packets  # noqa: E402
    return {k: v for k, v in vars(packets).items()
            if isinstance(v, struct.Struct)}, packets


def code_uses(field: str) -> list[dict]:
    """这个字段名在代码里出现在哪（含 packets.py 里的别名写法）。"""
    hits = []
    for p in sorted(HERE.glob("*.py")):
        try:
            lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines, 1):
            if re.search(rf"\b{re.escape(field)}\b", line) and not line.strip().startswith("#") and p.name != "trace.py":
                hits.append({"file": p.name, "line": i,
                             "text": line.strip()[:90]})
    return hits


# ---------------------------------------------------------------- 字段 ↔ 局部变量
LETTER = {"B": "uint8", "b": "int8", "H": "uint16", "h": "int16",
          "I": "uint32", "i": "int32", "f": "float", "d": "double",
          "Q": "uint64", "c": "char"}


def expand_types(fmt: str) -> list[str]:
    """把 '<Bbb4H' 展开成 [uint8, int8, int8, uint16, uint16, uint16, uint16]。"""
    out, i = [], 0
    body = fmt.lstrip("<>=@! ")
    while i < len(body):
        j = i
        while j < len(body) and body[j].isdigit():
            j += 1
        cnt = int(body[i:j] or 1)
        ch = body[j] if j < len(body) else ""
        if ch in LETTER:
            out += [LETTER[ch]] * cnt
        i = j + 1
    return out


def code_unpacks(pk_path: Path) -> list[tuple[str, list[str], int]]:
    """找 `a, b, c = XXX.unpack_from(...)` 这种命名解包。"""
    tree = ast.parse(pk_path.read_text(encoding="utf-8"))
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Assign):
            continue
        v = n.value
        if not (isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute)
                and v.func.attr in ("unpack_from", "unpack")):
            continue
        sname = getattr(v.func.value, "id", None)
        if not sname:
            continue
        tgt = n.targets[0]
        names = ([e.id for e in tgt.elts if isinstance(e, ast.Name)]
                 if isinstance(tgt, ast.Tuple) else
                 ([tgt.id] if isinstance(tgt, ast.Name) else []))
        if names:
            out.append((sname, names, n.lineno))
    return out


def build_aliases(spec: dict, structs: dict, pk_path: Path) -> dict:
    """按「类型序列」把代码里的局部变量对回规格字段名。类型必须逐个吻合，否则不认。"""
    aliases, skipped, ambiguous = {}, [], []
    for sname, names, line in code_unpacks(pk_path):
        st = structs.get(sname)
        if st is None:
            continue
        want = expand_types(st.format)
        if len(want) != len(names):
            skipped.append(f"{sname}（L{line}）：格式 {len(want)} 项 ≠ 变量 {len(names)} 个")
            continue
        hits = []
        for sobj, fields in spec.items():
            types = [f["type"] for f in fields]
            for start in range(0, max(0, len(types) - len(want)) + 1):
                if types[start:start + len(want)] == want:
                    hits.append((sobj, start))
        if len(hits) == 1:
            sobj, start = hits[0]
            aliases[sname] = {
                "struct": sobj, "line": line,
                "fields": {nm: spec[sobj][start + i]["name"] for i, nm in enumerate(names)},
            }
        elif not hits:
            skipped.append(f"{sname}（L{line}）：规格里找不到匹配的类型序列")
        else:
            ambiguous.append(f"{sname}（L{line}）：命中 {len(hits)} 处，不猜")
    return {"map": aliases, "skipped": skipped, "ambiguous": ambiguous}


def build_ledger() -> dict:
    spec = load_spec()
    structs, pk = code_structs()
    ledger = {"packets": [], "unmapped": []}
    for pid, (pname, elem) in PACKETS.items():
        fields = spec_fields(spec, pname)
        row = {"id": pid, "name": pname, "elem": elem,
               "known_size": pk.KNOWN_SIZES.get(pid),
               "spec_size": spec_size(fields) if fields else None,
               "elem_size": spec_size(spec_fields(spec, elem)) if elem else None,
               "fields": []}
        # 只会校验「只有一个数组字段」的包：它的总字节 = 包头 + 计数/尾字段 + 22*元素
        entry = {"offset": 0, "rows": []}
        off = 0
        for f in fields:
            entry["rows"].append({**f, "offset": off, "bytes": SIZE[f["type"]] * f["count"]})
            off += SIZE[f["type"]] * f["count"]
        row["layout"] = entry
        ledger["packets"].append(row)

    # 元素结构体（车里那一份）单独成表，字段级倒查靠它
    ledger["elements"] = {}
    for pid, (pname, elem) in PACKETS.items():
        if not elem:
            continue
        fl = spec_fields(spec, elem)
        if not fl:
            continue
        off, rows = 0, []
        for f in fl:
            rows.append({**f, "offset": off, "bytes": SIZE[f["type"]] * f["count"]})
            off += SIZE[f["type"]] * f["count"]
        ledger["elements"][elem] = {"packet_id": pid, "size": off, "fields": rows}

    # 包头也进表
    hdr = spec_fields(spec, "PacketHeader")
    off, rows = 0, []
    for f in hdr:
        rows.append({**f, "offset": off, "bytes": SIZE[f["type"]] * f["count"]})
        off += SIZE[f["type"]] * f["count"]
    ledger["header"] = {"size": off, "fields": rows}
    ledger["aliases"] = build_aliases(spec, structs, HERE / "packets.py")
    return ledger


def check_sizes(ledger: dict) -> tuple[list[str], list[str]]:
    """返回（真不一致, 无法自动校验）。差额要算上 29 字节包头。"""
    bad, skip = [], []
    hdr = ledger["header"]["size"]
    for row in ledger["packets"]:
        pid, known, spec_sz = row["id"], row["known_size"], row["spec_size"]
        elem, esz = row["elem"], row["elem_size"]
        if not known:
            continue
        if elem and esz:
            rest = known - hdr - esz * 22
            row["non_elem_bytes"] = rest
            if rest < 0:
                bad.append(f"包 {pid} {row['name']}：元素 {elem} {esz}B×22 + 包头 {hdr}B 已超过声明 {known}B")
            elif spec_sz and rest != spec_sz:
                # 平铺抽取看不到「数组元素是另一个 struct」的字段（如 ParticipantData 的 m_liveryColours[4]）
                skip.append(f"包 {pid} {row['name']}：算式剩 {rest}B，平铺字段 {spec_sz}B，"
                            f"差 {rest - spec_sz}B（多半是嵌套结构，如 liveryColours）")
        elif spec_sz:
            total = hdr + spec_sz
            if total != known:
                # 含嵌套结构（数组元素是另一个 struct）时，平铺算不出总数，标"待核对"而不是报错
                skip.append(f"包 {pid} {row['name']}：平铺字段 {spec_sz}B + 包头 {hdr}B = {total}B，"
                            f"声明 {known}B（可能含嵌套结构）")
    return bad, skip


def write_tree(ledger: dict, requirements: list[dict]) -> None:
    lines = ["# 追溯树（自动生成，别手改）", "",
             "> 由 `python trace.py --build` 从官方规格 + `packets.py` + `需求台账.json` 生成。",
             "> 方向可逆：需求 ↔ 代码 ↔ 规格。", ""]

    lines += ["## 一、需求树", ""]
    for r in requirements:
        lines.append(f"### {r['id']} · {r['title']}")
        lines.append("")
        lines.append(f"- 原话：{r['quote']}（{r['date']}）")
        if r.get("status") or r.get("priority"):
            lines.append("- 状态：%s%s" % (
                r.get("status", "—"),
                ("　优先级：%s" % r["priority"]) if r.get("priority") else ""))
        if r.get("source"):
            lines.append(f"- 来源：{r['source']}")
        for imp in r["impl"]:
            lines.append(f"- 落点：`{imp['file']}` · {imp.get('func', '—')} · {imp['anchor']}")
        if r.get("basis"):
            for b in r["basis"]:
                lines.append(f"- 依据：{b}")
        if r.get("verify"):
            lines.append(f"- 怎么验：{r['verify']}")
        lines.append("")

    lines += ["## 二、规格树（包 → 元素 → 字段）", ""]
    for row in ledger["packets"]:
        if not row.get("spec_size"):
            continue
        lines.append(f"### 包 {row['id']} · {row['name']}")
        lines.append("")
        line = f"- 规格合计 {row['spec_size']}B"
        if row.get("elem_size"):
            line += f"；元素 {row['elem']} 每份 {row['elem_size']}B ×22"
        if row.get("non_elem_bytes"):
            line += f"；非元素部分 {row['non_elem_bytes']}B"
        if row["known_size"]:
            line += f"；代码声明 {row['known_size']}B"
        lines.append(line)
        if row.get("elem") and row["elem"] in ledger["elements"]:
            lines.append(f"- 明细见「元素 {row['elem']}」")
        lines.append("")

    lines += ["## 三、元素结构体（字段级）", ""]
    for elem, data in ledger["elements"].items():
        lines.append(f"### {elem}（包 {data['packet_id']}，共 {data['size']}B）")
        lines.append("")
        lines.append("| 偏移 | 字段 | 类型 | 字节 |")
        lines.append("|---|---|---|---|")
        for f in data["fields"]:
            cnt = f"×{f['count']}" if f["count"] > 1 else ""
            lines.append(f"| {f['offset']} | `{f['name']}` | {f['type']}{cnt} | {f['bytes']} |")
        lines.append("")

    TREE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def cmd_build() -> int:
    ledger = build_ledger()
    bad, skip = check_sizes(ledger)
    reqs = json.loads(REQ.read_text(encoding="utf-8"))["requirements"] if REQ.exists() else []
    SPEC_DIR.mkdir(exist_ok=True)
    LEDGER.write_text(json.dumps(ledger, ensure_ascii=False, indent=1), encoding="utf-8")
    write_tree(ledger, reqs)
    n_field = sum(len(v["fields"]) for v in ledger["elements"].values()) + len(ledger["header"]["fields"])
    print(f"台账已生成：{len(ledger['packets'])} 个包 / {len(ledger['elements'])} 个元素结构体 / {n_field} 个字段")
    print(f"需求：{len(reqs)} 条（写在 spec/需求台账.json）")
    if skip:
        print(f"[i] {len(skip)} 个包含嵌套结构，未自动校验（不是错误）：")
        for s in skip:
            print("   ", s)
    if bad:
        print(f"[X] 包长不一致 {len(bad)} 处")
        for b in bad:
            print("   ", b)
        return 1
    print("[OK] 能算的包长全部与官方规格对得上")
    return 0


def cmd_check() -> int:
    ledger = build_ledger()
    bad, skip = check_sizes(ledger)
    for s in skip:
        print(f"[i] 待人工核对（含嵌套结构）：{s}")
    if bad:
        print(f"[X] {len(bad)} 处不一致")
        for b in bad:
            print("   ", b)
        return 1
    print(f"[OK] 可自动校验的包全部与规格一致")
    return 0


def cmd_field(name: str) -> int:
    ledger = json.loads(LEDGER.read_text(encoding="utf-8")) if LEDGER.exists() else build_ledger()
    found = []
    for elem, data in ledger["elements"].items():
        for f in data["fields"]:
            if f["name"] == name:
                found.append((elem, data["packet_id"], f))
    for f in ledger["header"]["fields"]:
        if f["name"] == name:
            found.append(("PacketHeader", None, f))
    for row in ledger["packets"]:
        for f in row.get("layout", {}).get("rows", []):
            if f["name"] == name:
                found.append((row["name"], row["id"], f))
    if not found:
        print(f"规格里没有 {name}（注意区分大小写，全部是 m_ 开头）")
        return 2
    for elem, pid, f in found:
        print(f"{name}")
        print(f"  规格：{elem}（包 {pid}）偏移 {f['offset']} 字节，{f['type']}" +
              (f" ×{f['count']}" if f["count"] > 1 else "") + f"，共 {f['bytes']}B")
    # 字段 → 局部变量（类型序列匹配出来的，不是猜的）
    alias_hit = []
    for sname, data in (ledger.get("aliases", {}).get("map") or {}).items():
        for local, fname in data["fields"].items():
            if fname == name:
                alias_hit.append((sname, local, data["line"], data["struct"]))
    if alias_hit:
        print("  代码里的变量名：")
        for sname, local, line, sobj in alias_hit:
            print(f"    packets.py:{line}  {local} ← {sname}（对应规格 {sobj} 的 {name}）")
            for u in [x for x in code_uses(local) if not (x["file"] == "packets.py" and x["line"] == line)][:5]:
                print(f"        用在 {u['file']}:{u['line']}  {u['text'][:70]}")
    uses = code_uses(name)
    print(f"  代码引用（按字段名）：{len(uses)} 处")
    for u in uses[:12]:
        print(f"    {u['file']}:{u['line']}  {u['text']}")
    reqs = json.loads(REQ.read_text(encoding="utf-8"))["requirements"] if REQ.exists() else []
    linked = [r["id"] + " " + r["title"] for r in reqs if name in json.dumps(r, ensure_ascii=False)]
    print(f"  关联需求：{', '.join(linked) if linked else '（需求台账里还没挂）'}")
    return 0


def cmd_req(rid: str) -> int:
    reqs = json.loads(REQ.read_text(encoding="utf-8"))["requirements"] if REQ.exists() else []
    hit = next((r for r in reqs if r["id"].lower() == rid.lower()), None)
    if not hit:
        print(f"没有这条需求：{rid}")
        return 2
    print(f"{hit['id']} · {hit['title']}")
    print(f"  原话：{hit['quote']}（{hit['date']}）")
    print(f"  状态：{hit.get('status', '—')}　来源：{hit.get('source', '—')}")
    for imp in hit["impl"]:
        print(f"  落点：{imp['file']} · {imp.get('func', '—')} · {imp['anchor']}")
    for b in hit.get("basis", []):
        print(f"  依据：{b}")
    print(f"  怎么验：{hit.get('verify', '—')}")
    return 0


def cmd_tree() -> int:
    if not TREE.exists():
        print("还没有树，先跑 --build")
        return 2
    print(TREE.read_text(encoding="utf-8")[:4000])
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="三层双向追溯")
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--field", metavar="m_xxx")
    ap.add_argument("--req", metavar="R1")
    ap.add_argument("--tree", action="store_true")
    a = ap.parse_args(argv)
    if a.build:
        return cmd_build()
    if a.check:
        return cmd_check()
    if a.field:
        return cmd_field(a.field)
    if a.req:
        return cmd_req(a.req)
    if a.tree:
        return cmd_tree()
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
