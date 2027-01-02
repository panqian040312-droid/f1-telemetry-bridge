# -*- coding: utf-8 -*-
"""codemap —— 自动维护的代码地图（人不用写，AI 每次改完跑一条命令）。

它替代手写「文件清单 / 数据流 / 接口」这类能从代码里读出来的部分；
手写的 索引.md 只留「为什么这么改、连带要动哪几处」这种人脑知识。

命令：
  python codemap.py --build              扫描并生成 code-map.json / code-map.md
  python codemap.py --impact coach       查影响面：谁用了它、改了要连带看哪里
  python codemap.py --record "说明"      把本次改动写进 变更记录.md，并更新快照
  python codemap.py --check              体检：语法、循环依赖、没人用的文件、快照是否落后
  python codemap.py --inventory          生成 脚本索引.md：按用途分组的人眼索引
  python codemap.py --selftest           自检（不碰真实项目）

只读代码，不改任何 .py。唯一会写的文件：code-map.json / code-map.md /
脚本索引.md / 变更记录.md / codemap.snapshot.json。
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from datetime import datetime
from pathlib import Path

EXCLUDE_DIRS = {".venv", "venv", "__pycache__", ".git", "backup", "logs",
                "models", "map", "trace", ".workbuddy", "node_modules"}
CODE_EXT = (".json", ".txt", ".db", ".flag", ".pid", ".lock", ".wav", ".log", ".md", ".cmd")
SQL_RE = re.compile(r"\b(?:CREATE\s+TABLE(?:\s+IF\s+NOT\s+EXISTS)?|INSERT\s+INTO|UPDATE|FROM)\s+([A-Za-z_]\w*)", re.I)
# 路由只认「全小写的路径段」，把 /c、/FI 这类误判挡掉
ROUTE_RE = re.compile(r"^/[a-z][a-z0-9_\-/%.]*$")
INDEX_MD = "脚本索引.md"
MAP_JSON = "code-map.json"
MAP_MD = "code-map.md"
SNAPSHOT = "codemap.snapshot.json"
CHANGELOG = "变更记录.md"


# 脚本索引的分组。**只在这里维护分组**，表格内容全部由源码读出来。
# 新文件不加进来就会掉到「未分类」——那是有意的：漏一个立刻看得见。
CATEGORIES: list[tuple[str, list[str]]] = [
    ("一、常驻进程（比赛时在跑）", [
        "bridge.py", "listen.py", "voice.py", "sup.py", "panel.py", "tray.py",
        "healthcheck.py", "speech.py", "duck.py", "radio.py", "tts_edge.py", "ttslock.py",
        "mode.py", "wheel.py", "ai_direct.py", "mcp_tools.py", "asr_cloud.py",
    ]),
    ("二、解析与领域（被常驻进程 import）", [
        "packets.py", "analysis.py", "lapctx.py", "rivals.py", "manualtyre.py",
        "coach.py", "context.py",
        "garage.py", "driving.py", "ers.py", "calc.py", "atomicio.py",
    ]),
    ("三、赛后分析 / 复盘工具（人工跑）", [
        "session_view.py", "telemetry_view.py", "practice.py", "quali.py",
        "corners.py", "drive.py", "incident.py", "pitentry.py", "racingline.py",
        "brakemap.py", "ers_map.py", "ers_advice.py", "ers_plan.py", "trackmap.py", "broadcast_audit.py", "udpcover.py", "trace.py",
        "replay.py", "replaycap.py", "fitpage.py", "stint_fit.py", "race_report.py",
        "weekend_prep.py",
    ]),
    ("四、赛道图 / 卫星配准（拉斯维加斯那套）", [
        "lv_gates.py", "lv_clean.py", "lv_shape.py", "lv_sat.py", "lv_lap_html.py",
        "autofit.py", "autofit2.py", "prefetch_tracks.py",
    ]),
    ("五、数据源与存档", [
        "racenet.py", "racenet_all.py", "rawdump.py", "rawread.py", "rawprune.py",
    ]),
    ("六、项目治理（改完代码要跑的）", [
        "codemap.py", "lint.py", "check-index.py", "selftest.py", "verify_ers.py",
        "setup-hooks.py", "reqgate.py",
    ]),
    ("七、开发期测试台 / 探针（跑得少，但留着能复现）", [
        "aec_probe.py", "aec_test.py", "asr_test.py", "mic_check.py",
        "replayprobe.py", "replaytest.py", "chat.py", "desktop_icon.py", "set-port.py",
        "_tyre_raw.py",
        "check-apikey.py",
    ]),
]


# ---------------------------------------------------------------- 扫描
def _docline(node: ast.AST) -> str:
    doc = ast.get_docstring(node) or ""
    return doc.strip().splitlines()[0].strip() if doc.strip() else ""


def _strings(tree: ast.AST) -> list[str]:
    return [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _local_imports(tree: ast.AST, stems: set[str]) -> list[str]:
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                head = alias.name.split(".")[0]
                if head in stems:
                    out.add(head)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            head = node.module.split(".")[0]
            if head in stems:
                out.add(head)
    return sorted(out)


def _udp_tables(tree: ast.AST) -> dict[str, dict[str, int]]:
    """抓形如 KNOWN_SIZES / PACKET_NAMES 的「整数键 → 整数」常量表。"""
    found: dict[str, dict[str, int]] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Dict):
            continue
        names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if not names:
            continue
        keys = [k.value for k in node.value.keys if isinstance(k, ast.Constant)]
        vals = [v.value for v in node.value.values if isinstance(v, ast.Constant)]
        if len(keys) < 3 or len(keys) != len(vals) or not all(isinstance(k, int) for k in keys):
            continue
        found[names[0]] = {str(k): int(v) if isinstance(v, int) else 0
                           for k, v in zip(keys, vals) if isinstance(v, int)}
    return found


def _is_http(tree: ast.AST) -> bool:
    """结构判断：有继承自 *RequestHandler 的类，或有 self.path 访问。
    不用字符串匹配，否则本文件自己的源码会被误判。"""
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                name = getattr(base, "id", "") or getattr(base, "attr", "")
                if "RequestHandler" in name or "HTTPServer" in name:
                    return True
        if isinstance(node, ast.Attribute) and node.attr == "path":
            if isinstance(node.value, ast.Name) and node.value.id == "self":
                return True
    return False


def scan_module(path: Path, stems: set[str]) -> dict:
    src = path.read_text(encoding="utf-8", errors="ignore")
    tree = ast.parse(src)
    funcs = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.append({
                "name": node.name,
                "line": node.lineno,
                "args": len(node.args.args),
                "doc": _docline(node),
                "private": node.name.startswith("_"),
            })
    classes = [{"name": n.name, "line": n.lineno,
                "methods": sum(1 for m in n.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)))}
               for n in tree.body if isinstance(n, ast.ClassDef)]
    routes, touched = set(), set()
    is_http = _is_http(tree)
    for value in _strings(tree):
        v = value.strip()
        if ROUTE_RE.match(v) and len(v) <= 40 and (len(v) >= 3 or v == "/"):
            routes.add(v.split("?")[0])
        if v.lower().endswith(CODE_EXT) and len(v) <= 80 and "*" not in v \
                and "%s" not in v and "{" not in v:
            touched.add(v.lstrip("./"))
    tables: set[str] = set()
    for value in _strings(tree):
        if any(k in value.upper() for k in ("CREATE TABLE", "INSERT INTO", "SELECT ", "UPDATE ")):
            tables.update(SQL_RE.findall(value))
    return {
        "doc": _docline(tree),
        "lines": len(src.splitlines()),
        "funcs": funcs,
        "classes": classes,
        "imports": _local_imports(tree, stems),
        "routes": sorted(routes),
        "is_http": is_http,
        "files": sorted(touched),
        "tables": sorted(tables),
        "udp": _udp_tables(tree),
        "has_main": "__main__" in src,
    }


def scan(root: Path) -> dict[str, dict]:
    stems = {p.stem for p in root.glob("*.py")}
    out: dict[str, dict] = {}
    for path in sorted(root.glob("*.py")):
        try:
            out[path.name] = scan_module(path, stems)
        except SyntaxError as exc:
            out[path.name] = {"error": f"第 {exc.lineno} 行语法错误：{exc.msg}"}
    return out


# ---------------------------------------------------------------- 生成
def write_maps(root: Path, modules: dict[str, dict]) -> None:
    (root / MAP_JSON).write_text(
        json.dumps(modules, ensure_ascii=False, indent=1), encoding="utf-8")

    used_by: dict[str, list[str]] = {name: [] for name in modules}
    for name, mod in modules.items():
        for dep in mod.get("imports", []):
            dep_file = dep + ".py"
            if dep_file in used_by:
                used_by[dep_file].append(name)

    lines = ["# 代码地图（自动生成，别手改）",
             "",
             f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}　"
             f"文件 {len(modules)} 个　函数 "
             f"{sum(len(m.get('funcs', [])) for m in modules.values())} 个",
             "",
             "> 这份表由 `python codemap.py --build` 从源码直接读出来，不会过期。",
             "> 「为什么这么改、连带要动哪几处」这类人脑知识仍在 `索引.md`。",
             "",
             "## 一、文件职责与依赖",
             "",
             "| 文件 | 行数 | 职责（模块 docstring 首行） | 依赖谁 | 被谁依赖 |",
             "|---|---|---|---|---|"]
    for name, mod in modules.items():
        if "error" in mod:
            lines.append(f"| `{name}` | — | **解析失败：{mod['error']}** | — | — |")
            continue
        doc = mod["doc"] or "（没写模块 docstring）"
        lines.append(f"| `{name}` | {mod['lines']} | {doc} | "
                     f"{', '.join(mod['imports']) or '—'} | {', '.join(used_by[name]) or '—'} |")

    lines += ["", "## 二、对外接口", "",
              "### 提供服务的文件（这些路由真的能被访问）", "",
              "| 路由 | 文件 |", "|---|---|"]
    served = False
    for name, mod in modules.items():
        if not mod.get("is_http"):
            continue
        for route in mod.get("routes", []):
            served = True
            lines.append(f"| `{route}` | `{name}` |")
    if not served:
        lines.append("| — | 没检测到 HTTP 服务 |")

    lines += ["", "### 调用这些接口的文件（客户端）", "", "| 路由 | 文件 |", "|---|---|"]
    called = False
    for name, mod in modules.items():
        if mod.get("is_http"):
            continue
        for route in mod.get("routes", []):
            called = True
            lines.append(f"| `{route}` | `{name}` |")
    if not called:
        lines.append("| — | 没有客户端调用 |")

    lines += ["", "## 三、读写哪些文件", "", "| 文件 | 出现在 |", "|---|---|"]
    for name, mod in modules.items():
        for f in mod.get("files", []):
            lines.append(f"| `{f}` | `{name}` |")

    lines += ["", "## 四、数据库表", "", "| 表 | 出现在 |", "|---|---|"]
    any_table = False
    for name, mod in modules.items():
        for t in mod.get("tables", []):
            any_table = True
            lines.append(f"| `{t}` | `{name}` |")
    if not any_table:
        lines.append("| — | 没检测到 SQL |")

    lines += ["", "## 五、协议常量表（包 ID / 字节数等）", ""]
    for name, mod in modules.items():
        for var, mapping in mod.get("udp", {}).items():
            pairs = ", ".join(f"{k}:{v}" for k, v in list(mapping.items())[:12])
            more = " …" if len(mapping) > 12 else ""
            lines.append(f"- `{name}` · `{var}`（{len(mapping)} 项）：{pairs}{more}")

    lines += ["", "## 六、函数索引", ""]
    for name, mod in modules.items():
        public = [f for f in mod.get("funcs", []) if not f["private"]]
        if not public:
            continue
        lines.append(f"### `{name}`")
        lines.append("")
        for f in public:
            note = f" — {f['doc']}" if f["doc"] else ""
            lines.append(f"- `{f['name']}()` L{f['line']}{note}")
        lines.append("")

    (root / MAP_MD).write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_inventory(root: Path, modules: dict[str, dict]) -> None:
    """生成 脚本索引.md：按人维护的分组，把文件/行数/职责/跑法列成表。

    和其它地图的分工：code-map.md 回答"谁依赖谁"（全量、不分组的机器视图），
    这份回答"我要找的那件事在哪个文件、怎么跑"（分组的人眼视图）。
    """
    used_by: dict[str, list[str]] = {n: [] for n in modules}
    for name, mod in modules.items():
        for dep in mod.get("imports", []):
            if dep + ".py" in used_by:
                used_by[dep + ".py"].append(name)

    def usage(name: str) -> str:
        """从模块 docstring 里抠「python xxx.py ...」这类用法；抠不到就标服务/被 import。"""
        try:
            src = (root / name).read_text(encoding="utf-8")
        except OSError:
            return "—"
        m = re.search(r"(?:^|\n)\s*python\s+" + re.escape(name) + r"[^\n]*", src)
        if m:
            # docstring 里常在命令后接一串说明，用两个以上空格隔开；只留命令本身
            cmd = re.split(r"\s{2,}", m.group(0).strip())[0]
            return "`" + re.sub(r"\s{2,}", " ", cmd).strip() + "`"
        if "__main__" not in src:
            return "被 import（无命令行）"
        return "`python %s`（参数不明）" % name

    grouped: dict[str, list[str]] = {}
    for title, names in CATEGORIES:
        grouped[title] = [n for n in names if n in modules]
    covered = {n for names in grouped.values() for n in names}
    rest = [n for n in modules if n not in covered]

    lines = ["# 脚本索引（自动生成，别手改）", "",
             "生成时间：%s　文件 %d 个" % (datetime.now().strftime("%Y-%m-%d %H:%M"), len(modules)),
             "",
             "> 分组在 `codemap.py` 的 `CATEGORIES` 里维护，表格内容从源码读出来。",
             "> 新文件不分组就会掉进「未分类」——那是有意的。",
             "> 依赖关系看 `code-map.md`；为什么这么改看 `索引.md`。", ""]

    for title in list(grouped) + (["八、未分类（新文件或漏登记）"] if rest else []):
        names = grouped.get(title, rest) if title.startswith("八") else grouped[title]
        if not names:
            continue
        lines += ["## " + title, "",
                  "| 文件 | 行数 | 职责（docstring 首行） | 跑法 | 被谁 import |",
                  "|---|---|---|---|---|"]
        for n in sorted(names):
            mod = modules[n]
            if "error" in mod:
                lines.append("| `%s` | — | **解析失败** | — | — |" % n)
                continue
            lines.append("| `%s` | %d | %s | %s | %s |"
                         % (n, mod["lines"], mod["doc"] or "（没写 docstring）",
                            usage(n), ", ".join(used_by[n]) or "—"))
        lines.append("")

    (root / INDEX_MD).write_text("\n".join(lines), encoding="utf-8")
    print("已生成 %s：%d 个文件，%d 组%s"
          % (INDEX_MD, sum(len(v) for v in grouped.values()) + len(rest),
             len([g for g in grouped.values() if g]),
             ("，%d 个未分类" % len(rest)) if rest else ""))


def snapshot_of(modules: dict[str, dict]) -> dict:
    return {name: {
        "funcs": sorted(f["name"] for f in mod.get("funcs", [])),
        "routes": mod.get("routes", []),
        "files": mod.get("files", []),
        "lines": mod.get("lines", 0),
    } for name, mod in modules.items()}


def load_snapshot(root: Path) -> dict:
    path = root / SNAPSHOT
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def diff(old: dict, new: dict) -> dict[str, list[str]]:
    added_files = sorted(set(new) - set(old))
    removed_files = sorted(set(old) - set(new))
    added_funcs, removed_funcs, changed = [], [], []
    for name in sorted(set(old) & set(new)):
        of, nf = set(old[name]["funcs"]), set(new[name]["funcs"])
        added_funcs += [f"{name}:{f}" for f in sorted(nf - of)]
        removed_funcs += [f"{name}:{f}" for f in sorted(of - nf)]
        if old[name].get("lines") != new[name].get("lines"):
            changed.append(f"{name}（{old[name].get('lines')} → {new[name].get('lines')} 行）")
    return {"added_files": added_files, "removed_files": removed_files,
            "added_funcs": added_funcs, "removed_funcs": removed_funcs,
            "changed_files": changed}


# ---------------------------------------------------------------- 影响面
def impact(root: Path, modules: dict[str, dict], target: str) -> int:
    target = target.replace(".py", "")
    hit_files = [n for n in modules if n[:-3] in (target, target.rsplit(".", 1)[0])]
    func_hits = [(n, f) for n, m in modules.items() for f in m.get("funcs", [])
                 if f["name"] == target]
    if not hit_files and not func_hits:
        print(f"没找到 {target}（既不是文件名也不是函数名）")
        return 2

    print(f"影响面：{target}")
    for n, f in func_hits:
        print(f"  定义：{n}:{f['line']}  {f['name']}()  {f['doc']}")
    for n in hit_files:
        print(f"  文件：{n}  （{modules[n].get('doc') or '无 docstring'}）")

    # owners 统一用不带 .py 的模块名，才能和 imports 里的写法对上
    owners = {n[:-3] for n, _ in func_hits} | {n[:-3] for n in hit_files}
    print("\n  依赖它的文件（import 关系）：")
    found = False
    for name, mod in modules.items():
        if name[:-3] in owners:
            continue
        if set(mod.get("imports", [])) & owners:
            found = True
            print(f"    - {name}")
    if not found:
        print("    （没有文件 import 它）")

    print("\n  代码里提到这个名字的文件（可能是字符串引用、提示词、路由表）：")
    found = False
    for name, mod in modules.items():
        if name[:-3] in owners:
            continue
        src = (root / name).read_text(encoding="utf-8", errors="ignore")
        if re.search(rf"\b{re.escape(target)}\b", src):
            found = True
            print(f"    - {name}")
    if not found:
        print("    （没有其它文件提到它）")

    print("\n  手写知识里有没有记过它：")
    hand = root / "索引.md"
    if hand.exists() and target in hand.read_text(encoding="utf-8", errors="ignore"):
        print(f"    - 索引.md 里提到过，改之前先看一眼那几行")
    else:
        print(f"    - 索引.md 没提过（如果是新功能，改完记得补一条）")
    return 0


# ---------------------------------------------------------------- 体检
def check(root: Path, modules: dict[str, dict]) -> int:
    problems: list[str] = []
    tips: list[str] = []

    for name, mod in modules.items():
        if "error" in mod:
            problems.append(f"语法错误：{name} → {mod['error']}")

    problems += _find_cycles(modules)

    cmd_text = "\n".join(p.read_text(encoding="utf-8", errors="ignore")
                         for p in root.glob("*.cmd"))
    imported = {d for m in modules.values() for d in m.get("imports", [])}
    for name, mod in modules.items():
        if "error" in mod:
            continue
        stem = name[:-3]
        if stem in imported or mod.get("has_main") or stem in cmd_text:
            continue
        tips.append(f"没人用也没入口：{name}（既不被 import，也没有 __main__，.cmd 里也没提）")

    snap = load_snapshot(root)
    cur = snapshot_of(modules)
    d = diff(snap, cur)
    stale = d["added_files"] or d["removed_files"] or d["added_funcs"] or d["removed_funcs"] or d["changed_files"]

    print(f"代码体检  |  {len(modules)} 个文件")
    if problems:
        print(f"[X] 问题 {len(problems)} 项")
        for p in problems:
            print(f"  - {p}")
    else:
        print("[OK] 没有语法错误，没有循环依赖")

    if tips:
        print(f"[!] 提示 {len(tips)} 项")
        for t in tips:
            print(f"  - {t}")
    else:
        print("[OK] 每个文件都有明确的入口或调用者")

    if snap and stale:
        print("[!] 代码比快照新：上次生成地图之后又改过东西")
        for label, key in (("新文件", "added_files"), ("删文件", "removed_files"),
                           ("新函数", "added_funcs"), ("删函数", "removed_funcs"),
                           ("行数变化", "changed_files")):
            if d[key]:
                print(f"  {label}：{', '.join(d[key][:8])}{' …' if len(d[key]) > 8 else ''}")
        print("  → 改完跑一下：python codemap.py --record \"这次改了什么\"")
    elif not snap:
        print("[!] 还没有快照：先跑 python codemap.py --build")
    else:
        print("[OK] 地图是最新的")

    return 1 if problems else 0


# ---------------------------------------------------------------- 记录
def record(root: Path, modules: dict[str, dict], note: str) -> int:
    snap = load_snapshot(root)
    cur = snapshot_of(modules)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    block = [f"## {stamp} — {note}", ""]
    if not snap:
        n_func = sum(len(m.get("funcs", [])) for m in modules.values())
        block.append(f"- 首次建立基线：{len(cur)} 个文件、{n_func} 个函数")
        block.append("- 之后的改动按增量记录")
        block.append("")
    else:
        d = diff(snap, cur)
        rows = [("新增文件", d["added_files"]), ("删除文件", d["removed_files"]),
                ("新增函数", d["added_funcs"]), ("删除函数", d["removed_funcs"]),
                ("行数变化", d["changed_files"])]
        wrote = False
        for label, items in rows:
            if items:
                block.append(f"- {label}：{', '.join(items)}")
                wrote = True
        if not wrote:
            block.append("- 结构没变（只改了内部逻辑）")
        block.append("")

    path = root / CHANGELOG
    header = "# 变更记录（AI 自动追加，人不用管）\n\n> 每次改完代码由 `python codemap.py --record \"说明\"` 写入。\n\n"
    old = path.read_text(encoding="utf-8") if path.exists() else header
    path.write_text(old.rstrip() + "\n\n" + "\n".join(block), encoding="utf-8")
    (root / SNAPSHOT).write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
    write_maps(root, modules)
    write_inventory(root, modules)
    print(f"已记录到 {CHANGELOG}，并刷新 {MAP_MD} / {SNAPSHOT} / {INDEX_MD}")
    for line in block:
        if line.startswith("- "):
            print("  " + line)
    return 0


# ---------------------------------------------------------------- 自检
def selftest() -> int:
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "b.py").write_text(
            '"""第二个模块。"""\nfrom a import helper\n\ndef use():\n    """调用 helper。"""\n    return helper()\n',
            encoding="utf-8")
        (root / "a.py").write_text(
            '"""第一个模块。"""\nKNOWN_SIZES = {1: 753, 2: 1285, 6: 1352}\n\n'
            'def helper():\n    """纯函数。"""\n    return "/state"\n\n'
            'def _hidden():\n    return 0\n\n'
            'if __name__ == "__main__":\n    print(helper())\n',
            encoding="utf-8")
        mods = scan(root)
        assert mods["a.py"]["doc"] == "第一个模块。", mods["a.py"]["doc"]
        assert [f["name"] for f in mods["a.py"]["funcs"]] == ["helper", "_hidden"]
        assert mods["a.py"]["udp"]["KNOWN_SIZES"]["6"] == 1352
        assert mods["b.py"]["imports"] == ["a"], mods["b.py"]["imports"]
        assert "/state" in mods["a.py"]["routes"], mods["a.py"]["routes"]

        write_maps(root, mods)
        assert (root / MAP_MD).exists() and "helper()" in (root / MAP_MD).read_text(encoding="utf-8")
        d1 = diff({}, snapshot_of(mods))
        assert "a.py" in d1["added_files"]

        (root / SNAPSHOT).write_text(json.dumps(snapshot_of(mods), ensure_ascii=False), encoding="utf-8")
        mods2 = scan(root)
        assert diff(snapshot_of(mods), snapshot_of(mods2))["added_funcs"] == []

        # 循环依赖必须能抓到
        (root / "c.py").write_text("import d\n", encoding="utf-8")
        (root / "d.py").write_text("import c\n", encoding="utf-8")
        assert any("循环" in p for p in _find_cycles(scan(root)))

        # 语法错误必须能抓到且不崩
        (root / "bad.py").write_text("def broken(:\n", encoding="utf-8")
        assert "error" in scan(root)["bad.py"]

        # 记录能落盘
        record(root, mods, "自检写入")
        assert "自检写入" in (root / CHANGELOG).read_text(encoding="utf-8")
    print("codemap.py self-check ok (扫描/生成/差异/循环/语法错/记录)")
    return 0


def _reachable(graph: dict[str, set[str]], src: str, dst: str) -> bool:
    seen, stack = set(), [src]
    while stack:
        cur = stack.pop()
        if cur == dst:
            return True
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(graph.get(cur, ()))
    return False


def _find_cycles(graph: dict[str, dict]) -> list[str]:
    """import 图里的环。名字统一用不带 .py 的模块名。"""
    g = {n[:-3]: set(m.get("imports", [])) for n, m in graph.items() if "error" not in m}
    out: list[str] = []
    for start in sorted(g):
        for nxt in sorted(g[start]):
            if _reachable(g, nxt, start):
                msg = f"循环依赖：{start}.py → {nxt}.py → … → {start}.py"
                if msg not in out:
                    out.append(msg)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="自动代码地图")
    ap.add_argument("--build", action="store_true", help="重新生成地图与快照")
    ap.add_argument("--impact", metavar="名字", help="查某个文件/函数的影响面")
    ap.add_argument("--record", metavar="说明", help="记录本次改动并更新快照")
    ap.add_argument("--check", action="store_true", help="体检")
    ap.add_argument("--inventory", action="store_true", help="生成 脚本索引.md（分组的人眼索引）")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args(argv)

    if args.selftest:
        return selftest()

    root = Path.cwd()
    modules = scan(root)
    if "error" in modules.get("codemap.py", {}):
        print("[X] codemap.py 自己都解析不了，先修语法")
        return 1

    if args.impact:
        return impact(root, modules, args.impact)
    if args.record:
        return record(root, modules, args.record)
    if args.check:
        return check(root, modules)
    if args.inventory:
        write_inventory(root, modules)
        return 0

    write_maps(root, modules)
    (root / SNAPSHOT).write_text(json.dumps(snapshot_of(modules), ensure_ascii=False, indent=1),
                                 encoding="utf-8")
    n_func = sum(len(m.get("funcs", [])) for m in modules.values())
    print(f"已生成 {MAP_MD} / {MAP_JSON}：{len(modules)} 个文件、{n_func} 个函数")
    bad = [n for n, m in modules.items() if "error" in m]
    if bad:
        print(f"[!] 这几个文件解析失败：{', '.join(bad)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
