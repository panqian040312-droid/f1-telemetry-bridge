# -*- coding: utf-8 -*-
"""2027-01-02 P0-C 门禁测试：台账 schema / 实现引用 / 冲突状态 / 例外覆盖 / 追溯树 / 提交声明。"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import reqgate


def _write(path, obj):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    if isinstance(obj, str):
        Path(path).write_text(obj, encoding="utf-8")
    else:
        Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def _base_root():
    root = Path(tempfile.mkdtemp(prefix="reqgate_test_"))
    (root / "demo.py").write_text("def f():\n    pass\n\nclass K:\n    def m(self):\n        pass\n",
                                  encoding="utf-8")
    ledger = {
        "说明": "test",
        "requirements": [{
            "id": "R1", "title": "测试需求", "quote": "测试原话", "date": "2027-01-02",
            "priority": "未分级", "status": "已实现", "verify": "单测",
            "impl": [{"file": "demo.py", "func": "f", "anchor": "demo"}],
        }],
    }
    conflicts = {"conflicts": [{
        "id": "C-1", "title": "t", "reqs": ["R1"], "status": "resolved",
        "conclusion": "ok",
    }]}
    exc = {"files": {}}
    tree = "# 追溯树\n\n### R1 · 测试需求\n"
    _write(root / "spec" / "需求台账.json", ledger)
    _write(root / "spec" / "需求冲突.json", conflicts)
    _write(root / "spec" / "需求关联例外.json", exc)
    _write(root / "spec" / "树.md", tree)
    return root


def _ok(root):
    errs, warns, info = reqgate.run_checks(root)
    assert not errs, errs
    return warns, info


def test_clean_fixture_passes_and_real_repo_passes():
    root = _base_root()
    try:
        _ok(root)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    # 真实仓库也必须全绿（清单/树/例外已对齐）
    errs, warns, info = reqgate.run_checks()
    assert not errs, errs[:5]
    assert info["reqs"] >= 30 and info["conflicts"] == 5, info


def test_schema_and_impl_errors():
    root = _base_root()
    try:
        p = root / "spec" / "需求台账.json"
        base = json.loads(p.read_text(encoding="utf-8"))

        # 1) 不存在的函数
        d = json.loads(json.dumps(base))
        d["requirements"][0]["impl"][0]["func"] = "nope"
        _write(p, d)
        errs, _, _ = reqgate.run_checks(root)
        assert any("函数不存在" in e for e in errs), errs

        # 2) 方法可用 Class.method 解析
        d = json.loads(json.dumps(base))
        d["requirements"][0]["impl"][0]["func"] = "K.m"
        _write(p, d)
        _ok(root)

        # 3) 已实现但 impl 为空
        d = json.loads(json.dumps(base))
        d["requirements"][0]["impl"] = []
        _write(p, d)
        errs, _, _ = reqgate.run_checks(root)
        assert any("impl 为空" in e for e in errs), errs

        # 4) 非法状态 / 日期 / 重复 ID
        d = json.loads(json.dumps(base))
        d["requirements"][0]["status"] = "差不多好了"
        d["requirements"][0]["date"] = "2027/01/02"
        _write(p, d)
        errs, _, _ = reqgate.run_checks(root)
        assert any("status 不合法" in e for e in errs) and any("日期格式" in e for e in errs), errs
        d = json.loads(json.dumps(base))
        d["requirements"].append(dict(d["requirements"][0]))
        _write(p, d)
        errs, _, _ = reqgate.run_checks(root)
        assert any("ID 重复" in e for e in errs), errs
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_conflict_registry_must_be_terminal():
    root = _base_root()
    try:
        cp = root / "spec" / "需求冲突.json"
        # 未处理状态 → 报错
        _write(cp, {"conflicts": [{"id": "C-1", "reqs": ["R1"], "status": "open",
                                   "conclusion": "x"}]})
        errs, _, _ = reqgate.run_checks(root)
        assert any("冲突状态未处理" in e for e in errs), errs
        # 待用户裁决但没写问题 → 报错
        _write(cp, {"conflicts": [{"id": "C-1", "reqs": ["R1"], "status": "pending_user_decision",
                                   "conclusion": "x"}]})
        errs, _, _ = reqgate.run_checks(root)
        assert any("没有写 question" in e or "没写 question" in e for e in errs), errs
        # 写清 question → 只警告不失败
        _write(cp, {"conflicts": [{"id": "C-1", "reqs": ["R1"], "status": "pending_user_decision",
                                   "conclusion": "x", "question": "要不要？"}]})
        warns, _ = _ok(root)
        assert any("C-1 待用户裁决" in w for w in warns), warns
        # 引用不存在的需求 → 报错
        _write(cp, {"conflicts": [{"id": "C-1", "reqs": ["R9"], "status": "resolved",
                                   "conclusion": "x"}]})
        errs, _, _ = reqgate.run_checks(root)
        assert any("引用了不存在的需求" in e for e in errs), errs
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_unregistered_file_and_tree_sync():
    root = _base_root()
    try:
        # 新文件没挂需求也没进例外 → 报错（防“未登记的新功能”）
        (root / "new_feature.py").write_text("def g():\n    pass\n", encoding="utf-8")
        errs, _, _ = reqgate.run_checks(root)
        assert any("未登记文件" in e and "new_feature.py" in e for e in errs), errs
        # 登记进例外（写明原因与合法状态）→ 通过
        _write(root / "spec" / "需求关联例外.json", {"files": {
            "new_feature.py": {"reason": "实验工具，待确认", "status": "待确认"}}})
        _ok(root)
        # 例外文件不存在 → 报错
        _write(root / "spec" / "需求关联例外.json", {"files": {
            "ghost.py": {"reason": "x", "status": "待确认"}}})
        errs, _, _ = reqgate.run_checks(root)
        assert any("例外清单里的文件不存在" in e for e in errs), errs

        # 树缺需求 / 树有旧需求 → 报错（提醒 trace.py --build）
        _write(root / "spec" / "需求关联例外.json", {"files": {}})
        _write(root / "spec" / "树.md", "# 树\n")
        errs, _, _ = reqgate.run_checks(root)
        assert any("追溯树缺需求" in e for e in errs), errs
        _write(root / "spec" / "树.md", "# 树\n### R1 · x\n### R99 · 旧\n")
        errs, _, _ = reqgate.run_checks(root)
        assert any("已不存在的需求" in e for e in errs), errs
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_commit_message_gate():
    root = _base_root()
    try:
        code = ["f1bridge/coach.py"]
        # 代码改动但没声明 → 拦
        errs, _ = reqgate.check_commit_message(staged=code, root=root, msg_path=None)
        assert any("必须写一行" in e or "Req" in e for e in errs), errs

        def msg(text):
            p = root / "msg.txt"
            p.write_text(text, encoding="utf-8")
            return reqgate.check_commit_message(p, staged=code, root=root)

        e, _ = msg("fix: 调整阈值")
        assert e and any("必须写一行" in x for x in e), e
        e, _ = msg("fix: 调整阈值\n\nReq: R1")
        assert not e, e
        e, _ = msg("fix: 调整阈值\n\nReq: R404")
        assert any("不存在" in x for x in e), e
        e, _ = msg("fix: 调整阈值\n\nReq: R1\nNoReq: 顺手")
        assert any("不能同时" in x for x in e), e
        e, _ = msg("refactor: 改名\n\nNoReq: 纯重命名")
        assert not e, e
        e, _ = msg("refactor: 改名\n\nNoReq: 改")
        assert any("太短" in x for x in e), e

        # 纯文档提交不要求声明
        d, _ = reqgate.check_commit_message(msg_path=None, staged=["docs/a.md"], root=root)
        assert not d, d
        # 改台账（治理文件）也要声明
        s, _ = reqgate.check_commit_message(msg_path=None,
                                            staged=["f1bridge/spec/需求台账.json"], root=root)
        assert s and any("治理文件" in x or "必须写一行" in x for x in s), s
        # Merge 提交放行
        e, _ = msg("Merge branch 'x' into main")
        assert not e, e
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_simulated_new_requirement_stays_in_sync_in_one_change():
    """验收 4：新增一条模拟需求，台账 + 追溯树 + 实现映射 + 门禁在同一次变更里保持同步。"""
    root = _base_root()
    try:
        (root / "demo2.py").write_text("def g():\n    pass\n", encoding="utf-8")
        p = root / "spec" / "需求台账.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        d["requirements"].append({
            "id": "R2", "title": "模拟新需求", "quote": "模拟用户原话", "date": "2027-01-02",
            "priority": "未分级", "status": "已实现", "verify": "单测",
            "impl": [{"file": "demo2.py", "func": "g", "anchor": "demo2"}],
        })
        _write(p, d)
        # 1) 台账加了、树没重建 → 门禁报错
        errs, _, _ = reqgate.run_checks(root)
        assert any("追溯树缺需求：R2" in e for e in errs), errs
        # 2) 同一次变更里把树也更新（等价于 trace.py --build）→ 全绿
        _write(root / "spec" / "树.md", "# 树\n\n### R1 · 测试需求\n\n### R2 · 模拟新需求\n")
        _ok(root)
        # 3) 反查能查到新需求的实现
        hits, _ = reqgate.reverse_lookup("g", root=root)
        assert hits and hits[0][0] == "R2", hits
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main():
    test_clean_fixture_passes_and_real_repo_passes()
    test_schema_and_impl_errors()
    test_conflict_registry_must_be_terminal()
    test_unregistered_file_and_tree_sync()
    test_commit_message_gate()
    test_simulated_new_requirement_stays_in_sync_in_one_change()
    print("test_reqgate: 6/6 OK")


if __name__ == "__main__":
    main()
