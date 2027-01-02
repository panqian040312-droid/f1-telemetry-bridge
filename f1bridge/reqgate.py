# -*- coding: utf-8 -*-
"""reqgate —— 需求台账校验、冲突登记与提交门禁（只读，不改任何文件）。

用法:
  python reqgate.py --check                 校验台账/冲突/例外/追溯树，全绿返回 0
  python reqgate.py --check-commit <msg>    commit-msg 钩子：改代码必须声明 Req 或 NoReq
  python reqgate.py --reverse <func>        反查：某个函数/文件名有没有需求依据
  python reqgate.py --coverage              覆盖率摘要（未挂需求的文件→例外清单）

三份数据（都在 spec/）:
  需求台账.json      唯一权威源：用户原话 + 日期 + 状态 + 实现落点 + 验证
  需求冲突.json      冲突候选及处理状态（resolved / accepted / pending_user_decision）
  需求关联例外.json  没有直接需求依据的文件清单（必须写明原因与状态，不能默认放过）

门禁规则:
  · 台账字段齐全、ID 唯一、日期格式、状态合法；
  · impl.file 必须存在，impl.func（支持 Class.method）必须在文件里真实定义；
  · 已实现/部分实现 → impl 不能为空；
  · 冲突条目必须是终态之一；pending_user_decision 必须写清要用户裁决什么；
  · f1bridge 根目录每个 .py 文件要么被某条需求 impl 引用，要么登记在例外清单里；
  · spec/树.md 里的需求 ID 必须与台账完全一致（改了台账要跑 trace.py --build）；
  · 提交信息：staged 里有 f1bridge 的 .py 或 spec 治理文件时，提交说明必须带
    `Req: R13` 或 `NoReq: 原因`（纯文档提交不要求）。
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SPEC_REL = "spec"

ALLOWED_STATUS = {
    "已实现", "部分实现", "待实现", "待设计、实现与验证", "待实现与验证",
    "待用户确认", "流程约定", "来源缺失",
}
CONFLICT_STATUS = {"resolved", "accepted", "pending_user_decision"}
EXC_STATUS = {"待确认", "无直接需求", "工具/脚手架", "测试/自检", "治理/门禁"}


# ---------------------------------------------------------------- 基础读写
def _paths(root=None):
    root = Path(root) if root else HERE
    spec = root / SPEC_REL
    return {
        "root": root,
        "req": spec / "需求台账.json",
        "conflicts": spec / "需求冲突.json",
        "exceptions": spec / "需求关联例外.json",
        "tree": spec / "树.md",
    }


def _load_json(path, errors, label):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        errors.append("缺少文件：%s" % path)
    except Exception as e:
        errors.append("%s 解析失败：%s" % (label, e))
    return None


# ---------------------------------------------------------------- 函数名解析
def file_symbols(path):
    """返回 (top_funcs, classes, methods)；methods 是 {类名: {方法名}}。"""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except Exception:
        return set(), set(), {}
    funcs, classes, methods = set(), set(), {}
    # 含嵌套函数（如 bridge.voice_loop 里的 fire 闭包）——用 walk 收全部 def
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.add(node.name)
        elif isinstance(node, ast.ClassDef):
            classes.add(node.name)
            methods[node.name] = {
                m.name for m in node.body
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
    return funcs, classes, methods


def resolve_impl(root, imp):
    """校验一条 impl；返回错误字符串或 None。"""
    if not isinstance(imp, dict):
        return "impl 项不是 dict: %r" % (imp,)
    f = imp.get("file")
    if not f:
        return "impl 缺 file"
    fp = Path(root) / f
    if not fp.exists():
        return "impl 文件不存在：%s" % f
    if not str(f).endswith(".py"):
        return None
    func = imp.get("func")
    if not func:
        return "impl 缺 func：%s" % f
    funcs, classes, methods = file_symbols(fp)
    if "." in str(func):
        cls, meth = str(func).split(".", 1)
        if cls in classes and meth in methods.get(cls, set()):
            return None
        return "函数不存在：%s · %s" % (f, func)
    if func in funcs or func in classes:
        return None
    # 容忍只写方法名（不写类名）——但给出明确提示仍算通过
    for ms in methods.values():
        if func in ms:
            return None
    return "函数不存在：%s · %s" % (f, func)


def _canonical_func(root, imp):
    """反查用的规范名：Class.method 或 func。"""
    return "%s · %s" % (imp.get("file"), imp.get("func"))


# ---------------------------------------------------------------- 校验
def _check_requirements(P, errors, info):
    """逐条校验需求；返回 (seen, linked_files)。"""
    seen, linked_files, impls_by_func, status_count = {}, set(), {}, {}
    data = _load_json(P["req"], errors, "需求台账")
    if data is None:
        return seen, linked_files
    reqs = data.get("requirements") if isinstance(data, dict) else None
    if not isinstance(reqs, list) or not reqs:
        errors.append("需求台账.json 缺少 requirements 列表")
        return seen, linked_files
    for i, r in enumerate(reqs):
        seen, linked_files = _check_one_req(i, r, P, errors, seen, linked_files,
                                            impls_by_func, status_count)
    info["reqs"] = len(reqs)
    info["status"] = status_count
    info["implements"] = impls_by_func
    return seen, linked_files


def _check_one_req(i, r, P, errors, seen, linked_files, impls_by_func, status_count):
    if not isinstance(r, dict):
        errors.append("第 %d 条不是 dict" % (i + 1))
        return seen, linked_files
    rid = r.get("id") or "?"
    for k in ("id", "title", "quote", "date", "status", "verify"):
        v = r.get(k)
        if not isinstance(v, str) or not v.strip():
            errors.append("%s 缺少字段或为空：%s" % (rid, k))
    if not re.match(r"^R\d+$", str(rid)):
        errors.append("ID 格式不是 R数字：%r" % rid)
    if rid in seen:
        errors.append("ID 重复：%s" % rid)
    seen[rid] = r
    d = r.get("date")
    if d and not re.match(r"^\d{4}-\d{2}-\d{2}$", str(d)):
        errors.append("%s 日期格式应为 YYYY-MM-DD：%r" % (rid, d))
    st = r.get("status")
    if st not in ALLOWED_STATUS:
        errors.append("%s status 不合法：%r（允许：%s）" % (rid, st, "/".join(sorted(ALLOWED_STATUS))))
    status_count[st] = status_count.get(st, 0) + 1
    quote = str(r.get("quote") or "").strip()
    if quote in ("", "-", "TBD"):
        errors.append("%s quote 为空（没有原话要标待用户确认/来源缺失，不能留空）" % rid)
    impls = r.get("impl")
    if not isinstance(impls, list):
        errors.append("%s impl 必须是列表" % rid)
        impls = []
    if st in ("已实现", "部分实现") and not impls:
        errors.append("%s 状态是「%s」但 impl 为空" % (rid, st))
    for imp in impls:
        e = resolve_impl(P["root"], imp)
        if e:
            errors.append("%s：%s" % (rid, e))
            continue
        if imp.get("file"):
            linked_files.add(Path(imp["file"]).as_posix())
        key = "%s::%s" % (imp.get("file"), imp.get("func"))
        impls_by_func.setdefault(key, []).append(rid)
    return seen, linked_files


def _check_conflicts(P, errors, warnings, seen):
    conf = _load_json(P["conflicts"], errors, "需求冲突")
    if conf is None:
        return 0
    if not isinstance(conf, dict):
        errors.append("需求冲突.json 顶层必须是 dict")
        return 0
    items = conf.get("conflicts")
    if not isinstance(items, list):
        errors.append("需求冲突.json 缺少 conflicts 列表")
        return 0
    c_seen = set()
    for c in items:
        cid = (c or {}).get("id") or "?"
        if not re.match(r"^C-\d+$", str(cid)):
            errors.append("冲突 ID 格式不是 C-数字：%r" % cid)
        if cid in c_seen:
            errors.append("冲突 ID 重复：%s" % cid)
        c_seen.add(cid)
        cst = c.get("status")
        if cst not in CONFLICT_STATUS:
            errors.append("%s 冲突状态未处理：%r（必须是 %s 之一）"
                          % (cid, cst, "/".join(sorted(CONFLICT_STATUS))))
        if not str(c.get("conclusion") or "").strip():
            errors.append("%s 缺少 conclusion（结论/处理）" % cid)
        for rid in (c.get("reqs") or []):
            if rid not in seen:
                errors.append("%s 引用了不存在的需求：%s" % (cid, rid))
        if cst == "pending_user_decision":
            if not str(c.get("question") or "").strip():
                errors.append("%s 是待用户裁决但没写 question" % cid)
            warnings.append("%s 待用户裁决：%s" % (cid, c.get("question")))
    return len(items)


def _check_exceptions(P, errors, linked_files, info):
    """例外清单 + 覆盖：未挂需求的新文件不得静默存在。"""
    exc = _load_json(P["exceptions"], errors, "需求关联例外")
    exc_files = set()
    if exc is None:
        pass
    elif not isinstance(exc, dict):
        errors.append("需求关联例外.json 顶层必须是 dict")
    else:
        files = exc.get("files")
        if not isinstance(files, dict):
            errors.append("需求关联例外.json 缺少 files 对象")
        else:
            for name, meta in files.items():
                if not (Path(P["root"]) / name).exists():
                    errors.append("例外清单里的文件不存在：%s" % name)
                if not isinstance(meta, dict) or not str(meta.get("reason") or "").strip():
                    errors.append("例外清单 %s 缺 reason" % name)
                elif meta.get("status") not in EXC_STATUS:
                    errors.append("例外清单 %s 的 status 不合法：%r" % (name, meta.get("status")))
                exc_files.add(Path(name).as_posix())
    root_py = sorted(p.name for p in Path(P["root"]).glob("*.py"))
    for n in root_py:
        if n not in linked_files and n not in exc_files:
            errors.append("未登记文件（没有需求挂载，也不在需求关联例外.json）：%s" % n)
    info["files_total"] = len(root_py)
    info["files_linked"] = len([n for n in root_py if n in linked_files])
    info["files_exception"] = len([n for n in root_py if n in exc_files])


def _check_tree(P, errors, seen):
    """追溯树里的需求 ID 必须和台账完全一致。"""
    tree = P["tree"]
    if not tree.exists():
        errors.append("缺少 spec/树.md（跑 python trace.py --build）")
        return
    in_tree = set(re.findall(r"^### (R\d+) ·", tree.read_text(encoding="utf-8"), re.M))
    missing = sorted(set(seen) - in_tree, key=lambda x: int(x[1:]))
    stale = sorted(in_tree - set(seen), key=lambda x: int(x[1:]))
    if missing:
        errors.append("追溯树缺需求：%s（跑 python trace.py --build）" % ",".join(missing))
    if stale:
        errors.append("追溯树有台账里已不存在的需求：%s（跑 python trace.py --build）" % ",".join(stale))


def run_checks(root=None):
    """返回 (errors, warnings, info)。errors 非空即不通过。"""
    P = _paths(root)
    errors, warnings, info = [], [], {}
    seen, linked_files = _check_requirements(P, errors, info)
    if not seen and errors:
        return errors, warnings, info
    info["conflicts"] = _check_conflicts(P, errors, warnings, seen)
    _check_exceptions(P, errors, linked_files, info)
    _check_tree(P, errors, seen)
    return errors, warnings, info


# ---------------------------------------------------------------- 提交门禁
REQ_RE = re.compile(r"(?im)^\s*(?:Req|需求)\s*[:：]\s*(.+?)\s*$")
NOREQ_RE = re.compile(r"(?im)^\s*(?:NoReq|无需求变化)\s*[:：]\s*(.+?)\s*$")


def parse_message_decl(msg):
    """从提交说明里取 (req_ids, noreq_reason)。"""
    ids, no_reason = [], None
    m = REQ_RE.search(msg or "")
    if m:
        ids = re.findall(r"R\d+", m.group(1))
    m2 = NOREQ_RE.search(msg or "")
    if m2:
        no_reason = m2.group(1).strip()
    return ids, no_reason


def check_commit_message(msg_path=None, staged=None, root=None):
    """返回 (errors, warnings)。staged 可传列表（测试用）；默认读 git 暂存区。"""
    errors, warnings = [], []
    P = _paths(root)
    msg = ""
    if msg_path and Path(msg_path).exists():
        lines = []
        for line in Path(msg_path).read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.lstrip().startswith("#"):
                continue
            lines.append(line)
        msg = "\n".join(lines).strip()
    if msg.startswith("Merge "):
        return errors, warnings
    if staged is None:
        try:
            out = subprocess.run(["git", "diff", "--cached", "--name-only"],
                                 cwd=str(REPO if root is None else root),
                                 capture_output=True, text=True, timeout=20)
            staged = [x.strip() for x in out.stdout.splitlines() if x.strip()]
        except Exception as e:
            warnings.append("读不到暂存区（跳过代码改动检查）：%s" % e)
            staged = []
    spec_files = {"f1bridge/spec/需求台账.json", "f1bridge/spec/需求冲突.json",
                  "f1bridge/spec/需求关联例外.json"}
    code_touched = [p for p in staged
                    if (p.startswith("f1bridge/") and p.endswith(".py")) or p in spec_files]
    if code_touched:
        ids, no_reason = parse_message_decl(msg)
        if ids and no_reason is not None:
            errors.append("提交说明不能同时写 Req 和 NoReq（二选一）")
        elif not ids and no_reason is None:
            errors.append(
                "本次改动涉及代码/需求治理文件（%d 个），提交说明必须写一行 `Req: Rxx` "
                "或 `NoReq: 原因`（纯重构/修 Bug 且不改变需求）" % len(code_touched))
        elif no_reason is not None and len(no_reason) < 4:
            errors.append("NoReq 原因太短，写清楚为什么没有需求变化")
        elif ids:
            try:
                data = json.loads(P["req"].read_text(encoding="utf-8"))
                known = {r.get("id") for r in data.get("requirements", [])}
            except Exception as e:
                errors.append("读不了需求台账：%s" % e)
                known = set()
            bad = [x for x in ids if x not in known]
            if bad:
                errors.append("提交说明引用了台账里不存在的需求：%s" % ",".join(bad))
    # 提交时同时跑一遍台账校验（坏台账不许进库）
    errs, _w, _i = run_checks(root)
    errors.extend(errs)
    return errors, warnings


# ---------------------------------------------------------------- 反查 / 摘要
def reverse_lookup(name, root=None):
    """从函数名/文件名反查需求；找不到就明确说「无需求依据 / 见例外」。"""
    P = _paths(root)
    data = json.loads(P["req"].read_text(encoding="utf-8"))
    hits = []
    for r in data.get("requirements", []):
        for imp in (r.get("impl") or []):
            f, fn = str(imp.get("file") or ""), str(imp.get("func") or "")
            if name in (f, fn) or (fn and name in fn) or (f and name == Path(f).stem):
                hits.append((r["id"], r["title"], "%s · %s" % (f, fn)))
    exc = {}
    try:
        exc = json.loads(P["exceptions"].read_text(encoding="utf-8")).get("files", {})
    except Exception:
        pass
    return hits, exc.get(name) or exc.get(name + ".py")


def main(argv=None):
    ap = argparse.ArgumentParser(description="需求台账校验/冲突登记/提交门禁")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--check-commit", metavar="MSG_FILE")
    ap.add_argument("--reverse", metavar="NAME")
    ap.add_argument("--coverage", action="store_true")
    a = ap.parse_args(argv)

    if a.check_commit:
        errs, warns = check_commit_message(a.check_commit)
        for w in warns:
            print("[!] %s" % w)
        if errs:
            print("[X] 提交被需求门禁拦下：")
            for e in errs:
                print("   - %s" % e)
            return 1
        print("[OK] 需求门禁通过")
        return 0

    if a.reverse:
        hits, e = reverse_lookup(a.reverse)
        if hits:
            for rid, title, imp in hits:
                print("%s  %s　←　%s" % (rid, title, imp))
        else:
            print("没有需求挂载：%s" % a.reverse)
            if e:
                print("  例外清单：%s（%s）" % (e.get("reason"), e.get("status")))
            else:
                print("  也不在例外清单 → 属于未登记，需要补需求或登记例外")
        return 0

    if a.coverage:
        errs, warns, info = run_checks()
        print("需求 %d 条；状态分布 %s" % (info.get("reqs"), info.get("status")))
        print("根目录 .py %d 个：挂需求 %d，例外 %d，未登记 %d"
              % (info.get("files_total"), info.get("files_linked"),
                 info.get("files_exception"),
                 info.get("files_total", 0) - info.get("files_linked", 0) - info.get("files_exception", 0)))
        print("冲突条目 %d 条" % info.get("conflicts"))
        for e in errs:
            print("[X] " + e)
        for w in warns:
            print("[!] " + w)
        return 1 if errs else 0

    if a.check:
        errs, warns, info = run_checks()
        for w in warns:
            print("[!] %s" % w)
        for e in errs:
            print("[X] %s" % e)
        if errs:
            print("需求台账检查：%d 项不通过" % len(errs))
            return 1
        print("需求台账检查通过：%d 条需求 / 冲突 %d 条 / 根目录 .py %d（挂需求 %d、例外 %d）"
              % (info["reqs"], info["conflicts"], info["files_total"],
                 info["files_linked"], info["files_exception"]))
        return 0

    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
