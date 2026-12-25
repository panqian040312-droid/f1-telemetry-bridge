# -*- coding: utf-8 -*-
"""算式通道（calc.py）的回归测试：双路取算式 + 求值器安全边界（不联网、不花 token）。

直接跑，退出码表达结果：

    cd f1bridge
    python tests\\test_calc.py

覆盖：
  c01  求值器：正常算式、白名单函数；非法输入（函数调用、变量名、中文、属性）一律拦住
  c02  parse_json：纯 JSON、包 ```json 代码块、前后带废话
  c03  取算式两路：先直连（apikey），直连不通/没 key 才走 8098 网关（CLI 登录态）
  c04  两条都不通：solve 返回 ok=False，why 里直连、网关两段原因都在
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import ai_direct
import calc

OK = BAD = 0


def check(name, cond, detail=""):
    global OK, BAD
    if cond:
        OK += 1
    else:
        BAD += 1
        print("  ✗ %s %s" % (name, detail))


def _patch(**kw):
    """临时替换 ai_direct 的属性，返回还原函数。"""
    old = {k: getattr(ai_direct, k) for k in kw}
    for k, v in kw.items():
        setattr(ai_direct, k, v)

    def back():
        for k, v in old.items():
            setattr(ai_direct, k, v)
    return back


def c01_eval():
    print("[c01 求值器]")
    check("油量", abs(calc.safe_eval("38.5-2.05*17") - 3.65) < 1e-9)
    check("cliff", abs(calc.safe_eval("0.15*(12-9)") - 0.45) < 1e-9)
    check("函数", abs(calc.safe_eval("sqrt(9)") - 3.0) < 1e-9)
    for bad in ("__import__('os').system('dir')", "a+b", "费+1", "open('x')", "1 if 2 else 3"):
        try:
            calc.safe_eval(bad)
            check("拦住 " + bad, False, "竟然通过了")
        except ValueError:
            check("拦住 " + bad, True)


def c02_parse():
    print("[c02 parse_json]")
    good = '{"expr": "1+1", "unit": "", "say": "二"}'
    check("纯 JSON", calc.parse_json(good).get("expr") == "1+1")
    fence = '```json\n{"expr": "2*3", "unit": "s", "say": "六"}\n```'
    check("代码块", calc.parse_json(fence).get("expr") == "2*3")
    noisy = '好，算式是：{"expr": "3*4", "unit": "kg", "say": "十二"} 就这样'
    check("带废话", calc.parse_json(noisy).get("expr") == "3*4")


def c03_two_paths():
    print("[c03 取算式两路]")
    calls = []

    back = _patch(read_key=lambda: "k",
                  ask_model=lambda p, k: (calls.append("direct") or '{"expr": "1+1"}'),
                  ask_via_gateway=lambda p: (calls.append("gateway") or '{"expr": "2"}'))
    try:
        raw, err = calc._ask_raw("q")
        check("直连通就不走网关", calls == ["direct"] and raw == '{"expr": "1+1"}' and err == "")
    finally:
        back()

    calls = []

    def boom(p, k):
        calls.append("direct")
        raise RuntimeError("401")

    back = _patch(read_key=lambda: "k", ask_model=boom,
                  ask_via_gateway=lambda p: (calls.append("gateway") or '{"expr": "2"}'))
    try:
        raw, err = calc._ask_raw("q")
        check("直连挂→走网关", calls == ["direct", "gateway"] and raw == '{"expr": "2"}', str((calls, raw, err)))
        r = calc.solve("q")
        check("solve 走兜底成功", r.get("ok") is True and r.get("value") == 2, str(r))
    finally:
        back()

    calls = []
    back = _patch(read_key=lambda: "", ask_model=lambda p, k: calls.append("direct") or "",
                  ask_via_gateway=lambda p: calls.append("gateway") or '{"expr": "3"}')
    try:
        raw, err = calc._ask_raw("q")
        check("没 key 不试直连直接走网关", calls == ["gateway"] and raw == '{"expr": "3"}', str(calls))
    finally:
        back()


def c04_both_fail():
    print("[c04 两条都不通]")
    def boom(p, k):
        raise RuntimeError("timeout")

    def gboom(p):
        raise RuntimeError("gateway down")

    back = _patch(read_key=lambda: "k", ask_model=boom, ask_via_gateway=gboom)
    try:
        raw, err = calc._ask_raw("q")
        check("返回 None 且带两段原因",
              raw is None and "直连" in err and "网关" in err, str((raw, err)))
        r = calc.solve("q")
        check("solve ok=False 不抛错",
              r.get("ok") is False and "取算式失败" in (r.get("why") or ""), str(r))
    finally:
        back()


CASES = [c01_eval, c02_parse, c03_two_paths, c04_both_fail]


def main():
    for fn in CASES:
        fn()
    print("\n结果：%d 通过，%d 失败" % (OK, BAD))
    return 0 if BAD == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
