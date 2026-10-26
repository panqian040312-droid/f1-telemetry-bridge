# -*- coding: utf-8 -*-
"""lint —— 这个项目的静态体检。只读，不改代码。

查的是「不报错但迟早出事」的那类问题：
  · 裸 except（连 Ctrl+C 都吞掉，出问题查不到）
  · open() 没写 encoding（换台非中文系统的机器就乱码/报错）
  · subprocess shell=True
  · 写死的盘符路径（换机器就废）
  · 可变默认参数（列表/字典，跨次调用会串）
  · 超长函数（改起来容易连带出错）
  · TODO / FIXME

用法：
  python lint.py                    看新增问题（有基线时只报新增）
  python lint.py --all              全量列出
  python lint.py --baseline         把当前问题记成基线（老债不阻塞，新债必须修）
  python lint.py --strict           连已知问题也算失败
返回码：0 通过；1 有新增问题（或 --strict 下有已知问题）
"""
from __future__ import annotations

import argparse
import ast
import json
import pathlib
import re
import sys

EXCLUDE = {".venv", "venv", "__pycache__", ".git", "backup", "logs", "models",
           "map", "trace", ".workbuddy", "node_modules"}
BASELINE = "lint.baseline.json"
MAX_FUNC_LINES = 120
ABS_PATH_RE = re.compile(r"""["'][A-Za-z]:[\\/]""")
# 只认 TODO / FIXME。**不能带 XXX** —— Python 里 `XXX.unpack_from(...)` 是
# "这个位置我不关心"的常规占位写法（trace.py 的文档串里就有），
# 算进待办会误报（2026-10-21 实测）。
TODO_RE = re.compile(r"\b(TODO|FIXME)\b")


def fingerprint(path: str, code: str, detail: str) -> str:
    """指纹不带行号：行号会随编辑漂移，指纹要能跨版本对上。"""
    return f"{path}|{code}|{detail}"


def check_file(path: pathlib.Path) -> list[tuple[str, str, int, str]]:
    """返回 [(code, detail, line, message)]。"""
    out: list[tuple[str, str, int, str]] = []
    src = path.read_text(encoding="utf-8", errors="ignore")
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        out.append(("SYNTAX", f"L{exc.lineno}", exc.lineno or 0, f"语法错误：{exc.msg}"))
        return out

    lines = src.splitlines()
    # 不扫自己的规则定义（文档串和正则里就写着 TODO/FIXME 这些词，会误报）
    self_file = path.name == pathlib.Path(__file__).name

    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and node.type is None:
            out.append(("BARE_EXCEPT", lines[node.lineno - 1].strip()[:60], node.lineno,
                        "裸 except：会把 KeyboardInterrupt 一起吞掉，改成 except Exception"))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open":
            kw = {k.arg for k in node.keywords}
            mode = ""
            if len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
                mode = str(node.args[1].value)
            if "encoding" not in kw and "b" not in mode:
                out.append(("OPEN_NO_ENC", lines[node.lineno - 1].strip()[:60], node.lineno,
                            "open() 没写 encoding：非中文系统会读写法不一致"))
        if isinstance(node, ast.Call):
            fn = node.func
            name = getattr(fn, "id", None) or getattr(fn, "attr", None)
            if name in ("run", "Popen", "call", "check_output", "check_call"):
                if any(k.arg == "shell" and getattr(k.value, "value", False) is True
                       for k in node.keywords):
                    out.append(("SHELL_TRUE", f"L{node.lineno}", node.lineno,
                                "shell=True：参数里带空格/中文就会解析错，改用列表传参"))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for default in list(node.args.defaults) + list(node.args.kw_defaults):
                if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                    out.append(("MUTABLE_DEFAULT", node.name, node.lineno,
                                f"{node.name}() 用了可变默认参数，跨调用会串"))
            span = (node.end_lineno or node.lineno) - node.lineno
            if span > MAX_FUNC_LINES:
                out.append(("LONG_FUNC", node.name, node.lineno,
                            f"{node.name}() 有 {span} 行，超过 {MAX_FUNC_LINES}，改它容易连带出错"))

    for i, line in enumerate(lines, 1):
        if self_file or line.lstrip().startswith("#"):
            continue
        if ABS_PATH_RE.search(line) and "expandvars" not in line:
            out.append(("ABS_PATH", line.strip()[:60], i,
                        "写死了盘符路径：换机器/换盘就废，改成相对路径或环境变量"))
        if TODO_RE.search(line):
            out.append(("TODO", line.strip()[:60], i, "留了 TODO/FIXME"))
    return out


def collect(root: pathlib.Path) -> list[tuple[str, str, int, str, str]]:
    issues: list[tuple[str, str, int, str, str]] = []
    for path in sorted(root.glob("*.py")):
        for code, detail, line, msg in check_file(path):
            issues.append((path.name, code, line, detail, msg))
    return issues


def load_baseline(root: pathlib.Path) -> set[str]:
    path = root / BASELINE
    if not path.exists():
        return set()
    try:
        return set(json.loads(path.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, TypeError):
        return set()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="项目静态体检（只读）")
    ap.add_argument("--all", action="store_true", help="连已知问题一起列")
    ap.add_argument("--baseline", action="store_true", help="把当前问题记成基线")
    ap.add_argument("--strict", action="store_true", help="已知问题也算失败")
    args = ap.parse_args(argv)

    root = pathlib.Path.cwd()
    issues = collect(root)
    prints = {fingerprint(f, c, d) for f, c, _l, d, _m in issues}

    if args.baseline:
        (root / BASELINE).write_text(json.dumps(sorted(prints), ensure_ascii=False, indent=1),
                                     encoding="utf-8")
        print(f"已把 {len(prints)} 项记为基线（{BASELINE}）。以后只报新增问题。")
        return 0

    base = load_baseline(root)
    new = [i for i in issues if fingerprint(i[0], i[1], i[3]) not in base]
    known = [i for i in issues if fingerprint(i[0], i[1], i[3]) in base]

    print(f"代码体检  |  {len(list(root.glob('*.py')))} 个文件  |  问题 {len(issues)} 项"
          + (f"（基线 {len(base)} 项）" if base else ""))
    print()

    def show(items: list[tuple[str, str, int, str, str]]) -> None:
        for f, code, line, _d, msg in items[:60]:
            print(f"  {f}:{line}  [{code}]  {msg}")
        if len(items) > 60:
            print(f"  … 还有 {len(items) - 60} 项，用 --all 看全部")

    if new:
        print(f"[X] 新增 {len(new)} 项（必须处理）")
        show(new)
        print()
    else:
        print("[OK] 没有新增问题")

    if known and args.all:
        print(f"[!] 已知 {len(known)} 项（基线里，不阻塞）")
        show(known)
    elif known:
        print(f"[!] 已知 {len(known)} 项（基线里；--all 看，--strict 时才算失败）")

    ok = not new and not (args.strict and known)
    print()
    print("结论：" + ("通过" if ok else "需要处理"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
