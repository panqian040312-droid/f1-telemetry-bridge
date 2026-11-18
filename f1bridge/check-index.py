# -*- coding: utf-8 -*-
"""索引一致性检查：核对 索引.md（代码地图）与真实代码是否还对得上。

只读，不改任何文件。做两件事：
  1. 地图里提到的文件，是否真的存在
  2. 地图里提到的函数 / 接口，代码里是否真的有

「有没有新文件漏登记」不归这里管——交给 `codemap.py --check`，它直接从源码扫，
不依赖手写清单（手写清单一定会过期）。

用法：
  python check-index.py                 # 检查当前目录的 索引.md
  python check-index.py --verbose       # 连通过项一起看
  python check-index.py --strict        # 提示项也算失败（想强制登记时用）
  python check-index.py --map 别的.md   # 换一份地图

返回码：0 没有错误；1 有错误（文件不存在 / 函数不存在）
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# 这里放「地图提到、但不该在项目里找」的文件，写明原因，别乱加
IGNORE_FILES = {
    "pits.json": "运行时由桥自动生成，不入库",
    "F1控制台.cmd": "放在桌面/别处的一键入口，不随项目走",
    # 手动赛段兜底的状态文件。run/ 整个被 gitignore，新机器克隆下来没有这个文件，
    # 而 mode.session_override() 读不到就当"自动"，行为本来就是对的，所以只是文档引用。
    "run/session_type.txt": "运行时生成（默认 auto），run/ 不入库",
}

EXCLUDE_DIRS = {".venv", "venv", "__pycache__", ".git", "backup",
                "node_modules", "models", "map", "trace", ".workbuddy"}

FILE_EXT = ("py", "json", "txt", "md", "cmd", "db", "xml", "cfg", "ini")
FILE_RE = re.compile(r"`([^`\s]+\.(?:" + "|".join(FILE_EXT) + r"))`")
FUNC_RE = re.compile(r"`([A-Za-z_][A-Za-z0-9_.]*)\(\s*\)?\s*`")
HTTP_RE = re.compile(r"`(/[a-z][\w/\-]{1,40})`")
HTTP_TABLE_RE = re.compile(r"\|\s*(/[a-z][\w/\-]{1,40})\s*\|")
DEF_RE = re.compile(r"^\s*def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", re.M)


def load_code(root: Path) -> tuple[str, dict[str, str]]:
    """返回（所有 py 拼起来的文本, {文件名: 源码}）。"""
    corpus: dict[str, str] = {}
    for path in sorted(root.glob("*.py")):
        corpus[path.name] = path.read_text(encoding="utf-8", errors="ignore")
    return "\n".join(corpus.values()), corpus


def resolve_file(name: str, root: Path) -> Path | None:
    """按名字在项目里找文件：先根目录，再递归（跳过第三方/产物目录）。"""
    bare = name.lstrip("./").split("/")[-1]
    direct = root / bare
    if direct.exists():
        return direct
    for path in root.rglob(bare):
        if not any(part in EXCLUDE_DIRS for part in path.parts):
            return path
    return None


def is_placeholder(func: str) -> bool:
    return "xxx" in func.lower() or "..." in func or "某" in func


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="索引一致性检查（只读）")
    ap.add_argument("--map", default="索引.md", help="地图文件名，默认 索引.md")
    ap.add_argument("--verbose", action="store_true", help="连通过项也打印")
    ap.add_argument("--strict", action="store_true", help="把「提示」也算失败")
    ap.add_argument("--out", default="", help="把结果另存为文本文件（方便发给别人看）")
    args = ap.parse_args(argv)

    root = Path.cwd()
    map_path = root / args.map
    if not map_path.exists():
        print(f"[X] 找不到地图：{map_path}")
        print("    在项目根目录跑这个脚本，或用 --map 指定文件名。")
        return 1

    text = map_path.read_text(encoding="utf-8", errors="ignore")
    code_text, _corpus = load_code(root)

    errors: list[str] = []
    warns: list[str] = []
    passed: list[str] = []

    # ---------- 1. 文件存在 ----------
    mentioned_files = sorted(set(FILE_RE.findall(text)))
    for name in mentioned_files:
        if any(ch in name for ch in "*?"):
            passed.append(f"文件 {name}（通配写法，跳过）")
            continue
        if name in IGNORE_FILES:
            passed.append(f"文件 {name}（跳过：{IGNORE_FILES[name]}）")
            continue
        if resolve_file(name, root):
            passed.append(f"文件 {name}")
        else:
            errors.append(f"文件不存在：{name}")
            errors.append(f"    → 要么补上这个文件，要么把地图里这一行删掉/改对名字")

    # ---------- 2. 函数存在 ----------
    mentioned_funcs = sorted({f.split(".")[-1] for f in set(FUNC_RE.findall(text))})
    for func in mentioned_funcs:
        if is_placeholder(func):
            passed.append(f"函数 {func}（示意写法，跳过）")
            continue
        if re.search(rf"^\s*def\s+{re.escape(func)}\s*\(", code_text, re.M):
            passed.append(f"函数 {func}()")
        else:
            errors.append(f"函数在地图里有、代码里没有 def：{func}()")
            errors.append(f"    → 多半是函数改名了，或地图抄旧了；搜一下 def {func} 附近的名字")

    # ---------- 4. HTTP 路径（提示级） ----------
    http_paths = set(HTTP_RE.findall(text)) | set(HTTP_TABLE_RE.findall(text))
    for path in sorted(http_paths):
        if len(path) < 2:
            continue
        if path in code_text:
            passed.append(f"接口 {path}")
        else:
            warns.append(f"地图里写了接口 {path}，代码里找不到这个字符串")
            warns.append(f"    → 确认路由是否改名，或这一行已作废")

    # ---------- 输出 ----------
    lines: list[str] = []

    def say(text: str = "") -> None:
        lines.append(text)
        print(text)

    say(f"索引一致性检查  |  项目：{root.name}  |  地图：{args.map}")
    say(f"地图提到 {len(mentioned_files)} 个文件、{len(mentioned_funcs)} 个函数")
    say()

    if args.verbose:
        for line in passed:
            say(f"[OK] {line}")
        if passed:
            say()

    if errors:
        say(f"[X] 错误 {len([e for e in errors if not e.startswith('    ')])} 项")
        for line in errors:
            say(f"  {line}")
        say()
    else:
        say("[OK] 没有错误：地图提到的文件和函数都存在")

    if warns:
        say(f"[!] 提示 {len([w for w in warns if not w.startswith('    ')])} 项（不算失败）")
        for line in warns:
            say(f"  {line}")
        say()
    else:
        say("[OK] 所有提到的文件和接口都对得上")

    ok = not errors and not (args.strict and warns)
    say("结论：" + ("通过" if ok else "需要处理（按上面的 → 改完再跑一次）"))

    if args.out:
        Path(args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"（报告已写入 {args.out}）")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
