# -*- coding: utf-8 -*-
"""让模型"临场算"——但它只出算式，数字由本地精确求值。

## 为什么要有这个文件（2026-12-10 实测）

直接问 `deepseek-v4.1-flash` 拿数字，四道题对两道：

| 题 | 模型答案 | 正确 |
|---|---|---|
| 剩 12 圈、每圈慢 0.35 秒，丢多少 | 4.2 秒 | ✓ |
| 前车差 3.4 秒、每圈快 0.45 秒、剩 6 圈能否追上 | 差 0.7 秒，追不上 | ✓ |
| 油 38.5 kg、每圈 2.05 kg、剩 17 圈够不够 | **不够，差 3.35 kg** | ✗（够，余 3.65 kg） |
| 第 38→43 圈进站、胎龄 9、cliff 12、衰减 0.15 秒/圈 | **3.6 秒** | ✗（0.45 秒） |

错的那两道都是"三步以上 + 带小数 + 多条件"，而且**错得像对的** —— 比赛里没法察觉。
但它给的**公式**是对的（同一次测试里它主动写出 `((2.48+1.3-0.62)/4)×100`）。

所以分工改成：**模型负责"该加该减"的语义，Python 负责精度。**

⚠️ 但它**不能**替你保证"建模对"。实测同一道 cliff 题，算式通道给出的
`0.15*(43-38)` = 0.75 秒 —— 算式本身算对了，**问题理解错了**（该用"到 cliff 的 3 圈"，
不是"到进站口的 5 圈"）。区别在于：纯问答时代你看不出它错在哪，算式通道把它的理解
摆在桌面上，一眼能挑出来。所以关键量（进站窗口、罚时、胎龄）必须写在 `coach.py` 的判据里，
这个通道只留给出"临时、非关键、人能一眼核对算式"的问题。

## 用法

    python calc.py --check                     # 求值器自检（不花 token）
    python calc.py --ask "还剩 17 圈，每圈耗 2.05 kg，油 38.5 kg 够不够"
    python calc.py --ask "..." --json          # 给程序吃

程序里调用：`from calc import solve` → `solve(question)` 返回
`{"expr","unit","value","say","ok"}`，失败时 `ok=False` 并带 `why`。
取算式两条路：先 apikey 直连（`ai_direct.ask_model`），不通再走 8098 网关
（`ai_direct.ask_via_gateway`，CLI 本机登录态），两条都不通才报 `why`。
"""
import argparse
import ast
import json
import operator
import re
import sys

# 求值白名单：只有数、四则、幂、括号、几个纯函数。没有变量名，没有属性访问。
_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
        ast.Mod: operator.mod, ast.Pow: operator.pow}
_UN = {ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS = {"abs": abs, "round": round, "min": min, "max": max, "sqrt": lambda x: x ** 0.5}

PROMPT = """你是 F1 比赛工程师的计算器。只输出一行 JSON，不要任何解释、不要代码块。

格式：{"expr": "纯算术式", "unit": "结果的单位", "say": "一句人话，不超过20字"}

规则：
- expr 里只许出现数字、+ - * / ** ( ) 和 sqrt/min/max/abs/round，不许出现中文、变量名、单位。
- 所有单位换算你自己在算式里做完（例如"每圈 0.35 秒、共 12 圈"写成 0.35*12）。
- 百分比写成分数（62% → 0.62），不要写 % 号。
- 算不出来就把 expr 写 null。

问题：__Q__"""

CJK = re.compile(r"[\u4e00-\u9fff]")


def safe_eval(expr):
    """只认数字和四则/幂/括号/白名单函数。非法一律抛 ValueError。"""
    if not isinstance(expr, str) or not expr.strip():
        raise ValueError("算式为空")
    if CJK.search(expr):
        raise ValueError("算式里有中文")
    node = ast.parse(expr, mode="eval").body

    def walk(n):
        if isinstance(n, ast.Constant):
            if not isinstance(n.value, (int, float)):
                raise ValueError("只允许数字")
            return n.value
        if isinstance(n, ast.BinOp):
            fn = _BIN.get(type(n.op))
            if not fn:
                raise ValueError("不支持的运算符")
            return fn(walk(n.left), walk(n.right))
        if isinstance(n, ast.UnaryOp):
            fn = _UN.get(type(n.op))
            if not fn:
                raise ValueError("不支持的一元运算")
            return fn(walk(n.operand))
        if isinstance(n, ast.Call):
            name = getattr(n.func, "id", None)
            if name not in _FUNCS or n.keywords:
                raise ValueError("不支持的函数")
            return _FUNCS[name](*[walk(a) for a in n.args])
        raise ValueError("表达式里出现了不允许的东西：%s" % type(n).__name__)

    return walk(node)


def parse_json(text):
    """模型偶尔包 ```json，偶尔前后带废话，尽量捞出来。"""
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?|```$", "", t, flags=re.M).strip()
    try:
        return json.loads(t)
    except ValueError:
        pass
    m = re.search(r"\{[^{}]*\"expr\"[^{}]*\}", t, re.S)
    if not m:
        raise ValueError("模型没按要求给 JSON：%s" % (t[:80] or "空"))
    return json.loads(m.group(0))


def _ask_raw(prompt, key=None):
    """拿模型原文：先直连（apikey.txt），不通再走 8098 网关（CLI 登录态）。"""
    from ai_direct import ask_model, read_key, ask_via_gateway
    errs = []
    k = key or read_key()
    if k:
        try:
            return ask_model(prompt, k), ""
        except Exception as e:
            errs.append("直连：%s" % str(e)[:80])
    else:
        errs.append("直连：没读到 apikey.txt")
    try:
        return ask_via_gateway(prompt), ""
    except Exception as e:
        errs.append("网关：%s" % str(e)[:80])
    return None, "；".join(errs)


def solve(question, key=None):
    """问模型 → 拿算式 → 本地算。返回 dict，永不抛异常。"""
    try:
        raw, err = _ask_raw(PROMPT.replace("__Q__", question), key)
        if raw is None:
            raise RuntimeError(err)
        d = parse_json(raw)
    except Exception as e:                      # 链路问题：老实报，不编
        return {"ok": False, "why": "取算式失败：%s" % e, "expr": None,
                "value": None, "unit": None, "say": None}

    expr = d.get("expr")
    if not expr or str(expr).lower() in ("null", "none"):
        return {"ok": False, "why": "模型说这题没法用算式表达", "expr": None,
                "value": None, "unit": d.get("unit"), "say": d.get("say")}
    try:
        val = safe_eval(str(expr))
    except Exception as e:
        return {"ok": False, "why": "算式不能求值：%s" % e, "expr": str(expr),
                "value": None, "unit": d.get("unit"), "say": d.get("say")}
    if isinstance(val, float):
        val = round(val, 2) if abs(val) >= 0.01 else round(val, 4)
    return {"ok": True, "expr": str(expr), "value": val,
            "unit": d.get("unit") or "", "say": d.get("say") or "", "why": ""}


def check():
    """求值器自检：不碰网络、不花 token。用实测里模型算错的那几道当靶子。"""
    cases = [
        ("33 圈 * 0.35", "0.35*12", 4.2),
        ("进站账", "21-0.8*24", 1.8),
        ("够不够油", "38.5-2.05*17", 3.65),
        ("cliff 前额外衰减", "0.15*(12-9)", 0.45),
        ("追前车", "3.4-0.45*6", 0.7),
        ("电量百分比", "(2.48+1.3-0.62)/4*100", 79.0),
        ("函数", "round(21/0.45,1)", 46.7),
        ("嵌套", "sqrt((3*3)+(4*4))", 5.0),
    ]
    bad = 0
    print("求值器自检：")
    for name, expr, want in cases:
        try:
            got = safe_eval(expr)
            got = round(float(got), 4)
            ok = abs(got - want) < 1e-6
        except Exception as e:
            got, ok = str(e), False
        print("  %-16s %-24s → %-10s 期望 %-8s %s"
              % (name, expr, got, want, "OK" if ok else "×"))
        bad += 0 if ok else 1

    print("\n挡非法输入的检查：")
    for expr in ("__import__('os').system('dir')", "a+b", "费+1", "open('x')"):
        try:
            safe_eval(expr)
            print("  %-30s × 竟然通过了" % expr)
            bad += 1
        except ValueError as e:
            print("  %-30s 拦住（%s）" % (expr, str(e)[:20]))
    print("\n结论：%s" % ("全部通过" if not bad else "有 %d 项不对" % bad))
    return 0 if not bad else 1


def main():
    ap = argparse.ArgumentParser(description="模型出算式，本地算数")
    ap.add_argument("--ask", help="问一句，模型出算式、本地求值")
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    ap.add_argument("--check", action="store_true", help="求值器自检")
    a = ap.parse_args()

    if a.check or not a.ask:
        return check()

    import time
    t0 = time.time()
    r = solve(a.ask)
    r["elapsed_ms"] = int((time.time() - t0) * 1000)
    if a.json:
        print(json.dumps(r, ensure_ascii=False))
        return 0 if r["ok"] else 1
    if not r["ok"]:
        print("✗ %s" % r["why"])
        if r["expr"]:
            print("  模型给的算式：%s" % r["expr"])
        return 1
    print("算式  %s" % r["expr"])
    print("结果  %s %s（本地求值，%d ms）" % (r["value"], r["unit"], r["elapsed_ms"]))
    print("播报  %s" % r["say"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
