# -*- coding: utf-8 -*-
"""把 tools/pre-commit 装进 .git/hooks/pre-commit。

为什么要分两步：
    `.git/` 目录不参与版本控制，换台电脑克隆下来 hook 就没了。
    所以检查逻辑放在 `tools/pre-commit` 跟着项目走，这个脚本只负责复制过去。
    换电脑之后跑一次就行，重复跑没有副作用。

用法：
    python setup-hooks.py           装（或更新到最新）
    python setup-hooks.py --check   只看看装没装，不改东西
"""

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "tools", "pre-commit")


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
    if not os.path.exists(SRC):
        print("找不到检查脚本：%s" % SRC)
        return 1
    root = repo_root()
    if not root:
        print("这里不是 git 仓库，或者 git 不在 PATH 上 —— 装不了。")
        return 1

    dst = os.path.join(root, ".git", "hooks", "pre-commit")
    want = _read(SRC)
    installed = os.path.exists(dst) and _read(dst) == want

    if "--check" in argv:
        if installed:
            print("已装好：%s" % dst)
            return 0
        print("还没装（或内容和 tools/pre-commit 不一致）：%s" % dst)
        return 0

    if installed:
        print("已经是最新的，没动：%s" % dst)
        return 0

    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst, "w", encoding="utf-8", newline="") as f:
        f.write(want)
    try:
        os.chmod(dst, 0o755)          # Windows 上只改只读位，git 靠 shebang 跑，无害
    except OSError:
        pass
    print("已装：%s" % dst)
    print("下次 git commit 会先扫一遍暂存区，发现密钥就拦下。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
