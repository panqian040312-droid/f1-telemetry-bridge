# -*- coding: utf-8 -*-
"""把 tools/pre-commit 与 tools/commit-msg 装进 .git/hooks/。

为什么要分两步：
    `.git/` 目录不参与版本控制，换台电脑克隆下来 hook 就没了。
    所以检查逻辑放在 `tools/` 跟着项目走，这个脚本只负责复制过去。
    换电脑之后跑一次就行，重复跑没有副作用。

两个钩子：
    pre-commit   扫密钥（原来就有）+ 跑 `reqgate.py --check`（台账/冲突/树/例外一致）
    commit-msg   改代码或治理文件时，提交说明必须写 `Req: Rxx` 或 `NoReq: 原因`

用法：
    python setup-hooks.py           装（或更新到最新）
    python setup-hooks.py --check   只看看装没装，不改东西
"""

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
HOOKS = [
    ("pre-commit", "提交前：扫密钥 + 需求台账检查"),
    ("commit-msg", "提交说明：代码改动必须声明 Req / NoReq"),
]


def _read(path):
    with open(path, "r", encoding="utf-8", newline="") as f:
        return f.read()


def repo_root():
    """仓库根目录。不在 git 仓库里就返回 None。"""
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"],
                             cwd=HERE, capture_output=True, text=True, timeout=15)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except Exception:
        pass
    return None


def main(argv):
    check_only = "--check" in argv
    root = repo_root()
    if not root:
        print("这里不是 git 仓库，或者 git 不在 PATH 上 —— 装不了。")
        return 1

    rc = 0
    for name, desc in HOOKS:
        src = os.path.join(HERE, "tools", name)
        if not os.path.exists(src):
            print("找不到检查脚本：%s" % src)
            rc = 1
            continue
        dst = os.path.join(root, ".git", "hooks", name)
        want = _read(src)
        installed = os.path.exists(dst) and _read(dst) == want

        if check_only:
            if installed:
                print("已装好：%s" % dst)
            else:
                print("还没装（或内容和 tools/%s 不一致）：%s" % (name, dst))
            continue

        if installed:
            print("已经是最新的，没动：%s" % dst)
            continue

        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "w", encoding="utf-8", newline="") as f:
            f.write(want)
        try:
            os.chmod(dst, 0o755)      # Windows 上只改只读位，git 靠 shebang 跑，无害
        except OSError:
            pass
        print("已装：%s（%s）" % (dst, desc))

    if not check_only and rc == 0:
        print("下次 git commit 会先扫密钥并跑需求台账检查；提交说明由 commit-msg 检查（改代码要写 Req: Rxx 或 NoReq: 原因）。")
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
