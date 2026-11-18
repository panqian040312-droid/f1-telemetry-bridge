# -*- coding: utf-8 -*-
"""播报审计：这句话从"算出来"到"念出来"隔了多久，车又跑了多远。

为什么要这个工具
----------------
电台调度不是想说就说（见 radio.py）：普通消息要等直道，最多等 10 秒；
两句之间还要空 6 秒；排队上限 6 条。于是一条排在队尾的圈速点评，
从算出来到真正出声可能隔半分钟 —— 在 300 kph 下那是 2.5 公里，
一句"你在 T14 前该进站"到那时候早就是废话。

在这之前这件事查不了：桥只记"算出来"的时刻，语音只记"念出来"的时刻，
而且后者只有 HH:MM:SS、没有日期，两边对不上账。
2026-11-07 起两边都记 epoch 秒（bridge._rec → logs/broadcast.jsonl，
speech._log_spoken → run/spoken.txt），这个工具负责把账对上。

能查出四件事
------------
  A 不该出声却出声   赛段不是正赛（15/16/17），却真的念出来了 —— 违反"只播正赛"
  B 前三圈出声       正赛第 1-3 圈念出来了 —— 违反"发车三圈静音"
  C 说晚了           从算出来到念出来超了警戒线（紧急 3 秒 / 普通 8 秒）
  D 算了没说         记了"该说"，但窗口内没听到 —— 被队列丢掉 / 被掐断 / 进程退出

输出一份浅色 HTML（播报审计.html），双击就能看，不往终端刷。

注意 A/B 两条的判据
-------------------
bridge.fire() 里那两道前置拦截都依赖 CUR_SID[0] 认得出赛段。
赛段未知（sid 为 None，比如刚进赛道还没收到 Session 包）时拦不住，
所以 sid=None 的条目单独列成"赛段未知"，不算违规也不算干净 —— 它是真空白。
"""

import html
import json
import os
import sys
import time
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
BROADCAST = os.path.join(HERE, "logs", "broadcast.jsonl")
SPOKEN = os.path.join(HERE, "run", "spoken.txt")
REPORT = os.path.join(HERE, "播报审计.html")

RACE = (15, 16, 17)          # 官方 Session type：正赛 / 正赛2 / 正赛3

# 配对窗口。队列最坏情况：6 条 ×（10 秒等待 + 6 秒间隔）≈ 96 秒，取 120 留余量。
PAIR_WINDOW = 120.0
PAIR_BACK = 0.5              # 往前也认 0.5 秒，抵消同一秒内的先后误差

# 两条警戒线不是拍的：
#   紧急消息电台只等 4 秒（radio.URGENT_MAX_WAIT），超了就已经违反设计 → 取 3.0
#   普通消息等 10 秒（radio.NORMAL_MAX_WAIT）→ 取 8.0
LATE_URGENT = float(os.getenv("F1_LATE_URGENT", "3.0"))
LATE_NORMAL = float(os.getenv("F1_LATE_NORMAL", "8.0"))


# ------------------------------------------------------------------ 读数

def norm(s):
    """归一化：只留中英文和数字。播报文本是 TTS 直接念的，不做改写，
    所以正常情况下两边应该逐字相同；归一化只是防空白差异。"""
    return "".join(ch for ch in (s or "")
                   if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def load_broadcast(path=BROADCAST):
    """读 bridge 记的"算出来"那本账。坏行跳过，不中断。"""
    out, bad = [], 0
    if not os.path.exists(path):
        return out, bad
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if "t" in r and "text" in r:
                out.append(r)
    out.sort(key=lambda r: r["t"])
    return out, bad


def load_spoken(path=SPOKEN):
    """读语音记的"念出来"那本账。

    只认三段格式（epoch / HH:MM:SS / 文本）。旧的两段行没有日期，
    定位不到具体哪一天，硬猜会算出一堆假滞后，所以直接忽略并计数。
    """
    out, old = [], 0
    if not os.path.exists(path):
        return out, old
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            parts = line.rstrip("\n").split("  ", 2)
            if len(parts) == 3:
                try:
                    out.append((float(parts[0]), parts[2]))
                except ValueError:
                    continue
            elif len(parts) == 2:
                old += 1
    out.sort(key=lambda x: x[0])
    return out, old


# ------------------------------------------------------------------ 配对

def pair(live, spokens):
    """把"要说的"和"真说了的"对上。返回 (对上的, 没对上的)。

    配对规则：同一段文本、spoken 时刻落在 fire 之后 PAIR_WINDOW 秒内、
    且每条 spoken 只用一次。文本带具体数字，同场重复率低，够用。
    """
    hit, miss = [], []
    used = [False] * len(spokens)
    for f in live:
        t0 = f["t"] - PAIR_BACK
        t1 = f["t"] + PAIR_WINDOW
        target = norm(f["text"])
        found = None
        for i, (ts, text) in enumerate(spokens):
            if used[i] or ts < t0:
                continue
            if ts > t1:
                break                     # 已排序，后面只会更晚
            if norm(text) == target:
                found = i
                break
        if found is None:
            miss.append(f)
            continue
        used[found] = True
        rec = dict(f)
        rec["t_speak"] = spokens[found][0]
        rec["lag"] = round(spokens[found][0] - f["t"], 2)
        hit.append(rec)
    return hit, miss


def _ran_metres(rec):
    """滞后这段时间车又跑了多少米。spd 是 km/h，滞后是秒。"""
    spd = rec.get("spd") or 0
    return (rec.get("lag") or 0) * spd / 3.6


def analyse(fires, spokens, old_lines, bad_lines):
    """出四类结论。返回一个 dict，渲染和自检都吃它。"""
    live = [f for f in fires if not f.get("muted")]
    hit, miss = pair(live, spokens)

    def late_line(f):
        return LATE_URGENT if f.get("urgent") else LATE_NORMAL

    outside = [f for f in hit if f.get("sid") not in RACE and f.get("sid") is not None]
    unknown = [f for f in hit if f.get("sid") is None]
    # 手动指定赛段期间播出去的条目。它们不算违规也不算干净 ——
    # 判据本身没问题，只是那段的赛段 id 是人给的，不是游戏给的。
    manual = [f for f in hit if f.get("sid_src") == "manual"]
    early = [f for f in hit
             if f.get("sid") in RACE and f.get("lap") and 0 < f["lap"] <= 3]
    late = [f for f in hit if (f.get("lag") or 0) > late_line(f)]
    lags = sorted((f.get("lag") or 0) for f in hit)

    def pct(p):
        if not lags:
            return None
        i = min(int(len(lags) * p), len(lags) - 1)
        return round(lags[i], 2)

    return {
        "fires": len(fires), "live": len(live),
        "muted": len(fires) - len(live),
        "hit": len(hit), "miss": len(miss),
        "spoken_total": len(spokens), "old_lines": old_lines, "bad_lines": bad_lines,
        "outside": outside, "unknown": unknown, "early": early,
        "late": late, "missed": miss, "manual": manual,
        "lags": lags, "p50": pct(0.5), "p90": pct(0.9),
        "lag_max": (round(lags[-1], 2) if lags else None),
        "late_line_normal": LATE_NORMAL, "late_line_urgent": LATE_URGENT,
        "window": PAIR_WINDOW,
    }


# ------------------------------------------------------------------ 渲染

_CSS = """
*{box-sizing:border-box}
body{margin:0;padding:24px 28px;background:#f6f7f9;color:#1f2328;
 font:14px/1.6 "Microsoft YaHei","Segoe UI",sans-serif}
h1{font-size:20px;margin:0 0 4px}
.sub{color:#656d76;font-size:13px;margin-bottom:20px}
.wrap{max-width:1080px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:14px;margin-bottom:22px}
.card{background:#fff;border:1px solid #d8dee4;border-radius:8px;padding:14px 16px}
.card .k{font-size:12px;color:#656d76;margin-bottom:6px}
.card .v{font-size:22px;font-weight:600;line-height:1.2}
.card .n{font-size:12px;color:#656d76;margin-top:6px}
.ok{color:#1a7f37}.bad{color:#d1242f}.warn{color:#bc4c00}
table{width:100%;border-collapse:collapse;background:#fff;
 border:1px solid #d8dee4;border-radius:8px;overflow:hidden;margin-bottom:22px}
th,td{padding:8px 10px;text-align:left;border-bottom:1px solid #eaeef2;font-size:13px;vertical-align:top}
th{background:#f6f8fa;font-weight:600;color:#424a53;white-space:nowrap}
tr:last-child td{border-bottom:none}
td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
h2{font-size:15px;margin:26px 0 10px;padding-left:9px;border-left:3px solid #0969da}
.empty{background:#fff;border:1px dashed #d0d7de;border-radius:8px;padding:20px;color:#656d76}
code{background:#eff1f3;padding:1px 5px;border-radius:4px;font-size:12px}
.foot{margin-top:26px;color:#8c959f;font-size:12px}
"""


def _esc(s):
    return html.escape(str(s if s is not None else ""))


def _lag_table(rows, empty="没有超线的条目"):
    if not rows:
        return '<div class="empty">%s</div>' % _esc(empty)
    out = ['<table><tr><th>算出来的时刻</th><th>第几圈</th><th>赛道位置</th>'
           '<th>当时车速</th><th class="num">滞后</th><th class="num">车又跑了</th>'
           '<th>优先级</th><th>原话</th></tr>']
    for f in rows:
        out.append(
            '<tr><td>%s</td><td class="num">%s</td><td class="num">%s m</td>'
            '<td class="num">%s km/h</td><td class="num"><b>%s s</b></td>'
            '<td class="num">%s m</td><td>%s</td><td>%s</td></tr>' % (
                _esc(time.strftime("%m-%d %H:%M:%S", time.localtime(f["t"]))),
                _esc(f.get("lap")), _esc(f.get("dist")), _esc(f.get("spd")),
                _esc(f.get("lag")), _esc(int(_ran_metres(f))),
                "紧急" if f.get("urgent") else "普通",
                _esc((f.get("text") or "")[:80])))
    out.append("</table>")
    return "".join(out)


def _list_table(rows, empty):
    if not rows:
        return '<div class="empty">%s</div>' % _esc(empty)
    out = ['<table><tr><th>时刻</th><th>赛段</th><th>第几圈</th>'
           '<th>赛道位置</th><th>原话</th></tr>']
    for f in rows:
        out.append('<tr><td>%s</td><td class="num">%s</td><td class="num">%s</td>'
                   '<td class="num">%s m</td><td>%s</td></tr>' % (
                       _esc(time.strftime("%m-%d %H:%M:%S", time.localtime(f["t"]))),
                       _esc(f.get("sid")), _esc(f.get("lap")), _esc(f.get("dist")),
                       _esc((f.get("text") or "")[:80])))
    out.append("</table>")
    return "".join(out)


def render(a):
    """出 HTML 全文。"""
    if a["fires"] == 0:
        body = ('<div class="empty">还没有播报数据。<br><br>'
                '这份账要跑一场正赛才会长出来：桥把每条"算出来"的写进 '
                '<code>logs/broadcast.jsonl</code>，语音把每条"念出来"的写进 '
                '<code>run/spoken.txt</code>，两边都有货了这个页面才有内容。</div>')
        return _page(body)

    n_err = len(a["outside"]) + len(a["early"])
    verdict = ('<div class="card"><div class="k">硬错误（不该说的说了）</div>'
               '<div class="v %s">%d 条</div><div class="n">A 非正赛出声 + B 前三圈出声</div></div>'
               % ("ok" if n_err == 0 else "bad", n_err))

    cards = [
        ('要说的 / 真念了', '%d / %d' % (a["live"], a["hit"]),
         '另有 %d 条被静音挡住（这是正常的）' % a["muted"],
         "ok" if a["hit"] else "warn"),
        ('滞后中位数', ("%.2f s" % a["p50"]) if a["p50"] is not None else "—",
         ('P90 %.2f s，最长 %.2f s' % (a["p90"], a["lag_max"]))
         if a["p90"] is not None else "还没有配对成功的播报",
         "ok" if (a["p90"] or 0) <= a["late_line_normal"] else "warn"),
        ('说晚了', '%d 条' % len(a["late"]),
         '紧急 > %.0f s / 普通 > %.0f s' % (a["late_line_urgent"], a["late_line_normal"]),
         "ok" if not a["late"] else "warn"),
        ('算了没说', '%d 条' % len(a["missed"]),
         '%d 秒内没听到；可能是队列丢弃、被掐断、或进程退出' % int(a["window"]),
         "ok" if not a["missed"] else "warn"),
    ]
    grid = "".join('<div class="card"><div class="k">%s</div><div class="v %s">%s</div>'
                   '<div class="n">%s</div></div>' % (k, c, v, n)
                   for k, v, n, c in cards)

    head = (
        '<h1>播报审计</h1>'
        '<div class="sub">共 %d 条记录（%d 条要说的 / %d 条被静音挡住）｜'
        '念出来 %d 行｜配对成功 %d 条｜配对窗口 %d 秒｜'
        '数据源 <code>logs/broadcast.jsonl</code> + <code>run/spoken.txt</code></div>'
        % (a["fires"], a["live"], a["muted"], a["spoken_total"],
           a["hit"], int(a["window"])))

    body = head + '<div class="grid">%s%s</div>' % (verdict, grid)
    body += (
        '<h2>A 不该出声却出声（赛段不是正赛）</h2>'
        + _list_table(a["outside"], "没有。所有念出来的都在正赛赛段里。")
        + '<h2>B 前三圈出声</h2>'
        + _list_table(a["early"], "没有。发车三圈都守住了。")
        + '<h2>C 说晚了</h2>'
        + _lag_table(a["late"])
        + '<h2>D 算了没说</h2>'
        + _list_table(a["missed"], "没有。要说的都念出来了。"))

    if a["unknown"]:
        body += ('<h2>赛段未知（%d 条，不算违规也不算干净）</h2>' % len(a["unknown"])
                 + _list_table(a["unknown"],
                               "没有。桥在播报时都知道当前是什么赛段。")
                 + '<div class="empty">这几条念出来时桥读不到赛段 id，'
                   '而 <code>fire()</code> 的两道前置拦截都靠赛段 id 判断，'
                   '所以它们既没被"只播正赛"挡住，也没被"三圈静音"挡住。'
                   '要收紧的话得让 fire 在赛段未知时按"最保守"处理。</div>')

    notes = []
    if a.get("manual"):
        notes.append("%d 条播报用的是控制台手动指定的赛段（自动没读到才兜底，"
                     "所以这几条不能当自动判据的成绩看）" % len(a["manual"]))
    if a["old_lines"]:
        notes.append("忽略了 %d 行旧格式播报记录（只有时分秒没有日期，定位不到哪一天）"
                     % a["old_lines"])
    if a["bad_lines"]:
        notes.append("跳过了 %d 行读不出来的 JSON" % a["bad_lines"])
    if a["live"] and a["hit"] < a["live"]:
        notes.append("有 %d 条要在文本和窗口上都没配上对 —— 可能是同一句话被念了两遍、"
                     "或队列里被清了" % (a["live"] - a["hit"]))
    if notes:
        body += '<div class="foot">' + "；".join(_esc(n) for n in notes) + "</div>"
    return _page(body)


def _page(body):
    return ("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            "<title>播报审计</title><style>%s</style></head>"
            "<body><div class=\"wrap\">%s"
            "<div class=\"foot\">%s 生成｜"
            "判据口径见文件头注释，警戒线可用环境变量 "
            "F1_LATE_URGENT / F1_LATE_NORMAL 覆盖</div>"
            "</div></body></html>"
            % (_CSS, body, time.strftime("%Y-%m-%d %H:%M:%S")))


# ------------------------------------------------------------------ 自检

def _selftest():
    """造一组假账，验证配对和四类判定都对。"""
    t0 = 1700000000.0
    fires = [
        # 正常：算出来 2 秒后念
        {"t": t0, "text": "胎还剩六圈", "lap": 10, "dist": 1200.0, "spd": 280.0,
         "sid": 15, "prio": 0, "urgent": False, "key": "wear"},
        # 晚了：14 秒才念（普通线 8 秒）
        {"t": t0 + 10, "text": "黄胎还剩六圈，差四圈", "lap": 11, "dist": 2400.0,
         "spd": 300.0, "sid": 15, "prio": 1, "urgent": False, "key": "pit_call"},
        # 静音挡住的，不该去配对
        {"t": t0 + 20, "text": "第 11 圈完成", "muted": True, "why": "x",
         "lap": 11, "dist": 3000.0, "spd": 250.0, "sid": 15, "prio": 0, "key": "lap"},
        # 前三圈出声（应该被抓）
        {"t": t0 + 30, "text": "刹车温度偏低", "lap": 2, "dist": 800.0, "spd": 200.0,
         "sid": 15, "prio": 0, "urgent": False, "key": "brake_temp"},
        # 非正赛出声（应该被抓）
        {"t": t0 + 40, "text": "这套胎还能跑八圈", "lap": 5, "dist": 1500.0,
         "spd": 260.0, "sid": 6, "prio": 1, "urgent": False, "key": "tyre_life"},
        # 算了但没念
        {"t": t0 + 50, "text": "安全车，进站", "lap": 20, "dist": 4000.0,
         "spd": 80.0, "sid": 15, "prio": 2, "urgent": True, "key": "sc_pit"},
    ]
    spokens = [
        (t0 + 2.0, "胎还剩六圈"),
        (t0 + 24.0, "黄胎还剩六圈，差四圈"),
        (t0 + 31.5, "刹车温度偏低"),
        (t0 + 43.0, "这套胎还能跑八圈"),
    ]
    a = analyse(fires, spokens, old_lines=3, bad_lines=1)
    assert a["live"] == 5, a["live"]                     # 6 条里 1 条被静音
    assert a["hit"] == 4, a["hit"]
    assert len(a["missed"]) == 1, a["missed"]
    assert len(a["early"]) == 1, a["early"]
    assert len(a["outside"]) == 1, a["outside"]
    assert len(a["late"]) == 1, a["late"]                # 14 秒那条
    assert a["late"][0]["text"].startswith("黄胎"), a["late"]
    assert abs(a["late"][0]["lag"] - 14.0) < 0.01, a["late"][0]["lag"]
    assert a["missed"][0]["key"] == "sc_pit"
    # 车又跑了多少米：14 秒 × 300 km/h ÷ 3.6 = 1166 米
    assert abs(_ran_metres(a["late"][0]) - 1166.6) < 1.0, _ran_metres(a["late"][0])
    print("自检通过：%d 条要说的，%d 条对上，%d 条超线，%d 条算了没说，"
          "%d 条前三圈，%d 条非正赛" % (a["live"], a["hit"], len(a["late"]),
                                        len(a["missed"]), len(a["early"]),
                                        len(a["outside"])))
    return a


# ------------------------------------------------------------------ 入口

def main(argv):
    if "--selftest" in argv:
        _selftest()
        return 0
    fires, bad = load_broadcast()
    spokens, old = load_spoken()
    a = analyse(fires, spokens, old, bad)
    path = REPORT
    if "--out" in argv:
        path = argv[argv.index("--out") + 1]
    with open(path, "w", encoding="utf-8") as f:
        f.write(render(a))
    print("报告：%s" % path)
    print("要说的 %d 条，念出来 %d 条，超线 %d 条，算了没说 %d 条"
          % (a["live"], a["hit"], len(a["late"]), len(a["missed"])))
    if "--no-open" not in argv:
        try:
            webbrowser.open("file:///" + path.replace("\\", "/"))
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
